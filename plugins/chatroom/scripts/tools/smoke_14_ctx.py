"""exp-context (the context work from the paper arXiv 2611.34147): one check per piece, each in its own temporary config dir,
fake models only, no request to any host.
Sections: hooks (ctxhook, squeeze, cost self-tests), wait (I8: a role that waits asks nothing, the silence timer gets an
idle status), address (I1), collapse (A1-A3), gate (A5), useful (I5), handover (A4 and the archive), recall (I6), checks
(I3 rotate at a dead cache, B2 notebook --fresh, C2 the LEAD draft), chapter (I2).
Run: python -X utf8 smoke_14_ctx.py [section ...]"""
import atexit
import shutil
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(os.environ.get('SMOKE_SCRIPTS') or Path(__file__).resolve().parent.parent)
sys.path.insert(0, str(HERE))
CFG = tempfile.mkdtemp(prefix='s14ctx_')
atexit.register(__import__('_cleanup').rmtree, CFG)   # 1.4.3 I1: the folder goes at the end, also when the test fails
os.environ['CLAUDE_CONFIG_DIR'] = CFG
os.environ['HOME'] = os.environ['USERPROFILE'] = CFG
import chat  # noqa: E402
import compress  # noqa: E402
from spawn import context, keys, runner  # noqa: E402
from spawn.catalog import catalog  # noqa: E402

keys.load = lambda provider: {'key': 'k', 'extra': None}
fails = 0
WANT = set(sys.argv[1:])


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  <- {info}'), flush=True)
    fails += 0 if cond else 1


def section(name):
    return not WANT or name in WANT


def attempt(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        ok(name, False, f'{type(exc).__name__}: {exc}')


def world(name, ctx=200000, lang='en'):
    room = chat.Room(Path(tempfile.mkdtemp(prefix=f's14_{name}_')) / 'room')
    room.dir.mkdir()
    room.save_config({'topic': 't', 'title': 'Test', 'participants': ['A', 'ARCH'], 'lang': lang, 'user_name': 'USER',
                      'self_names': ['LEAD'], 'heartbeat': 120})
    route = {'adapter': 'open_router', 'model_id': 'x/m', 'ctx': ctx, 'free': True, 'tools': True, 'ping': {'ok': True, 'ms': 10}}
    catalog.save({'updated': 1, 'providers': {}, 'models': [{'canonical': 'm', 'name': 'M', 'routes': [route], 'aa': 40.0, 'strengths': []}]})
    rs = runner.roles(room)
    rs['ARCH'] = {'name': 'ARCH', 'mission': 'm', 'canonical': 'm', 'route': route, 'tools': [], 'effort': None, 'state': 'service',
                  'tried': [], 'usage': {}}
    runner._write(runner._dir(room) / 'roles.json', rs)
    return room, route


def reply(text=None, calls=()):
    calls = list(calls)
    return {'message': {'role': 'assistant', 'content': text, **({'tool_calls': calls} if calls else {})}, 'text': text or '',
            'reasoning': '', 'tool_calls': calls, 'finish': 'stop', 'usage': {'prompt_tokens': 50, 'completion_tokens': 3}}


def call(name, args, i):
    return {'id': f'c{i}', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}


# ------------------------------------------------------------------ hooks: the self-tests of the hook scripts
if section('hooks'):
    for script, args in (('ctxhook.py', ['--prova']), ('squeeze.py', ['--prova']), ('cost.py', []), ('fit.py', ['--prova'])):
        p = subprocess.run([sys.executable, '-X', 'utf8', str(HERE / script), *args], capture_output=True, text=True, timeout=120,
                           env={**os.environ, 'CLAUDE_CONFIG_DIR': tempfile.mkdtemp()})
        ok(f'hooks {script} self-test', p.returncode == 0 and 'ok' in p.stdout, (p.stdout[-300:], p.stderr[-300:]))

# ------------------------------------------------------------------ wait (I8)
if section('wait'):
    def wait():
        room, _ = world('wait', lang='it')
        asked = []
        r = runner.Runner(room, 'ARCH', complete=lambda *a, **k: asked.append(1) or reply('ok'))
        h = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'start'}, {'role': 'assistant', 'content': 'fatto'}]
        runner._write(runner._history_path(room, 'ARCH'), h)
        r.step(runner.roles(room)['ARCH'])                                   # nobody wrote: the silence timer comes back
        idle = [m for m in room.messages() if m['from'] == 'ARCH' and m.get('kind') == 'idle']
        ok('wait an empty wait asks the model nothing', asked == [], asked)
        ok('wait the silence timer gets an idle status on the role\'s behalf, with no request', len(idle) == 1 and '0%' in idle[0]['text'], room.messages())
        room.append('A', '@ARCH una domanda')
        r.step(runner.roles(room)['ARCH'])
        h2 = json.loads(runner._history_path(room, 'ARCH').read_text(encoding='utf-8'))
        ok('wait a message wakes it: one request, the message in its history', asked == [1] and any('una domanda' in str(m.get('content')) for m in h2), (asked, h2[-3:]))
    attempt('wait the check ran', wait)

