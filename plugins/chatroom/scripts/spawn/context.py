"""How a spawn role's history stays small (experimental, exp-context). From the paper "Letting Models Manage Their Own
Context" (NVIDIA, arXiv 2611.34147), its fact-check and our benches (claude-plugins-dev-tools/paper-contesto-nvidia):

- a budget chosen, not suffered (I5): a role works inside min(window, spawn_budget, 64k by default) less its answer's room,
  the tokens a minute and the host's cap: the paper finds the gain of good management at 16K-64K, none past 128K;
- by address first (I1): room messages already read become one line with their number (#N), old board and notebook reads
  are dropped once a newer one exists; the originals stay in the room. No request, nothing lost;
- the model itself (A1-A3 reduced): one tool, context_collapse(from, to, summary), on the [eN] tags of the harness'
  messages, whole turns only, the summary added to the harness message before the range (no new message: some hosts refuse
  two roles in a row), the originals archived in the room's compress store (chat_expand ID, or recall); a usage line saved in
  every tool answer, "only from 85%", a warning from 85%, a collapse under 50% refused (Kimi at 10%, the paper's Fig. 8);
- a gate per model (A5, I7): a model tries its own management; of its roles that met the 85% warning in the last 7 days,
  when at least 5 are counted and fewer than 3 in 10 collapsed (Opus: 4% of tasks), it goes back to the harness, and tries
  again once those counts are a week old. The counts are the paper's: collapses, compression factor, reopenings, usage at
  the first collapse, handovers, stops, plus the cached tokens the host declares;
- a librarian (I6): recall(question, ids) has a free model with a large window read archived history and answer with the
  tags it used, so a role does not pull the whole original back into its own context.
The harness' handover stays the last resort (80% of the budget, 97% for a model that manages itself)."""
import json
import re
import threading
import time

SOFT_BUDGET = 64_000          # tokens: the soft window of a role (config spawn_budget, a role's 'budget')
ADDRESS_AT = 0.70             # share of the useful budget at which the address pass runs (no request)
HANDOVER_AT = 0.80            # the harness' handover, for a model that does not manage itself
MODEL_HANDOVER_AT = 0.97      # ... and for one that does: its own collapse comes first
WARN_AT = 0.85                # the usage line warns from here, as the paper's "only from 85%"
COLLAPSE_FLOOR = 0.50         # a collapse below this usage is refused
TAIL_SHARE = 0.35             # what a handover keeps word for word, of the useful budget
KEEP_TURNS = 2                # the last turns the address pass never touches
GATE_MIN, GATE_SHARE, GATE_DAYS = 5, 0.3, 7   # of the roles that met the 85% warning in the last 7 days, at least 5 and under 3 in 10 collapsed: harness
MIN_USEFUL = 6000             # under this useful budget the planned thresholds do not apply (the host's own refusal decides, as in 1.3.7)
WHOLE_CHARS = 400             # what the address pass keeps of a message of the user or the lead
ARCHIVE_CHARS = 40_000        # what recall sends of one archive
TAG = re.compile(r'^\[e(\d+)\] ')
BLOCK = re.compile(r'^--- #(\d+) \S+ (\S+?)( \[[A-Z]+\])?:\n(.*?)(?=^--- #\d+ |\Z)', re.M | re.S)
COLLAPSED = re.compile(r'\n\[e\d+\.\.e\d+ compressed: .*?\(originals: chat_expand [0-9a-f]{12}\)\]', re.S)
BANNER = re.compile(r'^\*\*\*.*$', re.M)      # the room's notices to the reader (timer, wake-up, the lead's message): never cut
READS = {'board': 'id', 'notebook': 'text'}  # a read of these tools is a call without this argument; a newer read replaces an older
PTR = '[ptr]'

COLLAPSE = {'type': 'function', 'function': {
    'name': 'context_collapse',
    'description': ('Replace your own events from tag `from` to tag `to` (the [eN] at the start of tool answers and room '
                    'messages) with your summary: keep the facts, numbers, decisions and #n you still need. The originals '
                    'stay in the archive (chat_expand ID, or recall). Use it only when the usage line says over 85%; it can '
                    'go together with other tool calls.'),
    'parameters': {'type': 'object', 'properties': {'from': {'type': 'string'}, 'to': {'type': 'string'},
                                                    'summary': {'type': 'string'}}, 'required': ['from', 'to', 'summary']}}}
