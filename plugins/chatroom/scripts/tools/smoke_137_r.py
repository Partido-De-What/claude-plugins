"""1.3.7 round 2, RUOLI: what a spawn role does when a call goes wrong or goes round in circles (spawn/runner.py).
S3/D3 a refused request does not run the role over every host; S6 a role that repeats one call is told, handed over, then stopped;
S8 the context is measured from the tokens the host declared; S9/D8 a handover that fails does not kill the role, and there is a
ceiling of handovers in a row; S4 a stalled stream changes host; C2 a long wait is not waited when another host is free.
Each check builds its own room in a temporary config dir. Nothing waits a fixed time: a check waits for the role's state, and the
only timers are guards that fail a check that would otherwise hang.
Run: python -X utf8 smoke_137_r.py [section ...]    (sections: w s3 s6 s8 s9 s4 c2; none = all)
SMOKE_SCRIPTS=DIR runs it against another copy of the scripts (the 1.3.6 one, to see the checks of the defects fail first)."""
import atexit
import shutil
import copy
import json
import os
import random
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(os.environ.get('SMOKE_SCRIPTS') or Path(__file__).resolve().parent.parent)
sys.path.insert(0, str(HERE))
CFG = tempfile.mkdtemp(prefix='s137r_')
atexit.register(__import__('_cleanup').rmtree, CFG)   # 1.4.3 I1: the folder goes at the end, also when the test fails
os.environ['CLAUDE_CONFIG_DIR'] = CFG
os.environ['HOME'] = os.environ['USERPROFILE'] = CFG      # the catalog and the keys are read from here: never the real ones
import chat  # noqa: E402
from spawn import errors, keys, runner  # noqa: E402
from spawn.catalog import catalog  # noqa: E402

fails = 0
WANT = set(sys.argv[1:])
HOSTS = ('open_router', 'kilo', 'groq', 'cerebras')
keys.load = lambda provider: {'key': 'k', 'extra': None}


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  <- {info}'), flush=True)
    fails += 0 if cond else 1


def section(name):
    return not WANT or name in WANT


def attempt(name, fn):
    """a check that runs code: an exception (a function the 1.3.6 scripts do not have) fails the check instead of ending the run"""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        ok(name, False, f'{type(exc).__name__}: {exc}')


def until(cond, what, secs=30):
    """waits for the event (the role's state, a counter) and fails after secs: a guard, not a pause"""
    end, gate = time.time() + secs, threading.Event()
    while not cond():
        if time.time() > end:
            raise AssertionError(f'never happened: {what}')
        gate.wait(0.01)


def world(name, hosts=3, ctx=100000, lang='en'):
    room = chat.Room(Path(tempfile.mkdtemp(prefix=f's137r_{name}_')) / 'room')
    room.dir.mkdir()
    room.save_config({'topic': 't', 'title': 'Test', 'participants': ['A'], 'lang': lang, 'user_name': 'USER',
                      'self_names': ['LEAD'], 'heartbeat': 120})
    routes = [{'adapter': a, 'model_id': f'x/{a}', 'ctx': ctx, 'free': True, 'tools': True, 'ping': {'ok': True, 'ms': 10 + i}}
              for i, a in enumerate(HOSTS[:hosts])]
    catalog.save({'updated': 1, 'providers': {}, 'models': [{'canonical': 'm', 'name': 'M', 'routes': routes, 'aa': 40.0, 'strengths': []}]})
    return room, routes


def make_role(room, name, route, **extra):
    """a role of the room without its thread: the check drives it (step, fail) or starts the Runner itself"""
    room.edit_config(lambda c: c.setdefault('participants', []).append(name))

    def write():
        rs = runner.roles(room)
        rs[name] = {'name': name, 'mission': 'm', 'canonical': 'm', 'route': route, 'tools': [], 'effort': None, 'state': 'service',
                    'tried': [], 'usage': {}, **extra}
        runner._write(runner._dir(room) / 'roles.json', rs)
    room.locked(write)


def reply(text=None, calls=(), prompt=10):
    calls = list(calls)
    return {'message': {'role': 'assistant', 'content': text, **({'tool_calls': calls} if calls else {})}, 'text': text or '',
            'reasoning': '', 'tool_calls': calls, 'finish': 'stop', 'usage': {'prompt_tokens': prompt, 'completion_tokens': 3}}


def call(name='chat_read', args='{}', i=1):
    return {'id': f'c{i}', 'type': 'function', 'function': {'name': name, 'arguments': args}}


