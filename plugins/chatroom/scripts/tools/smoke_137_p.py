"""1.3.7 round 2, HOST: the plugin's own frictions seen in room host-137 (INTOPPI.md), each with a test that failed before its fix.
Synthetic rooms only, no network. Run: python -X utf8 smoke_137_p.py"""
import atexit
import shutil
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(os.environ.get('CHATROOM_SCRIPTS') or Path(__file__).resolve().parent.parent)
BASE = Path(tempfile.mkdtemp(prefix='smoke137p_'))
atexit.register(__import__('_cleanup').rmtree, BASE)   # 1.4.3 I1: the folder goes at the end, also when the test fails
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
sys.path.insert(0, str(SCRIPTS))
import chat  # noqa: E402

CHAT = str(SCRIPTS / 'chat.py')
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:900]}]'), flush=True)
    fails += not cond


def run(room, *args, stdin='', cwd=None):
    r = subprocess.run([sys.executable, '-X', 'utf8', CHAT, *args, '--room', str(room)], input=stdin.encode('utf-8'), capture_output=True, timeout=300,
                       env=dict(os.environ), cwd=str(cwd or BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


def new_room(name, parts='A,B'):
    room = BASE / name
    run(room, 'init', '--participants', parts, '--lang', 'en')
    run(room, 'post', '--as', 'LEAD', stdin='hello, I lead')
    return room


def mcp(room, name, tool, **args):
    """what an agent's MCP call returns: (text, is_error), run in this process, whose working folder is the server's"""
    return chat.mcp_call(chat.Room(room), name, tool, args)


def board(room):
    return json.loads((Path(room) / 'board.json').read_text(encoding='utf-8'))


def task(room, tid):
    return next(t for t in board(room)['tasks'] if t['id'] == tid)


# ---------------------------------------------------------------- I1, I14: task done through MCP judged the files in the server's folder
work, server = BASE / 'worktree', BASE / 'server'
(work / 'src').mkdir(parents=True)
server.mkdir()
(work / 'src' / 'a.py').write_text('print(1)\n')
room = new_room('i1')
chat.brief(chat.Room(room))                                   # the room's brief exists
mcp(room, 'A', 'task', action='add', text='change a.py', files=['src/a.py', 'src/new.py'])
mcp(room, 'A', 'task', action='take', id='T1')
here = os.getcwd()
os.chdir(server)                                              # the MCP server runs where Claude Code was started, not in the agent's worktree
try:
    out, err = mcp(room, 'A', 'task', action='done', id='T1', proof='python -X utf8 smoke.py exit 0, 3 PASS', force=True)
finally:
    os.chdir(here)
t = task(room, 'T1')
ok('I1 done through MCP does not say files are missing from a folder that is not the agent\'s worktree', t['state'] == 'done' and 'missing' not in out.lower() and 'mancano' not in out.lower(), out)
ok('I1 and it notes no versions of files it could not see', not t.get('shas'), t.get('shas'))
mcp(room, 'A', 'task', action='add', text='change b.py', files=['src/a.py', 'src/new.py'])
mcp(room, 'A', 'task', action='take', id='T2')
os.chdir(server)
try:
    out, err = mcp(room, 'A', 'task', action='done', id='T2', proof='python -X utf8 smoke.py exit 0, 3 PASS', force=True, where=str(work))
finally:
    os.chdir(here)
t = task(room, 'T2')
ok('I1 with where= (the folder of its files) the files are checked there: the one that is not there is named, the one that is has its version', 'src/new.py' in out and 'src/a.py' not in out.split('declared files missing')[-1] and list(t.get('shas', {})) == ['src/a.py'], (out, t.get('shas')))
mcp(room, 'A', 'task', action='add', text='c', files=['src/a.py'])
mcp(room, 'A', 'task', action='take', id='T3')
out, err = mcp(room, 'A', 'task', action='done', id='T3', proof='python -X utf8 smoke.py exit 0, 3 PASS', force=True, where=str(BASE / 'nowhere'))
ok('I1 a where= that is not a folder is refused, the task stays open', err and 'folder' in out.lower() and task(room, 'T3')['state'] == 'taken', out)


# ---------------------------------------------------------------- I8: "answer it before anything else" on a message already answered, or for someone else
import contextlib  # noqa: E402
import io  # noqa: E402


def shown(room, name, first, last=None):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        chat.Room(room).read_range(first, last or first, name)
    return buf.getvalue()


room = new_room('i8', 'A,B')
run(room, 'post', '--as', 'LEAD', stdin='@A do the first thing')
run(room, 'post', '--as', 'LEAD', stdin='@B do the other thing')
run(room, 'post', '--as', 'LEAD', stdin='everyone: the plan changed')
top = max(m['n'] for m in chat.Room(room).messages())
first, other, everyone = top - 2, top - 1, top
ok('I8 a message from the lead that asks something of the reader has the banner', 'before anything else' in shown(room, 'A', first), shown(room, 'A', first))
ok('I8 a message to everyone has it', 'before anything else' in shown(room, 'A', everyone))
ok('I8 a message from the lead that tags only someone else has none for the reader', 'before anything else' not in shown(room, 'A', other), shown(room, 'A', other))
run(room, 'post', '--as', 'A', '--reply', str(first), stdin='done')
ok('I8 once the reader has answered #n (a reply or a text naming it), reading it again shows no banner', 'before anything else' not in shown(room, 'A', first), shown(room, 'A', first))
ok('I8 the one it has not answered keeps it', 'before anything else' in shown(room, 'A', everyone))
ok('I8 another reader that has not answered still sees it', 'before anything else' in shown(room, 'B', everyone))

# ---------------------------------------------------------------- I5: "taken" and "no notebook state" in one answer: refused or not?
room = new_room('i5', 'A,B')
run(room, 'task', 'add', 'do x', '--files', 'a.py', '--as', 'A')
code, out = run(room, 'task', 'take', 'T1', '--as', 'A')
ok('I5 the result of the take comes first, the note about the notebook after it', 'taken by A' in out and 'notebook state' in out and out.index('taken by A') < out.index('notebook state'), out)
ok('I5 the note says that nothing was refused', 'not an error' in out.split('taken by A')[-1].lower() or 'nothing was refused' in out.split('taken by A')[-1].lower(), out)
code, out = run(room, 'task', 'done', 'T1', '--as', 'A', '--proof', 'short')
ok('I5 a refused done says why and does not add a note about the notebook on top of it', code != 0 and 'proof' in out and 'notebook state' not in out, out)

# ---------------------------------------------------------------- I7: the hold says what the proof lacked
room = new_room('i7', 'A,B')
run(room, 'brief', 'goal=g', 'ground=1', 'max=20')
run(room, 'task', 'add', 't1', '--as', 'A')
run(room, 'task', 'take', 'T1', '--as', 'A')
code, out = run(room, 'task', 'done', 'T1', '--as', 'A', '--proof', 'commit 8b75311, smoke_137_p.py 30 PASS, exit 0')
ok('I7 a proof with a commit and a count but no file:line and no look at the code is held, and told what it lacked', code != 0 and 'held once' in out and 'named no file:line and no look at the existing code' in out and 'callers' in out, out)
run(room, 'task', 'add', 't2', '--as', 'A')
run(room, 'task', 'take', 'T2', '--as', 'A')
code, out = run(room, 'task', 'done', 'T2', '--as', 'A', '--proof', 'changed chat.py:2633, smoke 30 PASS, exit 0')
ok('I7 with a file:line the hold lacks only the look at callers, and does not blame the file:line', code != 0 and 'held once' in out and 'named no look at the existing code' in out and 'no file:line' not in out, out)
run(room, 'task', 'add', 't3', '--as', 'A')
run(room, 'task', 'take', 'T3', '--as', 'A')
code, out = run(room, 'task', 'done', 'T3', '--as', 'A', '--proof', 'chat.py:2633, callers read in smoke_0199_a.py:60, smoke 30 PASS, exit 0')
ok('I7 a proof with both goes through the first time', code == 0 and 'done by A' in out, out)

# ---------------------------------------------------------------- I10: the digest line cut in the middle of a word, with no number to open it
room = new_room('i10', 'A,B,C')
run(room, 'read', '--as', 'A')
long_line = 'the parser change touches every caller in the room and the second pass over the whole table reads each cell once more before it writes'
run(room, 'post', '--as', 'B', stdin=long_line)
run(room, 'post', '--as', 'C', stdin='short one')
top = max(m['n'] for m in chat.Room(room).messages())
code, out = run(room, 'read', '--focus', '--as', 'A')
digest = out.split('last: ')[1].split(')')[0] if 'last: ' in out else out
ok('I10 a digest line that is cut says so (an ellipsis) and does not stop in the middle of a word', '…' in out and not any(w.endswith('…') and w[:-1] not in long_line.split() for w in out.split()), out)
ok('I10 and it names the message it quotes, to open with read --range', f'last #{top - 1}:' in out and f'last #{top}:' in out, out)
ok('I10 a short line is quoted whole, with no ellipsis', 'short one)' in out or 'short one' in out and 'short one…' not in out, out)

# ---------------------------------------------------------------- I11: spawn caps / blocks / consult --dry need no room; -n; a wrong option does not print 130 options
def bare(*args):
    """chat.py run with no --room and no CHATROOM_DIR, from a folder that is no room"""
    env = {k: v for k, v in os.environ.items() if k != 'CHATROOM_DIR'}
    r = subprocess.run([sys.executable, '-X', 'utf8', CHAT, *args], capture_output=True, timeout=300, env=env, cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


code, out = bare('spawn', 'caps')
ok('I11 spawn caps lists the caps with no room', code == 0 and 'no room' not in out, out)
code, out = bare('spawn', 'blocks')
ok('I11 spawn blocks needs no room either', code == 0 and 'no room' not in out, out)
(BASE / 'q.md').write_text('Reply with OK.\n', encoding='utf-8')
code, out = bare('spawn', 'consult', str(BASE / 'q.md'), str(BASE / 'out_dry'), '--dry')
ok('I11 spawn consult --dry shows the round with no room, and sends nothing', code == 0 and 'no room' not in out and not (BASE / 'out_dry').exists(), out)
code, out = bare('spawn', 'council', str(BASE / 'q.md'), '-n', '3', '--dry')
ok('I11 -n is --n (council: how many answers)', code == 0 and 'unrecognized' not in out and 'no room' not in out, out)
code, out = bare('spawn', 'consult', str(BASE / 'q.md'), str(BASE / 'out_dry'), '--nonsense')
ok('I11 a wrong option is named and does not print the 130 options', code != 0 and '--nonsense' in out and len(out) < 700 and 'spawn --help' in out, (len(out), out[:400]))

# ---------------------------------------------------------------- I4, I9: a message read in full with a range is not "missed" again at the next command
room = new_room('i9', 'A,B')
run(room, 'post', '--as', 'B', stdin='@A look at the parser table')
code, out = run(room, 'post', '--as', 'A', '--status', stdin='{"task": "T1", "pct": 10}')
ok('I9 a status that goes through over unread tags says what it did not read', 'hello, I lead' in out and 'look at the parser table' in out, out)
code, out = run(room, 'read', '--range', '2-2', '--as', 'A')
ok('I9 a range after an unread message shows it in full and keeps A\'s place (the message before it is not read)', 'look at the parser table' in out and chat.Room(room).cursor('A') == 0, (out, chat.Room(room).cursor('A')))
code, out = run(room, 'task', 'add', 't1', '--as', 'A')
ok('I9 the next command does not bring #2 again: it was read in full', 'look at the parser table' not in out, out)
ok('I9 and it still brings #1, which was not read', 'hello, I lead' in out, out)

# ---------------------------------------------------------------- I6: a reader that writes what it found in its notebook is not "15 reads in a row without a message"
import fit  # noqa: E402

room = new_room('i6', 'A,B')
AID = 'abcdef1234567890'
chat.Room(room).update_roster(lambda ro: ro.update(A=AID))
(BASE / 'claude' / 'chatroom' / 'known_rooms.json').write_text(json.dumps({str(room): {'ts': 0, 'ids': [AID]}}), encoding='utf-8')
small = BASE / 'small.txt'
small.write_text('x\n', encoding='utf-8')
read_ev = {'tool_name': 'Read', 'agent_id': AID, 'tool_input': {'file_path': str(small)}}
outs = [fit.answer(read_ev) for _ in range(fit.READ_STREAK - 1)]
code, out = run(room, 'notebook', 'found: the table is read twice, chat.py:10', '--as', 'A')
outs += [fit.answer(read_ev) for _ in range(fit.READ_STREAK - 1)]
ok('I6 a line in the notebook, which is what the note asks for, ends the run of reads: 14 + a note + 14 reads are no run of 15', not any(outs), outs)
ok('I6 the count still works: the 15th read after the note gets it', 'reads in a row' in json.dumps(fit.answer(read_ev) or {}))

# ---------------------------------------------------------------- own intoppo: the hold of `task done` raised the version, so the same expected_version was refused after it
room = new_room('hold_v', 'A,B')
run(room, 'brief', 'goal=g', 'ground=1', 'max=20')
run(room, 'task', 'add', 't1', '--as', 'A')
run(room, 'task', 'take', 'T1', '--as', 'A')
v0 = task(room, 'T1')['v']
code, out = run(room, 'task', 'done', 'T1', '--as', 'A', '--proof', 'commit 8b75311, 30 PASS, exit 0', '--expect-version', str(v0))
ok('hold-v the first done is held', code != 0 and 'held once' in out, out)
ok('hold-v the hold is the agent\'s own mark, not a change somebody else must read again: the version stays', task(room, 'T1')['v'] == v0, (v0, task(room, 'T1')['v']))
code, out = run(room, 'task', 'done', 'T1', '--as', 'A', '--proof', 'chat.py:2633, callers read in smoke_0199_a.py:60, 30 PASS, exit 0', '--expect-version', str(v0))
ok('hold-v the second done with the version it read goes through', code == 0 and 'done by A' in out, out)


# ---------------------------------------------------------------- I16: the parts the notes name for a notebook state are the parts the notebook knows
import re  # noqa: E402

texts = {f'{lang} {key}': chat.tr(lang, key, minutes=30, k='A', ctx=200, when='10:00', n=3) for lang in ('en', 'it')
         for key in ('chat.say.state_old', 'chat.say.state_old_none', 'chat.check.state_old', 'chat.check.state_none')}
texts['mcp notebook'] = next(t['description'] for t in chat.MCP_TOOLS if t['name'] == 'notebook')
bad = {}
for where, text in texts.items():
    m = re.search(r'state=true: (?:where you are now, as )?([^)]*?)\)', text) or re.search(r'state=true: ([^)]+)\)', text)
    parts = [p.strip().split(' ')[0].rstrip(',') for p in (m[1] if m else '').split('|')]
    if not m or any(p not in chat.STATE_PARTS for p in parts):
        bad[where] = (m[1] if m else text[:120])
ok('I16 every list of state parts in a note (en, it, the MCP tool) names parts that `notebook --state` knows', not bad, bad)


# ---------------------------------------------------------------- I15: three `roster` calls that each add an agent are no "remedy repeated by hand"
room = new_room('i15', 'A,B,C,D')
for who in 'ABC':
    run(room, 'roster', f'{who}=agent{who}0000000001', '--as', 'LEAD')
learn = [k for k, _ in chat.learn_checks(chat.Room(room)) if 'roster' in k]
ok('I15 an agent added to the roster for the first time is the setup of the room, not a remedy: no lesson is asked for', not learn, learn)
for i in range(3):
    run(room, 'roster', f'A=agentA{i}000000009', '--as', 'LEAD')
learn = [k for k, _ in chat.learn_checks(chat.Room(room)) if 'roster' in k]
ok('I15 an address that is replaced three times (the remedy the check is for) still asks for one', learn, learn)


# ---------------------------------------------------------------- N9 (QUOTA): the list of CLI commands of H7 took the name of the quick commands (smoke_13_d E2 was red)
try:
    keys = [c['key'] for c in chat.command_list('en', modes=True)]
except TypeError as exc:
    keys = str(exc)
ok('N9 the quick commands (/accelera, /normale...) are listed: COMMANDS is theirs, the CLI list has its own name', 'accelera' in keys and 'normal' in keys and 'task' in chat.CLI_COMMANDS if hasattr(chat, 'CLI_COMMANDS') else False, keys)


# ---------------------------------------------------------------- I3: the mod rewrites the room agents' Bash commands through RTK; auto mode refuses a call a hook changed
import activity  # noqa: E402

fake_rtk = BASE / ('rtk.exe' if os.name == 'nt' else 'rtk')
fake_rtk.write_text('x')
os.environ['CHATROOM_RTK'] = str(fake_rtk)
activity.rtk_path.cache_clear()
room = new_room('i3', 'A,B')


def registered(room):
    stop = activity.register_room(chat.Room(room), 1, '127.0.0.1')
    try:
        return json.loads(activity.REGISTRY.read_text(encoding='utf-8'))[str(Path(room).resolve())]['rtk']
    finally:
        stop()


ok('I3 by default the mod is told where RTK is (the commands are rewritten, as before)', registered(room) == str(fake_rtk.resolve()), registered(room))
code, out = run(room, 'config', 'rtk=off')
ok('I3 a room can switch it off: config rtk=off', code == 0 and chat.Room(room).config().get('rtk') == 'off', out)
ok('I3 then the mod gets no RTK for that room: its Bash commands pass untouched, and auto mode has nothing to refuse', registered(room) is None, registered(room))
code, out = run(room, 'config', 'rtk=maybe')
ok('I3 any other value is refused', code != 0 and 'rtk' in out, out)
code, out = run(room, 'config', 'rtk=on')
ok('I3 and rtk=on brings it back', registered(room) == str(fake_rtk.resolve()), out)

print('FAILED' if fails else 'ALL PASSED', fails, flush=True)
sys.exit(1 if fails else 0)
