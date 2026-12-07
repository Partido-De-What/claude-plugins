"""What each agent of a room and its lead cost, read from Claude Code's own transcripts: requests, input, cache reads and
writes, output, in input-equivalent tokens (input 1, cache write 1.25 at 5 minutes or 2 at one hour, cache read 0.1,
output 5), the cache rewrites (a write over half of the context after a pause longer than the cache: the waste that was
37% of a night room), and the share of the room's protocol (wait, read, post, statuses, pings) against the work. Each
request is charged to the tool result it digests. Files are read incrementally (offset and totals kept per file), so the
relay can ask every minute. No transcript (Codex, another machine): "n/a"."""
import json
import re
import time
from pathlib import Path

import layers

W_IN, W_W5, W_W1, W_READ, W_OUT = 1, 1.25, 2, 0.1, 5
PROTOCOL = re.compile(r'chat\.py["\']?\s+(?:wait|read|post|board|task|notebook|status|check|expand|recap)\b|mcp__chatroom__|^SendMessage$')
WAITING = re.compile(r'chat\.py["\']?\s+wait\b|mcp__chatroom__chat_wait')
PROTOCOL_MIN = 100             # requests: below it the share of a few reads means nothing
_STATE = {}                    # (path, since) -> [offset, totals, seen message ids, last ts, last tool, last context]: a new since starts over


def transcript_of(agent_id=None, session_id=None):
    base = layers.claude_dir() / 'projects'
    pattern = f'*/*/subagents/agent-{agent_id}.jsonl' if agent_id else f'*/{session_id}.jsonl'
    return next(iter(base.glob(pattern)), None) if (agent_id or session_id) else None


def _blank():
    return {'requests': 0, 'input': 0, 'read': 0, 'write': 0, 'out': 0, 'eq': 0.0, 'rewrites': 0, 'protocol_eq': 0.0, 'wait_eq': 0.0, 'context': 0,
            'compactions': 0}


def scan(path, since=0.0):
    """the totals of one transcript, read from where the last call stopped; lines before `since` (epoch) are skipped"""
    path = Path(path)
    off, tot, seen, last_ts, last_tool, last_ctx = _STATE.get((str(path), since), [0, _blank(), set(), 0.0, '', 0])
    try:
        with open(path, 'rb') as f:
            f.seek(off)
            data = f.read()
    except OSError:
        return None
    end = data.rfind(b'\n') + 1                           # a line being written waits for the next call
    for raw in data[:end].splitlines():
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if since and _ts(d.get('timestamp')) < since:
            continue                                      # before the room's reset (ROOM/cost_since.txt)
        m = d.get('message') or {}
        if d.get('subtype') == 'compact_boundary':
            tot['compactions'] += 1                       # a counter: rules and notes live in the notebook, re-read after each
            continue
        if d.get('type') == 'assistant':
            u, mid = m.get('usage'), m.get('id')
            calls = [c.get('name', '') + ' ' + str((c.get('input') or {}).get('command') or '')[:200]
                     for c in m.get('content') or [] if isinstance(c, dict) and c.get('type') == 'tool_use']
            if not isinstance(u, dict) or mid in seen:
                last_tool = calls[-1] if calls else last_tool
                continue
            seen.add(mid)
            cc = u.get('cache_creation') or {}
            w1 = int(cc.get('ephemeral_1h_input_tokens') or 0)
            w = int(u.get('cache_creation_input_tokens') or 0)
            r, i, o = int(u.get('cache_read_input_tokens') or 0), int(u.get('input_tokens') or 0), int(u.get('output_tokens') or 0)
            eq = i * W_IN + (w - w1) * W_W5 + w1 * W_W1 + r * W_READ + o * W_OUT
            ts = _ts(d.get('timestamp'))
            ctx = i + r + w
            if last_ts and ts - last_ts > (3600 if w1 else 300) and w > ctx / 2:
                tot['rewrites'] += 1                     # it woke after its cache died and wrote the whole context again
            if PROTOCOL.search(last_tool.split(' ', 1)[-1]) or PROTOCOL.search(last_tool.split(' ', 1)[0]):
                tot['protocol_eq'] += eq
                if WAITING.search(last_tool):
                    tot['wait_eq'] += eq
            tot['requests'] += 1
            tot['input'] += i
            tot['read'] += r
            tot['write'] += w
            tot['out'] += o
            tot['eq'] += eq
            tot['context'] = ctx
            last_ts = ts or last_ts
            last_tool = calls[-1] if calls else last_tool       # the next request digests this call's result
    _STATE[(str(path), since)] = [off + end, tot, seen, last_ts, last_tool, last_ctx]
    return dict(tot)


