"""1.4.3 D: agents that leave an open room. Who voted stays while its PLAN is open, a resident stays, long work (heavy, external,
research role) has no cap of empty turns, gone.json always says why, the report is asked again only after new work, the waits
sit under the watchdog with margin, a tag to a gone agent is said for every kind of post, END: delivered.
Synthetic rooms only. Run: python -X utf8 smoke_143_d.py"""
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
BASE = Path(tempfile.mkdtemp(prefix='smoke143d_'))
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


def new_room(name, parts='A,B', lang='en'):
    room = BASE / name
    run(room, 'init', '--participants', parts, '--lang', lang)
    run(room, 'post', '--as', 'LEAD', stdin='hello, I lead')
    return room


import chat  # noqa: E402
import hold  # noqa: E402
import limits  # noqa: E402

AID = {}


def roster(room):
    """agent ids of their own in each room: the hook finds a room by the id, the first room with it wins"""
    import hashlib
    h = hashlib.sha1(room.name.encode()).hexdigest()[:10]
    AID.clear()
    AID.update(A=f'a{h}1', B=f'b{h}2')
    r = chat.Room(room)
    r.update_roster(lambda ro: ro.update(AID))
    return r


# D1a: who voted stays while its PLAN is open; after the CLOSED it may go
room = new_room('plan')
r = roster(room)
run(room, 'post', '--as', 'A', stdin='PLAN v1: we measure the parser first, then the cache')
run(room, 'post', '--as', 'B', stdin='VOTE v1: yes, checked parser.py:10')
ok('D1 a PLAN open: B (voted, nothing in hand) waits for it', hold.waits(r, 'B') == 'plan', hold.waits(r, 'B'))
got = hold.handback({'agent_id': AID['B'], 'tool_input': {'result': 'END: completed; files: -; gaps: -'}})
ok('D1 its report is put off while the PLAN is open', bool(got) and got['hookSpecificOutput']['permissionDecision'] == 'deny', got)
run(room, 'post', '--as', 'LEAD', stdin='CLOSED v1: done')
ok('D1 after the CLOSED nothing keeps B', hold.waits(r, 'B') == '', hold.waits(r, 'B'))
room = new_room('deliv')
r = roster(room)
run(room, 'brief', 'mode=deliveries', '--as', 'LEAD')
run(room, 'post', '--as', 'A', stdin='PLAN v1: just a sketch')
ok('D1 a room of deliveries: a PLAN does not keep anyone', hold.waits(r, 'B') == '', hold.waits(r, 'B'))

# D1a: a resident stays with nothing in hand
room = new_room('resident')
r = roster(room)
run(room, 'config', 'resident=B', '--as', 'LEAD')
ok('D1 config resident=B: B stays', hold.waits(r, 'B') == 'resident' and hold.waits(r, 'A') == '', (hold.waits(r, 'B'), hold.waits(r, 'A')))

# D1b: long work has no cap of empty turns; a plain idle still goes
room = new_room('external')
r = roster(room)
r.set_cursor('A', 1)
run(room, 'post', '--as', 'A', '--idle', '--external', stdin='40%: waiting for the training run on the Blackwell')
ok('D1 an external idle', hold.waits(r, 'A') == 'external', hold.waits(r, 'A'))
for _ in range(hold.EMPTY_MAX + 3):
    got = hold.decide({'agent_id': AID['A']}, wait=0.3, poll=0.1)
ok('D1 an external wait is never let go for empty turns', got and got['decision'] == 'block' and 'A' not in chat.read_json(room / 'gone.json', {}), got)
import machine  # noqa: E402
room = new_room('heavy')
r = roster(room)
with machine.machine_lock('B: train', room=str(room.resolve()), who='B'):
    ok('D1 a heavy job of its own: waits says heavy', hold.waits(r, 'B') == 'heavy', hold.waits(r, 'B'))
ok('D1 heavy, external, role, resident have no cap; task, lead, plan have the long one', {'heavy', 'external', 'role', 'resident', 'run'} <= set(hold.NO_CAP)
   and {'task', 'lead', 'plan'} <= set(hold.LONG_CAP))

# D3: gone.json always says why
room = new_room('why')
r = roster(room)
r.set_cursor('A', 1)
run(room, 'post', '--as', 'A', stdin='my part is in A.md')
hold.decide({'agent_id': AID['A']}, wait=0.3, poll=0.1)
ok('D3 nothing in hand: why "done"', chat.read_json(room / 'gone.json', {}).get('A', {}).get('why') == 'done', chat.read_json(room / 'gone.json', {}))
r.set_cursor('B', 1)
run(room, 'post', '--as', 'B', '--idle', stdin='30%: waiting for @A')
for _ in range(hold.EMPTY_MAX + 1):
    hold.decide({'agent_id': AID['B']}, wait=0.3, poll=0.1)
ok('D3 an idle at its limit of empty turns: why "cap:idle"', chat.read_json(room / 'gone.json', {}).get('B', {}).get('why') == 'cap:idle', chat.read_json(room / 'gone.json', {}))
room = new_room('stop')
r = roster(room)
hold.stopped({'tool_input': {'task_id': AID['A']}})
ok('D3 a TaskStop: why "taskstop"', chat.read_json(room / 'gone.json', {}).get('A', {}).get('why') == 'taskstop', chat.read_json(room / 'gone.json', {}))

