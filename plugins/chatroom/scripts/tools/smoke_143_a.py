"""1.4.3 A: shared locks. A holder at work is renewed (up to three TTLs when others wait), an idle one is told when its lock ends,
the next in queue confirms within CONFIRM_S, a late release is no refusal, the lines speak the room's language.
Synthetic rooms only. Run: python -X utf8 smoke_143_a.py"""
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
BASE = Path(tempfile.mkdtemp(prefix='smoke143a_'))
atexit.register(shutil.rmtree, BASE, True)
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


def new_room(name, parts='A,B,C,D', lang='en'):
    room = BASE / name
    run(room, 'init', '--participants', parts, '--lang', lang)
    run(room, 'post', '--as', 'LEAD', stdin='hello, I lead')
    return room


def expire(room, key, by=1):
    p = room / 'locks.json'
    d = json.loads(p.read_text(encoding='utf-8'))
    d[key]['until'] = time.time() - by
    p.write_text(json.dumps(d), encoding='utf-8')


held = lambda room: json.loads((room / 'locks.json').read_text(encoding='utf-8')) if (room / 'locks.json').exists() else {}
said = lambda room: [json.loads(x)['text'] for x in (room / 'chat.jsonl').read_text(encoding='utf-8').splitlines() if x.strip()]

import chat  # noqa: E402

# A1: an idle holder loses its lock at the TTL, and is told
room = new_room('idle')
run(room, 'lock', 'acquire', 'bench', '--as', 'A')
expire(room, 'bench')
chat.Locks(chat.Room(room)).tick()
ok('A1 an idle holder: the lock ends at its TTL', 'bench' not in held(room), held(room))
ok('A1 and the old holder is told, with how to take it again', any('@A your lock bench ended' in t and 'is free now' in t for t in said(room)), said(room)[-3:])

# A1: a holder at work is renewed, up to three TTLs while another waits
room = new_room('work')
run(room, 'lock', 'acquire', 'gpu', '--as', 'A')
run(room, 'lock', 'acquire', 'gpu', '--as', 'B')
run(room, 'post', '--as', 'A', stdin='rendering the clip, 40% done')
L = chat.Locks(chat.Room(room))
for i in (1, 2):
    expire(room, 'gpu')
    L.tick()
    ok(f'A1 renewal {i}: A works, the lock stays A\'s', held(room)['gpu']['owner'] == 'A' and held(room)['gpu']['renewed'] == i, held(room))
ev = (room / 'events.jsonl').read_text(encoding='utf-8')
ok('A1 each renewal is an event', ev.count('"renewed"') == 2, ev[-400:])
expire(room, 'gpu')
L.tick()
g = held(room)['gpu']
ok('A1 at three TTLs the lock goes to the queue, to be confirmed', g['owner'] == 'B' and g.get('confirm') and g['until'] - time.time() <= chat.Locks.CONFIRM_S + 2, g)
ok('A1 A is told why (three times its time with others waiting)', any('@A your lock gpu ended' in t and 'three times' in t and 'went to B' in t for t in said(room)), said(room)[-3:])
ok('A2 B is told to confirm within 3 minutes', any('@B lock gpu is yours' in t and 'confirm it within 3 min' in t for t in said(room)), said(room)[-3:])

# A1: with nobody waiting a working holder keeps its lock past the cap
room = new_room('alone')
run(room, 'lock', 'acquire', 'port', '--as', 'A')
run(room, 'post', '--as', 'A', stdin='serving the preview, 50% done')
L = chat.Locks(chat.Room(room))
for i in range(4):
    expire(room, 'port')
    L.tick()
ok('A1 nobody in queue: renewed past the cap while A works', held(room)['port']['owner'] == 'A' and held(room)['port']['renewed'] == 4, held(room))

# A2: the next in queue does not confirm: the lock goes on
room = new_room('confirm')
run(room, 'lock', 'acquire', 'gpu', '--as', 'A')
run(room, 'lock', 'acquire', 'gpu', '--as', 'B')
run(room, 'lock', 'acquire', 'gpu', '--as', 'C')
run(room, 'lock', 'release', 'gpu', '--as', 'A')
ok('A2 at the release the first in queue gets it to confirm', held(room)['gpu']['owner'] == 'B' and held(room)['gpu'].get('confirm'), held(room))
run(room, 'post', '--as', 'B', stdin='busy with something else, 10% done')
expire(room, 'gpu')
chat.Locks(chat.Room(room)).tick()
ok('A2 B did not confirm (working on other things does not count): C gets it', held(room)['gpu']['owner'] == 'C', held(room))
ok('A2 B is told, with how to queue again', any('@B you did not confirm lock gpu' in t and 'went to C' in t for t in said(room)), said(room)[-3:])
c, o = run(room, 'lock', 'acquire', 'gpu', '--as', 'C')
g = held(room)['gpu']
ok('A2 C confirms with lock acquire: a whole TTL, no confirm left', c == 0 and not g.get('confirm') and g['until'] - time.time() > 25 * 60, (c, o, g))

# A3: a late release is not a refusal
c, o = run(room, 'lock', 'release', 'gpu', '--as', 'A')
ev = (room / 'events.jsonl').read_text(encoding='utf-8') if (room / 'events.jsonl').exists() else ''
ok('A3 a release of a lock that already went on: exit 0, it says who holds it', c == 0 and 'holder: C' in o, (c, o))
ok('A3 and no refusal event', '"lock:release"' not in ev, ev[-400:])
c, o = run(room, 'lock', 'renew', 'gpu', '--as', 'C')
ok('A1 lock renew: the holder keeps it another TTL', c == 0 and held(room)['gpu']['owner'] == 'C', (c, o))

# A1: an idle holder is warned 2 minutes before its lock ends, once
room = new_room('warn')
run(room, 'lock', 'acquire', 'bench', '--as', 'D')
p = room / 'locks.json'
d = json.loads(p.read_text(encoding='utf-8'))
d['bench']['until'] = time.time() + 60
p.write_text(json.dumps(d), encoding='utf-8')
L = chat.Locks(chat.Room(room))
L.tick()
L.tick()
warns = [t for t in said(room) if '@D lock bench ends in 2 min' in t]
ok('A1 warned once, 2 minutes before the end', len(warns) == 1, said(room)[-3:])

# A4: the lines speak the room's language even when the hold hook ticks first
room = new_room('lingua', lang='it')
run(room, 'lock', 'acquire', 'gpu', '--as', 'A')
run(room, 'lock', 'acquire', 'gpu', '--as', 'B')
chat.use('en')                                         # as a fresh process that set no language
expire(room, 'gpu')
chat.Locks(chat.Room(room)).tick()
ok('A4 the hand-over line is in Italian in an Italian room', any('il lock gpu è tuo' in t for t in said(room)), said(room)[-2:])
ok('A4 the old holder\'s line too', any('il tuo lock gpu è finito' in t for t in said(room)), said(room)[-2:])

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
