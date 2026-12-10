"""1.4.3 R: the research kernel no longer cuts or forces experiments. Its limits live in the contract (amend --policy), artifacts
are never pruned, a queued run is never dropped, similar ideas can come in, keep can be amended and the clean writes down what it
removes, drain stops new runs, a worker's second attempt does not replace the first, the longest run counts its replica, the log
is read from its tail. Synthetic repos only. Run: python -X utf8 smoke_143_r.py"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = str(Path(__file__).resolve().parent.parent)
BASE = Path(tempfile.mkdtemp(prefix='smoke143r_'))
atexit.register(__import__('_cleanup').rmtree, BASE)
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
sys.path.insert(0, SCRIPTS)
import chat  # noqa: E402
import research  # noqa: E402

CHAT = str(Path(SCRIPTS) / 'chat.py')
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:700]}]'), flush=True)
    fails += not cond


def run(room, *args, timeout=180):
    r = subprocess.run([sys.executable, CHAT, *args, '--room', str(room)], capture_output=True, timeout=timeout, env=dict(os.environ))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


def git(*a, cwd):
    return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True)


def research_room(name):
    repo = BASE / f'repo-{name}'
    repo.mkdir()
    git('init', '-q', '-b', 'main', cwd=repo); git('config', 'user.email', 't@t', cwd=repo); git('config', 'user.name', 't', cwd=repo)
    (repo / 'program.py').write_text('X = 5\n')
    (repo / 'eval.py').write_text('import program\nprint("loss:", (program.X - 2) ** 2)\n')
    git('add', '-A', cwd=repo); git('commit', '-qm', 'base', cwd=repo)
    room = BASE / f'room-{name}'
    subprocess.run([sys.executable, CHAT, 'init', '--room', str(room), '--participants', 'W', '--lang', 'en'], capture_output=True)
    (room / 'research').mkdir(exist_ok=True)
    (room / 'research' / 'task.md').write_text('# task: minimise loss')
    c, o = run(room, 'research', 'init', '--repo', str(repo), '--program', 'program.py', '--evaluate', f'"{sys.executable}" eval.py',
               '--metric', 'loss', '--direction', 'min', '--budget-min', '0.5', '--sealed', 'eval.py', '--tag', name, '--as', 'LEAD')
    assert c == 0, o
    return room, repo


contract = lambda room: json.loads((room / 'research' / 'contract.json').read_text(encoding='utf-8'))

# N12: the limits, their defaults, set in the contract by the lead
ok('R defaults: artifacts never pruned, no cap, queue never drops, wait until done', research._pol({}, 'artifact_runs') == 0
   and research._pol({}, 'artifact_max_mb') == 0 and research._pol({}, 'queue_retry_max') == 0 and research._pol({}, 'wait_minutes') == 0)
room, repo = research_room('pol')
c, o = run(room, 'research', 'amend', '--policy', 'similar=0', '--policy', 'crash_max=0', '--policy', 'machine_lock=blackwell', '--as', 'LEAD')
ok('N12 amend --policy sets the limits in the contract', c == 0 and contract(room)['policy'] == {'similar': 0.0, 'crash_max': 0, 'machine_lock': 'blackwell'}, (o, contract(room).get('policy')))
c, o = run(room, 'research', 'amend', '--policy', 'log_tail_mb=0', '--as', 'LEAD')
ok('L6 a limit out of range is refused', c != 0, o)
c, o = run(room, 'research', 'amend', '--policy', 'nonsense=1', '--as', 'LEAD')
ok('N12 an unknown limit is refused', c != 0, o)
c, o = run(room, 'research', 'amend', '--policy', 'similar=0.9', '--as', 'W')
ok('N12 only the lead or the user sets them', c != 0, o)
log = (room / 'research' / 'log.jsonl').read_text(encoding='utf-8')
ok('N12 each change is in the kernel log', '"amend"' in log and 'similar' in log)

# R14: keep amended, and the clean writes down what it removes
c, o = run(room, 'research', 'amend', '--keep', 'checkpoints,data', '--as', 'LEAD')
ok('R14 keep can be amended', c == 0 and {'checkpoints/', 'data/'} <= set(contract(room)['keep']), (o, contract(room).get('keep')))
work = Path(contract(room)['work'])
(work / 'scratch.bin').write_text('x')
(work / 'checkpoints').mkdir(exist_ok=True)
(work / 'checkpoints' / 'ck.pt').write_text('weights')
research._clean(work, contract(room))
cleaned = (room / 'research' / 'runs' / 'cleaned.log').read_text(encoding='utf-8')
ok('R14 the clean wrote down what it removed, and kept what keep names', 'scratch.bin' in cleaned and (work / 'checkpoints' / 'ck.pt').is_file()
   and not (work / 'scratch.bin').exists(), cleaned)

# R15: the longest run counts the replica and the paired measure
cc = contract(room)
ok('R15 max_run_seconds covers build, two measures and the paired one', research.max_run_seconds(cc) >= 2 * 2 * cc['budget_s'] + 2 * cc['budget_s'], research.max_run_seconds(cc))

# R20: the log's tail
big = BASE / 'big.log'
big.write_text('x' * (2 * 1024 * 1024) + '\nloss: 3\n', encoding='utf-8')
ok('R20 the tail of a big log keeps its last lines', research._tail(big, 1).rstrip().endswith('loss: 3') and len(research._tail(big, 1)) <= 1024 * 1024 + 10)

ok('A1 a repeat reads its own output from its byte offset', research._tail(big, 1, big.read_bytes().rindex(b'loss')).strip() == 'loss: 3')

# R22: drain
c, o = run(room, 'research', 'drain', 'on', '--as', 'LEAD')
st = json.loads((room / 'research' / 'state.json').read_text(encoding='utf-8'))
ok('R22 research drain on: the state says so', c == 0 and st.get('drain') is True, o)
c, o = run(room, 'research', 'evaluate', '--desc', 'during drain', '--as', 'W')
ok('M8 a direct evaluate is refused while drained', c != 0 and 'drain' in o, o)
c, o = run(room, 'research', 'drain', 'off', '--as', 'LEAD')
ok('R22 drain off', json.loads((room / 'research' / 'state.json').read_text(encoding='utf-8')).get('drain') is False)

# R13: a second attempt in the queue does not replace the first (the runner is not started: drain on)
run(room, 'research', 'drain', 'on', '--as', 'LEAD')
q = []
research._queue_runner = lambda r: None                 # nothing detached in this test
research.queue(chat.Room(room), 'W', 'first try')
research.queue(chat.Room(room), 'W', 'second try')
q = json.loads((room / 'research' / 'queue.json').read_text(encoding='utf-8'))
ok('R13 two attempts of one worker are both queued', [x['desc'] for x in q] == ['first try', 'second try'], q)
research.queue(chat.Room(room), 'W', 'third, instead', replace=True)
q = json.loads((room / 'research' / 'queue.json').read_text(encoding='utf-8'))
ok('R13 --replace takes the place of its own older ones', [x['desc'] for x in q] == ['third, instead'], q)

# R4: artifacts beyond ten runs are kept by default
d = BASE / 'art'
(d / 'runs').mkdir(parents=True)
(d / 'results.tsv').write_text(research.TSV_HEAD, encoding='utf-8')
w = BASE / 'artwork'
(w / 'out').mkdir(parents=True)
for n in range(1, 14):
    (w / 'out' / f'a{n}.txt').write_text(str(n))
    research._keep_artifacts({'artifacts': ['out']}, w, d, n, 0)
ok('R4 thirteen runs: every run keeps its artifacts', len(list((d / 'runs').glob('*/artifacts'))) == 13)

# R7: a run refused by the precheck stays in the queue past 72 tries
lead = 'LEAD'
x = {'by': 'W', 'desc': 'precheck says busy', 'kind': 'attempt', 'tries': 80}
research._requeue(chat.Room(room), lead, x, 'GPU busy')
q = json.loads((room / 'research' / 'queue.json').read_text(encoding='utf-8'))
ok('R7 tried 81 times: still in the queue (queue_retry_max 0)', any(y['desc'] == 'precheck says busy' for y in q), q)

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