RECALL = {'type': 'function', 'function': {
    'name': 'recall',
    'description': ('A question about archived history (the ids of "originals: chat_expand ID" lines): a model with a large '
                    'window reads them and answers with the [eN] tags it used. Cheaper than pulling the originals back.'),
    'parameters': {'type': 'object', 'properties': {'question': {'type': 'string'}, 'ids': {'type': 'string'}},
                   'required': ['question', 'ids']}}}
RULES = ('\nYour context: every tool answer and room message starts with a tag [eN] and the tool answers end with a usage '
         'line. With context_collapse(from, to, summary) you replace old events with your own summary; the originals stay '
         'in the archive (recall answers questions on it). Compress only when the usage is over 85%, old events in one go '
         'rather than many small ones; a collapse under 50% is refused.')


# ------------------------------------------------------------------ the address pass (I1)
def calls_by_id(h):
    """{tool_call_id: (tool name, its arguments)} of the history's assistant messages"""
    out = {}
    for m in h:
        for c in (m.get('tool_calls') or []) if m.get('role') == 'assistant' else []:
            f = c.get('function') or {}
            try:
                args = json.loads(f.get('arguments') or '{}')
            except ValueError:
                args = {}
            out[c.get('id')] = (f.get('name'), args if isinstance(args, dict) else {})
    return out


def is_read(name, args):
    return name in READS and not args.get(READS[name])


def split_tag(text):
    m = TAG.match(text)
    return (m.group(0), text[m.end():]) if m else ('', text)


def shorten_blocks(text, whole=()):
    """room messages ('--- #N time FROM [KIND]:' blocks) as one line each, with how to read them whole; the user's and the
    lead's kept to WHOLE_CHARS, the room's notices (*** lines) kept as they are; None: no block"""
    blocks = BLOCK.findall(text)
    if not blocks:
        return None
    head = text[:text.find('--- #')].strip()
    rows, notices = [], BANNER.findall(text[text.find('--- #'):])
    for n, who, kind, body in blocks:
        flat = ' '.join(BANNER.sub('', body).split())
        rows.append(f"#{n} {who}{kind}: {flat[:WHOLE_CHARS] if who in whole else flat[:90]}")
    ns = [int(b[0]) for b in blocks]
    return ((f'{head}\n' if head else '') + f'{PTR} room messages #{min(ns)}-#{max(ns)}, one line each (whole: chat_read with range, '
            f'or chat_expand #N):\n' + '\n'.join(rows) + ''.join(f'\n{x}' for x in notices))


def address(h, whole=()):
    """the address pass: (history, how many messages it shortened). Old room messages become lines with their number; a board
    or notebook read older than a newer read of the same kind says so. Never touched: the last KEEP_TURNS turns (all of a
    history that has fewer), the summaries a context_collapse added (they ride along, word for word), the room's notices"""
    asks = [i for i, m in enumerate(h) if m.get('role') == 'assistant']
    stop = asks[-KEEP_TURNS] if len(asks) >= KEEP_TURNS else 0
    calls = calls_by_id(h)
    last = {}
    for i, m in enumerate(h):
        name, args = calls.get(m.get('tool_call_id'), (None, {}))
        if m.get('role') == 'tool' and is_read(name, args):
            last[name] = i
    out, n = [], 0
    for i, m in enumerate(h):
        c = m.get('content')
        if i < 2 or i >= stop or m.get('role') not in ('tool', 'user') or not isinstance(c, str) or PTR in c[:30]:
            out.append(m)
            continue
        tag, body = split_tag(c)
        tails = ''.join(COLLAPSED.findall(body))
        core = COLLAPSED.sub('', body)
        name, args = calls.get(m.get('tool_call_id'), (None, {}))
        if is_read(name, args) and last.get(name, i) > i:
            new = f'{PTR} {name} read here; a newer read of it comes later'
        else:
            new = shorten_blocks(core, whole)
        if new is None or len(new) + len(tails) >= len(body):
            out.append(m)
            continue
        out.append({**m, 'content': tag + new + tails})
        n += 1
    return out, n


# ------------------------------------------------------------------ tags, usage line, collapse (A1-A3)
def next_tag(h):
    return 1 + max((int(m.group(1)) for x in h if isinstance(x.get('content'), str) for m in [TAG.match(x['content'])] if m), default=0)


def tagged(h, text):
    return f'[e{next_tag(h)}] {text}'