# ------------------------------------------------------------------ address (I1)
if section('address'):
    def address():
        h = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'start'}]
        for i in range(4):
            h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', {}, i)]})
            body = '\n'.join(f'--- #{10 * i + k} 10:0{k}:00+0100 A:\n' + 'parola ' * 60 for k in range(3))
            h.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': body})
        h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('board', {}, 8)]})
        h.append({'role': 'tool', 'tool_call_id': 'c8', 'content': 'board v1 ' * 50})
        h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('board', {}, 9)]})
        h.append({'role': 'tool', 'tool_call_id': 'c9', 'content': 'board v2 ' * 50})
        new, n = context.address(h)
        ok('address old room messages become one line each with their number', n >= 4 and '#0 A:' in new[3]['content'] and 'chat_read' in new[3]['content']
           and len(new[3]['content']) < len(h[3]['content']), new[3]['content'][:200])
        ok('address the last two turns stay whole', new[-1] == h[-1] and new[-3] == h[-3], new[-3:])
        ok('address the history keeps its shape (same roles, same calls)', [m['role'] for m in new] == [m['role'] for m in h]
           and [m.get('tool_call_id') for m in new] == [m.get('tool_call_id') for m in h])
        again, n2 = context.address(new)
        ok('address a second pass changes nothing', n2 == 0 and again == new, n2)
    attempt('address the check ran', address)

# ------------------------------------------------------------------ collapse (A1-A3)
if section('collapse'):
    def collapse():
        room, _ = world('collapse')
        h = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '[e1] start'}]
        for i in range(2, 8):
            h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', {}, i)]})
            h.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': f'[e{i}] fact {i}: the value is {i * 111} ' + 'x' * 400})
        h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('context_collapse', {}, 99)]})
        same, out, saved = context.collapse(room, h, {'from': 'e3', 'to': 'e5', 'summary': 'facts 3-5: 333 444 555'}, 0.40)
        ok('collapse under 50% is refused', same is h and saved == 0 and 'refused' in out, out)
        new, out, saved = context.collapse(room, h, {'from': 'e3', 'to': 'e5', 'summary': 'facts 3-5: 333 444 555'}, 0.90)
        k = out.rsplit(' ', 1)[-1]
        ok('collapse whole turns go, the summary joins the message before them', saved > 0 and len(new) == len(h) - 6
           and 'facts 3-5' in new[3]['content'] and new[3]['content'].startswith('[e2]'), [m.get('content') for m in new][:5])
        ok('collapse the originals are in the archive (chat_expand ID)', 'fact 4: the value is 444' in compress.expand(room, k), out)
        ok('collapse the roles still alternate (each tool answer right after its call)',
           all(new[i - 1].get('role') == 'assistant' or new[i - 1].get('role') == 'tool' for i, m in enumerate(new) if m.get('role') == 'tool'))
        cur = h + [{'role': 'tool', 'tool_call_id': 'c98', 'content': '[e8] read in this very turn'}]
        _, out, saved = context.collapse(room, cur, {'from': 'e7', 'to': 'e8', 'summary': 'x'}, 0.90)
        ok('collapse the turn in progress is never taken', 'refused' in out and saved == 0, out)
        ok('collapse the usage line warns from 85%', 'WARNING' in context.usage_line(0.86, 32000) and 'WARNING' not in context.usage_line(0.84, 32000))
    attempt('collapse the check ran', collapse)

