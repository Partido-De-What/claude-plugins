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
- a gate per model (A5, I7): the first roles of a model try the model's own management; a model that collapsed in fewer
  than 3 of 10 roles (Opus: 4% of tasks) goes back to the harness. The counts are the paper's: collapses, compression
  factor, reopenings, usage at the first collapse, handovers, plus the cached tokens the host declares;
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
GATE_ROLES, GATE_SHARE = 10, 0.3   # after 10 roles of a model, under 3 in 10 that collapsed: back to the harness
TAG = re.compile(r'^\[e(\d+)\] ')
BLOCK = re.compile(r'^--- #(\d+) \S+ (\S+?)( \[[A-Z]+\])?:\n(.*?)(?=^--- #\d+ |\Z)', re.M | re.S)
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
    """{tool_call_id: tool name} of the history's assistant messages"""
    return {c.get('id'): (c.get('function') or {}).get('name') for m in h if m.get('role') == 'assistant'
            for c in m.get('tool_calls') or []}


def split_tag(text):
    m = TAG.match(text)
    return (m.group(0), text[m.end():]) if m else ('', text)


def shorten_blocks(text):
    """room messages ('--- #N time FROM [KIND]:' blocks) as one line each, with how to read them whole; None: no block"""
    blocks = BLOCK.findall(text)
    if not blocks:
        return None
    head = text[:text.find('--- #')].strip()
    lines = [f"#{n} {who}{kind}: {' '.join(body.split())[:90]}" for n, who, kind, body in blocks]
    ns = [int(b[0]) for b in blocks]
    return (f'{head}\n' if head else '') + (f'{PTR} room messages #{min(ns)}-#{max(ns)}, one line each (whole: chat_read '
                                            f'with range, or chat_expand #N):\n' + '\n'.join(lines))


def address(h):
    """the address pass: (history, how many messages it shortened). Old room messages become lines with their number, a board,
    a status or a notebook read older than a newer read of the same tool says so; the last KEEP_TURNS turns stay whole"""
    asks = [i for i, m in enumerate(h) if m.get('role') == 'assistant']
    stop = asks[-KEEP_TURNS] if len(asks) >= KEEP_TURNS else len(h)
    names = calls_by_id(h)
    last = {}
    for i, m in enumerate(h):
        if m.get('role') == 'tool' and names.get(m.get('tool_call_id')) in ('board', 'status', 'notebook'):
            last[names[m['tool_call_id']]] = i
    out, n = [], 0
    for i, m in enumerate(h):
        c = m.get('content')
        if i < 2 or i >= stop or m.get('role') not in ('tool', 'user') or not isinstance(c, str) or PTR in c[:20]:
            out.append(m)
            continue
        tag, body = split_tag(c)
        name = names.get(m.get('tool_call_id'))
        if name in last and last[name] > i:
            new = f'{PTR} {name} read here; a newer read of it comes later'
        else:
            new = shorten_blocks(body)
        if new is None or len(new) >= len(body):
            out.append(m)
            continue
        out.append({**m, 'content': tag + new})
        n += 1
    return out, n


# ------------------------------------------------------------------ tags, usage line, collapse (A1-A3)
def next_tag(h):
    return 1 + max((int(m.group(1)) for x in h if isinstance(x.get('content'), str) for m in [TAG.match(x['content'])] if m), default=0)


def tagged(h, text):
    return f'[e{next_tag(h)}] {text}'


def usage_line(u, useful):
    return f'\n[context: {u:.0%} of {useful // 1000}k]' + (
        ' WARNING: over 85%: compress your old events with context_collapse now.' if u >= WARN_AT else '')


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
SAMPLES = ('factor', 'first_use')     # kept as their last 50 values (medians in the report); every other count adds up


def stats_path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'context_stats.json'


def stats():
    try:
        return json.loads(stats_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def count(model, **inc):
    """add to the counts of one model: the SAMPLES keep their last 50 values, every other count adds up"""
    import chat
    with _LOCK:
        all_ = stats()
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


def mode(model, config):
    """'model' (the role manages its context itself) or 'harness'. config spawn_context forces it; 'auto' lets the first
    GATE_ROLES roles of a model try, then keeps the model's own management only if at least GATE_SHARE of them collapsed"""
    forced = (config or {}).get('spawn_context')
    if forced in ('model', 'harness'):
        return forced
    s = stats().get(model) or {}
    roles = s.get('roles', 0)
    return 'harness' if roles >= GATE_ROLES and s.get('roles_collapsing', 0) / roles < GATE_SHARE else 'model'


def report():
    """chat.py spawn context: the paper's four measures per model, from the room's own use"""
    rows = [f"{'model':38} {'mode':7} {'roles':>5} {'collapse%':>9} {'factor':>6} {'reopen':>6} {'first%':>6} {'handover':>8} {'cached':>7}"]
    for m, s in sorted(stats().items(), key=lambda x: -x[1].get('roles', 0)):
        roles = s.get('roles', 0) or 1
        f, u = s.get('factor') or [], s.get('first_use') or []
        med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None
        cached = s.get('cached_tokens', 0) / s['prompt_tokens'] if s.get('prompt_tokens') else None
        rows.append(f"{m[:38]:38} {mode(m, {}):7} {s.get('roles', 0):>5} {s.get('roles_collapsing', 0) / roles:>9.0%} "
                    f"{(f'{med(f):.1f}x' if f else '-'):>6} {s.get('reopens', 0):>6} {(f'{med(u):.0%}' if u else '-'):>6} "
                    f"{s.get('handovers', 0):>8} {(f'{cached:.0%}' if cached is not None else '-'):>7}")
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
            texts.append(f'--- archive {k}\n{compress.expand(room, k)}')
        except ValueError as e:
            texts.append(f'--- archive {k}: {e}')
    r = role.get('route') or {}
    lib = librarian_route(exclude=(f"{r.get('adapter')}:{r.get('model_id')}",)) or r
    msgs = [{'role': 'system', 'content': 'You read archived history of an agent and answer its question from it only, short, '
                                          'naming the [eN] tags and #n you used. If the answer is not there, say so.'},
            {'role': 'user', 'content': f'Question: {question}\n\n' + '\n\n'.join(texts)}]
    if complete is None:
        from spawn.providers import complete
    try:
        got = complete(lib['adapter'], lib['model_id'], msgs, max_tokens=800, stop=stop)
    except Exception as e:                            # the librarian is a help: its failure is an answer, never a stop of the role
        return f'recall failed ({type(e).__name__}): open the archive with chat_expand ID instead'
    return f"recall ({lib['adapter']}:{lib['model_id']}): {(got.get('text') or '').strip()}"