def usage_line(u, useful, h=None):
    """the usage, and from 85% the warning with a map of the biggest tagged events (FACTCHECK A3: the model does not spend a
    request to look at its history, as GPT read the docs and DeepSeek the history in the paper's Fig. 7)"""
    line = f'\n[context: {u:.0%} of {useful // 1000}k]'
    if u < WARN_AT:
        return line
    sizes = []
    if h:
        from spawn.runner import tokens
        sizes = sorted(((tokens([m]), TAG.match(m['content']).group(1)) for m in h
                        if isinstance(m.get('content'), str) and TAG.match(m['content'])), reverse=True)[:12]
    big = ', '.join(f'e{t} {n / 1000:.1f}k' for n, t in sorted(sizes, key=lambda x: int(x[1])))
    return (line + ' WARNING: over 85%: compress your old events with context_collapse now, then go on with your task.'
            + (f' Events by size: {big}.' if big else ''))


def find(h, tag):
    tag = tag.strip().strip('[]')
    return next((i for i, m in enumerate(h) if isinstance(m.get('content'), str) and m['content'].startswith(f'[{tag}] ')), None)


def collapse(room, h, args, usage):
    """(history, answer for the model, tokens it took out or 0). Whole turns only: from the assistant message before the
    first tag to the one after the last; never the turn in progress; the summary goes at the end of the harness message
    before the range; the originals go to the room's compress store"""
    from spawn.runner import tokens
    import compress
    if usage < COLLAPSE_FLOOR:
        return h, f'collapse refused: the context is at {usage:.0%}; compress only over 85% (refused under 50%)', 0
    a, b, summary = str(args.get('from', '')), str(args.get('to', '')), str(args.get('summary', '')).strip()
    i, j = find(h, a), find(h, b)
    if i is None or j is None or j < i or not summary:
        return h, 'collapse refused: unknown or reversed tags, or an empty summary', 0
    start = next((k for k in range(i, -1, -1) if h[k].get('role') == 'assistant'), None)
    cur = max(k for k, m in enumerate(h) if m.get('role') == 'assistant')
    end = next((k for k in range(j + 1, len(h)) if h[k].get('role') == 'assistant'), len(h))
    if start is None or start < 2 or end > cur or h[start - 1].get('role') == 'assistant':
        return h, 'collapse refused: the range must be old events, before the turn in progress', 0
    gone = h[start:end]
    k = compress.keep(room, json.dumps(gone, ensure_ascii=False), summary)
    before = tokens(h)
    prev = dict(h[start - 1])
    prev['content'] = f"{prev.get('content') or ''}\n[{a.strip('[]')}..{b.strip('[]')} compressed: {summary} (originals: chat_expand {k})]"
    new = h[:start - 1] + [prev] + h[end:]
    saved = before - tokens(new)
    return new, f'compressed {a}..{b}: {len(gone)} messages, about {saved} tokens out; originals: chat_expand {k}', saved


# ------------------------------------------------------------------ the gate and the counts per model (A5, I7)
_LOCK = threading.Lock()
SAMPLES = ('factor', 'first_use', 'recent')    # kept as their last 50 values (medians and the gate); every other count adds up
_CACHE = {'t': 0.0, 'v': {}}


def stats_path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'context_stats.json'