# ------------------------------------------------------------------ driven: the whole turn inside the runner
if section('driven'):
    def driven():
        room, _ = world('driven', ctx=16000)
        seen = []
        r = runner.Runner(room, 'ARCH', complete=None)
        useful_ = r.useful(runner.roles(room)['ARCH'])
        h, i = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '[e1] start'}], 2
        while runner.tokens(h) < 0.88 * useful_:          # plain answers the address pass leaves alone, up to ~88% of the budget
            h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', {}, i)]})
            h.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': f'[e{i}] read {i}: ' + ' '.join(f'w{j}' for j in range(150))})
            i += 1
        runner._write(runner._history_path(room, 'ARCH'), h)

        def fake(provider, model, msgs, tools=None, **kw):
            seen.append([t['function']['name'] for t in tools or []])
            got = reply(calls=[call('context_collapse', {'from': 'e2', 'to': 'e6', 'summary': 'reads 2-6, nothing to keep'}, 50)])
            got['usage'] = {}                             # no declared count: the runner's own estimate decides
            return got
        r.complete = fake
        s0 = dict(context.stats().get('m') or {})
        r.step(runner.roles(room)['ARCH'])
        after = json.loads(runner._history_path(room, 'ARCH').read_text(encoding='utf-8'))
        s1 = context.stats().get('m') or {}
        s = {k: (v - s0.get(k, 0) if isinstance(v, (int, float)) else v) for k, v in s1.items()}
        ok('driven the model sees context_collapse when its gate lets it', seen and 'context_collapse' in seen[0], seen)
        ok('driven its collapse shrinks the history and its answer is tagged with the usage', len(after) < len(h)
           and after[-1]['content'].startswith('[e') and '[context:' in after[-1]['content'] and 'compressed e2..e6' in after[-1]['content'], after[-1])
        ok('driven the collapse is counted for the gate (roles, collapses, factor, first use, one recent entry)', s.get('roles') == 1 and s.get('collapses') == 1
           and s.get('roles_collapsing') == 1 and s.get('factor') and s.get('first_use') and len(s1.get('recent') or []) == len(s0.get('recent') or []) + 1, s)
        ok('driven the archive id is on the role, so recall is offered', runner.roles(room)['ARCH'].get('archived'), runner.roles(room)['ARCH'])
        room.edit_config(lambda c: c.update(spawn_context='harness'))
        seen.clear()
        r.call(runner.roles(room)['ARCH'], after)
        ok('driven in harness mode the tool is not offered', seen and 'context_collapse' not in seen[0] and 'recall' in seen[0], seen)
    attempt('driven the check ran', driven)

