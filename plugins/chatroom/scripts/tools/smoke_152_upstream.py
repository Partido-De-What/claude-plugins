"""1.5.2: the twelve bugs of the upstream room (BUG-1.5.1-STANZA-UPSTREAM-11DIC.md). B1 the watchdog says a room that stopped
once per stop, detach starts a process apart; B2 the lead's hooks say the relay is off and hold the end of its turn; B3 a cursor
written half; B4 heavy out of the job; B5 a task holder that works; B6 idles that only name the lead; B7 100% on a task closed
with its proof, done as a boolean; B8 the CPU lane; B9 an empty hand-over; B10 a reply to one that ended; B11 a WATCH line
cut says how to open it; B12 --resend alone. Synthetic, local. Run: python -X utf8 smoke_152_upstream.py"""
import atexit
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
BASE = Path(tempfile.mkdtemp(prefix='smoke152_'))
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


def age(room, n, minutes):
    """message #n written `minutes` ago"""
    p = room / 'chat.jsonl'
    rows = [json.loads(x) for x in p.read_text(encoding='utf-8').splitlines() if x.strip()]
    for r in rows:
        if r.get('n') == n:
            r['ts'] = time.time() - minutes * 60
    p.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')


room = BASE / 'room'
code, out = run('init', '--room', str(room), '--topic', 't', '--participants', 'ALFA,BETA', '--skip-update', '--lang', 'it')
ok('init', code == 0, out[-300:])
import chat  # noqa: E402
import ctxhook  # noqa: E402
import watchdog  # noqa: E402
R = chat.Room(str(room))

# B3
(room / 'cursor_ALFA.txt').write_text('', encoding='utf-8')
ok('B3 a cursor written half is read as 0, not a crash', R.cursor('ALFA') == 0)
R.set_cursor('ALFA', 7)
ok('B3 set_cursor writes it whole', R.cursor('ALFA') == 7 and not list(room.glob('cursor_ALFA.txt.*.tmp')))

# B6
leads = ['LEAD']
ok('B6 an idle that only names the lead does not wait for it', not chat.waits_on_lead('a chiamata (LEAD #1930). Pronto per: rifare il banco', leads))
ok('B6 waiting for an agent, the lead named later, is no wait for the lead',
   not chat.waits_on_lead('aspetto banco_lc2 di ODY... sesto riavvio quando lo decide il LEAD', leads))
ok('B6 "aspetto il via del LEAD" and a tag wait for it', chat.waits_on_lead('aspetto il via del LEAD per partire', leads) and chat.waits_on_lead('@LEAD posso partire?', leads))

# B7
st = chat.parse_state('{"task": "T1", "pct": 100, "done": true}')
ok('B7 "done": true is no text "True"', 'done' not in st, st)

# B10, B11, B12
code, out = run('post', '--room', str(room), '--as', 'BETA', 'il rapporto finale')
n_beta = max(m['n'] for m in R.messages())
(room / 'gone.json').write_text(json.dumps({'BETA': {'n': n_beta, 'why': 'done'}}), encoding='utf-8')
roster = {'ALFA': 'a1', 'BETA': 'b1'}
(room / 'roster.json').write_text(json.dumps(roster), encoding='utf-8')
code, out = run('post', '--room', str(room), '--as', 'LEAD', '--reply', str(n_beta), '@ALFA vai avanti tu')
last = R.messages()[-1]
ok('B10 a reply to one that ended its run does not tag it', '@BETA' not in last['text'] and f'#{n_beta}' in last['text'], last['text'])
long = {'n': 42, 'from': 'ALFA', 'text': 'parola ' * 80}
line = chat.watch_line(long, set())
ok('B11 a WATCH line cut says how to open the message', line.endswith('[read --range 42-42]'), line[-80:])
chat.keep_draft(R, 'ALFA', 'aspetto la misura di BETA, 60%', chat.IDLE)
code, out = run('post', '--room', str(room), '--as', 'ALFA', '--resend')
last = R.messages()[-1]
ok('B12 --resend alone finds the held idle and posts it as an idle', code == 0 and last.get('kind') == chat.IDLE and 'aspetto la misura' in last['text'], (out, last))

# B9
chat.relay_handover(R, 'LEAD', 5, [])
ok('B9 an empty hand-over leaves nothing to give again', not (room / 'relay_sent_LEAD.json').exists())

# B5: a task holder that posted lately is working; one silent for half an hour is said
code, out = run('task', 'add', 'prova di ogni commit', '--files', 'a.py', '--room', str(room), '--as', 'LEAD')
code, out = run('task', 'take', 'T1', '--room', str(room), '--as', 'ALFA')
ok('B5 setup: ALFA holds T1', code == 0, out)
(room / 'gone.json').write_text('{}', encoding='utf-8')
(room / 'empty_ALFA.txt').write_text('9', encoding='utf-8')
run('post', '--room', str(room), '--as', 'ALFA', '--status', 'T1: provo il commit 3, 40%')
said = [k for k, _ in chat.failures(R) if k.startswith('taskidle:ALFA')]
ok('B5 a holder that posted a minute ago is not "doing nothing for 63 minutes"', not said, said)
for m in R.messages():
    if m['from'] == 'ALFA':
        age(room, m['n'], 30)
said = [t for k, t in chat.failures(R) if k.startswith('taskidle:ALFA')]
ok('B5 silent for 30 minutes: said, with its 30 minutes', said and '30' in said[0], said)

