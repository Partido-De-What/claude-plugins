"""1.3.7 round 2, HOST: the plugin's own frictions seen in room host-137 (INTOPPI.md), each with a test that failed before its fix.
Synthetic rooms only, no network. Run: python -X utf8 smoke_137_p.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(os.environ.get('CHATROOM_SCRIPTS') or Path(__file__).resolve().parent.parent)
BASE = Path(tempfile.mkdtemp(prefix='smoke137p_'))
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

print('FAILED' if fails else 'ALL PASSED', fails, flush=True)
sys.exit(1 if fails else 0)