# ------------------------------------------------------------------ gate (A5)
if section('gate'):
    def gate():
        ok('gate a model with no counts tries its own management', context.mode('new', {}) == 'model')
        for i in range(10):                               # roles that met the warning: 1 of 10 collapsed, then 4 of 10
            context.record('opus-like', i == 0)
            context.record('gpt-like', i < 4)
        context.count('gpt-like', roles=10, roles_collapsing=4, collapses=7, factor=3.7, first_use=0.82)
        context.count('short-roles', roles=10)
        ok('gate a model that collapsed in 1 of 10 pressed roles goes back to the harness', context.mode('opus-like', {}) == 'harness')
        ok('gate a model that collapsed in 4 of 10 keeps its own management', context.mode('gpt-like', {}) == 'model')
        ok('gate roles that never met the pressure do not count against a model', context.mode('short-roles', {}) == 'model')
        st = context.stats()
        st['opus-like']['recent'] = [[r[0] - 8 * 86400, r[1]] for r in st['opus-like']['recent']]
        context.stats_path().write_text(json.dumps(st), encoding='utf-8')
        context._CACHE['t'] = 0.0
        ok('gate counts older than a week age out: the model tries again', context.mode('opus-like', {}) == 'model')
        ok('gate config spawn_context forces it', context.mode('gpt-like', {'spawn_context': 'harness'}) == 'harness')
        rows = context.report()
        ok('gate spawn context prints the paper\'s measures per model', any('gpt-like' in r and '3.7x' in r and '82%' in r for r in rows), rows)
        ok('gate the counts live in the config dir, never elsewhere', str(context.stats_path()).startswith(CFG), context.stats_path())
    attempt('gate the check ran', gate)

# ------------------------------------------------------------------ useful (I5)
if section('useful'):
    def useful():
        room, route = world('useful', ctx=200000)
        r = runner.Runner(room, 'ARCH', complete=lambda *a, **k: reply('x'))
        role = runner.roles(room)['ARCH']
        out = r.budget(role)
        ok('useful a 200k window works inside the 64k soft budget, less the answer', r.useful(role) == 64000 - out, (r.useful(role), out))
        room.edit_config(lambda c: c.update(spawn_budget=32000))
        ok('useful config spawn_budget sets it', r.useful(role) == 32000 - out, r.useful(role))
        small = {**role, 'route': {**route, 'ctx': 16000}}
        ok('useful a smaller window wins', r.useful(small) == 16000 - out, r.useful(small))
        nim = {**role, 'route': {**route, 'adapter': 'nvidia_nim'}}
        ok('useful the host cap on one request wins too', r.useful(nim) == min(32000 - out, 25000), r.useful(nim))
    attempt('useful the check ran', useful)

# ------------------------------------------------------------------ handover (A4)
if section('handover'):
    def handover():
        room, _ = world('handover')
        r = runner.Runner(room, 'ARCH', complete=lambda *a, **k: reply('task T1 half done, #4 decided'))
        role = runner.roles(room)['ARCH']
        h = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'start'}]
        for i in range(30):
            h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', {}, i)]})
            h.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': f'answer {i} ' + 'y' * 3000})
        new = r.handover(role, h)
        ok('handover a planned one keeps its last turns word for word', len(new) > 2 and new[-1] == h[-1] and new[2]['role'] == 'assistant', [m['role'] for m in new][:4])
        k = new[1]['content'].split('chat_expand ')[1].split(',')[0]
        ok('handover the rest goes to the archive, named in the new history', 'answer 3 ' in compress.expand(room, k) and k in (runner.roles(room)['ARCH'].get('archived') or []), new[1]['content'][-200:])
        full = r.handover(role, h, full=True)
        ok('handover after the host refused the size keeps no tail', len(full) == 2, len(full))
    attempt('handover the check ran', handover)

