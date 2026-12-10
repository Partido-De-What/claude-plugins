"""One question to many free models at once, and the model council built on it.

    chat.py spawn consult PROMPT.md OUT_DIR [--top N | --per-host N] [--stealth] [--new-since DATE] [--ids host:id,id] [--openrouter]
                          [--attach FILE ...] [--web] [--deadline S] [--max-tokens N] [--retry-failed] [--retry-dead] [--claude MODEL] [--dry]
                          [--once | --budget N] [--effort low|medium|high|xhigh|max]
    chat.py spawn council "the situation" [OUT_DIR] [--n 10] [--attach FILE ...] [--web] [--once | --budget N] [--effort E]

A room wrote the consult by hand five times (consulto.py, chiedi.py); here it is, with what those scripts patched from outside.
No budget of tokens of our own: the output asked is the most the host takes (correct() lowers it at the host's 400), there is no
deadline unless one is given, a route waits an hour for a byte when it is the model's only one (C1: when another route is free, a stream that says
nothing is left after STALL seconds, and a host that asks for more than RATE_SWITCH seconds of waiting is left for the other route, C2), searching is
not counted. One cap there is, on requests (Q4): a
question may send BUDGET (5) requests to the hosts, the first, the tries after a 429, the corrections, the resumes, the empty
answers asked again and the repairs all counted (--once: one request and no other); a round of searching starts the count again.
The models stand in the line of their host (Q1, one request in flight on a host) and are asked in an order that alternates hosts
(Q3). A council (C6) keeps N models in flight: a model gives its place to the next one only when it fails, never because it is slow, and
the council waits for every model it asked: the strong ones think and search for 10-40 minutes. What still cuts an answer (the host's quota, a gateway's duration limit, a truncated or empty answer) is written in the
outcome, never silent, and never saved as an answer.

OUT_DIR/<model>.md is one answer, with its outcome in the head; OUT_DIR/stato.json is the state, written while the models think
(seconds, characters of thought and of answer, searches, the route in use) and at the end with every route tried and why it
fell. The same command again asks only the models that have no answer yet. What each route did is remembered across runs
(<config>/chatroom/spawn/consult_memory.json): a route that asked money or is not a chat model is skipped next time, the ones
that answered long questions are tried first."""
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PARTIAL_EVERY = 30                                   # seconds between two saves of what a stream said so far (H2)
MAX_OUT = 65536           # output asked of a host that does not say its own maximum
MAX_CAP = 262144          # a truncated answer is asked again with twice the output, up to this
STALL = (180.0, 300.0)    # C1: seconds a route may send no byte at all, and nothing but keep-alives (no text, thought or call), before it is left for another route
RATE_SWITCH = 10.0        # C2: a wait longer than this, asked by a host, is not waited for when the model has another route
READ_LONG = 3600          # seconds without a byte before a route is given up: a model that thinks, a host that does not stream
MIN_CHARS = 400           # shorter is an empty answer or a refusal
WORKERS = 20
TOOL_ROUNDS = 40          # a guard, not a budget: past this many rounds of searching the next one is asked without tools, and said
GATEWAY_S = {'kilo': 600}  # gateways that close a request after so many seconds; more are learnt from their error text
PERMANENT = {'not_free', 'not_chat', 'not_found', 'paid_only', 'no_free'}   # what a route did that will not change tomorrow (not_free: until catalog.NOT_FREE_S, Q8)
# C3: what a route's failure says about the route. A QUESTION kind is the question's doing (too long, a deadline, a thought that
# used the whole output): it does not change where the route stands. A HARD kind (the key, the plan, the model gone) is the
# route's at once. Any other is of the moment: it counts only when it comes FAILS times within FAIL_S
QUESTION = {'too_large', 'context', 'bad_request', 'deadline', 'truncated', 'short', 'no_output', 'gateway', 'budget'}
HARD = PERMANENT | {'auth', 'forbidden', 'payment', 'quota', 'account'}
FAILS, FAIL_S = 3, 900.0
BUDGET = 5                # Q4: requests one question may send to the hosts (the first included); --once is 1, --budget N is N
TPM_ROOM = 512            # Q9: a question that leaves a host's minute fewer tokens than this for the answer is not sent there
LIVE_EVERY = 5            # seconds between two writes of the live state
TEXT_CALL = re.compile(r'<tool_call\b|<\|tool_call|<function[=\s>]|\binvoke name=|\bfunction=\w+|"name"\s*:\s*"(?:search_web|search_arxiv|read_page|cerca\w*)"', re.I)
_GATEWAY = re.compile(r'(\d{2,5})[- ]second', re.I)
_TPM = re.compile(r'limit\s+(\d{1,9})\s*,\s*requested\s+(\d{1,9})', re.I)

COUNCIL = """You are one of {n} independent advisers, each a different AI model, asked the same thing at the same time. The user describes a
situation, a problem or some information below. Answer in the language the user writes in, with exactly three sections:

1. Improvements: concrete changes that would make the result better, the most valuable first, each with why.
2. Constructive fact-check: statements in the user's text that are wrong, outdated or unverified; for each, what is true instead and
   how sure you are (a source when you have one). Say plainly when everything checks out.
3. Brilliant ideas: non-obvious moves with high leverage that the user has probably not considered.

Be specific to this situation: no generic advice, no restating the question. If something essential is missing, say what and why.

=== THE USER'S REQUEST ===
{question}"""


# ------------------------------------------------------------------ memory of the routes, across runs
def mem_path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'consult_memory.json'


def priority_path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'council_priority.json'


def load_priority():
    """H15: the user's own order for the council: {'tiers': [[name, ...], ...], 'votes': {name: vote}}; {} when none"""
    try:
        d = json.loads(priority_path().read_text(encoding='utf-8'))
        return d if isinstance(d, dict) and isinstance(d.get('tiers'), list) else {}
    except (OSError, ValueError):
        return {}


