"""1.5.1: what a new user and a new lead are given. Help pages without a room, the index naming the 1.5 functions, the campaign's
commands listed when a word is wrong, an experiment's card readable before anything is written for it, an hours and a decision
column read, a prompt of an agent alone in its room, the permissions line without a signature nobody wrote, the MCP texts that
name the campaign. Synthetic, local. Run: python -X utf8 smoke_151_init.py"""
import atexit
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
BASE = Path(tempfile.mkdtemp(prefix='smoke151_'))
atexit.register(__import__('_cleanup').rmtree, BASE)
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
os.environ.pop('CHATROOM_DIR', None)
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
CHAT = str(SCRIPTS / 'chat.py')
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:900]}]'), flush=True)
    fails += not cond


def run(*args, stdin=''):
    r = subprocess.run([sys.executable, CHAT, *args], input=stdin.encode('utf-8'), capture_output=True, timeout=300,
                       env=dict(os.environ), cwd=str(BASE))
    return r.returncode, (r.stdout + r.stderr).decode('utf-8', errors='replace')


# help without a room
code, out = run('help', 'lock')
ok('help lock without a room: the page, ROOM and NAME left as words', code == 0 and 'lock acquire' in out and '"ROOM"' in out, out[:300])
code, out = run('help', 'shell')
ok('help shell without a room: refused, it is this room\'s commands', code != 0, out[:200])
code, out = run('help')
ok('help without a room: the topics and how to get a page of this room', code == 0 and 'lock' in out and '--room DIR' in out, out)
code, out = run('help', 'features')
ok('the index names the 1.5 functions: priority, drain and policy, decide, doctor --room',
   code == 0 and all(w in out for w in ('spawn priority set', 'drain', 'amend --policy', 'decide', 'doctor --room')), out)

# a room, a campaign
room = BASE / 'room'
code, out = run('init', '--room', str(room), '--topic', 'prova', '--participants', 'ALFA', '--skip-update', '--lang', 'en',
                '--profile', 'ALFA|🦊|#e17055|builder', '--profile', 'LEAD|👓|#6c5ce7|lead')
ok('init', code == 0, out[-400:])
table = BASE / 'table.md'
table.write_text('## Level 0\n\n| ID | Idea | Hours | Decision |\n|---|---|---|---|\n| 0.1 | Base CE | 0,5 | threshold |\n'
                 '| 0.2 | Seed sweep | 2-4 h | compare |\n', encoding='utf-8')
code, out = run('research', 'campaign', 'import', str(table), '--room', str(room), '--as', 'LEAD')
ok('import', code == 0 and '2 experiments' in out, out)
c = json.loads((room / 'research' / 'campaign' / 'campaign.json').read_text(encoding='utf-8'))
e1, e2 = c['experiments']['0.1'], c['experiments']['0.2']
ok('an hours column: a bare number is hours, a range its middle', e1.get('planned_h') == 0.5 and e2.get('planned_h') == 3.0, (e1, e2))
ok('a decision column is what it decides, not an extra', e1.get('decides') == 'threshold' and 'Decision' not in (e1.get('extra') or {}), e1)
code, out = run('research', 'campaign', 'brief', '0.1', '--room', str(room), '--as', 'LEAD')
ok('the card of an experiment nothing was written for: text, not JSON', code == 0 and out.startswith('# 0.1 Base CE') and 'planned 0.5 h' in out
   and 'not written yet' in out, out)
code, out = run('research', 'campaign', 'nonsense', '--room', str(room), '--as', 'LEAD')
ok('a wrong word lists every command with its arguments', code != 0 and all(w in out for w in ('prereg-file SPEC.json', 'run ID | ready', 'repo=PATH', 'drain on|off')), out)
code, out = run('research', '--help')
ok('research --help names policy, the campaign and the guide', 'amend --policy' in out and 'research campaign' in out and 'guide research' in out, out[:600])

# the prompt of an agent alone, without permissions
code, out = run('prompt', 'ALFA', '--room', str(room), '--tools', 'mcp')
first = out.splitlines()[0] if out else ''
ok('an agent alone is in a chat with the lead, not with "-"', 'with LEAD,' in first and 'with -' not in first, first)
ok('no permissions: no signature of nobody at no time', "The user's permissions: none given" in out and 'written by -' not in out, out[:2000])

# MCP: the server's instructions and the research tool name the campaign
req = ''.join(json.dumps(m) + '\n' for m in ({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'test'}}},
                                             {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}))
r = subprocess.run([sys.executable, CHAT, 'mcp'], input=req.encode('utf-8'), capture_output=True, timeout=120, env=dict(os.environ), cwd=str(BASE))
msgs = [json.loads(x) for x in r.stdout.decode('utf-8', errors='replace').splitlines() if x.strip().startswith('{')]
init = next((m['result'] for m in msgs if m.get('id') == 1), {})
tools = next((m['result']['tools'] for m in msgs if m.get('id') == 2), [])
research = next((t for t in tools if t['name'] == 'research'), {})
ok('MCP instructions name research rooms and campaigns', 'campaigns' in init.get('instructions', ''), init)
ok('MCP research tool describes its campaign action', 'campaign (args' in research.get('description', ''), research.get('description', '')[-400:])

print(f'\n{fails} failed' if fails else '\nall passed')
sys.exit(1 if fails else 0)