# ------------------------------------------------------------------ recall (I6)
if section('recall'):
    def recall():
        room, route = world('recall')
        big = {**route, 'adapter': 'gemini', 'model_id': 'g/big', 'ctx': 1_000_000}
        catalog.save({'updated': 1, 'providers': {}, 'models': [{'canonical': 'm', 'name': 'M', 'routes': [route], 'aa': 40.0, 'strengths': []},
                                                                {'canonical': 'g', 'name': 'G', 'routes': [big], 'aa': 40.0, 'strengths': []}]})
        k = compress.keep(room, '[e7] the build failed on line 42 of parser.py', 'summary')
        seen = []
        got = context.recall(room, runner.roles(room)['ARCH'], {'question': 'where did the build fail?', 'ids': k},
                             complete=lambda p, m, msgs, **kw: seen.append(msgs) or reply('line 42 of parser.py, [e7]'))
        ok('recall the librarian reads the archive and answers with the tags', 'line 42' in got and 'parser.py' in seen[0][1]['content'], (got, seen))
        ok('recall the librarian is the large window, not the role\'s own host', seen and 'gemini' in got, got)
        ok('recall without ids says how to ask', 'give a question' in context.recall(room, {}, {'question': 'x'}))
        catalog.save({'updated': 1, 'providers': {}, 'models': [{'canonical': 'm', 'name': 'M', 'routes': [route], 'aa': 40.0, 'strengths': []}]})
        ok('recall with no large window free it says so instead of failing on the role\'s host', 'no free model' in context.recall(room, runner.roles(room)['ARCH'], {'question': 'q', 'ids': k}, complete=lambda *a, **kw: 1 / 0))
    attempt('recall the check ran', recall)

