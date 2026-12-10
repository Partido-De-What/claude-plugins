"""1.4.3 E: posts, tasks, commands. A refused idle or status keeps its text, the valve logs no negative seconds, heavy does not
queue a bare word, tasks for later and reassigned by the lead, the decide alias, help per command and without a room.
Synthetic rooms only. Run: python -X utf8 smoke_143_e.py"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
BASE = Path(tempfile.mkdtemp(prefix='smoke143e_'))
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
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:700]}]'), flush=True)
    fails += not cond


def run(room, *args, stdin=''):
    cmd = [sys.executable, CHAT, *args] + (['--room', str(room)] if room else [])
    r = subprocess.run(cmd, input=stdin.encode('utf-8'), capture_output=True, timeout=300, env=dict(os.environ), cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


def new_room(name, parts='A,B', lang='en'):
    room = BASE / name
    run(room, 'init', '--participants', parts, '--lang', lang)
    run(room, 'post', '--as', 'LEAD', stdin='hello, I lead')
    return room


board = lambda room: json.loads((room / 'board.json').read_text(encoding='utf-8'))

# E2, E3: a refused status or idle keeps its text for post --resend
room = new_room('drafts')
c, o = run(room, 'post', '--as', 'A', '--status', stdin='working on the parser')
ok('E3 a status without a percentage is refused', c != 0)
ok('E3 and its text is kept apart from crossed drafts', (room / 'drafts' / 'A.status.txt').read_text(encoding='utf-8') == 'working on the parser' and not (room / 'drafts' / 'A.txt').exists())
run(room, 'post', '--as', 'B', stdin='@A one question for you: which parser?')
c, o = run(room, 'post', '--as', 'A', '--idle', stdin='40%: waiting for @B')
ok('E2 an idle with a message for it unread is refused', c != 0, o)
ok('E2 and its text is kept in drafts', 'waiting for @B' in (room / 'drafts' / 'A.status.txt').read_text(encoding='utf-8') and '--resend --idle' in o, o)
run(room, 'read', '--as', 'A')
c, o = run(room, 'post', '--as', 'A', '--idle', '--resend')
ok('E2 post --resend --idle posts the kept idle, and its draft goes', c == 0 and 'waiting for @B' in (room / 'chat.jsonl').read_text(encoding='utf-8')
   and not (room / 'drafts' / 'A.status.txt').exists(), o)

# A-1: a CLOSED crossed by any message is still held
room = new_room('closedcross')
run(room, 'post', '--as', 'A', stdin='PLAN v1: one thing')
run(room, 'read', '--as', 'LEAD')
run(room, 'post', '--as', 'B', stdin='@LEAD do not close yet, I found a gap in step 2')
c, o = run(room, 'post', '--as', 'LEAD', stdin='CLOSED v1: done')
ok('A-1 a CLOSED crossed by a report is held', c != 0, (c, o))
room = BASE / 'drafts'

# E4: the valve's event says no negative seconds without a deadline
import chat  # noqa: E402
r = chat.Room(room)
(room / 'valve').mkdir(exist_ok=True)
every = chat.checkpoint_every(r)
if every >= 10:
    chat.valve_line(r, 'A', mine=int(every * 0.85))
    ev = (room / 'events.jsonl').read_text(encoding='utf-8')
    ok('E4 a valve event without a deadline has no "left -..." seconds', '"valve"' in ev and ' left -' not in ev, ev[-300:])
else:
    ok('E4 (no checkpoint in this room: skipped)', True)

# E5: heavy does not queue a bare word
c, o = run(room, 'heavy', 'status', '--as', 'LEAD')
ok('E5 heavy with a bare word: the usage, nothing run, exit not 0', c != 0 and 'nothing was queued' in o, (c, o))

# E6: a task for later is not offered, not taken by an agent, until the lead opens it
room = new_room('later')
run(room, 'task', 'add', 'run the long training after all the steps', '--later', '--as', 'LEAD')
t = board(room)['tasks'][-1]
ok('E6 task add --later marks it', t.get('later') is True, t)
r = chat.Room(room)
ok('E6 a later task is not free (the relay never assigns it)', t['id'] not in chat.free_tasks(r, 'A'))
c, o = run(room, 'task', 'take', t['id'], '--as', 'A')
ok('E6 an agent cannot take it', c != 0 and 'later' in o.lower(), (c, o))
c, o = run(room, 'task', 'open', t['id'], '--as', 'LEAD')
ok('E6 the lead opens it: free again', c == 0 and t['id'] in chat.free_tasks(chat.Room(room), 'A'), o)
c, o = run(room, 'task', 'later', t['id'], '--as', 'A')
ok('E6 only the lead sets for later', c != 0, o)

# E7: the lead reassigns a taken task
run(room, 'task', 'take', t['id'], '--as', 'A')
c, o = run(room, 'task', 'reassign', t['id'], 'B', '--as', 'LEAD')
t2 = next(x for x in board(room)['tasks'] if x['id'] == t['id'])
ok('E7 task reassign: B holds it now, with a note', c == 0 and t2['owner'] == 'B' and t2['state'] == 'taken' and any('A -> B' in n for n in t2['notes']), (o, t2))
c, o = run(room, 'task', 'reassign', t['id'], 'A', '--as', 'B')
ok('E7 only the lead reassigns', c != 0, o)

# E8: decide alias, help for task and board
c, o = run(room, 'decide', 'we keep the old parser', '--as', 'LEAD')
ok('E8 chat.py decide = task decide', c == 0 and board(room)['decisions'] and 'old parser' in board(room)['decisions'][-1].get('text', json.dumps(board(room)['decisions'][-1])), o)
c, o = run(None, 'board', '--help')
ok('E8 board --help says what board shows', 'board' in o and 'tasks' in o, o)
c, o = run(None, 'task', '--help')
ok('E8 task --help lists its acts', 'reassign' in o and 'later' in o and 'decide' in o, o[:500])

# E9: help without a room
c, o = run(None, 'help')
ok('E9 chat.py help with no room: the topics', c == 0 and 'lock' in o and 'features' in o, o)

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