# D1c: the report is asked again only after new work
room = new_room('report')
r = roster(room)
ag = BASE / 'claude' / 'projects' / 'p' / 's' / 'subagents'
ag.mkdir(parents=True, exist_ok=True)
(ag / f"agent-{AID['A']}.jsonl").write_text(json.dumps({'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'waiting'}]}}) + '\n')
chat._AGENT_FILES.clear()
run(room, 'post', '--as', 'A', stdin='part one done in A.md')
first = hold.report(r, 'A')
run(room, 'post', '--as', 'A', stdin='a small note')
again = hold.report(r, 'A')
ok('D1 asked once, not again for one more message', first and again is None, (first, again))
time.sleep(1.1)
b = {'facts': [], 'decisions': [], 'tasks': [{'id': 'T1', 'title': 'x', 'state': 'done', 'owner': 'A', 'ts': time.time(), 'proof': 'A.md', 'files': [], 'notes': []}]}
(room / 'board.json').write_text(json.dumps(b), encoding='utf-8')
run(room, 'post', '--as', 'A', stdin='part two done in B.md')
ok('D1 asked again after a task done since', bool(hold.report(r, 'A')))

# D2: waits under the watchdog with margin; hooks.json in step
hooks = json.loads((SCRIPTS.parent / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))
stop_to = hooks['hooks']['SubagentStop'][0]['hooks'][0]['timeout']
ok('D2 hold and idle wait at 420 s, hook timeout 480 s, all under the 600 s watchdog',
   limits.HOLD_WAIT == 420 and limits.IDLE_WAIT_LONG == 420 and limits.HOLD_TIMEOUT == 480 == stop_to and stop_to < limits.WATCHDOG, (limits.HOLD_WAIT, stop_to))

# D4: a status that tags a gone agent says so to its author
room = new_room('gonetag')
r = roster(room)
run(room, 'post', '--as', 'B', stdin='my part is done')
(room / 'gone.json').write_text(json.dumps({'B': {'n': r.messages()[-1]['n'], 'why': 'done'}}), encoding='utf-8')
c, o = run(room, 'post', '--as', 'A', '--status', stdin='60%: @B can you check my numbers')
ok('D4 a status with a tag to a gone agent: its author is told', 'GONE' in o or 'B' in o and 'SendMessage' in o, o)
c, o = run(room, 'post', '--as', 'A', '--no-ping', stdin='@B fyi the numbers are in A.md')
ok('D4 a --no-ping post too', 'SendMessage' in o, o)

# D5: END: delivered
room = new_room('end')
r = roster(room)
hold.keep_report(r, 'A', {'result': 'END: delivered; files: MOTORE.md; gaps: the gains are estimates'})
ok('D5 END: delivered is kept as its own state', chat.read_json(room / 'reports' / 'A.json', {}).get('end') == 'delivered', chat.read_json(room / 'reports' / 'A.json', {}))

# fact-check D, A-1: a free-text "waiting" keeps nobody
room = new_room('freetext')
r = roster(room)
run(room, 'post', '--as', 'A', stdin='I was waiting for the CI and it is green: my part is done')
ok('A-1 a line that only says it waited: nothing keeps it', hold.waits(r, 'A') == '', hold.waits(r, 'A'))

# A-4: a voted agent with a task, while a PLAN is open: its report is put off all the same
room = new_room('votedtask')
r = roster(room)
run(room, 'post', '--as', 'A', stdin='PLAN v1: first the parser')
run(room, 'post', '--as', 'B', stdin='VOTE v1: yes, checked parser.py:3')
b = {'facts': [], 'decisions': [], 'tasks': [{'id': 'T1', 'title': 'x', 'state': 'taken', 'owner': 'B', 'ts': 1, 'files': [], 'notes': []}]}
(room / 'board.json').write_text(json.dumps(b), encoding='utf-8')
got = hold.handback({'agent_id': AID['B'], 'tool_input': {'result': 'END: completed; files: -; gaps: -'}})
ok('A-4 voted, holds a task, PLAN open: the report is put off', bool(got) and got['hookSpecificOutput']['permissionDecision'] == 'deny', got)

# A-3: leaving after the closing with a plan reason is a normal end, no hold/left event
room = new_room('closingplan')
r = roster(room)
r.set_cursor('A', 1)
run(room, 'post', '--as', 'B', stdin='PLAN v1: one thing')
run(room, 'post', '--as', 'LEAD', stdin='CLOSING: send your final word')
run(room, 'post', '--as', 'A', stdin='my final word: agreed')
hold.decide({'agent_id': AID['A']}, wait=0.3, poll=0.1)
ev = (room / 'events.jsonl').read_text(encoding='utf-8') if (room / 'events.jsonl').exists() else ''
ok('A-3 no hold/left event for an agent that answered the closing', '"left"' not in ev or '"hold"' not in ev, ev[-300:])

# A-5: long waits are held for hours, then go; config long_wait_hours=0 holds for ever
room = new_room('longwait')
r = roster(room)
ok('A-5 three hours of turns by default', hold.long_wait_turns(r) == 3 * 3600 // limits.HOLD_WAIT, hold.long_wait_turns(r))
run(room, 'config', 'long_wait_hours=0', '--as', 'LEAD')
ok('A-5 long_wait_hours=0: no limit', hold.long_wait_turns(chat.Room(room)) is None)

# B-9: the gone CHECK says a cap in words
room = new_room('gonecap')
r = roster(room)
run(room, 'post', '--as', 'A', stdin='starting the run, 10%')
(room / 'gone.json').write_text(json.dumps({'A': {'n': r.messages()[-1]['n'], 'why': 'cap:external', 'tasks': [], 'procs': []}}), encoding='utf-8')
texts = [t for k, t in chat.failures(chat.Room(room)) if k.startswith('gone:A')]
ok('B-9 gone at a cap: the CHECK says its limit and what it waited for', texts and 'limit of empty turns' in texts[0] and 'outside the room' in texts[0], texts)

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