# B7 on the board: 100% on a task closed with its proof
code, out = run('task', 'done', 'T1', '--proof', 'pytest -q: 12 passed, exit 0', '--room', str(room), '--as', 'ALFA')
code, out = run('post', '--room', str(room), '--as', 'ALFA', '--status', '{"task": "T1", "pct": 100, "step": "fatto"}')
claims = [k for k, _ in chat.failures(R) if k.startswith('claim:ALFA')]
ok('B7 100% on a task the board closed with its proof is no claim', not claims, (claims, out))

# B4, B8
ok('B4 heavy is not in the job that kills what it leaves running', 'heavy' not in chat.LONG_COMMANDS)
code, out = run('heavy', '--cpu', '--room', str(room), '--as', 'ALFA', '--', sys.executable, '-c', 'print(41+1)')
import machine  # noqa: E402
last_job = machine.outcomes()[-1] if machine.outcomes() else {}
ok('B8 heavy --cpu runs in the CPU lane', code == 0 and '42' in out and last_job.get('lane') == 'cpu', (out, last_job))
code, out = run('heavy', 'list', '--room', str(room))
ok('B8 heavy list names the lanes', code == 0 and '[machine]' in out, out)

# B2: the lead's hooks
sid = 'sess-lead-1'
(room / 'sessions.json').write_text(json.dumps({sid: 'LEAD'}), encoding='utf-8')
(BASE / 'claude' / 'chatroom' / 'rooms.json').write_text(json.dumps({str(room): {}}), encoding='utf-8')
dead = subprocess.run([sys.executable, '-c', 'import os; print(os.getpid())'], capture_output=True, text=True).stdout.strip()
(room / 'relay_alerts_LEAD.owner').write_text(f'{dead} {time.time()}', encoding='utf-8')
got = ctxhook.answer({'hook_event_name': 'PostToolUse', 'session_id': sid, 'tool_name': 'Bash'})
ctx = ((got or {}).get('hookSpecificOutput') or {}).get('additionalContext', '')
ok('B2 a tool call of the lead hears that its relay is off, with the command', 'relay' in ctx and '--until-line' in ctx, got)
ok('B2 said once in 10 minutes', ctxhook.answer({'hook_event_name': 'PostToolUse', 'session_id': sid, 'tool_name': 'Bash'}) is None)
ok('B2 an agent\'s tool call is not told', ctxhook.answer({'hook_event_name': 'PostToolUse', 'session_id': sid, 'agent_id': 'a1'}) is None)
ctxhook.STOP_WAIT = 0
got = ctxhook.answer({'hook_event_name': 'Stop', 'session_id': sid})
ok('B2 the end of the lead\'s turn is held while its relay is off', (got or {}).get('decision') == 'block' and 'pause' in got.get('reason', ''), got)
ok('B2 held once: stop_hook_active lets it go', ctxhook.answer({'hook_event_name': 'Stop', 'session_id': sid, 'stop_hook_active': True}) is None)
ok('B2 another session is left alone', ctxhook.answer({'hook_event_name': 'Stop', 'session_id': 'other'}) is None)
(room / 'paused.json').write_text('{"ts": 1, "by": "LEAD", "why": "notte"}', encoding='utf-8')
ok('B2 a paused room is left alone', ctxhook.answer({'hook_event_name': 'Stop', 'session_id': sid}) is None)
(room / 'paused.json').unlink()
alive = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
(room / 'relay_alerts_LEAD.owner').write_text(f'{alive.pid} {time.time()}', encoding='utf-8')
ok('B2 a relay that runs holds nothing', ctxhook.answer({'hook_event_name': 'Stop', 'session_id': sid}) is None)
alive.kill()

# B1: the watchdog
(room / 'relay_alerts_LEAD.owner').write_text(f'{dead} {time.time()}', encoding='utf-8')
old = time.time() - 20 * 60
os.utime(room / 'chat.jsonl', (old, old))
told = []
watchdog.check_all(quiet=15, notify=lambda t, b: told.append(b))
ok('B1 a room still for 20 minutes with its relay off is said', len(told) == 1 and 'relay off' in told[0] and (room / 'WATCHDOG.log').is_file(), told)
watchdog.check_all(quiet=15, notify=lambda t, b: told.append(b))
ok('B1 once per stop', len(told) == 1, told)
(room / 'paused.json').write_text('{"ts": 1}', encoding='utf-8')
ok('B1 a paused room is no stop', watchdog.stopped(room, 15) is None)
(room / 'paused.json').unlink()
ok('B1 the task runs pythonw on the launcher', 'watchdog_launch.py' in watchdog.task_command() and 'pythonw' in watchdog.task_command().lower() or os.name != 'nt',
   watchdog.task_command())
watchdog.write_launcher(15)
src = watchdog.launcher_path().read_text(encoding='utf-8')
compile(src, 'launcher', 'exec')
ok('B1 the launcher finds the installed version and checks', 'installed_plugins.json' in src and 'check_all(quiet=15' in src)
log = BASE / 'detach.log'
pid = watchdog.detach(f'"{sys.executable}" -c "print(6*7)"', log, BASE)
for _ in range(40):
    if log.is_file() and '42' in log.read_text(encoding='utf-8', errors='replace'):
        break
    time.sleep(0.25)
ok('B1 detach starts a process apart, its output in the log', pid > 0 and log.is_file() and '42' in log.read_text(encoding='utf-8', errors='replace'), (pid, log.read_text(errors='replace') if log.is_file() else '-'))

print(f'\n{fails} failed' if fails else '\nall passed')
sys.exit(1 if fails else 0)