def parse_priority(text):
    """'1: muse-ember-1-1=9, step-5-preview=8; 2: qwen3-8-27b=6.5' -> {'tiers', 'votes'}; a tier number is optional"""
    from spawn.catalog.identity import canonical_id
    tiers, votes = [], {}
    for part in [p for p in text.split(';') if p.strip()]:
        part = re.sub(r'^\s*\d+\s*:', '', part)
        names = []
        for item in [x.strip() for x in re.split(r',(?=\s*[^=,]+=|\s*[A-Za-z][^=,]*(?:,|$))', part) if x.strip()]:   # M5: "8,5" stays a vote
            name, _, vote = item.partition('=')
            name = canonical_id(name.strip().replace(' ', '-'))    # M5: "Muse Ember 1.1" and "qwen3.8-27b" as the catalog names them
            if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,80}', name):
                raise ValueError(f'not a model name: {name!r}')
            names.append(name)
            if vote.strip():
                votes[name] = float(vote.replace(',', '.'))
        if names:
            tiers.append(names)
    if not tiers:
        raise ValueError('no model named')
    return {'tiers': tiers, 'votes': votes}


def prioritize(models, prio):
    """H15: the models of the user's tiers first, tier by tier, in its order; the rest after them as they were (smartest first).
    A name matches a catalog key, or the key without its sizes (nemotron-3-ultra for nemotron-3-ultra-550b-a55b)"""
    from spawn.catalog.identity import no_size
    first, used = [], set()
    for tier in prio.get('tiers') or []:
        for name in tier:
            m = (next((m for m in models if m['canonical'] not in used and m['canonical'] == name), None)
                 or next((m for m in models if m['canonical'] not in used and no_size(m['canonical']) == name), None))   # B3: the exact name first
            if m:
                first.append({**m, 'prio': len(first)})     # A1: the rank the council keeps whatever the host
                used.add(m['canonical'])
    return first + [m for m in models if m['canonical'] not in used]


def load_mem(path):
    try:
        got = json.loads(Path(path).read_text(encoding='utf-8'))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def save_mem(path, mem):
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(path).with_suffix('.tmp')
        tmp.write_text(json.dumps(mem, ensure_ascii=False, indent=1), encoding='utf-8')
        tmp.replace(path)
    except OSError:
        pass


# ------------------------------------------------------------------ what to ask
def with_files(prompt, attach=()):
    """the prompt and the files to read with it, each under its name"""
    parts = [prompt.rstrip()]
    for f in attach or ():
        p = Path(f)
        parts.append(f"===== FILE: {p.name} =====\n{p.read_text(encoding='utf-8', errors='replace').rstrip()}")
    return '\n\n'.join(parts) + '\n'


def _free(r, has_key):
    from spawn.catalog import catalog
    return catalog.is_free(r) and has_key(r['adapter'])           # Q8: a route marked not free by an answer is free again after catalog.NOT_FREE_S


def _routes(m, has_key):
    from spawn.catalog import catalog
    proof = getattr(catalog, 'proof_rank', None)                        # H6: 0 answered a real try, 1 never tried, 2 failed; absent: no order
    rs = [r for r in m.get('routes') or [] if _free(r, has_key)]
    return sorted(rs, key=lambda r: (r['adapter'] == 'huggingface', proof(m, r) if proof else 0))      # huggingface last: its quota ends at the ping


def pick(top=60, ids=None, openrouter=False, catalog_models=None, has_key=None, live=None, per_host=None, stealth=False,
         new_since=None, mem=None, priority=None):
    """the models to ask: [(prefix, model)]. From the catalog, smartest first: the first `top`, or the first `per_host` of every
    host with a key (a model picked for a host is asked there first); `stealth` adds the stealth models of OpenRouter's live list;
    `new_since` (YYYY-MM-DD) adds the models the consult never asked, or first asked since that day. Or a host and ids chosen by
    hand (`ids` = 'host:id,id'), or the live list of OpenRouter (`openrouter`)."""
    if ids:                                           # H9: 'host:id,id' or several hosts: 'host:id,id;host2:id' or 'host:id,host2:id2'
        out, host = [], None
        for part in [x.strip() for x in ids.replace(';', ',').split(',') if x.strip()]:
            h, sep, i = part.partition(':')
            if sep and h and re.fullmatch(r'[A-Za-z][\w-]*', h) and (host is None or h != host or i):
                if h in known_hosts() or host is None:
                    host, part = h, i
            if part:
                out.append((host or '', part))
        names = [i.replace('/', '_').replace(':', '_') for _, i in out]
        return [('', {'canonical': n if names.count(n) == 1 else f'{n}@{h}', 'aa': None,    # H11: names as the council's, the host only when two share one
                      'routes': [{'adapter': h, 'model_id': i, 'free': True}]}) for (h, i), n in zip(out, names)]
    live_rows = lambda rows: [('', {'canonical': m['id'].replace('/', '_').replace(':', '_'), 'aa': None, 'ctx': m.get('context_length'),
                                      'routes': [{'adapter': 'open_router', 'model_id': m['id'], 'free': True, 'ctx': m.get('context_length')}]})
                              for m in rows]
    if openrouter:
        import research
        return live_rows(research.panel_models(live or [])[:top])
    from spawn.catalog import catalog
    models = [m for m in sorted(catalog_models if catalog_models is not None else catalog.load()['models'], key=catalog.order)
              if _routes(m, has_key)]
    if priority:                                      # H15: the council asks the user's own tiers first
        models = prioritize(models, priority)
    if per_host:
        hosts, out, seen = {}, [], set()
        for m in models:
            for r in _routes(m, has_key):
                if len(hosts.setdefault(r['adapter'], [])) < per_host and m['canonical'] not in seen:
                    hosts[r['adapter']].append(m['canonical'])
                    seen.add(m['canonical'])
                    first = [x for x in m['routes'] if x is r] + [x for x in m['routes'] if x is not r]
                    out.append(('', {**m, 'routes': first}))
                    break
    else:
        out = [('', m) for m in models][:top]
    if new_since:
        seen_at = (mem or {}).get('seen', {})
        since = time.mktime(time.strptime(new_since, '%Y-%m-%d'))
        have = {m['canonical'] for _, m in out}
        out += [('', m) for m in models if m['canonical'] not in have and seen_at.get(m['canonical'], since) >= since]
    if stealth and live:
        have = {m['canonical'] for _, m in out}
        out += [x for x in live_rows([m for m in live if 'stealth' in (str(m.get('name', '')) + str(m.get('description', ''))).lower()])
                if x[1]['canonical'] not in have]
    return out


