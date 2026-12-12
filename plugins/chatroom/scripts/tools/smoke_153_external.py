"""1.5.3: the plugin items of the report of 12/12. A2 what the lead read itself from the file is not handed again and not "DI NUOVO";
A3 a thanks to one that ended its run raises no GONE and no gonetag; A4 the "parto" and "fatto" lines of a participant driven by
a script do not make "drift"; A5 `add --external`, `config external=`, the participant is "external" in status and in the wake
line. Synthetic, local. Run: python -X utf8 smoke_153_external.py"""
import atexit
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
BASE = Path(tempfile.mkdtemp(prefix='smoke153_'))
atexit.register(__import__('_cleanup').rmtree, BASE)
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
os.environ.pop('CHATROOM_DIR', None)
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
CHAT = str(SCRIPTS / 'chat.py')
sys.path.insert(0, str(SCRIPTS))
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:900]}]'), flush=True)
    fails += not cond


def run(*args, stdin=''):
    r = subprocess.run([sys.executable, CHAT, *args], input=stdin.encode('utf-8'), capture_output=True, timeout=300, env=dict(os.environ), cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


room = BASE / 'room'
code, out = run('init', '--room', str(room), '--topic', 't', '--participants', 'ALFA,ODY', '--skip-update', '--lang', 'it')
ok('init', code == 0, out[-300:])
code, out = run('add', '--room', str(room), '--participants', 'QWEN1,QWEN2', '--external')
import chat  # noqa: E402
R = chat.Room(str(room))
ok('A5 add --external writes the config', chat.external_of(R.config()) == {'QWEN1', 'QWEN2'}, R.config().get('external'))
code, out = run('config', '--room', str(room), 'external=QWEN1')
ok('A5 config external= sets it', chat.external_of(R.config()) == {'QWEN1'}, (code, out[-200:]))
code, out = run('config', '--room', str(room), 'external=QWEN1,QWEN2')

# A3
ok('A3 "@ODY ricevuto #2289, grazie" is a thanks', chat.ack_to("LEAD @ODY ricevuto #2289, grazie: payload identici confermati, l'A/A x6 ha poi mostrato che oscillano", 'ODY'))
ok('A3 a thanks with a question is not one', not chat.ack_to('@ODY ricevuto, ma puoi rifare il banco?', 'ODY'))
ok('A3 an order is not a thanks', not chat.ack_to('@ODY fai il banco di ieri', 'ODY'))
ok('A3 a thanks to another is not a thanks to this one', not chat.ack_to('@SB ricevuto, grazie', 'ODY'))
(room / 'roster.json').write_text(json.dumps({'ODY': 'a38c3b98fe0c5a751', 'ALFA': 'a6b309f613e037d42'}), encoding='utf-8')
code, out = run('post', '--room', str(room), '--as', 'ODY', 'rapporto finale')
n_ody = max(m['n'] for m in R.messages())
(room / 'gone.json').write_text(json.dumps({'ODY': {'n': n_ody, 'why': 'done'}}), encoding='utf-8')
code, out = run('post', '--room', str(room), '--as', 'LEAD', '@ODY ricevuto, grazie: payload identici confermati')
ok('A3 the thanks raises no GONE line', 'GONE' not in out and 'finito la sua corsa' not in out, out)
ok('A3 and no gonetag CHECK', not [k for k, _ in chat.failures(R) if k.startswith('gonetag:ODY')], [k for k, _ in chat.failures(R)])
code, out = run('post', '--room', str(room), '--as', 'LEAD', '@ODY riprendi il banco di VERIFICA')
ok('A3 an order to the same agent still says it ended', 'GONE' in out or 'finito' in out, out)
ok('A3 and the gonetag CHECK says it', [k for k, _ in chat.failures(R) if k.startswith('gonetag:ODY')], [k for k, _ in chat.failures(R)])

# A4, A5
code, out = run('task', 'add', 'portare il commit', '--files', 'a.py', '--room', str(room), '--as', 'LEAD')
for i in range(130):
    R.append('QWEN1', f'QWEN1 parto ({i}): compito' if i % 2 == 0 else f'QWEN1 fatto (codice 0, {i}). Commit: nessuno')
drift = [k for k, _ in chat.failures(R) if k.startswith('drift:')]
ok('A4 130 lines of a participant driven by a script make no "drift"', not drift, drift)
code, out = run('config', '--room', str(room), 'external=QWEN2')
drift = [k for k, _ in chat.failures(R) if k.startswith('drift:')]
ok('A4 the same lines from one that is not external do make it (the control)', drift, drift)
code, out = run('config', '--room', str(room), 'external=QWEN1,QWEN2')
items = R.messages()
ok('A5 the status says "external" of it', chat.turn_state(R, items, 'QWEN1', {}, R.roster()) == 'external', chat.turn_state(R, items, 'QWEN1', {}, R.roster()))
ok('A5 and not of one with no run to end that is a normal agent', chat.turn_state(R, items, 'ALFA', {}, R.roster()) != 'external')
wake = chat.wake_summary(R)
ok('A5 the wake line names them apart', 'QWEN1' in wake and 'QWEN2' in wake and 'script' in wake, wake)

# A2
sid = 'sess-lead-153'
(room / 'sessions.json').write_text(json.dumps({sid: 'LEAD'}), encoding='utf-8')
proj = BASE / 'claude' / 'projects' / 'p'
proj.mkdir(parents=True)
body = ("21:21:37\n2289 ODY ODY @LEAD @VERIFICA R4 h1/st1/m11: 100% analisi, NESSUN commit, niente da correggere nel diff dbd6546f..cf3675a3. "
        "Prova (solo CPU): ho rifatto il payload del banco (harness_v7.trasforma, flag VIVA, lista strumenti, messaggi\r\nfinali)")
(proj / f'{sid}.jsonl').write_text(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'content': body}]}}) + '\n', encoding='utf-8')
seen = ["WATCH #2289 MSG ODY: ODY @LEAD @VERIFICA R4 h1/st1/m11: 100% analisi, NESSUN commit, niente da correggere nel diff dbd6546f..cf3675a3. Prova (solo CPU): ho rifatto il payload del banco"]
other = ['WATCH #2300 MSG SB: una cosa nuova che il lead non ha letto da nessuna parte, in nessun file']
ok('A2 a message the lead read from the file is seen, without the WATCH prefix', chat.lead_saw(R, 'LEAD', seen, every=True), None)
ok('A2 a message it never read is not', not chat.lead_saw(R, 'LEAD', other, every=True), None)
ok('A2 one seen and one not is not "every"', not chat.lead_saw(R, 'LEAD', seen + other, every=True), None)
(room / 'relay_sent_LEAD.json').unlink(missing_ok=True)
chat.relay_handover(R, 'LEAD', 2289, seen)
ok('A2 a hand-over of what the lead read itself leaves nothing to give again', not (room / 'relay_sent_LEAD.json').exists())
events = [json.loads(x) for x in (room / 'events.jsonl').read_text(encoding='utf-8').splitlines() if x.strip()]
ok('A2 and the event says why', any('in its transcript' in str(e.get('detail')) for e in events), events[-2:])
chat.relay_handover(R, 'LEAD', 2300, other)
ok('A2 a hand-over of what it did not read is kept for the retry', (room / 'relay_sent_LEAD.json').exists())

print(f'\n{fails} failed' if fails else '\nall passed')
sys.exit(1 if fails else 0)
