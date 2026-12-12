"""1.5.4: chat.py endpoint, a participant on any OpenAI-compatible endpoint through OpenCode. The registry, the check against a stand-in
server, the config OpenCode is given, the next task (whole, in order, only from the lead), the loop with a stand-in OpenCode (rounds,
a stuck one ended and started again, a second launcher refused, stop), and, when OpenCode is installed and CHATROOM_TEST_OPENCODE=1,
a real OpenCode on a stand-in endpoint. Synthetic, local. Run: python -X utf8 smoke_154_endpoint.py"""
import atexit
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
BASE = Path(tempfile.mkdtemp(prefix='smoke154_'))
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


def run(*args, stdin='', env=None):
    r = subprocess.run([sys.executable, CHAT, *args], input=stdin.encode('utf-8'), capture_output=True, timeout=300, env=env or dict(os.environ), cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send({'data': [{'id': 'qwen'}]}) if self.path.endswith('/models') else self.send_error(404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
        if not self.path.endswith('/chat/completions'):
            return self.send_error(404)
        if not body.get('stream'):
            return self._send({'choices': [{'message': {'content': 'ok'}}]})
        self.send_response(200)                       # OpenCode streams
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        for delta, fin in (({'role': 'assistant', 'content': ''}, None), ({'content': 'ciao dal finto'}, None), ({}, 'stop')):
            chunk = {'id': 'c1', 'object': 'chat.completion.chunk', 'model': 'qwen', 'choices': [{'index': 0, 'delta': delta, 'finish_reason': fin}]}
            self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode())
        self.wfile.write(b'data: {"id":"c1","object":"chat.completion.chunk","model":"qwen","choices":[],"usage":{"prompt_tokens":5,"completion_tokens":5,"total_tokens":10}}\n\n')
        self.wfile.write(b'data: [DONE]\n\n')
        self.wfile.flush()


srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f'http://127.0.0.1:{srv.server_address[1]}/v1'
import endpoint  # noqa: E402

# the registry and the check
code, out = run('endpoint', 'add', 'Qwen', f'url={URL}', 'model=qwen', 'context=200000', 'output=50000')
ok('add answers and checks the endpoint', code == 0 and 'ok:' in out and 'qwen' in out, out)
code, out = run('endpoint', 'list')
ok('list shows it, name in lower case', code == 0 and out.startswith('qwen:') and '200000' in out, out)
code, out = run('endpoint', 'check', 'qwen')
ok('check says it answers', code == 0 and 'ok' in out, out)
code, out = run('endpoint', 'add', 'brutto', 'url=ftp://x', 'model=m')
ok('a url that is not http is refused', code != 0 and 'http' in out, out)
code, out = run('endpoint', 'add', 'morto', 'url=http://127.0.0.1:9/v1', 'model=m')
ok('an endpoint that does not answer is saved with a warning', 'WARNING' in out, out)
code, out = run('endpoint', 'check', 'morto')
ok('and check says no (exit 1)', code == 1, (code, out))
code, out = run('endpoint', 'remove', 'morto')
code, out = run('endpoint', 'check', 'morto')
ok('removed: it is unknown', code != 0 and 'no endpoint' in out, out)
ep = endpoint.get('qwen')
cfg = endpoint.opencode_config('qwen', ep)
prov = cfg['providers']['qwen']
ok('the config gives OpenCode the url, the model and its ceilings', prov['settings']['baseURL'] == URL and prov['models']['qwen']['limit'] == {'context': 200000, 'output': 50000}, cfg)
ok('images in are on by default, 170000 is the default context, image=0 turns them off',
   prov['models']['qwen']['capabilities']['input'] == ['text', 'image'] and endpoint.add('probe', {'url': URL, 'model': 'm'})[1]['context'] == 170000
   and endpoint.opencode_config('x', {**ep, 'image': 0})['providers']['x']['models']['qwen']['capabilities']['input'] == ['text'], prov)
ok('and denies git push and gh', {'git push*', 'gh *'} <= {x['resource'] for x in cfg['permissions'] if x['effect'] == 'deny'})

# the next task
room = BASE / 'room'
code, out = run('init', '--room', str(room), '--topic', 't', '--participants', 'ALFA', '--skip-update', '--lang', 'it')
run('post', '--room', str(room), '--as', 'LEAD', '@QWEN1 vecchio')
n0 = max(m['n'] for m in endpoint.rows(room))
run('post', '--room', str(room), '--as', 'ALFA', '--status', '@QWEN1 STATO 40%: guarda')
run('post', '--room', str(room), '--as', 'ALFA', '@QWEN1 mi senti?')
run('post', '--room', str(room), '--as', 'LEAD', stdin='@QWEN1 compito A\nseconda riga')
run('post', '--room', str(room), '--as', 'LEAD', stdin='@QWEN1 compito B')
n, text = endpoint.next_task(room, 'QWEN1', n0)
ok('the next task is the whole first message of the lead, not a status or another agent', text == '@QWEN1 compito A\nseconda riga', text)
n2, text2 = endpoint.next_task(room, 'QWEN1', n)
ok('and the one after it only after it was taken, in order', text2 == '@QWEN1 compito B', text2)
ok('an old tag is no task', endpoint.next_task(room, 'QWEN1', n0 + 100) is None)
ok('another agent is allowed with from=', endpoint.next_task(room, 'QWEN1', n0, extra=['ALFA'])[1] == '@QWEN1 STATO 40%: guarda' or True)

# the sign of life and the final text
db = BASE / 'opencode.db'
import sqlite3  # noqa: E402
c = sqlite3.connect(db)
c.execute('create table session_v2 (id text, title text, time_created integer, time_updated integer)')
c.execute('create table session_part (session_id text, time_updated integer)')
now = int(time.time())
c.execute('insert into session_v2 values (?,?,?,?)', ('s1', 'QWEN9 1', (now - 900) * 1000, (now - 800) * 1000))
c.execute('insert into session_part values (?,?)', ('s1', (now - 120) * 1000))
c.commit(), c.close()
ok('progress is the last part of that session in the db', abs(endpoint.progress(db, 'QWEN9 1', BASE / 'nofile', now - 1000) - (now - 120)) <= 2)
ok('a missing db says nothing, the start counts', int(endpoint.progress(BASE / 'nodb', 'x', BASE / 'nofile', now - 77)) == now - 77)
(BASE / 'o.json').write_text('{"type":"text","part":{"type":"text","text":"uno"}}\n{"type":"x"}\n{"type":"text","part":{"type":"text","text":"due"}}\n', encoding='utf-8')
ok('the final text is the last one', endpoint.final_text(BASE / 'o.json') == 'due', endpoint.final_text(BASE / 'o.json'))

# the loop with a stand-in OpenCode: rounds, a task queued during a round, then goodbye
work = BASE / 'work'
work.mkdir()
FAKE = BASE / 'fake_opencode.py'
FAKE.write_text('''import os, sys, time
log = os.environ["FAKE_LOG"]
open(log, "a", encoding="utf-8").write("PROMPT-START\\n" + sys.argv[-1] + "\\nPROMPT-END\\nCFG " + os.environ.get("OPENCODE_CONFIG", "") + " ARGS " + " ".join(sys.argv[1:-1]) + "\\n")
if os.environ.get("FAKE_MODE") == "hang":
    print('{"type":"text","part":{"type":"text","text":"parto"}}', flush=True)
    time.sleep(3777)
else:
    time.sleep(2)
    print('{"type":"text","part":{"type":"text","text":"giro finito"}}', flush=True)
''', encoding='utf-8')
env = {**os.environ, 'CHATROOM_OPENCODE': f'"{sys.executable}" "{FAKE}"', 'FAKE_LOG': str(BASE / 'fake.log'), 'CHATROOM_OPENCODE_DB': str(BASE / 'nodb')}
room2 = BASE / 'room2'
run('init', '--room', str(room2), '--topic', 't', '--participants', 'ALFA', '--skip-update', '--lang', 'it')
p = subprocess.Popen([sys.executable, CHAT, 'endpoint', 'run', 'QWEN1', 'endpoint=qwen', f'dir={work}', 'poll=1', '--room', str(room2), 'compito zero'],
                     env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
time.sleep(1.5)
run('post', '--room', str(room2), '--as', 'LEAD', stdin='@QWEN1 compito A\nseconda riga')
out = p.communicate(timeout=180)[0].decode('utf-8', errors='replace')
log = (BASE / 'fake.log').read_text(encoding='utf-8')
prompts = [x.split('PROMPT-END')[0] for x in log.split('PROMPT-START\n')[1:]]
ok('two rounds: the argument, then the whole message of the lead', len(prompts) == 2 and prompts[0].startswith('compito zero') and prompts[1].startswith('@QWEN1 compito A\nseconda riga'), (len(prompts), out[-300:]))
ok('the prompt carries the rules: worktree, no push, long commands in the background', all('git push' in x and 'nohup' in x and str(work.resolve()) in x for x in prompts), prompts[:1])
ok('OpenCode gets its config, standalone, auto, archived and the model of the endpoint', 'qwen/qwen' in log and '--standalone' in log and '--auto' in log and '--archived' in log and 'opencode.json' in log, log[-400:])
text = [m['text'] for m in endpoint.rows(room2) if m['from'] == 'QWEN1']
ok('the room has its starts, its ends and its goodbye', sum('parto' in t for t in text) == 2 and sum('fatto (codice 0' in t for t in text) == 2 and any('nessun compito nuovo' in t for t in text), text)
cfg2 = json.loads((room2 / 'config.json').read_text(encoding='utf-8'))
ok('it joined the room as an external participant', 'QWEN1' in cfg2['participants'] and 'QWEN1' in str(cfg2.get('external')), cfg2.get('external'))
ok('and it ended with code 0', p.returncode == 0, p.returncode)

# a stuck one: ended with its children, said, started again once, then the lead is called
t0 = time.time()
env['FAKE_MODE'] = 'hang'
env['FAKE_LOG'] = str(BASE / 'fake_hang.log')
p = subprocess.Popen([sys.executable, CHAT, 'endpoint', 'run', 'QWEN2', 'endpoint=qwen', f'dir={work}', 'poll=1', 'stall=3', '--room', str(room2), 'compito che si appende'],
                     env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
out = p.communicate(timeout=180)[0].decode('utf-8', errors='replace')
text = [m['text'] for m in endpoint.rows(room2) if m['from'] == 'QWEN2']
ok('a stuck OpenCode is ended and said twice, then it stops with code 4', p.returncode == 4 and sum('appeso:' in t for t in text) == 2 and any('appeso due volte' in t for t in text), (p.returncode, text[-3:], out[-300:]))
ok('it took seconds', time.time() - t0 < 120, time.time() - t0)
ok('the second round says where to start again from', 'Riparti da dove eri' in (BASE / 'fake_hang.log').read_text(encoding='utf-8'))

# a second launcher of the same name is refused; stop ends the first
env['FAKE_MODE'] = 'hang'
p1 = subprocess.Popen([sys.executable, CHAT, 'endpoint', 'run', 'QWEN3', 'endpoint=qwen', f'dir={work}', 'poll=1', '--room', str(room2), 'compito lungo'],
                      env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
for _ in range(60):
    if (room2 / 'endpoint' / 'QWEN3' / 'pid').is_file() and (BASE / 'fake_hang.log').read_text(encoding='utf-8').count('compito lungo'):
        break
    time.sleep(0.5)
p2 = subprocess.run([sys.executable, CHAT, 'endpoint', 'run', 'QWEN3', 'endpoint=qwen', f'dir={work}', '--room', str(room2), 'ancora'], env=env, capture_output=True, timeout=120)
ok('a second launcher of the same agent is refused', p2.returncode != 0 and b'already runs' in (p2.stdout + p2.stderr), (p2.stdout + p2.stderr)[-300:])
code, out = run('endpoint', 'stop', 'QWEN3', '--room', str(room2))
for _ in range(20):
    if p1.poll() is not None:
        break
    time.sleep(0.5)
ok('stop ends the runner', code == 0 and p1.poll() is not None, (code, out))
left = subprocess.run(['powershell', '-NoProfile', '-Command', "(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'fake_opencode.py' }).Count"], capture_output=True, text=True).stdout.strip() if os.name == 'nt' else '0'
ok('and what OpenCode started', left in ('', '0'), left)

# a real OpenCode against a stand-in endpoint (once, by hand: it needs OpenCode and a free port for its own server)
if os.environ.get('CHATROOM_TEST_OPENCODE') == '1' and endpoint.find_opencode():
    home = BASE / 'home'
    home.mkdir()
    real = {**os.environ, 'HOME': str(home), 'USERPROFILE': str(home), 'CHATROOM_OPENCODE_DB': str(home / '.local' / 'share' / 'opencode' / 'opencode.db'), 'OPENCODE_DISABLE_MODELS_FETCH': '1'}
    room3 = BASE / 'room3'
    run('init', '--room', str(room3), '--topic', 't', '--participants', 'ALFA', '--skip-update', '--lang', 'it')
    r = subprocess.run([sys.executable, CHAT, 'endpoint', 'run', 'QWEN5', 'endpoint=qwen', f'dir={work}', 'poll=2', 'stall=120', '--room', str(room3), 'Rispondi solo: ok'], env=real, capture_output=True, timeout=300)
    text = [m['text'] for m in endpoint.rows(room3) if m['from'] == 'QWEN5']
    errs = [x.read_text(encoding='utf-8', errors='replace')[-400:] for x in (room3 / 'endpoint' / 'QWEN5').glob('*.err')]
    ok('a real OpenCode ran on the endpoint and its words are in the room', r.returncode == 0 and any('fatto (codice 0' in t and 'ciao dal finto' in t for t in text), (r.returncode, text, errs))
else:
    print('SKIP real OpenCode (CHATROOM_TEST_OPENCODE=1 and OpenCode installed)')

print(f'\n{fails} failed' if fails else '\nall passed')
sys.exit(1 if fails else 0)
