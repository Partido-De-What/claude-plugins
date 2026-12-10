"""1.4.3 N: the campaign of a research room. A table becomes experiments (ids, levels, resources, planned hours, notes of what was
not read), pre-registration with a sealed threshold, runs that start detached when their resource is free and are never
dropped, dependencies, stalls said and never killed, drain, the outcome with its error and the command that recomputes it,
an SSH resource (with a stand-in ssh), the views the kernel writes, the worker held while its run goes.
Synthetic, local. Run: python -X utf8 smoke_143_n.py"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
BASE = Path(tempfile.mkdtemp(prefix='smoke143n_'))
atexit.register(__import__('_cleanup').rmtree, BASE)
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
os.environ.pop('CHATROOM_DIR', None)
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
CHAT = str(SCRIPTS / 'chat.py')
PY = sys.executable.replace('\\', '/')
sys.path.insert(0, str(SCRIPTS))
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:900]}]'), flush=True)
    fails += not cond


def run(room, *args, stdin=''):
    r = subprocess.run([sys.executable, CHAT, *args, '--room', str(room)], input=stdin.encode('utf-8'), capture_output=True, timeout=300,
                       env=dict(os.environ), cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


def camp(room, *words, who='LEAD', extra=()):
    return run(room, 'research', 'campaign', *words, '--as', who, *extra)


def until(fn, s=60):
    end = time.time() + s
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.5)
    return False


TABLE = """Autore: test.

## Livello 0: nessun training

| # | Idea o test | Area | Training | Hardware | Cosa decide | Proposta da (voto) | Fonte chiave | Rif. |
|---|---|---|---|---|---|---|---|---|
| 0.1 | **Misura di base**: tutto sullo stesso banco | misura | 0 | Blackwell 3-8 h | la base vera | Opus C (9) | card | C0 |
| 0.2 | ★ **Sonda del loop** | loop | 0 | 1080 2-3 h | quale finestra regge | Fable (9) | 2605.23872 | I2 |
| 0.3 | **Spettro dei delta** | crescita | 0 | CPU 30 min | se l'esperto è una LoRA | Fable (9) | — | E4 |

## Livello 1: training minimo

| # | Idea o test | Area | Training | Hardware | Cosa decide | Proposta da (voto) | Fonte chiave | Rif. |
|---|---|---|---|---|---|---|---|---|
| 1.1 | **Prova d'impianto** | loop | adattatori | 1080, conferma 2-3 h Blackwell | se l'allineamento allena il loop | the user | NoT | E1 |

## Idee scartate

