"""1.3.6: the bugs of room kiq3. Each check builds its own room in a temporary folder."""
import atexit
import shutil
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ['CLAUDE_CONFIG_DIR'] = tempfile.mkdtemp(prefix='s136_')
os.environ['CHATROOM_NO_CLOSE_EXIT'] = '1'
import chat  # noqa: E402
import hold  # noqa: E402
import research  # noqa: E402

fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{info!r}]'))
    fails += not cond


def out(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a, **k)
    return buf.getvalue()


def new_room(**extra):
    d = Path(tempfile.mkdtemp(prefix='room136_'))
    atexit.register(__import__('_cleanup').rmtree, d)   # 1.4.3 I1: the folder goes at the end, also when the test fails
    (d / 'config.json').write_text(json.dumps({'user_name': 'USER', 'self_names': ['LEAD'], 'participants': ['A', 'B', 'C'], 'lang': 'en', **extra}))
    chat.use('en')
    return chat.Room(d)


# 1 guards
old = research.parse_guards('pp:max:5%,vram:min:abs=8100')
got = research.merge_guards(old, ['kld:min:abs=0.01'])
ok('1 a new guard is added, the others stay', [g['name'] for g in got] == ['pp', 'vram', 'kld'], got)
got = research.merge_guards(old, 'pp:max:10%')
ok('1 a guard of the same name is replaced in place', [(g['name'], g['tol']) for g in got] == [('pp', '10%'), ('vram', 'abs=8100')], got)
ok('1 NAME:off removes one', [g['name'] for g in research.merge_guards(old, 'pp:off')] == ['vram'])
try:
    research.merge_guards(old, 'nope:off')
    ok('1 removing an unknown guard is refused', False)
except ValueError as exc:
    ok('1 removing an unknown guard is refused', 'nope' in str(exc), str(exc))

# 4 a research role stays; 5 a stopped agent releases the GPU and its place in the line
r = new_room()
d = r.dir / 'research'
d.mkdir()
(d / 'contract.json').write_text(json.dumps({'roles': {'AUDITOR': ['A'], 'WORKER': ['B']}}))
(d / 'state.json').write_text(json.dumps({'phase': 2, 'workers': {'B': {'paused': False}}, 'attempts': []}))
r.append('LEAD', 'start')
ok('4 a worker and a role of an open research stay', hold.waits(r, 'A') == 'role' and hold.waits(r, 'B') == 'role', (hold.waits(r, 'A'), hold.waits(r, 'B')))
ok('4 a participant with no role goes', hold.waits(r, 'C') == '', hold.waits(r, 'C'))
(d / 'state.json').write_text(json.dumps({'phase': 6, 'workers': {'B': {}}, 'attempts': []}))
ok('4 a closed research keeps nobody', hold.waits(r, 'A') == '' and hold.waits(r, 'B') == '')
(d / 'state.json').write_text(json.dumps({'phase': 2, 'workers': {}, 'attempts': [], 'pending': None}))
r.update_roster(lambda ro: ro.update(B='a0b1c2d3e4f5'))
(d / 'gpu.hold').write_text(json.dumps({'by': 'B', 'reason': 'bench', 'until': time.time() + 600}))
(d / 'holdq.json').write_text(json.dumps([{'by': 'LEAD', 'reason': 'x', 'minutes': 5, 'ts': time.time()}]))
hold.stopped({'tool_name': 'TaskStop', 'tool_input': {'task_id': 'a0b1c2d3e4f5'}})
left = research._gpu_hold(r)
ok('5 TaskStop releases the GPU hold and the line moves on', (left or {}).get('by') == 'LEAD', left)
ok('5 a stop of a background shell touches nothing', hold.stopped({'tool_input': {'task_id': 'b12345'}}) is None)

# 2, 3 a waiting relay delivers messages without --messages
r = new_room()
r.append('LEAD', 'start')
r.set_cursor('_alerts_LEAD', 1)
r.append('A', '@LEAD look here')
args = argparse.Namespace(name='LEAD', follow=False, messages=False, until_line=True, stream=False, batch=0, heartbeat=None, author=None)
got = out(chat.cmd_alerts, r, args)
ok('2 --until-line without --messages still delivers the message', 'look here' in got, got)

# 7 alerts --from starts from now
r = new_room()
r.append('A', 'old news')
lines = r.chat.read_text(encoding='utf-8').splitlines()
m = json.loads(lines[-1])
m['ts'] = time.time() - 3600
r.chat.write_text(json.dumps(m) + '\n', encoding='utf-8')
r.set_cursor('_watch_A', 0)
threading.Timer(1.0, lambda: r.append('A', 'fresh news')).start()
got = out(chat.watch_author, r, 'A', True, 'LEAD')
ok('7 an old place does not replay: it waits for the next one', 'fresh news' in got and 'old news' not in got, got)

# 8 the ALERT of a message that tags agents in wait
r = new_room()
r.update_roster(lambda ro: ro.update(A='aaaa1111', B='bbbb2222', C='cccc3333'))
(r.dir / 'waiting_B.txt').write_text(f'{time.time() + 500:.0f} {os.getpid()}')
r.append('A', '@B your turn')
got = out(chat.print_alert, r, 'A', 1, '@B your turn')
ok('8 it does not say the message tags nobody', 'tags nobody' not in got and 'did not tag' in got, got)

print('FAILS', fails)
sys.exit(1 if fails else 0)