def stats():
    """the counts, {} when there are none yet, None when the file is there but cannot be read now (being replaced)"""
    for _ in range(3):
        try:
            return json.loads(stats_path().read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            time.sleep(0.05)
    return None


def cached_stats():
    """the counts read at most every 5 seconds: mode() is asked several times a step"""
    if time.time() - _CACHE['t'] > 5:
        _CACHE['v'], _CACHE['t'] = stats() or {}, time.time()
    return _CACHE['v']


def count(model, **inc):
    """add to the counts of one model: the SAMPLES keep their last 50 values, every other count adds up. A file that cannot
    be read now is left alone (writing it again would drop every other model's counts). shortcut: the lock holds within one
    process; two viewers of two rooms can still overwrite each other's last count, rare and harmless for a gate"""
    import chat
    with _LOCK:
        all_ = stats()
        if all_ is None:
            return
        s = all_.setdefault(model, {})
        for k, v in inc.items():
            if k in SAMPLES:
                s[k] = (s.get(k) or [])[-49:] + [v]
            else:
                s[k] = s.get(k, 0) + v
        s['ts'] = int(time.time())
        p = stats_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        chat.write_atomic(p, json.dumps(all_, ensure_ascii=False, indent=1))
        _CACHE['t'] = 0.0


def record(model, collapsed):
    """one entry for the gate per role that met the pressure while managing itself: did it collapse, or did the harness
    have to hand it over"""
    count(model, recent=[int(time.time()), bool(collapsed)])


def recent(model):
    return [r for r in (cached_stats().get(model) or {}).get('recent') or [] if time.time() - r[0] < GATE_DAYS * 86400]


def mode(model, config):
    """'model' (the role manages its context itself) or 'harness'. config spawn_context forces it. 'auto': a model is let try;
    it goes back to the harness when, of its roles that met the 85% warning in the last 7 days, at least 5 are counted and
    fewer than 3 in 10 collapsed (Opus collapsed in 4% of tasks in the paper). The counts age: after a week it tries again"""
    forced = (config or {}).get('spawn_context')
    if forced in ('model', 'harness'):
        return forced
    rec = recent(model)
    return 'harness' if len(rec) >= GATE_MIN and sum(1 for r in rec if r[1]) / len(rec) < GATE_SHARE else 'model'


def report():
    """chat.py spawn context: the paper's four measures per model, from the room's own use"""
    rows = [f"{'model':38} {'mode':7} {'roles':>5} {'pressed':>7} {'collapse%':>9} {'factor':>6} {'reopen':>6} {'first%':>6} "
            f"{'handover':>8} {'stops':>5} {'cached':>7}"]
    for m, s in sorted((stats() or {}).items(), key=lambda x: -x[1].get('roles', 0)):
        rec = recent(m)
        f, u = s.get('factor') or [], s.get('first_use') or []
        med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None
        cached = s.get('cached_tokens', 0) / s['prompt_tokens'] if s.get('prompt_tokens') else None
        share = f'{sum(1 for r in rec if r[1]) / len(rec):.0%}' if rec else '-'
        rows.append(f"{m[:38]:38} {mode(m, {}):7} {s.get('roles', 0):>5} {len(rec):>7} {share:>9} "
                    f"{(f'{med(f):.1f}x' if f else '-'):>6} {s.get('reopens', 0):>6} {(f'{med(u):.0%}' if u else '-'):>6} "
                    f"{s.get('handovers', 0):>8} {s.get('stops', 0):>5} {(f'{cached:.0%}' if cached is not None else '-'):>7}")
    return rows


# ------------------------------------------------------------------ the librarian (I6)
def librarian_route(exclude=()):
    """the free route with a key and the largest window, not cooling down: the model that reads archives"""
    from spawn import keys
    from spawn.catalog import catalog as c
    from spawn.limiter import LIMITER
    out = getattr(LIMITER, 'is_out', lambda *a: False)
    best = None
    for m in (c.load() or {}).get('models', []):
        for r in m.get('routes') or []:
            k = f"{r['adapter']}:{r['model_id']}"
            if k in exclude or not c.is_free(r) or not (r.get('ctx') or 0) >= 200_000 or out(r['adapter'], r['model_id']):
                continue
            if keys.load(r['adapter']) and (best is None or r['ctx'] > best['ctx']):
                best = r
    return best


def recall(room, role, args, complete=None, stop=None):
    """the answer of a large-window model to a question on archived history, with the tags it used"""
    import compress
    ids = [x.strip() for x in re.split(r'[,\s]+', str(args.get('ids', ''))) if x.strip()]
    question = str(args.get('question', '')).strip()
    if not ids or not question:
        return 'recall: give a question and the ids of the archive (originals: chat_expand ID)'
    texts = []
    for k in ids[:6]:
        try:
            body = compress.expand(room, k)
            texts.append(f'--- archive {k}\n{body[:ARCHIVE_CHARS]}' + (' [... cut]' if len(body) > ARCHIVE_CHARS else ''))
        except ValueError as e:
            texts.append(f'--- archive {k}: {e}')
    r = role.get('route') or {}
    lib = librarian_route(exclude=(f"{r.get('adapter')}:{r.get('model_id')}",))
    if not lib:                                       # the role's own small window would only fail after its tries
        return 'recall: no free model with a large window is available now; open the archive with chat_expand ID'
    msgs = [{'role': 'system', 'content': 'You read archived history of an agent and answer its question from it only, short, '
                                          'naming the [eN] tags and #n you used. If the answer is not there, say so.'},
            {'role': 'user', 'content': f'Question: {question}\n\n' + '\n\n'.join(texts)}]
    if complete is None:
        from spawn.providers import complete
    try:
        got = complete(lib['adapter'], lib['model_id'], msgs, max_tokens=800, stop=stop, tokens=len(json.dumps(msgs)) // 3 + 800)
    except Exception as e:                            # the librarian is a help: its failure is an answer, never a stop of the role
        return f'recall failed ({type(e).__name__}): open the archive with chat_expand ID instead'
    return f"recall ({lib['adapter']}:{lib['model_id']}): {(got.get('text') or '').strip()}"