def say_of(room, name, needle):
    return [m for m in room.messages() if m['from'] == name and needle in m['text']]


def run_role(room, name, fake, box, done):
    """the Runner thread of a role, until done() or the guard; returns the runner (stopped and joined)"""
    r = runner.Runner(room, name, fake)
    box['r'] = r
    r.start()
    try:
        until(lambda: done() or r.stop.is_set(), 'the role did not reach its end')
    finally:
        r.stop.set()
        r.wake.set()
        r.join(10)
    return r


def role_of(room, name='ARCH'):
    """the role's file read under the room's lock: a read beside the thread's os.replace is a PermissionError on Windows"""
    return room.locked(lambda: runner.roles(room).get(name) or {})


def with_tool(fn):
    """the role's tools answer with fn(call): the room's real tools are not the check's business"""
    real, runner.run_tool = runner.run_tool, (lambda room, role, c, stop: fn(c))
    return real


# ------------------------------------------------------------------------------------------------ S3 / D3: a refused request
if section('w'):
    def w():
        # Windows refuses the swap while another process has the file open: the write tries again, the role does not die
        path, real, tries = Path(CFG) / 'held.json', os.replace, []

        def held(a, b):
            tries.append(1)
            if len(tries) < 3:
                raise PermissionError(5, 'held')
            return real(a, b)
        os.replace = held
        try:
            runner._write(path, {'a': 1})
        finally:
            os.replace = real
        ok('W a role file held open for a moment is written at a later try', json.loads(path.read_text(encoding='utf-8')) == {'a': 1}, len(tries))
    attempt('W the check ran', w)

if section('s3'):
    REFUSED = 'messages.3: tool message without a call is invalid'

    def s3_all():
        room, routes = world('s3a')
        make_role(room, 'ARCH', routes[0])
        box, mains, notes = {}, [], []

        def fake(provider, model, msgs, tools=None, **kw):
            if tools is None:
                notes.append(provider)
                return reply('notes')
            mains.append(provider)
            if len(mains) >= 12:
                box['r'].stop.set()
            raise errors.ProviderError('bad_request', 400, None, REFUSED)
        run_role(room, 'ARCH', fake, box, lambda: role_of(room).get('state') == 'stopped')
        role = runner.roles(room)['ARCH']
        ok('S3 D3 a 400 on the request itself: not one change of door', not say_of(room, 'ARCH', 'change of door'), [m['text'] for m in room.messages()][-4:])
        ok('S3 the history is cleaned once (one handover), then the role stops and says the request was refused',
           role['state'] == 'stopped' and role['error'] == 'bad_request' and len(notes) == 1 and len(mains) == 2 and say_of(room, 'ARCH', 'refused'),
           (role['state'], role.get('error'), len(notes), len(mains)))
        ok('S3 the other hosts are untouched', role['route'] == routes[0] and role['tried'] == [], (role['route']['adapter'], role['tried']))

        # a 400 that is the host's own (not about the request): the old road, another host first
        room, routes = world('s3b')
        make_role(room, 'ARCH', routes[0])
        box, mains = {}, []

        def fake2(provider, model, msgs, tools=None, **kw):
            mains.append(provider)
            if len(mains) >= 12:
                box['r'].stop.set()
            raise errors.ProviderError('bad_request', 400, None, 'this endpoint is not enabled for the project')
        run_role(room, 'ARCH', fake2, box, lambda: role_of(room).get('state') == 'stopped')
        ok('S3 a 400 that is not about the request keeps the road of today: the other hosts one by one, then stopped',
           runner.roles(room)['ARCH']['state'] == 'stopped' and len(say_of(room, 'ARCH', 'change of door')) == 2 and len(mains) == 3, (runner.roles(room)['ARCH']['state'], len(mains)))

        # the cleaned history works: the role goes on and the count starts again
        room, routes = world('s3c')
        make_role(room, 'ARCH', routes[0])
        box, mains, notes = {}, [], []
        real = with_tool(lambda c: 'nothing new')

        def fake3(provider, model, msgs, tools=None, **kw):
            if tools is None:
                notes.append(1)
                return reply('notes')
            mains.append(len(msgs))
            if len(mains) == 1:
                raise errors.ProviderError('bad_request', 400, None, 'messages.3: tool message without a matching tool call')
            box['r'].stop.set()
            return reply(calls=[call()])
        try:
            run_role(room, 'ARCH', fake3, box, lambda: False)
        finally:
            runner.run_tool = real
        role = runner.roles(room)['ARCH']
        ok('S3 after the handover the request goes through, on the same host: in service, and a later refusal gets its own handover',
           role['state'] == 'service' and role['route'] == routes[0] and len(notes) == 1 and len(mains) == 2 and not role.get('refused'),
           (role['state'], role['route']['adapter'], notes, mains, role.get('refused')))
        pe = lambda body, status=400: runner.request_refused(errors.ProviderError('bad_request', status, None, body))
        wrap = lambda msg, **more: json.dumps({'error': {'message': msg, 'type': 'invalid_request_error', 'param': 'messages', **more}})
        ok('S3 request_refused: only the words of a request that is wrong, read from the message of the body (its type and keys say nothing):'
           ' a tool message without its call, plain or in a JSON body, a named parameter',
           pe('messages.3: tool message without a matching tool call') and pe(wrap('messages.3: tool message without a matching tool call'))
           and pe("Invalid parameter: 'tools'") and pe(wrap("roles must alternate between user and assistant")), '')
        ok('S3 request_refused: the four bodies of LEAD #70, every one an invalid_request_error with param messages, belong to the host: change host',
           not any(pe(wrap(m)) for m in ('The model is temporarily disabled for maintenance', 'Developer instruction is too long for this deployment',
                                         'Organization has been restricted'))
           and not pe(json.dumps({'error': {'message': 'Provider returned error', 'code': 400, 'metadata': {'raw': 'invalid_request_error'}}}))
           and not pe(wrap('Provider returned error')), '')
        ok('S3 request_refused: not a 422 by itself, not an auth error, not one that says the host does not support or allow something',
           not pe('', 422) and not runner.request_refused(errors.ProviderError('auth', 401)) and not pe('endpoint not enabled')
           and not pe('Unsupported parameter: reasoning_effort') and not pe('this model does not support tool calling')
           and not pe(wrap('messages.3: tool message without a matching tool call is not supported by this deployment')), '')
    attempt('S3 the check ran', s3_all)

