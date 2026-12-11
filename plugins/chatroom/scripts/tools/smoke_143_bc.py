"""1.4.3 B and C: the lead's relay (restart line, nothing shown twice, accents, a cap for waiting lines, lines cut at a word, real
questions, resumed agents) and the CHECKs that were false (loops, changed files, empty turns on purpose, proofs in files, echo
without a plan). Synthetic rooms only. Run: python -X utf8 smoke_143_bc.py"""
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
BASE = Path(tempfile.mkdtemp(prefix='smoke143bc_'))
atexit.register(__import__('_cleanup').rmtree, BASE)
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
os.environ['CHATROOM_NO_CLOSE_EXIT'] = '1'
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
CHAT = str(SCRIPTS / 'chat.py')
sys.path.insert(0, str(SCRIPTS))
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:700]}]'), flush=True)
    fails += not cond


def run(room, *args, stdin='', timeout=300):
    r = subprocess.run([sys.executable, CHAT, *args, '--room', str(room)], input=stdin.encode('utf-8'), capture_output=True, timeout=timeout,
                       env=dict(os.environ), cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


def new_room(name, parts='A,B', lang='en'):
    room = BASE / name
    run(room, 'init', '--participants', parts, '--lang', lang)
    run(room, 'post', '--as', 'LEAD', stdin='hello, I lead')
    return room


def events(room):
    p = room / 'events.jsonl'
    return [json.loads(x) for x in p.read_text(encoding='utf-8').splitlines() if x.strip()] if p.exists() else []


def add_event(room, **row):
    with open(room / 'events.jsonl', 'a', encoding='utf-8') as f:
        f.write(json.dumps({'ts': int(time.time()), **row}) + '\n')


import chat  # noqa: E402

# B1, B2: the restart line ends a relay's output; what the lead already had is not shown again
room = new_room('relay')
run(room, 'post', '--as', 'A', stdin='@LEAD first question for you?')
r = chat.Room(room)
n_first = r.messages()[-1]['n']
(room / 'delivered_LEAD.txt').write_text(str(n_first))          # handed already (by a relay it replaced, or its hook)
run(room, 'post', '--as', 'B', stdin='@LEAD second question for you?')
c, o = run(room, 'alerts', '--as', 'LEAD', '--follow', '--messages', '--until-line', '--batch', '1', timeout=120)
lines = [x for x in o.strip().splitlines() if x.strip()]
ok('B1 the relay\'s last line is the command to start it again', lines and 'start the relay again now' in lines[-1] and '--until-line' in lines[-1], o[-600:])
ok('B2 the new line is shown (the delivered mark of the mod is no floor: it marks lines it only hinted at)', 'second question' in o, o[-600:])

# B3: lead_saw recognizes a relay line with accents in the lead's transcript (raw UTF-8)
room = new_room('saw')
(room / 'sessions.json').write_text(json.dumps({'sess1': 'LEAD'}), encoding='utf-8')
tdir = BASE / 'claude' / 'projects' / 'p'
tdir.mkdir(parents=True, exist_ok=True)
line = 'WATCH #9 MSG A: la povertà dei dati è il problema vero del banco'
(tdir / 'sess1.jsonl').write_text(json.dumps({'message': {'content': line}}, ensure_ascii=False) + '\n', encoding='utf-8')
ok('B3 a line with accents is found in the lead\'s transcript', chat.lead_saw(chat.Room(room), 'LEAD', [line]))

# B4: lines that need no answer make a wake after lead_info_max minutes
room = new_room('infomax')
run(room, 'config', 'lead_info_max=1', '--as', 'LEAD')
p = subprocess.Popen([sys.executable, CHAT, 'alerts', '--room', str(room), '--as', 'LEAD', '--follow', '--messages', '--until-line'],
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(os.environ), cwd=str(BASE))
time.sleep(4)
run(room, 'post', '--as', 'A', stdin='@B here is the parser, have a look')
try:
    out, _ = p.communicate(timeout=150)
    out = out.decode('utf-8', 'replace')
except subprocess.TimeoutExpired:
    p.kill()
    out = 'TIMEOUT'
ok('B4 a line for nobody else woke the lead after the cap', 'parser' in out and 'start the relay again now' in out, out[-600:])

# B5: WATCH lines cut at a word
m = {'n': 3, 'from': 'A', 'text': ('word ' * 80) + 'Fableword'}
w = chat.watch_line(m, set())
w = w.split(' [read --range')[0]                 # 1.5.2 B11: then the command that opens the whole message
ok('B5 a long WATCH line ends at a word with an ellipsis', w.endswith('…') and not w.rstrip('…').endswith('wor'), w[-40:])

# B6: a '?' inside a command is no question
ok('B6 "?f=" inside prose is no question', not chat.asks("l'OK è dato. La sintassi ?f= la ho riletta sulla fonte"))
ok('B6 a question that ends a sentence is one', chat.asks('mi dai il via? Grazie'))
for q in ('procedo con T7/T8?', 'sì/no?', 'va bene?!', 'quale dei due?…', 'lo vedi in https://x.com/a?', '**pronto?**'):
    ok(f'B6 a real question: {q}', chat.asks(q))
ok('B6 an acknowledgement that asks is no acknowledgement', not chat.is_ack('ricevuto, procedo con T7/T8?'))
ok('B6 a code block with ? at a line end is no question', not chat.asks('ecco:\n```\nx = a ?\ny\n```\nfatto'))
room = new_room('waits')
run(room, 'post', '--as', 'A', stdin="@LEAD l'OK su cabb357 è già dato in #2. La sintassi ?f= la ho riletta: pronto a controllare subito dopo.")
ok('B6 "aspettano te" does not count a report with "?f=" in it', not chat.waits_for_lead(chat.Room(room)), chat.waits_for_lead(chat.Room(room)))

# B7: an agent resumed after gone.json is not gone
room = new_room('resumed')
r = chat.Room(room)
r.update_roster(lambda ro: ro.update(A='abcdef0123456789a'))
run(room, 'post', '--as', 'A', stdin='working on it, 30%', timeout=60)
ag = BASE / 'claude' / 'projects' / 'p' / 's' / 'subagents'
ag.mkdir(parents=True, exist_ok=True)
(ag / 'agent-abcdef0123456789a.jsonl').write_text('{}\n', encoding='utf-8')
chat._AGENT_FILES.clear()
(room / 'gone.json').write_text(json.dumps({'A': {'n': r.messages()[-1]['n'], 'why': 'idle', 'ts': time.time()}}), encoding='utf-8')
(room / 'letgo_A.json').write_text(json.dumps({'n': r.messages()[-1]['n'], 'aid': 'abcdef0123456789a', 'cur': r.cursor('A')}), encoding='utf-8')
ok('B7 gone right after it left, its report turn moving the transcript', chat.gone_agent(r, 'A', r.messages()))
(room / 'gone.json').write_text(json.dumps({'A': {'n': r.messages()[-1]['n'], 'why': 'idle', 'ts': time.time() - 600}}), encoding='utf-8')
ok('B7 its transcript moved long after it left (resumed): not gone', not chat.gone_agent(r, 'A', r.messages()))
(room / 'gone.json').write_text(json.dumps({'A': {'n': r.messages()[-1]['n'], 'why': 'idle', 'ts': time.time() + 600}}), encoding='utf-8')
run(room, 'post', '--as', 'LEAD', stdin='@A go on with T2')
run(room, 'read', '--as', 'A')
ok('B7 it read the room since it left (resumed): not gone', not chat.gone_agent(r, 'A', r.messages()))

# C1: a post that went through ends a run of refusals; a crossed post never counts
room = new_room('loops')
for _ in range(3):
    add_event(room, kind='refusal', key='chat_post', name='A', detail='x')
ok('C1 three refusals in a row: a loop', any(k == 'A' for k, _, _ in chat.refusal_loops(chat.Room(room))))
time.sleep(1.1)
run(room, 'post', '--as', 'A', stdin='posted fine, 40% done')
time.sleep(1.1)
add_event(room, kind='refusal', key='chat_post', name='A', detail='x')
ok('C1 a post between: the run starts again, no loop', not chat.refusal_loops(chat.Room(room)), chat.refusal_loops(chat.Room(room)))
for _ in range(4):
    add_event(room, kind='refusal', key='post:crossed', name='B', detail='crossed')
ok('C1 crossed posts are never a loop', not any(k == 'B' for k, _, _ in chat.refusal_loops(chat.Room(room))))
room = new_room('loops2')
add_event(room, kind='refusal', key='task:done', name='A', detail='x')
time.sleep(1.1)
run(room, 'post', '--as', 'A', '--status', stdin='working, 40%')
time.sleep(1.1)
add_event(room, kind='refusal', key='task:done', name='A', detail='x')
add_event(room, kind='refusal', key='task:done', name='A', detail='x')
ok('C1 a status does not end a run of task:done refusals', any(k == 'A' and key == 'task:done' for k, key, _ in chat.refusal_loops(chat.Room(room))), chat.refusal_loops(chat.Room(room)))

# C2: a changed file after done: said once, and not when a later task declares it
room = new_room('changed')
work = BASE / 'changed_work'
work.mkdir()
(work / 'contract.md').write_text('v1', encoding='utf-8')
b = json.loads((room / 'board.json').read_text(encoding='utf-8')) if (room / 'board.json').exists() else {'facts': [], 'tasks': [], 'decisions': []}
b['tasks'] = [{'id': 'T1', 'title': 'write the contract', 'state': 'done', 'owner': 'A', 'proof': 'contract.md written', 'ts': 1,
               'cwd': str(work), 'shas': {'contract.md': chat.file_sha(work / 'contract.md')}, 'files': ['contract.md'], 'notes': []}]
(room / 'board.json').write_text(json.dumps(b), encoding='utf-8')
(work / 'contract.md').write_text('v2', encoding='utf-8')
keys = [k for k, _ in chat.failures(chat.Room(room)) if k.startswith('changed:')]
(work / 'contract.md').write_text('v3', encoding='utf-8')
keys2 = [k for k, _ in chat.failures(chat.Room(room)) if k.startswith('changed:')]
ok('C2 one key per task and file, whatever the version', keys == keys2 == ['changed:T1:contract.md'], (keys, keys2))
b['tasks'].append({'id': 'T2', 'title': 'amend the contract', 'state': 'taken', 'owner': 'B', 'ts': 2, 'files': ['contract.md'], 'notes': []})
(room / 'board.json').write_text(json.dumps(b), encoding='utf-8')
ok('C2 a later task declares the file: no CHECK', not [k for k, _ in chat.failures(chat.Room(room)) if k.startswith('changed:')])

# C3: empty turns on purpose: a declared wait, a kernel run, a heavy job
room = new_room('busy')
r = chat.Room(room)
run(room, 'post', '--as', 'A', '--status', stdin="60%: render pronto, aspetto la scelta dell'utente")
ok('C3 a status that says it waits: busy (wait)', chat.busy_elsewhere(r, 'A') == 'wait')
(room / 'research').mkdir()
(room / 'research' / 'queue.json').write_text(json.dumps([{'by': 'B', 'desc': 'run'}]), encoding='utf-8')
ok('C3 a kernel run of its own in queue: busy (run)', chat.busy_elsewhere(r, 'B') == 'run')
import machine  # noqa: E402
run(room, 'post', '--as', 'B', '--status', stdin='50%: building')
(room / 'research' / 'queue.json').unlink()
with machine.machine_lock('B: make', room=str(room.resolve()), who='B'):
    ok('C3 a heavy job of its own on the machine: busy (heavy)', chat.busy_elsewhere(r, 'B') == 'heavy')
b = {'facts': [], 'decisions': [], 'tasks': [{'id': 'T5', 'title': 'render', 'state': 'taken', 'owner': 'A', 'ts': 1, 'files': [], 'notes': []}]}
(room / 'board.json').write_text(json.dumps(b), encoding='utf-8')
(room / 'empty_A.txt').write_text('5')
ok('C3 taskidle stays quiet for an agent that waits on purpose', not [k for k, _ in chat.failures(r) if k.startswith('taskidle:A')])

# C4: a 100% status whose files are its proof
room = new_room('claim')
run(room, 'post', '--as', 'A', '--status', stdin=json.dumps({'pct': 100, 'step': 'final render', 'files': ['out/final.mp4', 'DATI.md']}))
ok('C4 the files of a structured status are its proof: no claim CHECK', not [k for k, _ in chat.failures(chat.Room(room)) if k.startswith('claim:')])
ok('C4 a clip and a model file are artifacts', chat.has_artifact('render finale REGIA.mp4 pronto') and chat.has_artifact('salvato model.safetensors'))

# C5: no PLAN ever: no echo CHECK
room = new_room('echo')
run(room, 'post', '--as', 'A', stdin='my delivery is in DATI.md')
run(room, 'post', '--as', 'B', stdin='I read A first, here is mine: TREND.md')
ok('C5 a room without plans gets no echo CHECK', not [k for k, _ in chat.failures(chat.Room(room)) if k.startswith('echo:')])

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
