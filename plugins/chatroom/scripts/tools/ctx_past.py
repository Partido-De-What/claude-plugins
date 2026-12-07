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


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cost import compactions as measure, context_events as scan  # noqa: E402  (one reader for the bench and for chat.py cost context)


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