# ------------------------------------------------------------------------------------------------ S6: the same call again and again
if section('s6'):
    def s6():
        room, routes = world('s6')
        make_role(room, 'ARCH', routes[0])
        box, n, notice, handovers = {}, {'main': 0}, [], []
        real = with_tool(lambda c: 'nothing new')

        def fake(provider, model, msgs, tools=None, **kw):
            if tools is None:
                handovers.append(n['main'])
                return reply('notes')
            n['main'] += 1
            if 'same answer' in str(msgs[-1].get('content')) and msgs[-1]['role'] == 'user':
                notice.append(n['main'])
            if n['main'] >= 60:
                box['r'].stop.set()                                     # guard: without a brake it would go on while the quota lasts
            return reply(calls=[call('chat_read', '{"focus": true}', n['main'])])
        try:
            run_role(room, 'ARCH', fake, box, lambda: role_of(room).get('state') == 'stopped')
        finally:
            runner.run_tool = real
        role = runner.roles(room)['ARCH']
        ok('S6 the same call with the same result: the role is told after 6 calls (the 7th sees the notice)', notice[:1] == [7], notice)
        ok('S6 the second time it hands over (after call 12), the third time it stops (call 18) with the loop as the reason',
           handovers == [12] and n['main'] == 18 and role['state'] == 'stopped' and role['error'] == 'loop' and say_of(room, 'ARCH', 'repeats'),
           (handovers, n['main'], role['state'], role.get('error')))

        room, routes = world('s6b')
        make_role(room, 'ARCH', routes[0])
        box, n, notice = {}, {'main': 0}, []
        real = with_tool(lambda c: f'new message {random.random()}')

        def fake2(provider, model, msgs, tools=None, **kw):
            n['main'] += 1
            if msgs[-1]['role'] == 'user' and 'same answer' in str(msgs[-1].get('content')):
                notice.append(n['main'])
            if n['main'] >= 30:
                box['r'].stop.set()
            return reply(calls=[call('chat_read', '{"focus": true}', n['main'])])
        try:
            run_role(room, 'ARCH', fake2, box, lambda: False)
        finally:
            runner.run_tool = real
        ok('S6 the same call with a different result every time is no loop: 30 calls, no notice, still in service',
           not notice and runner.roles(room)['ARCH']['state'] == 'service' and n['main'] == 30, (notice, n['main']))

        r = runner.Runner(room, 'ARCH', None)
        slow = [r.repeats(call('chat_wait', '{"timeout": 540}'), 'nothing new', 540) for _ in range(12)]
        ok('S6 a call that waited (chat_wait answered after its wait) did not burn the quota: never counted', not any(slow), slow)
    attempt('S6 the check ran', s6)