# ------------------------------------------------------------------ review: one check per finding of REVISIONE-FABLE.md
if section('review'):
    def review():
        # 3: a collapse summary rides along through the address pass
        h = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'start'}]
        for i in range(4):
            h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', {}, i)]})
            body = '\n'.join(f'--- #{10 * i + k} 10:0{k}:00+0100 A:\n' + 'parola ' * 60 for k in range(3))
            h.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': body})
        h[3]['content'] += '\n[e3..e5 compressed: SUMMARY-KEEP-ME (originals: chat_expand 0123456789ab)]'
        new, _ = context.address(h)
        ok('review 3 the address pass keeps a collapse summary word for word', 'SUMMARY-KEEP-ME' in new[3]['content'] and '0123456789ab' in new[3]['content'], new[3]['content'][-160:])
        # 5: a history with one turn is never touched
        one = h[:4]
        ok('review 5 with fewer than two turns nothing is shortened', context.address(one)[1] == 0)
        # 6: a notebook write is not a newer read
        nb = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'start'},
              {'role': 'assistant', 'content': None, 'tool_calls': [call('notebook', {}, 1)]}, {'role': 'tool', 'tool_call_id': 'c1', 'content': 'my notes ' * 50},
              {'role': 'assistant', 'content': None, 'tool_calls': [call('notebook', {'text': 'x'}, 2)]}, {'role': 'tool', 'tool_call_id': 'c2', 'content': 'noted'}]
        nb += [{'role': 'assistant', 'content': 'a'}, {'role': 'user', 'content': 'b'}, {'role': 'assistant', 'content': 'c'}, {'role': 'user', 'content': 'd'}]
        ok('review 6 a notebook read is not replaced by a later write', context.address(nb)[0][3]['content'].startswith('my notes'))
        # 22: the lead's message stays, the room's notices stay
        lead = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'start'},
                {'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', {}, 1)]},
                {'role': 'tool', 'tool_call_id': 'c1', 'content': '--- #4 10:00:00+0100 LEAD:\n' + 'ordine importante ' * 15 + '\n--- #5 10:01:00+0100 A:\n' + 'chiacchiera ' * 40 + '\n*** MESSAGE OF THE LEAD: answer first ***'}]
        lead += [{'role': 'assistant', 'content': 'a'}, {'role': 'user', 'content': 'b'}, {'role': 'assistant', 'content': 'c'}, {'role': 'user', 'content': 'd'}]
        got = context.address(lead, {'LEAD', 'USER'})[0][3]['content']
        ok('review 22 the lead keeps its words and the notices stay', got.count('ordine importante') >= 10 and '*** MESSAGE OF THE LEAD' in got, got)
        # 2: a text-only turn with a task taken gets one nudge, then waits with no request
        room, _ = world('nudge')
        chat.Board(room).add('LEAD', 'parse the logs') if hasattr(chat.Board(room), 'add') else None
        b = chat.Board(room)
        try:
            b.change(lambda bd: bd['tasks'].append({'id': 'T1', 'title': 'x', 'owner': 'ARCH', 'state': 'taken', 'ts': time.time(), 'files': []}) or 'ok')
        except Exception:
            pass
        asked = []
        r = runner.Runner(room, 'ARCH', complete=lambda *a, **k: asked.append(1) or reply('now I read the file'))
        runner._write(runner._history_path(room, 'ARCH'), [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'start'}, {'role': 'assistant', 'content': 'now I read'}])
        holds = any(t.get('owner') == 'ARCH' and t.get('state') == 'taken' for t in chat.Board(room).load()['tasks'])
        for _ in range(3):
            r.step(runner.roles(room)['ARCH'])
        ok('review 2 a role that holds a task gets one nudge, then waits for free', holds and asked == [1], (holds, asked))
        # 7: a chat_wait the model calls itself costs no request while nothing comes
        room, _ = world('selfwait')
        calls_ = []

        def fake(provider, model, msgs, tools=None, **kw):
            calls_.append(1)
            return reply(calls=[call('chat_wait', {'timeout': 540}, len(calls_))]) if len(calls_) == 1 else reply('done')
        r = runner.Runner(room, 'ARCH', complete=fake)
        threading.Timer(1.5, lambda: room.append('A', '@ARCH here it is')).start()
        r.step(runner.roles(room)['ARCH'])
        h2 = json.loads(runner._history_path(room, 'ARCH').read_text(encoding='utf-8'))
        ok('review 7 the harness waits for the message inside the tool call: one request, the message as the answer', calls_ == [1] and 'here it is' in h2[-1]['content'], (calls_, h2[-1]))
        # 14: two collapses in one turn count the role once and keep both archive ids
        room, _ = world('twice', ctx=16000)
        rr = runner.Runner(room, 'ARCH', complete=None)
        hh = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '[e1] start'}]
        for i in range(2, 12):
            hh.append({'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', {}, i)]})
            hh.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': f'[e{i}] ' + ' '.join(f'w{j}' for j in range(140))})
        hh.append({'role': 'assistant', 'content': None, 'tool_calls': [call('context_collapse', {}, 90), call('context_collapse', {}, 91)]})
        before = dict(context.stats().get('m') or {})
        role = runner.roles(room)['ARCH']
        small = runner.tokens(hh) // 2                    # a budget the history fills twice over: both collapses are over 50%
        hh, _ = rr.collapse(role, hh, {'from': 'e2', 'to': 'e4', 'summary': 'first'}, small, 'm')
        role = runner.roles(room)['ARCH']
        hh, _ = rr.collapse(role, hh, {'from': 'e6', 'to': 'e8', 'summary': 'second'}, small, 'm')
        after = context.stats().get('m') or {}
        ok('review 14 two collapses: the role counted once, both archive ids kept', after.get('roles_collapsing', 0) - before.get('roles_collapsing', 0) == 1
           and len(runner.roles(room)['ARCH'].get('archived') or []) == 2, (after, runner.roles(room)['ARCH'].get('archived')))
        # 12: an archived range reopened whole is cut to a fifth of the budget
        # 19: chapter authors are the room's agents still there
        room, _ = world('authors')
        chat.write_atomic(room.dir / 'roster.json', json.dumps({'A': 'abcdef0123456789'}))
        for who, text in (('A', 'one'), ('ARCH', 'two'), ('GONE', 'three')):
            room.append(who, text)
        p = subprocess.run([sys.executable, '-X', 'utf8', str(HERE / 'chat.py'), 'chapter', 'make', '1', '3', 'summary', '--room', str(room.dir), '--as', 'LEAD'],
                           capture_output=True, text=True, timeout=120)
        c = chat.chapters(room)[0]
        ok('review 19 a spawn role and an agent that left are not asked; the command comes with its path', c['authors'] == ['A'] and 'chat.py' in room.messages()[-1]['text'], (c, p.stderr[-200:]))
    attempt('review the check ran', review)