def _ts(s):
    try:
        return time.mktime(time.strptime(str(s)[:19], '%Y-%m-%dT%H:%M:%S')) if s else 0.0
    except ValueError:
        return 0.0


def room_costs(room):
    """{name: totals or None} for the roster's agents and the lead's session, counted from ROOM/cost_since.txt if it exists"""
    try:                                              # an ISO time in UTC, as the transcripts write it: the counters start there
        since = _ts((room.dir / 'cost_since.txt').read_text(encoding='utf-8').strip())
    except OSError:
        since = 0.0
    out = {}
    try:                                              # B2: an agent that ended is moved to roster.left.json: its cost stays in the table
        left = json.loads((room.dir / 'roster.left.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        left = {}
    for name, aid in {**(left if isinstance(left, dict) else {}), **room.roster()}.items():
        p = transcript_of(agent_id=aid) if re.fullmatch(r'[0-9a-z]{8,40}', str(aid)) else None
        out[name] = scan(p, since) if p else None
    try:
        sessions = json.loads((room.dir / 'sessions.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        sessions = {}
    for sid, name in sessions.items():
        if name in room.config().get('self_names', []):
            p = transcript_of(session_id=sid)
            out[name] = scan(p, since) if p else None
    return out


def table(costs, leads=()):
    """the lines of chat.py cost; a lead has its row but stays out of the total: its session runs every room it leads"""
    rows = [f"{'who':12} {'requests':>8} {'eq tokens':>11} {'out':>8} {'rewrites':>8} {'wait':>6} {'chat':>6} {'context':>8} {'compact':>7}"]
    total = 0.0
    for name, t in sorted(costs.items(), key=lambda kv: -(kv[1] or {}).get('eq', 0)):
        if not t:
            rows.append(f'{name:12} n/a')
            continue
        total += 0 if name in leads else t['eq']
        share = (lambda x: 100 * x / t['eq'] if t['eq'] else 0)
        rows.append(f"{name:12} {t['requests']:>8} {t['eq'] / 1e6:>10.2f}M {t['out'] / 1e3:>7.0f}k {t['rewrites']:>8} "
                    f"{share(t.get('wait_eq', 0)):>5.0f}% {share(t['protocol_eq'] - t.get('wait_eq', 0)):>5.0f}% {t['context'] / 1e3:>7.0f}k {t.get('compactions', 0):>7}")
    rows.append(f"{'agents total':12} {'':>8} {total / 1e6:>10.2f}M" + ('  (lead apart)' if any(n in costs for n in leads) else ''))
    return rows


def checks(costs):
    """[(key, name, kind, value)] for the lead: cache rewrites, and the protocol over half of an agent's cost"""
    out = []
    for name, t in costs.items():
        if not t or t['requests'] < 20:
            continue
        if t['rewrites'] >= 3:
            out.append((f'rewrites:{name}:{t["rewrites"] // 3}', name, 'rewrites', t['rewrites']))
        if t.get('compactions', 0) >= 2:
            out.append((f"compactions:{name}:{t['compactions'] // 4}", name, 'compactions', t['compactions']))     # again every 4: 13 in one night is not the normal pace
        spent = t['eq'] - t['wait_eq']                    # a wait is the room's cost of waiting, not chatter to cut
        share = (t['protocol_eq'] - t['wait_eq']) / spent if spent else 0
        if share > 0.5 and t['requests'] >= PROTOCOL_MIN:
            out.append((f'protocol:{name}:{int(share * 10)}', name, 'protocol', round(100 * share)))
    return out


def context_events(path):
    """exp-context B7: one transcript as [('req', context, output, ts) | ('compact', pre_tokens, ts, ms) | ('read', file) | ('expand',)]:
    the paper's measures of context management (arXiv 2611.34147, Fig. 6 and 8), read from what Claude Code already writes"""
    seen, out = set(), []
    try:
        f = open(path, encoding='utf-8', errors='replace')
    except OSError:
        return out
    with f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get('subtype') == 'compact_boundary':
                m = d.get('compactMetadata') or {}
                out.append(('compact', int(m.get('preTokens') or 0), d.get('timestamp', ''), int(m.get('durationMs') or 0)))
                continue
            msg = d.get('message') or {}
            if d.get('type') != 'assistant' or not isinstance(msg, dict):
                continue
            u, mid = msg.get('usage') or {}, msg.get('id')
            if mid and mid not in seen and u:
                seen.add(mid)
                ctx = int(u.get('input_tokens') or 0) + int(u.get('cache_read_input_tokens') or 0) + int(u.get('cache_creation_input_tokens') or 0)
                out.append(('req', ctx, int(u.get('output_tokens') or 0), d.get('timestamp', '')))
            for b in msg.get('content') or []:
                if not isinstance(b, dict) or b.get('type') != 'tool_use':
                    continue
                name, inp = b.get('name', ''), b.get('input') or {}
                if name == 'Read' and inp.get('file_path'):
                    out.append(('read', str(inp['file_path']).replace('\\', '/').lower()))
                elif name.endswith('chat_expand') or (name == 'Bash' and re.search(r'\bexpand\b|--range', str(inp.get('command')))):
                    out.append(('expand',))
    return out


def compactions(ev):
    """per compaction: (before, after, factor, seconds, files read again that were read before it, reads after it, expands after it)"""
    rows, before = [], set()
    for i, e in enumerate(ev):
        if e[0] == 'read':
            before.add(e[1])
        if e[0] != 'compact':
            continue
        post = next((x[1] for x in ev[i + 1:] if x[0] == 'req'), None)
        after, exp = set(), 0
        for x in ev[i + 1:]:
            if x[0] == 'compact':
                break
            if x[0] == 'read':
                after.add(x[1])
            exp += x[0] == 'expand'
        if post and e[1]:
            rows.append((e[1], post, e[1] / post, e[3] / 1000, len(after & before), len(after), exp))   # before: every file read until this compaction
    return rows


def context_table(room):
    """chat.py cost context: per agent and lead, its first context, the compactions with the context before and after, how much
    each one shrank it, how often a file read before it was read again after it (the regret), and the rules its summaries kept
    (ctxhook.py PostCompact)"""
    import statistics
    try:
        left = json.loads((room.dir / 'roster.left.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        left = {}
    who = [(n, transcript_of(agent_id=a)) for n, a in {**(left if isinstance(left, dict) else {}), **room.roster()}.items()
           if re.fullmatch(r'[0-9a-z]{8,40}', str(a))]
    try:
        sessions = json.loads((room.dir / 'sessions.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        sessions = {}
    who += [(n, transcript_of(session_id=s)) for s, n in (sessions.items() if isinstance(sessions, dict) else []) if n in room.config().get('self_names', [])]
    kept = {}
    try:
        for line in (room.dir / 'events.jsonl').read_text(encoding='utf-8').splitlines():
            e = json.loads(line)
            m = re.search(r'rules kept (\d+)/(\d+)', str(e.get('detail') or '')) if e.get('kind') == 'ctx' else None
            if m:
                k = kept.setdefault(e.get('name'), [0, 0])
                k[0], k[1] = k[0] + int(m.group(1)), k[1] + int(m.group(2))
    except (OSError, ValueError):
        pass
    med = lambda xs: f'{statistics.median(xs) / 1000:.0f}k' if xs else '-'
    rows = [f"{'who':12} {'start':>6} {'compact':>7} {'before':>7} {'after':>6} {'factor':>6} {'regret':>6} {'rules':>7}"]
    for name, p in who:
        ev = context_events(p) if p else []
        reqs, cs = [e[1] for e in ev if e[0] == 'req'], compactions(ev)
        k = kept.get(name)
        rows.append(f"{name:12} {med(reqs[:1]):>6} {len(cs):>7} {med([c[0] for c in cs]):>7} {med([c[1] for c in cs]):>6} "
                    f"{(f'{statistics.median(c[2] for c in cs):.1f}x' if cs else '-'):>6} "
                    f"{(f'{sum(1 for c in cs if c[4]) / len(cs):.0%}' if cs else '-'):>6} {(f'{k[0]}/{k[1]}' if k else '-'):>7}")
    return rows


def _prova():
    import tempfile
    d = Path(tempfile.mkdtemp(prefix='cost_')) / 't.jsonl'
    lines = []
    def msg(mid, ts, i, r, w, w1, o, tool=None):
        content = [{'type': 'tool_use', 'name': 'Bash', 'input': {'command': tool}}] if tool else []
        return json.dumps({'type': 'assistant', 'timestamp': ts, 'message': {'id': mid, 'content': content, 'usage': {
            'input_tokens': i, 'cache_read_input_tokens': r, 'cache_creation_input_tokens': w,
            'cache_creation': {'ephemeral_1h_input_tokens': w1}, 'output_tokens': o}}})
    lines.append(msg('m1', '2026-10-30T10:00:00', 2, 0, 50000, 0, 100, 'python chat.py wait --focus --as A'))
    lines.append(msg('m1', '2026-10-30T10:00:00', 2, 0, 50000, 0, 100))           # the same message again: counted once
    lines.append(msg('m2', '2026-10-30T10:00:30', 2, 50000, 1000, 0, 100, 'pytest -q'))
    lines.append(msg('m3', '2026-10-30T10:10:00', 2, 0, 52000, 0, 100))           # after 9.5 minutes: the cache died
    d.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    t = scan(d)
    assert t['requests'] == 3 and t['rewrites'] == 1, t
    assert abs(t['eq'] - (2 + 50000 * 1.25 + 500 + 2 + 5000 + 1250 + 500 + 2 + 52000 * 1.25 + 500)) < 1, t['eq']
    assert t['protocol_eq'] > 0 and t['protocol_eq'] < t['eq']                     # m2 digests the wait: protocol
    with open(d, 'a', encoding='utf-8') as f:
        f.write(msg('m4', '2026-10-30T10:10:10', 2, 52000, 10, 0, 10) + '\n')
    assert scan(d)['requests'] == 4                                               # incremental
    _STATE.clear()
    t = scan(d, _ts('2026-10-30T10:05:00'))                                       # reset at 10:05: only m3 and m4
    assert t['requests'] == 2 and t['rewrites'] == 0, t
    c = d.with_name('c.jsonl')                                                    # B7: a compaction, its before and after, the regret
    read = lambda mid, f, ctx: json.dumps({'type': 'assistant', 'message': {'id': mid, 'content': [{'type': 'tool_use', 'name': 'Read', 'input': {'file_path': f}}],
                                           'usage': {'input_tokens': 1, 'cache_read_input_tokens': ctx}}})
    c.write_text('\n'.join([read('a', 'X/a.py', 60000), read('b', 'X/b.py', 160000),
                            json.dumps({'subtype': 'compact_boundary', 'compactMetadata': {'preTokens': 170000, 'durationMs': 60000}}),
                            read('c', 'x/A.py', 85000), read('d', 'x/z.py', 90000)]) + '\n', encoding='utf-8')
    rows = compactions(context_events(c))
    assert rows == [(170000, 85001, 170000 / 85001, 60.0, 1, 2, 0)], rows
    print('cost prova ok')


if __name__ == '__main__':
    _prova()