# ------------------------------------------------------------------------------------------------ S8: the context from the real tokens
if section('s8'):
    def s8():
        rnd = random.Random(7)
        word = lambda: ''.join(rnd.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(rnd.randint(3, 9)))
        text = lambda n: ' '.join(word() for _ in range(n))
        start = text(2620)
        chunks = [text(700) for _ in range(40)]

        def case(factor, steps=10):
            """steps of a role whose host counts factor times what we estimate (None: it declares nothing); the steps where it handed over"""
            room, routes = world('s8', hosts=2, ctx=32768)
            make_role(room, 'ARCH', routes[0])
            r = runner.Runner(room, 'ARCH', None)
            cut, k = [], {'i': 0}

            def fake(provider, model, msgs, tools=None, **kw):
                if tools is None:
                    cut.append(k['i'])
                    return reply('notes', prompt=0)
                return reply(calls=[call('chat_read', '{}', k['i'])], prompt=int(factor * runner.tokens(msgs)) if factor else 0)
            r.complete = fake
            r.save([{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': start}])
            real = with_tool(lambda c: chunks[k['i']])
            try:
                for i in range(1, steps + 1):
                    k['i'] = i
                    r.step(runner.roles(room)['ARCH'])
            finally:
                runner.run_tool = real
            return cut
        est = runner.tokens([{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': start}])
        ok('S8 the check starts from a history of about 9000 estimated tokens in a 32768 window', 7500 < est < 11500, est)
        guess, exact, wide = case(None), case(1.0), case(2.7)
        ok('S8 a host that declares 24000 tokens where we estimate 9000: the role hands over at step 2, before the window is full', wide[:1] and wide[0] <= 3, (wide, guess))
        ok('S8 a host that declares nothing: the estimate decides as today', guess and guess[0] >= 5, guess)
        ok('S8 a host that declares what we estimate: the handover comes at the same step as the estimate gives', exact[:1] == guess[:1], (exact, guess))
        ok('S8 after a handover the old count is not used again: no second handover in the two steps that follow', len(wide) == 1 or wide[1] - wide[0] > 2, wide)

        room, routes = world('s8r', hosts=2, ctx=32768)
        make_role(room, 'ARCH', routes[0])
        r, cut, k = runner.Runner(room, 'ARCH', None), [], {'i': 0}

        def fake2(provider, model, msgs, tools=None, **kw):
            if tools is None:
                cut.append(k['i'])
                return reply('notes', prompt=0)
            return reply(calls=[call('chat_read', '{}', k['i'])], prompt=int(2.7 * runner.tokens(msgs)))
        r.complete = fake2
        r.save([{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': start}])
        real = with_tool(lambda c: chunks[k['i']])
        try:
            k['i'] = 1
            r.step(runner.roles(room)['ARCH'])
            runner.update(room, 'ARCH', route=routes[1])                 # another host: its tokens are not the old host's
            k['i'] = 2
            r.step(runner.roles(room)['ARCH'])
        finally:
            runner.run_tool = real
        ok('S8 another host after a change of door: the count of the old host is dropped, the estimate decides', cut == [], cut)
    attempt('S8 the check ran', s8)

# ------------------------------------------------------------------------------------------------ S9 / D8: a handover that fails
if section('s9'):
    def s9():
        def history(room, pairs=12, size=5000):
            rnd = random.Random(3)
            h = [{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': 'start'}]
            for i in range(pairs):
                h.append({'role': 'assistant', 'content': None, 'tool_calls': [call('chat_read', '{}', i)]})
                h.append({'role': 'tool', 'tool_call_id': f'c{i}', 'content': ''.join(rnd.choice('abcdefghij klmnop') for _ in range(size))})
            runner._write(runner._history_path(room, 'ARCH'), h)

        # (a) a handover that is too big for the host: a shorter tail, not a dead role
        room, routes = world('s9a')
        make_role(room, 'ARCH', routes[0])
        history(room)
        box, mains, notes = {}, [], []
        real = with_tool(lambda c: 'nothing new')

        def fake(provider, model, msgs, tools=None, **kw):
            if tools is None:
                notes.append(len(json.dumps(msgs)))
                if notes[-1] > 20000:
                    raise errors.ProviderError('context', 400, None, 'too big')
                return reply('task T3 half done')
            mains.append(len(msgs))
            if len(mains) == 1:
                raise errors.ProviderError('context', 400, None, 'too big')
            box['r'].stop.set()
            return reply(calls=[call()])
        try:
            run_role(room, 'ARCH', fake, box, lambda: role_of(room).get('state') == 'stopped')
        finally:
            runner.run_tool = real
        role = runner.roles(room)['ARCH']
        ok('S9 D8 the handover asked of a host that holds 20 KB: a shorter tail, tool answers cut, and the role goes on',
           role['state'] == 'service' and 'task T3' in (role.get('handover') or '') and mains[1:] == [2], (role['state'], role.get('error'), notes, mains))

        # (b) a window that never holds the role: 3 handovers in a row, then it stops, with context as the reason
        room, routes = world('s9b')
        make_role(room, 'ARCH', routes[0])
        box, mains, notes = {}, [], []

        def fake2(provider, model, msgs, tools=None, **kw):
            if tools is None:
                notes.append(1)
                if len(notes) >= 20:
                    box['r'].stop.set()
                return reply('notes')
            mains.append(1)
            raise errors.ProviderError('context', 400, None, 'the prompt alone is over the window')
        run_role(room, 'ARCH', fake2, box, lambda: role_of(room).get('state') == 'stopped')
        role = runner.roles(room)['ARCH']
        ok('S9 D8 a host that always says context: 3 handovers, none of them worked, then stopped with context',
           len(notes) == 3 and role['state'] == 'stopped' and role['error'] == 'context' and say_of(room, 'ARCH', 'context'), (len(notes), role['state'], role.get('error')))

        # (c) a handover that cannot be written at all: it says so, keeps the history, and does not raise
        room, routes = world('s9c')
        make_role(room, 'ARCH', routes[0])
        history(room, pairs=2, size=200)
        box, notes = {}, []

        def fake3(provider, model, msgs, tools=None, **kw):
            if tools is None:
                notes.append(len(msgs))
                if len(notes) >= 30:
                    box['r'].stop.set()
            raise errors.ProviderError('context', 400, None, 'over the window')
        run_role(room, 'ARCH', fake3, box, lambda: role_of(room).get('state') == 'stopped')
        role = runner.roles(room)['ARCH']
        ok('S9 a handover that fails twice (the shorter tail too) says "handover failed" in the room and leaves the history as it was',
           say_of(room, 'ARCH', 'handover failed') and len(runner._history_path(room, 'ARCH').read_text(encoding='utf-8')) > 800
           and len(notes) == 6 and role['state'] == 'stopped', (len(notes), role['state'], role.get('error')))

        r = runner.Runner(room, 'ARCH', None)
        h = [{'role': 'system', 'content': 's'}] + [{'role': 'user', 'content': 'u ' * 4000}] * 12
        short = r.tail(h, 100000)
        ok('S9 the tail is cut by tokens, not by number: 12 messages of 4000 words are not all kept, and the system message stays',
           short[0] == h[0] and 1 < len(short) < len(h), len(short))
    attempt('S9 the check ran', s9)

# ------------------------------------------------------------------------------------------------ S4 and C2: a stalled stream, a long wait
# They ask the provider layer of QUOTA (q137: the stall kind, recovery.complete(max_wait=, stall=)): without it there is nothing to ask
from spawn.providers import openai_compat, recovery  # noqa: E402
from spawn import limiter as limiter_mod  # noqa: E402
LAYER = 'stall' in errors.KINDS and 'max_wait' in recovery.complete.__code__.co_varnames


def two_hosts(name, hosts=2):
    room, routes = world(name, hosts=hosts)
    make_role(room, 'ARCH', routes[0])
    return room, routes


def real_complete(lim, chat_fake):
    """the Runner's complete: the real recovery.complete and a real Limiter, the host's answer faked at openai_compat.chat"""
    def complete(provider, model, msgs, **kw):
        real, openai_compat.chat = openai_compat.chat, chat_fake
        try:
            return recovery.complete(provider, model, msgs, key='k', limiter=lim, **kw)
        finally:
            openai_compat.chat = real
    return complete


def step_error(r, room):
    try:
        r.step(runner.roles(room)['ARCH'])
    except errors.ProviderError as e:
        return e


if section('c2'):
    def c2():
        if not LAYER:
            print('SKIP C2 needs the provider layer of q137 (max_wait, stall): run it on the merge, or with SMOKE_SCRIPTS on a copy that has both')
            return
        room, routes = two_hosts('c2')
        seen = []
        r = runner.Runner(room, 'ARCH', lambda provider, model, msgs, **kw: seen.append(kw) or reply('x'))
        r.call(runner.roles(room)['ARCH'], [{'role': 'user', 'content': 'q'}])
        ok('C2 a role that has another host asks for the 10 s switch and the stall control: max_wait and stall go to the provider layer',
           seen[0].get('max_wait') == runner.RATE_SWITCH == 10.0 and seen[0].get('stall') == runner.STALL == (180.0, 300.0), seen[0])
        solo, routes = two_hosts('c2solo', hosts=1)
        seen.clear()
        r = runner.Runner(solo, 'ARCH', lambda provider, model, msgs, **kw: seen.append(kw) or reply('x'))
        r.call(runner.roles(solo)['ARCH'], [{'role': 'user', 'content': 'q'}])
        ok('C2 a role with no other host waits as it did: no max_wait, no stall in the call', 'max_wait' not in seen[0] and 'stall' not in seen[0], seen[0])

        lim, asked = limiter_mod.Limiter(), []

        def chat_fake(provider, model, msgs, **kw):
            asked.append(provider)
            if provider == 'open_router':
                raise errors.ProviderError('rate_limit', 429, 30.0, 'slow down, 30 s')
            return reply(calls=[call()])
        room, routes = two_hosts('c2b')
        r = runner.Runner(room, 'ARCH', real_complete(lim, chat_fake))
        timer = threading.Timer(5, r.stop.set)         # guard: the wait of 30 s the host asked would end here, as a 'stopped'
        timer.daemon = True
        timer.start()
        got = step_error(r, room)
        timer.cancel()
        ok('C2 a host that asks 30 s while another is free: the error comes at once, the host is out for that long, no wait',
           got is not None and got.kind == 'rate_limit' and got.retry_after == 30.0 and lim.is_out('open_router', 'x/open_router') and not r.stop.is_set(),
           (got and got.kind, r.stop.is_set()))
        r.fail(runner.roles(room)['ARCH'], got)
        real = with_tool(lambda c: 'nothing new')
        try:
            r.step(runner.roles(room)['ARCH'])
        finally:
            runner.run_tool = real
        role = runner.roles(room)['ARCH']
        ok('C2 the role went to the other host and its next step ran there', role['route']['adapter'] == 'kilo' and asked == ['open_router', 'kilo'], (role['route']['adapter'], asked))
    attempt('C2 the check ran', c2)

if section('s4'):
    def s4():
        if not LAYER:
            print('SKIP S4 needs the provider layer of q137 (the stall kind): run it on the merge')
            return
        seen, lim = [], limiter_mod.Limiter()

        def chat_fake(provider, model, msgs, **kw):
            seen.append((provider, kw.get('stall')))
            if provider == 'open_router':
                raise errors.ProviderError('stall', None, None, 'no byte after the stream opened')
            return reply(calls=[call()])
        room, routes = two_hosts('s4')
        r = runner.Runner(room, 'ARCH', real_complete(lim, chat_fake))
        got = step_error(r, room)
        ok('S4 a role with another host asks for the stall control: the stream is left when it says nothing', seen[:1] == [('open_router', runner.STALL)], seen)
        r.fail(runner.roles(room)['ARCH'], got)
        role = runner.roles(room)['ARCH']
        ok('S4 a stalled stream changes host, with the usual notice',
           role['route']['adapter'] == 'kilo' and role['state'] == 'switch' and say_of(room, 'ARCH', 'change of door open_router'), (role['route']['adapter'], role['state']))
        solo, routes = two_hosts('s4solo', hosts=1)
        seen.clear()
        r = runner.Runner(solo, 'ARCH', real_complete(lim, chat_fake))
        got = step_error(r, solo)
        r.fail(runner.roles(solo)['ARCH'], got)
        ok('S4 with no other host there is no stall control (the long wait of today stays), and a stall that comes anyway ends in "no tokens", not a loop',
           seen == [('open_router', None)] and runner.roles(solo)['ARCH']['state'] == 'notokens', (seen, runner.roles(solo)['ARCH']['state']))
    attempt('S4 the check ran', s4)

print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