def known_hosts():
    """the provider names chat.py knows (an id can hold ':' too, as OpenRouter's ':free')"""
    try:
        from spawn.providers import catalog as providers
        return set(providers.FREE)
    except Exception:
        return set()


def quota_note(host, left, tokens_in, models):
    """the line said before a round when a host gives so many free tokens a day (xKiro): how many of its models the question fits"""
    each = tokens_in + 8000                          # shortcut: the answer counted at 8k tokens; a long thinker spends more
    fits = int(left // each) if left else 0
    return (f"{host}: {int(left or 0):,} free tokens left today; the question (~{tokens_in:,} tokens in) fits about {fits} of its "
            f"{models} models, the smartest are asked first" + (' (the others will find the quota over)' if fits < models else ''))


# ------------------------------------------------------------------ one route
def estimate(text):
    return int(len(text) / 3.2) + 1                  # as openai_compat.estimate_tokens: 3.2 characters a token, prudently


def looks_like_call(text):
    """a tool call written as text (Kilo, NVIDIA): short, or the call right at the start; an answer that talks about tool calls is not one"""
    t = (text or '').strip()
    return bool(TEXT_CALL.search(t)) and (len(t) < 2000 or bool(TEXT_CALL.search(t[:300])))


def _kind_of(exc):
    """the error's kind, with what the catalog knows of the service's own answers (paid only, not a chat model, no free tier)"""
    from spawn.catalog import catalog
    kind, detail = getattr(exc, 'kind', type(exc).__name__), str(getattr(exc, 'detail', ''))
    if kind == 'forbidden' and catalog._PAID.search(detail):
        return 'paid_only'
    if kind == 'bad_request' and catalog._NOT_CHAT.search(detail):
        return 'not_chat'
    if kind == 'quota' and re.search(r'limit:\s*0\b', detail):
        return 'no_free'
    return kind


# ------------------------------------------------------------------ which route first, which host next (Q3), what a round asks (Q5)
def _lapsed(last, now):
    """Q8: what a route did that asked money does not hold for ever: after catalog.NOT_FREE_S it is tried once more"""
    from spawn.catalog import catalog
    return last.get('kind') == 'not_free' and now - (last.get('at') or 0) > catalog.NOT_FREE_S


def _class(last, now):
    """C3: 0 answered a long question before, 1 never tried (or failed only on the question's account), 2 failing now: refused for what
    it is (key, plan, model gone) or FAILS failures of its own within FAIL_S. A success clears the failures"""
    if not last:
        return 1
    if not last.get('ok') and last.get('kind') in HARD:
        return 2
    if len([t for t in last.get('fails') or [] if now - t < FAIL_S]) >= FAILS:
        return 2
    return 0 if last.get('ok') else 1


def ranked(m, has_key, routes_mem, retry_dead=False, pref=None, now=None):
    """([(class, route)] best first, [routes left out]) of one model: class 0 answered a long question before, 1 never tried, 2
    failed before; a route whose last outcome will not change (PERMANENT) is left out and said, unless retry_dead. pref: the
    host the round gave this model (Q3): first among the routes of its class"""
    rs, skipped, now = [], [], now or time.time()
    dead = ((m.get('probe') or {}).get('tries') or {})
    for r in _routes(m, has_key):
        last = routes_mem.get(f"{r['adapter']}|{r['model_id']}") or {}
        gone = last.get('kind') if last.get('kind') in PERMANENT and not _lapsed(last, now) else dead.get(r['adapter']) if dead.get(r['adapter']) in PERMANENT else None
        if gone and not retry_dead:
            skipped.append({'host': r['adapter'], 'model_id': r['model_id'], 'kind': gone, 'detail': 'skipped: remembered from an earlier try (--retry-dead to try it)'})
        else:
            rs.append((_class(last, now), r))
    return sorted(rs, key=lambda x: (x[0], 0 if pref and x[1]['adapter'] == pref else 1)), skipped


def first_hosts(rs, held=lambda r: False):
    """the hosts a model may be asked on first: those of its routes of the best class, the ones not held out first"""
    if not rs:
        return []
    best = rs[0][0]
    hosts = [r['adapter'] for c, r in rs if c == best and not held(r)]
    return list(dict.fromkeys(hosts or [r['adapter'] for c, r in rs if c == best]))


def _next(rest, hosts_of, used):
    """Q3: of the models waiting, the one whose host has been given the fewest models so far, the smartest of them (the list is
    in order of wit): (its index, its host). A model that goes to a host nobody was sent to yet always comes before one that
    goes to a host already used, so five strong models of one host are not asked one after the other while the rest wait"""
    pr = [(item[2]['prio'], i) for i, item in enumerate(rest) if item[2].get('prio') is not None]
    if pr:                                            # H15, A1: the user's tiers come first, whatever the host; the balance is for the rest
        i = min(pr)[1]
        hosts = hosts_of(rest[i][2]) or ['']
        return i, min(hosts, key=lambda h: used.get(h, 0))
    best = None
    for i, item in enumerate(rest):
        hosts = hosts_of(item[2]) or ['']
        host = min(hosts, key=lambda h: used.get(h, 0))
        if best is None or used.get(host, 0) < best[0]:
            best = (used.get(host, 0), i, host)
            if best[0] == 0:
                break
    return best[1], best[2]


def spread(items, hosts_of):
    """Q3: items [(n, prefix, model)], smartest first, in the order they are asked, alternating hosts; and {canonical: host}"""
    rest, used, order, assigned = list(items), {}, [], {}
    while rest:
        i, host = _next(rest, hosts_of, used)
        item = rest.pop(i)
        used[host] = used.get(host, 0) + 1
        assigned[item[2]['canonical']] = host
        order.append(item)
    return order, assigned


def estimate_requests(picked, has_key, n=BUDGET, need=None, mem=None, retry_dead=False):
    """Q5: what the round will ask of each host, before it starts: {host: {'models', 'lo', 'hi'}}. Each model sends at least one
    request and at most n (the cap of a question, None: no cap, hi is None); with `need` (the council) the first `need` models in
    the order they are asked. A model with no route here is left out"""
    routes_mem = (mem or {}).get('routes') or {}
    hosts_of = lambda m: first_hosts(ranked(m, has_key, routes_mem, retry_dead)[0])
    order, assigned = spread([(i + 1, p, m) for i, (p, m) in enumerate(picked)], hosts_of)
    per = {}
    for _, _, m in (order[:need] if need else order):
        host = assigned.get(m['canonical'])
        if host:
            d = per.setdefault(host, {'models': 0, 'lo': 0, 'hi': 0})
            d['models'] += 1
            d['lo'] += 1
            d['hi'] = None if n is None or d['hi'] is None else d['hi'] + n
    return per


def estimate_lines(per, n=BUDGET, need=None):
    """the lines `--dry` and the start of a round print: the estimate of requests per host"""
    from i18n import say
    hi = lambda x: say('spawn.consult.est.nocap') if x is None else x
    lines = [say('spawn.consult.est.head', n=hi(n)) + (say('spawn.consult.est.need', need=need) if need else '')]
    for host, d in sorted(per.items(), key=lambda kv: -kv[1]['models']):
        lines.append(say('spawn.consult.est.host_same' if d['lo'] == d['hi'] else 'spawn.consult.est.host', host=host, models=d['models'], lo=d['lo'], hi=hi(d['hi'])))
    models = sum(d['models'] for d in per.values())
    his = [d['hi'] for d in per.values()]
    lo, top = sum(d['lo'] for d in per.values()), None if None in his else sum(his)
    lines.append(say('spawn.consult.est.total_same' if lo == top else 'spawn.consult.est.total', models=models, hosts=len(per), lo=lo, hi=hi(top)))
    return lines


class Consult:
    def __init__(self, prompt, out, has_key, complete, deadline=None, workers=WORKERS, say=print, web=False, max_tokens=None,
                 retry_dead=False, mem=None, limiter=None, catalog_mod=None, tools_impl=None, read=READ_LONG, budget=BUDGET, effort='high',
                 stall=STALL):
        self.prompt, self.out, self.has_key, self.complete = prompt, Path(out), has_key, complete
        self.deadline, self.workers, self.say, self.web, self.max_tokens = deadline, workers, say, web, max_tokens
        self.retry_dead, self.read, self.tools_impl = retry_dead, read, tools_impl
        self.stall, self.stops = stall, set()                        # C1: (no byte, no content) seconds; the stops of the asks in flight
        self.budget, self.effort = budget, effort                    # Q4: requests a question may send (None: no cap); Q10: the effort asked of the models
        self.requests, self.used, self.assigned = {}, {}, {}            # Q5: requests sent per host; Q3: models given to each host, and which host each model was given
        self.mem_file = mem if mem is not None else mem_path()
        self.mem = load_mem(self.mem_file)
        self.mem.setdefault('routes', {})
        self.mem.setdefault('gateway', {})
        self.mem.setdefault('seen', {})
        self.limiter, self.catalog_mod = limiter, catalog_mod
        self.rows, self.lock, self.tokens_in = {}, threading.Lock(), estimate(prompt)
        self.out.mkdir(parents=True, exist_ok=True)
        self.state = self.out / 'stato.json'

    # ---- files
    def write_state(self):
        with self.lock:
            rows = sorted(self.rows.values(), key=lambda x: x['n'])
            data = json.dumps(rows, indent=1, ensure_ascii=False, default=str)
        try:
            tmp = self.state.with_suffix('.tmp')
            tmp.write_text(data, encoding='utf-8')
            tmp.replace(self.state)
        except OSError:
            pass

    def previous(self):
        try:
            return {r['model']: r for r in json.loads(self.state.read_text(encoding='utf-8')) if isinstance(r, dict) and r.get('model')}
        except (OSError, ValueError):
            return {}

    def head(self, m, row):
        bits = [f"host {row['host']}", row['route'], f"{row['s']} s", f"finish {row['finish']}", f"{row['searches']} searches",
                f"tools {row['tools']}"]
        u = row.get('usage') or {}
        if u and row.get('usage_suspect'):            # H7: "usage in 0 out 1" for 30k characters: the host's count is wrong, an estimate instead
            bits.append(f"usage not given by the host (about {self.tokens_in} in, {int((row.get('chars') or 0) / 3.2)} out, estimated)")
        elif u:
            bits.append(f"usage in {u.get('prompt_tokens', '?')} out {u.get('completion_tokens', '?')}")
        notes = ''.join(f'\n> {x}' for x in row['notes'])
        return f"# {m['canonical']}\n\n{' · '.join(bits)}{notes}\n\n"

    # ---- memory
    def remember(self, r, **what):
        """what this route did, for the next question (and the next run). C3: a failure keeps what the route had earned (ok) unless the
        host refused it for what it is, and is told apart: scope 'question' (not held against the route) or 'route', the latter added to
        fails (when, the last FAILS within FAIL_S)"""
        key, now = f"{r['adapter']}|{r['model_id']}", time.time()
        with self.lock:
            old = self.mem['routes'].get(key) or {}
            entry = {**what, 'at': now, 'tokens_in': self.tokens_in}
            if what.get('ok'):
                entry['fails'] = []
            else:
                question = what.get('kind') in QUESTION
                fails = [t for t in old.get('fails') or [] if now - t < FAIL_S]
                entry.update(scope='question' if question else 'route', fails=(fails if question else fails + [now])[-FAILS:],
                             ok=bool(old.get('ok')) and what.get('kind') not in HARD)
            self.mem['routes'][key] = entry

    def order(self, m):
        """the routes to try, the ones that answered a long question before first, then the host the round gave this model (Q3); a
        route that will not change is left out (one that asked money is tried again after a day, Q8)"""
        rs, skipped = ranked(m, self.has_key, self.mem['routes'], self.retry_dead, self.assigned.get(m['canonical']))
        return [r for _, r in rs], skipped

    def hosts_of(self, m):
        """the hosts this model may be asked on first (Q3): the best class of its routes, the ones the limiter holds out last"""
        held = (lambda r: self.limiter.is_out(r['adapter'], r['model_id'])) if self.limiter is not None else (lambda r: False)
        return first_hosts(ranked(m, self.has_key, self.mem['routes'], self.retry_dead)[0], held)

    def take(self, queue):
        """Q3: the next model of the waiting list [(n, prefix, model)] to ask: the one whose host has been given the fewest models so far
        (the smartest of them); the host is remembered, so the route of this model starts there"""
        i, host = _next(queue, self.hosts_of, self.used)
        item = queue.pop(i)
        self.used[host] = self.used.get(host, 0) + 1
        self.assigned[item[2]['canonical']] = host
        return item

    def count(self, host):
        """Q5: one more request sent to the host (told by the question's Budget at every request, whatever its reason)"""
        with self.lock:
            self.requests[host] = self.requests.get(host, 0) + 1

    def tpm_of(self, host, mid):
        """Q9: the tokens a minute the host takes for one request: what its headers said, else the figure known at the start; None unknown"""
        from spawn import limiter as lim
        return self.limiter.tpm_of(host, mid) if self.limiter is not None else lim.tpm_start(host)

    # ---- one model
    def ask_model(self, n, prefix, m):
        row = {'n': n, 'model': m['canonical'], 'aa': m.get('aa'), 'status': 'asking', 'host': None, 'route': None, 's': None,
               'chars': 0, 'finish': None, 'searches': 0, 'tools': 'web' if self.web else 'none', 'usage': None, 'notes': [],
               'tries': [], 'live': {}, 'file': None}
        with self.lock:
            self.rows[m['canonical']] = row
            self.mem['seen'].setdefault(m['canonical'], time.time())
        routes, skipped = self.order(m)
        row['tries'] += skipped
        from spawn.limiter import Budget
        budget = Budget(self.budget, count=self.count)            # Q4: the requests of this question to the hosts, in one count
        for i, r in enumerate(routes):
            if budget.left() == 0:
                from i18n import say
                row['tries'].append({'host': r['adapter'], 'model_id': r['model_id'], 'kind': 'budget',
                                     'detail': say('spawn.consult.budget', n=self.budget)})
                break
            if self.limiter is not None and self.limiter.is_out(r['adapter'], r['model_id']):
                until = max((u for p, _, mm, u in self.limiter.blocks() if p == r['adapter'] and mm in (r['model_id'], '*')), default=0)
                row['tries'].append({'host': r['adapter'], 'model_id': r['model_id'], 'kind': 'quota',
                                     'detail': 'not tried: blocked by the limiter until ' + time.strftime('%Y-%m-%d %H:%M', time.localtime(until))
                                               + f" (fixed it on the host's site? chat.py spawn blocks --clear {r['adapter']})"})
                continue
            ctx = r.get('ctx') or m.get('ctx')
            if ctx and self.tokens_in > ctx * 0.95:
                row['tries'].append({'host': r['adapter'], 'model_id': r['model_id'], 'kind': 'too_large',
                                     'detail': f'not sent: question of ~{self.tokens_in} tokens, context {ctx}'})
                continue
            tpm = self.tpm_of(r['adapter'], r['model_id'])
            if tpm and self.tokens_in + TPM_ROOM > tpm:            # Q9: a request the host's minute cannot hold is refused whatever the wait: not sent
                row['tries'].append({'host': r['adapter'], 'model_id': r['model_id'], 'kind': 'too_large',
                                     'detail': f'not sent: question of ~{self.tokens_in} tokens, the host takes {int(tpm)} tokens a minute'})
                continue
            more = any(not (self.limiter is not None and self.limiter.is_out(x['adapter'], x['model_id'])) for x in routes[i + 1:]) and budget.left() != 1
            if self.ask_route(m, r, row, prefix, budget, tpm, more):         # more: another route is free, and a request left to send there (C1, C2)
                break
        if row['status'] != 'ok':
            row['status'] = ('truncated' if any(t.get('kind') == 'truncated' for t in row['tries']) else 'failed')
        row['live'] = {}
        self.write_state()
        return row

    def ask_route(self, m, r, row, prefix, budget=None, tpm=None, more=False):
        """one route of one model; True when it answered. more: the model has another route to go to: a stream that says nothing is left
        after self.stall (C1) and a host's wait of more than RATE_SWITCH seconds is not waited for (C2); without another route the wait is the long one"""
        host, mid = r['adapter'], r['model_id']
        cap = self.max_tokens or r.get('max_out') or MAX_OUT
        room = (int(tpm) - self.tokens_in) if tpm else None
        clamped = bool(room and cap > room)
        if clamped:
            cap = room                                      # Q9: input and output together must fit the host's minute: asked so, not refused and corrected
        gateway = self.mem['gateway'].get(host) or GATEWAY_S.get(host)
        limit = min(x for x in (self.deadline, gateway and gateway - 15) if x) if (self.deadline or gateway) else None
        if gateway and not self.deadline:
            row['notes'].append(f'{host} closes a request after {gateway} s: what came by then is kept')
        tools = __import__('spawn.web', fromlist=['TOOLS']).TOOLS if self.web else None
        msgs = [{'role': 'user', 'content': self.prompt}]
        t0, retried, rounds, seen_calls = time.time(), set(), 0, set()
        live = row['live']
        live.update(route=f'{host}:{mid}', think=0, text=0, searches=row['searches'], started=t0)

        streamed, saved_at = [], [time.time()]

        def on_delta(kind, t):
            live['think' if kind == 'reasoning' else 'text'] = live.get('think' if kind == 'reasoning' else 'text', 0) + len(t)
            if kind != 'reasoning':
                streamed.append(t)
                if time.time() - saved_at[0] >= PARTIAL_EVERY:       # H2: a consult stopped by hand kept nothing of the stream
                    saved_at[0] = time.time()
                    try:
                        self.save(m, row, prefix, ''.join(streamed), partial=True)
                    except (OSError, UnicodeError):      # B2: a lone surrogate must not fail the request
                        pass

        while True:
            streamed.clear()                          # a new request: its own stream
            stop, fired = threading.Event(), threading.Event()
            with self.lock:
                self.stops.add(stop)
            timer = threading.Timer(limit, lambda: (fired.set(), stop.set())) if limit else None
            if timer:
                timer.start()
            try:
                got = self.complete(host, mid, msgs, tools=tools, max_tokens=cap, attempts=2, stop=stop, effort=self.effort,
                                    on_delta=on_delta, read=self.read, tokens=self.tokens_in + min(cap, 8192),
                                    **({'budget': budget} if budget is not None else {}),
                                    **({'max_wait': RATE_SWITCH, **({'stall': self.stall} if self.stall else {})} if more else {}))
            except Exception as exc:                  # one route failing must not stop the others: why it fell is kept
                kind, detail = _kind_of(exc), ' '.join(str(getattr(exc, 'detail', exc)).split())
                if streamed and not fired.is_set():   # M4: what the stream said before it fell is kept (the 30 s mark may not have come)
                    try:
                        self.save(m, row, prefix, ''.join(streamed), partial=True)
                    except (OSError, UnicodeError):
                        pass
                if kind == 'budget':                  # Q4: the question used its requests: not the route's fault, nothing remembered of it
                    row['tries'].append({'host': host, 'model_id': mid, 'kind': 'budget', 'detail': detail[:300], 's': round(time.time() - t0)})
                    return False
                if fired.is_set():
                    kind, detail = 'deadline', f'deadline of {int(limit)} s reached' + (f' ({host} gateway limit)' if gateway and limit < (self.deadline or 1e9) else '')
                    part = (getattr(exc, 'partial', None) or {}).get('text') or ''
                    if part.strip():
                        self.save(m, row, prefix, part, partial=True)
                elif 'duration limit' in detail.lower() and _GATEWAY.search(detail):
                    with self.lock:
                        self.mem['gateway'][host] = int(_GATEWAY.search(detail)[1])
                    kind = 'gateway'
                elif kind == 'account' and hasattr(exc, 'hint'):
                    detail = f'{exc.hint(host)} [{detail}]'      # Q7: what the user does about it, before what the host said
                elif kind == 'no_output' and cap < MAX_CAP and not clamped and 'cap' not in retried:
                    retried.add('cap')                  # it thought until the output ended: once more with twice the room
                    cap = min(cap * 2, MAX_CAP)
                    row['notes'].append(f'{host}: the thought used the whole output; asked again with max_tokens {cap}')
                    continue
                elif kind in ('payment', 'paid_only'):
                    kind = 'not_free'
                    try:
                        (self.catalog_mod or __import__('spawn.catalog.catalog', fromlist=['mark_not_free'])).mark_not_free(m['canonical'], host)
                    except Exception:
                        pass
                elif kind in ('too_large', 'context'):
                    t = _TPM.search(detail)
                    detail = (f'question of {t[2]} tokens, limit {t[1]}: ' if t else f'question of ~{self.tokens_in} tokens: ') + detail
                elif tools and kind == 'bad_request' and re.search(r'tool|function', detail, re.I) and 'notools' not in retried:
                    retried.add('notools')              # M2: this host takes no tools; the question again without them, said
                    tools, row['tools'] = None, 'refused by the host'
                    msgs = [{'role': 'user', 'content': self.prompt + '\n\n(Web search is not available on this host: answer from what you know.)'}]
                    row['notes'].append(f'{host} refused the tools: asked without web search')
                    continue
                row['tries'].append({'host': host, 'model_id': mid, 'kind': kind, 'status': getattr(exc, 'status', None),
                                     'detail': detail[:300], 's': round(time.time() - t0)})
                self.remember(r, ok=False, kind=kind, s=round(time.time() - t0))
                return False
            finally:
                if timer:
                    timer.cancel()
                with self.lock:
                    self.stops.discard(stop)
            calls = got.get('tool_calls') or []
            text, finish = (got.get('text') or '').strip(), got.get('finish')
            row['usage'], row['finish'], row['usage_suspect'] = got.get('usage'), finish, bool(got.get('usage_suspect'))
            if calls and tools:                       # M1: the searches it asked for, then the answer
                rounds += 1
                if budget is not None:
                    budget.refill()                   # Q4: a search round is the same question going on, not a retry: the count starts again
                msgs.append(got['message'])
                from spawn import web
                for c in calls:
                    key = json.dumps([c['function'].get('name'), c['function'].get('arguments')], sort_keys=True)
                    if key in seen_calls:
                        result = 'already done above: use those results, or answer'
                    else:
                        seen_calls.add(key)
                        result = web.run(c, self.tools_impl)
                        row['searches'] += 1
                        live['searches'] = row['searches']
                    msgs.append({'role': 'tool', 'tool_call_id': c.get('id') or 'call', 'content': result})
                if rounds >= TOOL_ROUNDS:              # B6: a guard against searching forever, said in the outcome
                    tools = None
                    msgs.append({'role': 'user', 'content': f'You have searched {rounds} rounds: write your answer now, without more searches.'})
                    row['notes'].append(f'{rounds} rounds of searching: the last one was asked without tools')
                continue
            if looks_like_call(text) and 'textcall' not in retried:
                retried.add('textcall')               # B2: a call written as text is not an answer
                row['notes'].append(f'{host} wrote a tool call as text; asked again without tools, in prose')
                tools, row['tools'] = None, ('text calls, asked without' if self.web else row['tools'])
                msgs = [{'role': 'user', 'content': self.prompt + '\n\n(Do not call tools: write the answer itself, in prose.)'}]
                continue
            if looks_like_call(text):
                kind, detail = 'tool_text', f'the answer is a tool call written as text ({len(text)} characters)'
            elif finish == 'length':
                self.save(m, row, prefix, text, partial=True)
                if cap < MAX_CAP and not clamped and 'length' not in retried:
                    retried.add('length')
                    row['notes'].append(f'{host}: cut at max_tokens {cap}; asked again with {min(cap * 2, MAX_CAP)}')
                    cap = min(cap * 2, MAX_CAP)
                    continue
                kind, detail = 'truncated', f'cut by the output limit (max_tokens {cap}): {len(text)} characters kept as .partial.md'
            elif len(text) < MIN_CHARS:              # B9: was it thinking without writing, or a refusal?
                kind = 'short'
                detail = (f'{len(text)} characters of answer after {round(time.time() - t0)} s, {len(got.get("reasoning") or "")} of thought, '
                          f'finish {finish}, usage {json.dumps(got.get("usage") or {})}')
            else:
                row.update(status='ok', host=host, route=f'{host}:{mid}', s=round(time.time() - t0), chars=len(text))
                self.save(m, row, prefix, text)
                self.remember(r, ok=True, chars=len(text), s=row['s'], finish=finish)
                return True
            row['tries'].append({'host': host, 'model_id': mid, 'kind': kind, 'detail': detail[:300], 's': round(time.time() - t0)})
            self.remember(r, ok=False, kind=kind, s=round(time.time() - t0), finish=finish)
            return False

    def save(self, m, row, prefix, text, partial=False):
        name = f"{prefix}{m['canonical']}" + ('.partial.md' if partial else '.md')
        if not partial:
            row['file'] = name
            (self.out / f"{prefix}{m['canonical']}.partial.md").unlink(missing_ok=True)   # the whole answer came: the partial is done
        (self.out / name).write_text(self.head(m, {**row, 's': row['s'] if row['s'] is not None else '-',
                                                   'host': row['host'] or row['live'].get('route', '?').split(':')[0],
                                                   'route': row['route'] or row['live'].get('route', '')}) + text + '\n', encoding='utf-8')

    # ---- the round
    def run(self, picked, need=None, retry_failed=False):
        """ask the picked models; with `need`, ask in order until that many answered, the next model taking a fallen one's place"""
        prev = self.previous()
        todo = []
        for i, (prefix, m) in enumerate(picked):
            p = prev.get(m['canonical'])
            done = p and p.get('status') == 'ok' and p.get('file') and (self.out / p['file']).is_file()
            if done:
                self.rows[m['canonical']] = {**p, 'n': i + 1}
            elif not retry_failed or p:
                todo.append((i + 1, prefix, m))
        if prev and len(todo) < len(picked):
            self.say(f"{len(picked) - len(todo)} answered before: asking only the {len(todo)} left")
        if todo:                                      # Q5: what the round will ask of each host, said before the first request
            for line in estimate_lines(estimate_requests([(p, m) for _, p, m in todo], self.has_key, self.budget, need, self.mem, self.retry_dead),
                                       self.budget, need):
                self.say(line)
        if todo and self.limiter is not None:         # H12: the routes closed now, said before the round, not found in its outcome
            hosts = {r['adapter'] for _, _, m in todo for r in m.get('routes', [])}
            shut = [(p, mm, u) for p, _, mm, u in self.limiter.blocks() if p in hosts]
            if shut:
                self.say('closed now: ' + '; '.join(f"{p}{'' if mm == '*' else ' ' + mm} until {time.strftime('%H:%M', time.localtime(u))}" for p, mm, u in shut[:12])
                         + (f' (+{len(shut) - 12})' if len(shut) > 12 else '') + ' · chat.py spawn blocks --clear HOST takes one off')
        ctx_of = lambda m: m.get('ctx') or max((r.get('ctx') or 0 for r in m.get('routes', [])), default=0)   # M3: the window is the routes'
        too_big = [m['canonical'] for _, _, m in todo if ctx_of(m) and self.tokens_in > ctx_of(m) * 0.95]
        if todo:                                      # H13: how big the question is, and who cannot read it, before a request goes out
            self.say(f'the question is about {self.tokens_in:,} tokens' + (f'; too long for {len(too_big)} models: {", ".join(too_big[:8])}' if too_big else ''))
        with self.lock:                               # H10: this round's state at once: a reader saw the last round's "failed" first
            for n, prefix, m in todo:
                self.rows[m['canonical']] = {'n': n, 'model': m['canonical'], 'status': 'waiting', 'notes': [], 'tries': [], 'live': {}}
        self.write_state()
        stop_live = threading.Event()

        def live():
            while not stop_live.wait(LIVE_EVERY):
                with self.lock:
                    for row in self.rows.values():
                        if row.get('live'):
                            row['live']['s'] = round(time.time() - row['live'].get('started', time.time()))
                self.write_state()
        ticker = threading.Thread(target=live, daemon=True)
        ticker.start()
        try:
            if need is None:
                todo, given = spread(todo, self.hosts_of)         # Q3: the hosts alternate, so the first workers are not all in the line of one host
                self.assigned.update(given)
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    list(pool.map(lambda x: self.ask_model(*x), todo))
            else:
                self.run_until(todo, need)
        finally:
            stop_live.set()
            save_mem(self.mem_file, self.mem)
            with self.lock:                           # H10: models of the list never asked (the council had its answers) leave no row
                for k in [k for k, x in self.rows.items() if x.get('status') == 'waiting']:
                    del self.rows[k]
            self.write_state()
        return self.report()

    def run_until(self, todo, need):
        """C6: `need` models in flight at once, in order. A model gives its place to the next one only when it fails (quota, refusal,
        host down, an empty or cut answer), never because it is slow, and the council waits for every model it asked: the strong ones
        think and search for 10-40 minutes (1.4.1 asked a spare after 120 s and left the late ones, so the quick weak models made the
        council and the strong ones were thrown away). A model that hangs ends on its own limits (STALL, READ_LONG, --deadline)"""
        queue, cv, flying = list(todo), threading.Condition(), set()

        def good():
            with self.lock:
                return sum(r.get('status') == 'ok' for r in self.rows.values())

        def one(item):
            try:
                self.ask_model(*item)
            finally:
                with cv:
                    flying.discard(threading.current_thread())
                    cv.notify_all()

        def start():                                                           # the cv held
            item = self.take(queue)                                            # Q3: the next on a host that has had the fewest, the smartest of them
            t = threading.Thread(target=one, args=(item,), daemon=True)
            flying.add(t)
            t.start()
        with cv:
            while True:
                while queue and good() + len(flying) < need and len(flying) < self.workers:   # a place frees only when a model fails
                    start()
                if not flying:
                    break
                cv.wait()
        if good() < need:
            self.say(f'only {good()} of {need} answered: no other model with a free route was left')

    def report(self):
        rows = sorted(self.rows.values(), key=lambda x: x['n'])
        self.say(f"{'n':>2} {'model':<34} {'route':<34} {'s':>6} {'chars':>6} {'finish':<8} {'srch':>4}  why it fell")
        for r in rows:
            why = '' if r.get('status') == 'ok' else '; '.join(f"{t.get('host', '')} {t.get('kind', '')}: {t.get('detail', '')[:70]}" for t in r.get('tries', [])[-3:]) or str(r.get('status'))
            self.say(f"{r['n']:>2} {r['model'][:34]:<34} {(r.get('route') or 'NO ANSWER')[:34]:<34} {r.get('s') if r.get('s') is not None else '':>6} "
                     f"{r.get('chars', 0):>6} {str(r.get('finish') or '')[:8]:<8} {r.get('searches', 0):>4}  {why[:160]}")
        self.say(f"{sum(r.get('status') == 'ok' for r in rows)}/{len(rows)} answers in {self.out}")
        if self.requests:                             # Q5: what was really sent, host by host
            from i18n import say
            self.say(say('spawn.consult.requests', hosts=', '.join(f'{h} {n}' for h, n in sorted(self.requests.items(), key=lambda kv: -kv[1])),
                         n=sum(self.requests.values())))
        return rows


def consult(prompt, out, picked, has_key, complete, deadline=None, workers=WORKERS, say=print, need=None, retry_failed=False, **kw):
    """ask every picked model (or, with `need`, until that many answered); returns the rows, one line printed for each"""
    return Consult(prompt, out, has_key, complete, deadline=deadline, workers=workers, say=say, **kw).run(picked, need, retry_failed)


def council(question, out, candidates, has_key, complete, n=10, say=print, **kw):
    """the model council: the n smartest models with a free route are asked for improvements, a constructive fact-check and
    brilliant ideas on the user's situation; a model that does not answer gives its place to the next one, until n answered"""
    rows = consult(COUNCIL.format(n=n, question=question.strip()), out, candidates, has_key, complete, say=say, need=n, **kw)
    good = [r for r in rows if r['status'] == 'ok']
    votes = load_priority().get('votes') or {}
    from spawn.catalog.identity import no_size
    vote = lambda name: votes.get(name, votes.get(no_size(name)))
    index = [f'# Model council: {len(good)} of {n} advisers answered', '']
    index += [f"- [{r['model']}]({r['file']}) ({r['route']}, {r['s']} s, {r['chars']} characters)"
              + (f", your vote {vote(r['model']):g}" if vote(r['model']) is not None else '') for r in good]   # H15
    (Path(out) / 'COUNCIL.md').write_text('\n'.join(index) + '\n', encoding='utf-8')
    return rows


# ------------------------------------------------------------------ the Claude arm (claude -p beside the free models)
def claude_arm(prompt, out, model, runner=None, say=print):
    """the same question to Claude through `claude -p` with web search, started detached so it outlives this process (a rerun
    picks up its output); the full model id is passed and checked in modelUsage, since an alias can land on another model.
    Returns the row; waits for the end."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    src, res, err = out / 'claude-prompt.txt', out / f'claude-{model}.json', out / f'claude-{model}.err'
    row = {'model': f'claude:{model}', 'status': 'asking', 'route': 'claude -p', 'file': None, 'tries': []}
    if not (res.is_file() and res.stat().st_size):
        src.write_text(prompt, encoding='utf-8')
        cmd = [shutil.which('claude') or 'claude', '-p', '--model', model, '--output-format', 'json', '--allowedTools', 'WebSearch', 'WebFetch']
        if runner is None:
            import doctor
            problem = doctor.claude_login_problem(cmd[0])
            if problem:
                row.update(status='failed', tries=[{'kind': 'claude', 'detail': problem}])
                say(problem)
                return row
            flags = {'creationflags': 0x00000008 | 0x00000200} if sys.platform == 'win32' else {'start_new_session': True}   # DETACHED_PROCESS | NEW_PROCESS_GROUP
            with open(src, 'rb') as i, open(res, 'wb') as o, open(err, 'wb') as e:
                proc = subprocess.Popen(cmd, stdin=i, stdout=o, stderr=e, **flags)
            say(f'claude -p started (pid {proc.pid}): {res}')
            proc.wait()
        else:
            runner(cmd, src, res)
    try:
        data = json.loads(res.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        row.update(status='failed', tries=[{'kind': 'claude', 'detail': f'no JSON from claude -p: {exc}'}])
        return row
    used = list((data.get('modelUsage') or {}).keys())
    text = (data.get('result') or '').strip()
    if used and not any(u == model or u.startswith(model) for u in used):
        row.update(status='failed', tries=[{'kind': 'wrong_model', 'detail': f'asked {model}, claude -p used {", ".join(used)}'}])
    elif data.get('is_error') or len(text) < MIN_CHARS:
        row.update(status='failed', tries=[{'kind': 'claude', 'detail': f"error or short answer ({len(text)} characters): {str(data.get('subtype', ''))}"}])
    else:
        name = f'claude-p-{model}.md'           # not <model>.md: a free route of the same model may answer too
        (out / name).write_text(f"# claude:{model}\n\nclaude -p · {', '.join(used) or '?'} · {round((data.get('duration_ms') or 0) / 1000)} s\n\n{text}\n", encoding='utf-8')
        row.update(status='ok', file=name, chars=len(text))
    return row
