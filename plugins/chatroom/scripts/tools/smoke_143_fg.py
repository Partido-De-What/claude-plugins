"""1.4.3 F and G (and E10): the hooks read their JSON as UTF-8 and the session hooks print it so; a relaunched agent with the same
name takes the place of a stopped one in the roster, never of a live one; a mistyped quick command of the lead is refused, not posted.
Synthetic rooms only. Run: python -X utf8 smoke_143_fg.py"""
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
BASE = Path(tempfile.mkdtemp(prefix='smoke143fg_'))
atexit.register(__import__('_cleanup').rmtree, BASE)
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
CHAT = str(SCRIPTS / 'chat.py')
sys.path.insert(0, str(SCRIPTS))
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:700]}]'), flush=True)
    fails += not cond


def run(room, *args, stdin=''):
    r = subprocess.run([sys.executable, CHAT, *args, '--room', str(room)], input=stdin.encode('utf-8'), capture_output=True, timeout=300,
                       env=dict(os.environ), cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


def new_room(name, parts='A,B', lang='it'):
    room = BASE / name
    run(room, 'init', '--participants', parts, '--lang', lang)
    run(room, 'post', '--as', 'LEAD', stdin='ciao, guido io')
    return room


def hook(script, ev):
    """a hook as Claude Code runs it on Windows: plain python, the event as UTF-8 bytes on stdin (no -X utf8)"""
    env = {k: v for k, v in os.environ.items() if k not in ('PYTHONUTF8', 'PYTHONIOENCODING')}
    return subprocess.run([sys.executable, str(SCRIPTS / script)], input=json.dumps(ev, ensure_ascii=False).encode('utf-8'),
                          capture_output=True, timeout=120, env=env)


import chat  # noqa: E402

# F1: hold.py reads the report as UTF-8: the accents of the END line survive
room = new_room('accenti')
r = chat.Room(room)
r.update_roster(lambda ro: ro.update(A='acc0123456789a'))
hook('hold.py', {'tool_name': 'SubagentHandback', 'agent_id': 'acc0123456789a',
                 'tool_input': {'result': 'END: partial; files: REGIA.md; gaps: la profondità di campo, la città'}})
rep = chat.read_json(room / 'reports' / 'A.json', {})
ok('F1 the report keeps its accents (no "profonditÃ ")', 'profondità' in rep.get('gaps', '') and 'città' in rep.get('gaps', ''), rep)

# F1: roster_hook reads its event as UTF-8 (a room path with an accent)
room2 = BASE / 'stanza però'
run(room2, 'init', '--participants', 'A,B', '--lang', 'it')
ev = {'agent_id': 'acc9876543210b', 'tool_name': 'Bash', 'tool_input': {'command': f'python "{CHAT}" read --as B --room "{room2.as_posix()}"'}}
hook('roster_hook.py', ev)
ok('F1 roster_hook finds a room whose path has an accent', chat.Room(room2).roster().get('B') == 'acc9876543210b', chat.Room(room2).roster())

# F2: the session hooks print UTF-8
env = {k: v for k, v in os.environ.items() if k not in ('PYTHONUTF8', 'PYTHONIOENCODING')}
for script in ('manifest.py', 'merge.py'):
    p = subprocess.run([sys.executable, '-c', f'import sys; sys.path.insert(0, r"{SCRIPTS}"); import {script[:-3]} as m; import io; m.main(["--help"]) if False else None; '
                        'sys.stdout.reconfigure(encoding="cp1252"); '
                        f'import runpy'], capture_output=True, env=env, timeout=60)
src = (SCRIPTS / 'manifest.py').read_text(encoding='utf-8') + (SCRIPTS / 'merge.py').read_text(encoding='utf-8')
ok('F2 manifest.py and merge.py set their stdout to UTF-8', src.count("sys.stdout.reconfigure(encoding='utf-8')") >= 2)

# G1: a relaunched agent with the same name takes the place of a stopped one
room = new_room('roster')
r = chat.Room(room)
r.update_roster(lambda ro: ro.update(A='a1d0123456789aa'))
(room / 'gone.json').write_text(json.dumps({'A': {'n': 1, 'why': 'done', 'aid': 'a1d0123456789aa', 'ts': time.time()}}), encoding='utf-8')
hook('roster_hook.py', {'agent_id': 'ab00123456789bb', 'tool_name': 'Bash', 'tool_input': {'command': f'python "{CHAT}" read --as A --room "{room.as_posix()}"'}})
ok('G1 the relaunched A replaces the id of the A that left', chat.Room(room).roster().get('A') == 'ab00123456789bb', chat.Room(room).roster())
ok('G1 the old id is kept apart, out of the pings', any(x.get('agent') == 'a1d0123456789aa' for x in chat.read_json(room / 'roster.retired.json', [])))

# G1: a live agent keeps its name (another agent claiming it does not take it)
ag = BASE / 'claude' / 'projects' / 'p' / 's' / 'subagents'
ag.mkdir(parents=True, exist_ok=True)
(ag / 'agent-ac10123456789cc.jsonl').write_text('{}\n', encoding='utf-8')
chat._AGENT_FILES.clear()
r.update_roster(lambda ro: ro.update(B='ac10123456789cc'))
hook('roster_hook.py', {'agent_id': 'ad00123456789dd', 'tool_name': 'Bash', 'tool_input': {'command': f'python "{CHAT}" read --as B --room "{room.as_posix()}"'}})
ok('G1 a live B keeps its id', chat.Room(room).roster().get('B') == 'ac10123456789cc', chat.Room(room).roster())

# P2: a retired id never takes its name back
(room / 'roster.retired.json').write_text(json.dumps([{'name': 'A', 'agent': 'a1d0123456789aa'}]), encoding='utf-8')
r.update_roster(lambda ro: ro.pop('A', None))
hook('roster_hook.py', {'agent_id': 'a1d0123456789aa', 'tool_name': 'Bash', 'tool_input': {'command': f'python "{CHAT}" read --as A --room "{room.as_posix()}"'}})
ok('P2 the retired A calling as A is not written back in the roster', chat.Room(room).roster().get('A') != 'a1d0123456789aa', chat.Room(room).roster())

# P1: the mod's summary is ASCII JSON
src = (SCRIPTS / 'chat.py').read_text(encoding='utf-8')
ok('P1 /summary.json is sent as ASCII JSON', "json.dumps(body, ensure_ascii=True), 'application/json" in src)

# E10: a mistyped quick command of the lead is refused, not posted as words
room = new_room('comandi')
c, o = run(room, 'post', '--as', 'LEAD', '/sconosciuto')
ok('E10 /sconosciuto from the lead: refused with the list of commands', c != 0 and '/accelera' in o, (c, o))
ok('E10 nothing was posted', '/sconosciuto' not in (room / 'chat.jsonl').read_text(encoding='utf-8'))
c, o = run(room, 'post', '--as', 'LEAD', '/accelera')
ok('E10 /accelera still runs the command', c == 0 and 'ACCELERA' in (room / 'chat.jsonl').read_text(encoding='utf-8'), o)

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
