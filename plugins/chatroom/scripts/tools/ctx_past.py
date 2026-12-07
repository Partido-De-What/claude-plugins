"""Bench 1 (experimental, context): what Claude Code's compactions did to room agents, read from their transcripts.
Per compaction: context before (compactMetadata.preTokens) and after (the next request's input + cache read + cache write),
the compression factor (before / after, as the paper's Fig. 6), the time it took; the regret: files read before the boundary
and read again after it (Read file_path, before the next boundary), and chat_expand / read --range after it. Then a replay of
each agent's context curve with a lower compaction threshold, to estimate what a smaller autoCompactWindow costs (B6):
input-equivalent tokens with cost.py's weights (cache read 0.1, write 1.25/2, input 1, output 5), quality not measured.
Run: python ctx_past.py [FILES...]   (no files: every subagent transcript under ~/.claude/projects with a compact_boundary)"""
import json
import os
import statistics
import sys
from pathlib import Path

W_READ, W_W1, W_OUT = 0.1, 2, 5


def transcripts():
    root = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'projects'
    for f in root.glob('*/*/subagents/agent-*.jsonl'):
        if f.stat().st_size > 200_000 and b'"compact_boundary"' in f.read_bytes():
            yield f


def scan(path):
    """[('req', ctx, out, ts) | ('compact', pre, ts, dur) | ('read', file) | ('expand',)] in order"""
    seen, out = set(), []
    for line in open(path, encoding='utf-8', errors='replace'):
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
        mid = msg.get('id')
        u = msg.get('usage') or {}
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
            elif name.endswith('chat_expand') or (name == 'Bash' and (' expand ' in str(inp.get('command')) or '--range' in str(inp.get('command')))):
                out.append(('expand',))
    return out


def measure(ev):
    """per compaction: (pre, post, factor, seconds, regret_reads, expands_after); and the request contexts"""
    rows, before, i = [], set(), 0
    while i < len(ev):
        e = ev[i]
        if e[0] == 'read':
            before.add(e[1])
        if e[0] == 'compact':
            post = next((x[1] for x in ev[i + 1:] if x[0] == 'req'), None)
            after, exp = set(), 0
            for x in ev[i + 1:]:
                if x[0] == 'compact':
                    break
                if x[0] == 'read':
                    after.add(x[1])
                if x[0] == 'expand':
                    exp += 1
            if post and e[1]:
                rows.append((e[1], post, e[1] / post, e[3] / 1000, len(after & before), len(after), exp))
            before = set()
        i += 1
    return rows


def replay(ctxs, outs, threshold, post):
    """the same growth with compaction at `threshold`: each request reads its context (cache read), a compaction costs one read
    of the whole context plus ~3k of output and leaves `post` tokens (measured: ~85k whatever the context before, a floor of
    summary, recent turns, prompt and tools); returns (input-equivalent tokens, compactions)"""
    cost, cur, prev, n = 0.0, 0, None, 0
    for c, o in zip(ctxs, outs):
        grow = c - prev if prev is not None and c >= prev else (c if prev is None else 0)   # a drop = the real compaction: no growth
        prev = c
        cur += grow
        if cur > threshold:
            cost += cur * W_READ + 3000 * W_OUT
            cur, n = min(cur, post), n + 1
        cost += cur * W_READ + o * W_OUT
    return cost, n


def main(files):
    allrows, sims, agents = [], {}, 0
    for f in files:
        ev = scan(f)
        rows = measure(ev)
        if not rows:
            continue
        agents += 1
        allrows += rows
        ctxs = [e[1] for e in ev if e[0] == 'req']
        outs = [e[2] for e in ev if e[0] == 'req']
        post = statistics.median(r[1] for r in rows)
        for t in (267_000, 180_000, 142_000, 110_000):
            c, n = replay(ctxs, outs, t, post)
            sims[t] = (sims.get(t, (0, 0))[0] + c, sims.get(t, (0, 0))[1] + n)
    if not allrows:
        return print('no compaction found')
    q = lambda xs, p: sorted(xs)[min(len(xs) - 1, int(p * len(xs)))]
    pre, post, fac = [r[0] for r in allrows], [r[1] for r in allrows], [r[2] for r in allrows]
    print(f'agents {agents}, compactions {len(allrows)}')
    print(f'before: median {statistics.median(pre):,.0f}  p10 {q(pre, .1):,.0f}  p90 {q(pre, .9):,.0f}')
    print(f'after:  median {statistics.median(post):,.0f}  p10 {q(post, .1):,.0f}  p90 {q(post, .9):,.0f}')
    print(f'factor: median {statistics.median(fac):.1f}x  p10 {q(fac, .1):.1f}x  p90 {q(fac, .9):.1f}x')
    print(f'time:   median {statistics.median(r[3] for r in allrows):.0f} s')
    reg = [r[4] for r in allrows]
    print(f'regret: compactions followed by a re-read of a file read before: {sum(1 for x in reg if x) / len(reg):.0%}; '
          f're-read files per compaction: mean {statistics.mean(reg):.1f}, of {statistics.mean(r[5] for r in allrows):.1f} reads after')
    print(f'chat expand / range after a compaction: {sum(1 for r in allrows if r[6]) / len(allrows):.0%} of compactions')
    base, nb = sims[267_000]
    for t, (c, n) in sorted(sims.items(), reverse=True):
        print(f'replay threshold {t // 1000}k: {c / 1e6:,.1f}M eq ({c / base - 1:+.0%} vs 267k), compactions {n} ({n / nb:.1f}x)')


if __name__ == '__main__':
    main([Path(x) for x in sys.argv[1:]] or list(transcripts()))