# ------------------------------------------------------------------ checks (I3, B2, C2)
if section('checks'):
    def checks():
        room, _ = world('checks')
        aid = 'abcdef0123456789'
        room.save_roster({'ARCH': aid}) if hasattr(room, 'save_roster') else chat.write_atomic(room.dir / 'roster.json', json.dumps({'ARCH': aid}))
        t = Path(CFG) / 'projects' / 'p' / 's' / 'subagents' / f'agent-{aid}.jsonl'
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(json.dumps({'type': 'assistant', 'message': {'id': 'm', 'usage': {'input_tokens': 1, 'cache_read_input_tokens': 100000}}}) + '\n', encoding='utf-8')
        old = time.time() - 7200
        os.utime(t, (old, old))
        keys_ = [k for k, _ in chat.failures(room)]
        ok('checks an agent idle past its cache with 100k of context is rotated, not resumed', 'dead:ARCH' in keys_, keys_)
        st = room.dir / 'notes' / 'ARCH.state.md'
        st.parent.mkdir(exist_ok=True)
        st.write_text('goal: x', encoding='utf-8')
        p = subprocess.run([sys.executable, '-X', 'utf8', str(HERE / 'chat.py'), 'notebook', '--fresh', '--room', str(room.dir), '--as', 'ARCH'],
                           capture_output=True, text=True, timeout=120)
        keys_ = [k for k, _ in chat.failures(room)]
        ok('checks notebook --fresh tells the lead', p.returncode == 0 and any(k.startswith('fresh:ARCH:') for k in keys_), (p.stdout, p.stderr[-300:], keys_))
        d = chat.lead_draft(room)
        ok('checks without a LEAD.md the draft is rebuilt from the recap', d and d.exists() and 'Test' in d.read_text(encoding='utf-8'), d)
        (room.dir / 'LEAD.md').write_text('mine', encoding='utf-8')
        ok('checks a fresh LEAD.md needs no draft', chat.lead_draft(room) is None)
    attempt('checks the check ran', checks)

# ------------------------------------------------------------------ chapter (I2)
if section('chapter'):
    def chapter():
        room, _ = world('chapter')
        chat.write_atomic(room.dir / 'roster.json', json.dumps({'A': 'abcdef0123456789', 'ARCH': 'bcdef0123456789a'}))
        for who, text in (('A', 'I take the parser'), ('ARCH', 'I take the tests'), ('A', 'decided: parser first')):
            room.append(who, text)
        run = lambda *w, who='LEAD': subprocess.run([sys.executable, '-X', 'utf8', str(HERE / 'chat.py'), 'chapter', *w, '--room', str(room.dir), '--as', who],
                                                    capture_output=True, text=True, timeout=120)
        p = run('make', '1', '3', 'A parser, ARCH tests, #3 parser first')
        msg = room.messages()[-1]
        ok('chapter make tags the authors of the stretch', p.returncode == 0 and '@A' in msg['text'] and '@ARCH' in msg['text'], (p.stdout, p.stderr[-200:]))
        run('ok', 'S1', who='A')
        ok('chapter one answer of two: still in review', chat.chapters(room)[0]['state'] == 'review')
        run('fix', 'S1', 'tests with pytest', who='ARCH')
        c = chat.chapters(room)[0]
        ok('chapter all authors answered: frozen, with the fix', c['state'] == 'frozen' and 'pytest' in chat.chapter_text(c), c)
        ok('chapter recap reads it', any('S1 #1-#3' in x for x in chat.chapter_lines(room)))
        p = run('make', '2', '4', 'overlap')
        ok('chapter an overlapping stretch is refused', p.returncode != 0, p.stdout)
    attempt('chapter the check ran', chapter)

print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