| Idea | Chi la scarta | Perché |
|---|---|---|
| Diffusione | tutti | perde sui clic |
"""

import chat  # noqa: E402
import campaign  # noqa: E402
import hold  # noqa: E402

room = BASE / 'room'
run(room, 'init', '--participants', 'W1,W2', '--lang', 'en')
run(room, 'post', '--as', 'LEAD', stdin='hello, I lead')
(BASE / 'TABLE.md').write_text(TABLE, encoding='utf-8')
r = chat.Room(room)

# N1: the table becomes the campaign
c, o = camp(room, 'import', str(BASE / 'TABLE.md'))
cj = campaign._load(r)
ok('N1 import: 4 experiments from the tables with an id column', c == 0 and cj and sorted(cj['experiments']) == ['0.1', '0.2', '0.3', '1.1'], o)
e = cj['experiments']
ok('N1 levels, resources and planned hours read from the cells', e['0.1']['level'] == 0 and e['1.1']['level'] == 1 and e['0.1']['resource'] == 'blackwell'
   and e['0.2']['resource'] == 'gtx1080' and e['0.3']['resource'] == 'cpu' and e['1.1']['resource'] == 'gtx1080' and e['0.1']['planned_h'] == 5.5, e)
ok('N1 the star and the bold go to their fields', e['0.2']['starred'] and e['0.2']['title'].startswith('Sonda del loop') and '**' not in e['0.1']['title'])
ok('N1 what was not read is said: the table with no id column', 'no id column' in o, o)
c, o = camp(room, 'import', str(BASE / 'TABLE.md'))
ok('N1 a second import without --update is refused', c != 0, o)
(BASE / 'TABLE2.md').write_text(TABLE.replace('la base vera', 'la base vera, rifatta').replace('| 0.3 |', '| 0.3x |'), encoding='utf-8')
c, o = camp(room, 'import', str(BASE / 'TABLE2.md'), extra=('--update',))
cj = campaign._load(r)
ok('N1 --update: a changed cell, a new row, the missing row kept and said', c == 0 and 'rifatta' in cj['experiments']['0.1']['decides'] and '0.3x' in cj['experiments']
   and '0.3' in cj['experiments'] and '0.3' in o, o)
ok('N1 each table imported is kept by its hash', len(list((campaign._dir(r) / 'imports').glob('*.md'))) == 2)

# N2: pre-registration, sealed
res = 'import json,os,sys; json.dump({"metric": -0.07, "items": [-0.06,-0.07,-0.08,-0.07,-0.07,-0.06,-0.08]}, open(os.environ["CHATROOM_RESULT"],"w"))'
cmd1 = f'"{PY}" -c "{res.replace(chr(34), chr(92) + chr(34))}"'
c, o = camp(room, 'resource', 'blackwell', 'kind=local', 'slots=1')
c, o = camp(room, 'prereg', '0.1', 'metric=dce', 'direction=min', 'threshold=-0.05', 'items=7', 'resource=cpu', f'command={cmd1}', 'hypothesis=the base is lower')
ok('N2 prereg written with its seal', c == 0 and 'seal' in o and campaign._load(r)['experiments']['0.1']['prereg']['sha'], o)
cmd2 = f'"{PY}" -c "import json,os; json.dump({{\\"metric\\": 0.5}}, open(os.environ[\\"CHATROOM_RESULT\\"],\\"w\\"))"'
c, o = camp(room, 'prereg', '0.2', 'metric=acc', 'direction=max', 'threshold=0.4', 'resource=cpu', f'command={cmd2}', 'deps=0.1')
ok('N11 0.2 depends on 0.1', c == 0 and campaign._load(r)['experiments']['0.2']['deps'] == ['0.1'], o)
c, o = camp(room, 'prereg', '0.1', 'deps=0.2')
ok('N11 a cycle is refused', c != 0 and 'cycle' in o, o)

# N4, N11: 0.2 queued waits for 0.1 to be decided; 0.1 runs
camp(room, 'assign', '0.2', 'W2')
c, o = camp(room, 'run', '0.2', who='W2')
ok('N4 a run is queued, never dropped', c == 0 and 'queued' in o, o)
ok('N11 it waits for its dependency', campaign._load(r)['runs']['0.2#1']['state'] == 'queued' and campaign._load(r)['runs']['0.2#1'].get('waits') == '0.1',
   campaign._load(r)['runs']['0.2#1'])
ok('R8 its owner is held: a campaign run of its own', chat.busy_elsewhere(r, 'W2') == 'run' and hold.waits(r, 'W2') == 'run', hold.waits(r, 'W2'))
c, o = camp(room, 'run', '0.1')
done = until(lambda: (campaign.tick(r), campaign._load(r)['runs']['0.1#1']['state'] == 'ended')[1], 60)
rr = campaign._load(r)['runs']['0.1#1']
ok('N5 0.1 ran detached and its result was collected', done and rr['result']['metric'] == -0.07, rr)
envj = json.loads((campaign._run_dir(r, '0.1#1') / 'env.json').read_text(encoding='utf-8'))
ok('N15 the run keeps its seed, command and prereg seal', envj['seed'] == rr['seed'] and envj['prereg_sha'] and 'command' in envj, envj)

# N2, N3: the outcome against the threshold, with its error, and the command that recomputes it
c, o = camp(room, 'decide', '0.1')
oc = campaign._load(r)['experiments']['0.1']['outcome']
ok('N2 decided PASSED: the whole 95% interval is under -0.05', c == 0 and oc['outcome'] == 'passed' and oc['se'] and oc['ci95'][1] < -0.05, (o, oc))
p = subprocess.run([sys.executable, str(SCRIPTS / 'campaign.py'), 'decide-file', str(campaign._run_dir(r, '0.1#1') / 'result.json'), '-0.05', 'min'],
                   capture_output=True, text=True, timeout=60)
ok('N14 the outcome is recomputed from the files alone', p.stdout.startswith("('passed'"), p.stdout + p.stderr)
ok('N14 OUTCOME.md written with the recompute command', 'decide-file' in (campaign._dir(r) / 'exp' / '0.1' / 'OUTCOME.md').read_text(encoding='utf-8'))
ok('R23 the decision is a board line the lead\'s relay wakes on', any('EXPERIMENT 0.1 PASSED' in m.get('text', '') for m in r.messages()))
done = until(lambda: (campaign.tick(r), campaign._load(r)['runs']['0.2#1']['state'] == 'ended')[1], 60)
ok('N11 with 0.1 passed, the queued 0.2 started and ended by itself', done, campaign._load(r)['runs']['0.2#1'])

# R15: a stall is said, never killed; stop ends it
camp(room, 'policy', 'stall_min=0.02')
sleeper = f'"{PY}" -c "import time; time.sleep(30)"'
camp(room, 'prereg', '0.3x', 'metric=m', 'direction=min', 'threshold=0', 'resource=cpu', f'command={sleeper}')
camp(room, 'run', '0.3x')
until(lambda: campaign._load(r)['runs']['0.3x#1']['state'] == 'running', 20)
time.sleep(3)
lines = campaign.tick(r)
ok('R15 a run whose log does not move is said stalled', any(k == 'stalled' for k, _ in lines), lines)
ok('R15 and it is not killed', campaign._load(r)['runs']['0.3x#1']['state'] == 'running')
c, o = camp(room, 'stop', '0.3x')
ok('R15 the lead stops it', c == 0 and campaign._load(r)['runs']['0.3x#1']['state'] == 'stopped', o)

# R22: drain
camp(room, 'drain', 'on')
camp(room, 'prereg', '1.1', 'metric=m', 'direction=min', 'threshold=0', 'resource=cpu', f'command={cmd2}')
camp(room, 'run', '1.1')
campaign.tick(r)
ok('R22 drain: a queued run does not start', campaign._load(r)['runs']['1.1#1']['state'] == 'queued')
camp(room, 'drain', 'off')
ok('R22 drain off: it starts', until(lambda: (campaign.tick(r), campaign._load(r)['runs']['1.1#1']['state'] in ('running', 'ended'))[1], 30))

# N5: an SSH resource, with a stand-in ssh that runs the remote script in a local bash
GITBASH = next((str(p) for p in ([Path(shutil.which('git')).parents[2] / 'bin' / 'bash.exe'] if shutil.which('git') and os.name == 'nt' else []) + [Path('/bin/bash')] if p.exists()), None)
if GITBASH:                                            # Git's bash, not WSL's (System32 bash.exe), stands for the host
    fake = BASE / 'fakessh.py'
    fake.write_text(f'import subprocess, sys\nr = subprocess.run([{GITBASH!r}, "-c", sys.argv[-1]], capture_output=True)\n'
                    'sys.stdout.buffer.write(r.stdout); sys.stderr.buffer.write(r.stderr); sys.exit(r.returncode)\n', encoding='utf-8')
    remote = BASE / 'remote'
    remote.mkdir()
    camp(room, 'resource', 'bw', 'kind=ssh', 'host=me@box', f'workdir={remote.as_posix()}', f'ssh={PY} {fake.as_posix()}')
    camp(room, 'prereg', '0.2', 'resource=bw', 'command=sleep 8; echo \'{"metric": 0.9}\' > "$CHATROOM_RESULT"; echo trained')
    t0 = time.time()
    camp(room, 'run', '0.2', who='W2')
    ok('C1 the ssh start returns at once, not at the end of the run', time.time() - t0 < 7 and campaign._load(r)['runs']['0.2#2']['state'] == 'running',
       (time.time() - t0, campaign._load(r)['runs']['0.2#2']))
    campaign.tick(r)
    ok('C1 a second tick does not start it again', sum(1 for x in campaign._load(r)['runs'].values() if x['exp'] == '0.2' and x['state'] == 'running') <= 1)
    done = until(lambda: (campaign.tick(r), campaign._load(r)['runs']['0.2#2']['state'] == 'ended')[1], 60)
    r2 = campaign._load(r)['runs']['0.2#2']
    ok('N5 an ssh run starts with nohup on the host, ends, and its result comes home', done and (r2.get('result') or {}).get('metric') == 0.9, r2)
    ok('N13 on an ssh host nothing is pulled home but the result and the log tail', (campaign._run_dir(r, '0.2#2') / 'log.txt').is_file())
    c, o = camp(room, 'check')
    ok('N17 check reaches the ssh resource', 'bw (me@box): reachable' in o, o)
else:
    ok('N5 (no bash/nohup here: ssh stand-in skipped)', True)

# N6, N7, N9, N16: the views the kernel writes
c, o = camp(room, 'table')
tbl = (campaign._dir(r) / 'TABLE.csv').read_text(encoding='utf-8')
ok('N7 TABLE.csv lists every experiment with status and outcome', c == 0 and '0.1,0,' in tbl and 'passed' in tbl, tbl[:400])
ok('N6 STATO.md written', 'Campaign' in (campaign._dir(r) / 'STATO.md').read_text(encoding='utf-8'))
brief = (campaign._dir(r) / 'exp' / '0.2' / 'BRIEF.md').read_text(encoding='utf-8')
ok('N9 BRIEF.md: card, prereg, the dependency\'s outcome, the runs', 'Pre-registration' in brief and '0.1: passed' in brief and '0.2#1' in brief, brief)
c, o = camp(room, 'hours')
ok('N16 hours planned and used per level and resource', c == 0 and 'planned h' in o and '\n0 |' in o, o)

# N2: a judged value changed after a run needs a reason, kept
c, o = camp(room, 'prereg', '0.1', 'threshold=-0.10')
ok('N2 changing the threshold after a run is refused without a reason', c != 0, o)
c, o = camp(room, 'prereg', '0.1', 'threshold=-0.10', extra=('--reason', 'the noise is 0.03'))
ok('N2 with a reason it is kept with before and after', c == 0 and campaign._load(r)['experiments']['0.1']['amendments'][0]['before']['threshold'] == -0.05, o)

# MCP: a worker uses the campaign through the research tool
txt, err = chat.mcp_call(r, 'W2', 'research', {'action': 'campaign', 'args': 'brief 0.2'})
ok('MCP research action=campaign args="brief 0.2"', not err and 'Pre-registration' in txt, txt[:300])

# decide_values: inconclusive when the interval crosses the threshold
ok('N2 an interval across the threshold is inconclusive', campaign.decide_values([-0.04, -0.06, -0.05, -0.07, -0.03], -0.05, 'min')[0] == 'inconclusive')

# fact-check RN
ok('A8 three values use Student\'s t: inconclusive, not passed', campaign.decide_values([1.1, 1.2, 1.3], 1.0, 'max')[0] == 'inconclusive')
ex, _ = campaign.parse_table(TABLE.replace('| 1080, conferma 2-3 h Blackwell |', '| dopo 0.2 |'))
ok('import: "dopo 0.2" is a dependency', ex['1.1'].get('deps') == ['0.2'], ex['1.1'])
c, o = camp(room, 'prereg', '1.1', 'command=echo hi', who='W1')
ok('M2 a worker cannot set the command of an experiment nobody owns', c != 0, o)
c, o = camp(room, 'decide', '0.2', who='W1')
ok('M2 nor decide one that is not its own', c != 0, o)
bad = f'"{PY}" -c "import json,os; json.dump({{\\"metric\\": \\"0.5\\"}}, open(os.environ[\\"CHATROOM_RESULT\\"],\\"w\\"))"'
spec = BASE / 'spec.json'
spec.write_text(json.dumps({'1.1': {'metric': 'm', 'direction': 'max', 'threshold': 1, 'resource': 'cpu', 'command': bad}}), encoding='utf-8')
c, o = camp(room, 'prereg-file', str(spec), extra=('--reason', 'string metric on purpose'))
ok('prereg-file pre-registers from a JSON file', c == 0 and campaign._load(r)['experiments']['1.1']['prereg']['command'] == bad, o)
c, o = camp(room, 'run', '1.1')
done = until(lambda: (campaign.tick(r), campaign._load(r)['experiments']['1.1']['status'] in ('error', 'ran'))[1], 60)
ok('C2 a string metric: the run is an error with its cause, the scheduler goes on', done and campaign._load(r)['experiments']['1.1']['status'] == 'error'
   and 'finite number' in (campaign._load(r)['runs'][campaign._load(r)['experiments']['1.1']['runs'][-1]].get('result_error') or ''), campaign._load(r)['experiments']['1.1'])
art = BASE / 'artw'
(art / 'out' / 'a').mkdir(parents=True)
(art / 'out' / 'b').mkdir(parents=True)
(art / 'out' / 'a' / 'ckpt.bin').write_text('A')
(art / 'out' / 'b' / 'ckpt.bin').write_text('B')
cc = campaign._load(r)
cc['policy']['artifacts_dir'] = str(BASE / 'store')
cc['runs']['0.1#1']['cwd'] = str(art)
items = campaign._artifacts(r, cc, {'id': '0.1', 'prereg': {'artifacts': ['out']}}, '0.1#1')
ok('A6 two ckpt.bin in two folders are two copies', len({i.get('copy') for i in items}) == 2 and all(i.get('copy') for i in items), items)
camp(room, 'prereg', '0.3x', 'deps=1.1', 'command=echo x')
camp(room, 'run', '0.3x')
campaign.tick(r)
last = campaign._load(r)['runs'][campaign._load(r)['experiments']['0.3x']['runs'][-1]]
ok('M10 a run whose dependency can never pass is blocked, not held', last['state'] == 'blocked' and chat.busy_elsewhere(r, 'LEAD') != 'run', last)

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
