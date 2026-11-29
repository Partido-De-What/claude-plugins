"""1.3.7, QUOTA: the host line, the request budget, the limiter defects, the account class, the catalog and the roles.
Each check builds its own folders in a temporary config dir. Nothing waits a fixed time: a check waits for an event, and the
only timers are guards that fail a check that would otherwise hang.
Run: python -X utf8 smoke_137_q.py [section ...]    (sections: q1 q2 q6 q7 q3 q4 q5 q8 q9 q10; none = all)
SMOKE_SCRIPTS=DIR runs it against another copy of the scripts (the 1.3.6 one, to see the checks of the defects fail first)."""
import contextlib
import io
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
CFG = tempfile.mkdtemp(prefix='s137q_')
os.environ['CLAUDE_CONFIG_DIR'] = CFG
os.environ.pop('CHATROOM_HOST_CAP', None)
from spawn import errors, limiter  # noqa: E402

fails = 0
WANT = set(sys.argv[1:])


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  <- {info}'), flush=True)
    fails += 0 if cond else 1


def section(name):
    return not WANT or name in WANT


def tmp(name):
    p = Path(tempfile.mkdtemp(prefix=f's137q_{name}_'))
    return p


def _run_catch(lim, fn, stop):
    try:
        lim.run('cohere', 'k', 'x', fn, stop)
        return 'ok'
    except errors.ProviderError as e:
        return e.kind


def guard(seconds, ev):
    """a timer that sets ev: the way a check that would hang fails instead"""
    t = threading.Timer(seconds, ev.set)
    t.daemon = True
    t.start()
    return t


class Flight:
    """how many requests are in flight at once, per host, and the most there ever were"""

    def __init__(self):
        self.lock = threading.Lock()
        self.now, self.most = {}, {}

    @contextlib.contextmanager
    def inside(self, host):
        with self.lock:
            self.now[host] = self.now.get(host, 0) + 1
            self.most[host] = max(self.most.get(host, 0), self.now[host])
        try:
            yield
        finally:
            with self.lock:
                self.now[host] -= 1


# ------------------------------------------------------------------------------------------------ Q1: the line of a host
if section('q1') and hasattr(limiter, 'HostSlots'):
    fl = Flight()
    lim = limiter.Limiter(slots=limiter.HostSlots(tmp('slots') / 's'))
    quiet = threading.Event()

    def req(host):
        with fl.inside(host):
            quiet.wait(0.01)                       # a request that takes a moment: the others would overlap if they could
            return 'ok'
    done = []
    ths = [threading.Thread(target=lambda i=i: done.append(lim.run('groq', 'k', f'm{i}', lambda: req('groq')))) for i in range(12)]
    [t.start() for t in ths]
    [t.join(60) for t in ths]
    ok('Q1 twelve models of one host (a limiter that counts per model) never have two requests in flight', fl.most.get('groq') == 1 and len(done) == 12, (fl.most, len(done)))

    a_in, b_in, gone = threading.Event(), threading.Event(), threading.Event()
    guard(30, gone)
    both = []

    def on_a():
        a_in.set()
        both.append(b_in.wait(20))
    def on_b():
        b_in.set()
        both.append(a_in.wait(20))
    ta = threading.Thread(target=lambda: lim.run('cerebras', 'k', 'm', on_a))
    tb = threading.Thread(target=lambda: lim.run('sambanova', 'k', 'm', on_b))
    ta.start(), tb.start(), ta.join(40), tb.join(40)
    ok('Q1 two different hosts are in flight together', both == [True, True], both)

    fl2 = Flight()
    two = limiter.Limiter(slots=limiter.HostSlots(tmp('slots2') / 's', cap=lambda h: 2))
    pair, results = threading.Event(), []

    def req2():
        with fl2.inside('h'):
            if fl2.now['h'] == 2:
                pair.set()
            results.append(pair.wait(20))
    ths = [threading.Thread(target=lambda i=i: two.run('groq', 'k', f'm{i}', req2)) for i in range(5)]
    [t.start() for t in ths]
    [t.join(60) for t in ths]
    ok('Q1 a cap of 2 lets two requests in flight, never three', fl2.most['h'] == 2 and len(results) == 5, (fl2.most, len(results)))

    # the host's turn: a request waiting in the line is told when it gets its turn, once
    turns, hold = [], threading.Event()
    one = limiter.Limiter(slots=limiter.HostSlots(tmp('slots3') / 's'))
    first_in = threading.Event()

    def long_one():
        first_in.set()
        hold.wait(20)
    t1 = threading.Thread(target=lambda: one.run('groq', 'k', 'a', long_one))
    t1.start()
    first_in.wait(20)
    t2 = threading.Thread(target=lambda: one.run('groq', 'k', 'b', lambda: 'x', on_turn=lambda: turns.append(time.monotonic())))
    t2.start()
    while one.slots.waiting('groq') < 1:
        threading.Event().wait(0.01)
    ok('Q1/Q2 on_turn is not called while the request waits in the line', turns == [], turns)
    hold.set()
    t1.join(20), t2.join(20)
    ok('Q1/Q2 on_turn is called once the request has its turn', len(turns) == 1, turns)

    # two real processes, one host: never two requests in flight in both together
    CHILD = '''
import os, sys, threading
sys.path.insert(0, sys.argv[1])
os.environ['CLAUDE_CONFIG_DIR'] = sys.argv[2]
from spawn import limiter
marker = sys.argv[3]
lim = limiter.Limiter(slots=limiter.HostSlots(limiter.slots_dir()))
quiet = threading.Event()
def req():
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        open(marker + '.violation', 'a').write('x')
        return 'v'
    quiet.wait(0.02)
    os.close(fd)
    os.remove(marker)
    return 'ok'
out = []
def work(i):
    for j in range(4):
        out.append(lim.run('groq', 'k', 'm%d_%d' % (i, j), req))
ths = [threading.Thread(target=work, args=(i,)) for i in range(3)]
[t.start() for t in ths]
[t.join() for t in ths]
print('done', out.count('ok'), out.count('v'))
'''
    marker = tmp('mark') / 'inflight'
    cfg = tmp('cfg')
    procs = [subprocess.Popen([sys.executable, '-c', CHILD, str(HERE), str(cfg), str(marker)], stdout=subprocess.PIPE, text=True) for _ in range(2)]
    outs = [p.communicate(timeout=120)[0].strip() for p in procs]
    ok('Q1 two real processes on one host: 24 requests, never two in flight', outs == ['done 12 0', 'done 12 0'] and not Path(str(marker) + '.violation').exists(), outs)

    # a process that dies holds nothing: the next one gets the slot
    HOLD = '''
import os, sys, time
sys.path.insert(0, sys.argv[1])
os.environ['CLAUDE_CONFIG_DIR'] = sys.argv[2]
from spawn import limiter
s = limiter.HostSlots(limiter.slots_dir())
s.acquire('groq')
print('in', flush=True)
time.sleep(600)
'''
    child = subprocess.Popen([sys.executable, '-c', HOLD, str(HERE), str(cfg)], stdout=subprocess.PIPE, text=True)
    held = child.stdout.readline().strip() == 'in'
    os.environ['CLAUDE_CONFIG_DIR'] = str(cfg)
    probe_slots = limiter.HostSlots(limiter.slots_dir())
    busy = probe_slots._try('groq', 1)
    ok('Q1 a slot held by another live process is held', held and busy == -1, (held, busy))
    child.kill()
    child.wait()
    stop = threading.Event()
    guard(30, stop)
    got = probe_slots.acquire('groq', stop)
    ok('Q1 the process that held it died: the slot is free, nobody guessed who held it', not stop.is_set() and got[0] == 'groq', stop.is_set())
    probe_slots.release(got)
    os.environ['CLAUDE_CONFIG_DIR'] = CFG

    # who waits for a stopped role leaves the line
    stop2, line = threading.Event(), limiter.HostSlots(tmp('slots4') / 's')
    held_slot = line.acquire('groq')
    res = []

    def waiter():
        try:
            line.acquire('groq', stop2)
        except errors.ProviderError as e:
            res.append(e.kind)
    tw = threading.Thread(target=waiter)
    tw.start()
    while line.waiting('groq') < 1:
        threading.Event().wait(0.01)
    stop2.set()
    tw.join(20)
    ok('Q1 a role stopped while it waits in the line leaves it with "stopped"', res == ['stopped'] and line.waiting('groq') == 0, res)
    line.release(held_slot)

    # the cap of a host: the user's word, the catalog's, the table, one
    limiter._CAPS[0] = 0
    os.environ['CHATROOM_HOST_CAP'] = 'groq=3, cerebras = 2'
    ok('Q1 the cap of a host is the user\'s: CHATROOM_HOST_CAP', limiter.host_cap('groq') == 3 and limiter.host_cap('gemini') == 1 and limiter.host_cap('nobody') == 1, limiter.host_cap('groq'))
    os.environ.pop('CHATROOM_HOST_CAP')
    limiter._CAPS[0] = 0
    limiter.caps_path().parent.mkdir(parents=True, exist_ok=True)
    limiter.caps_path().write_text(json.dumps({'mistral': 4}), encoding='utf-8')
    limiter._CAPS[0] = 0
    ok('Q1 the cap of a host is the user\'s: spawn/caps.json; Gemini and Z.ai are one in all', limiter.host_cap('mistral') == 4 and limiter.host_cap('zai_api') == 1 and limiter.host_cap('gemini') == 1)
    limiter.caps_path().unlink()
    limiter._CAPS[0] = 0

# ------------------------------------------------------------------------------------------------ Q2: ping and probe stand in the same line
if section('q2') and hasattr(limiter, 'HostSlots'):
    from spawn.catalog import catalog
    from spawn.providers import openai_compat, recovery
    fl = Flight()
    turned = []
    lim = limiter.Limiter(slots=limiter.HostSlots(tmp('q2') / 's'))
    quiet = threading.Event()

    def fake_chat(provider, model, msgs, tools=None, key=None, **kw):
        assert turned, 'a request was sent before its turn was told'
        with fl.inside(provider):
            quiet.wait(0.005)
        return {'message': {'role': 'assistant', 'content': 'OK', 'tool_calls': [{'id': 'c', 'type': 'function', 'function': {'name': 'here', 'arguments': '{}'}}]},
                'text': 'OK', 'reasoning': '', 'tool_calls': [{'id': 'c', 'type': 'function', 'function': {'name': 'here', 'arguments': '{}'}}], 'finish': 'stop', 'usage': {}}
    real_chat = openai_compat.chat
    openai_compat.chat = fake_chat

    def complete(provider, model, msgs, **kw):
        user_turn = kw.pop('on_turn', None)
        kw['on_turn'] = lambda: (turned.append(provider), user_turn and user_turn())
        return recovery.complete(provider, model, msgs, key='k', limiter=lim, **kw)
    models = [{'canonical': f'm{i}', 'name': f'm{i}', 'aa': 50 - i, 'routes': [{'adapter': h, 'model_id': f'm{i}', 'free': True} for h in ('groq', 'cerebras')]} for i in range(6)]
    cat = {'models': models, 'providers': {}}
    real_load, real_save = catalog.load, catalog.save
    catalog.load, catalog.save = lambda: cat, lambda c: None
    try:
        rows = catalog.ping(complete=complete, load_key=lambda a: True, workers=8)
        ok('Q2 ping of 6 models on 2 hosts, 8 workers: one in flight per host, every request had its turn first',
           len(rows) == 12 and all(r['result'].startswith('ok') for r in rows) and fl.most == {'groq': 1, 'cerebras': 1}, (fl.most, [r['result'] for r in rows][:3]))
        fl.most.clear()
        got = catalog.probe(complete=complete, workers=8)
        ok('Q2 probe of 6 models: one in flight per host', len(got) == 6 and all(v['ok'] for v in got.values()) and max(fl.most.values()) == 1, (fl.most, list(got.values())[:1]))
    finally:
        catalog.load, catalog.save = real_load, real_save
        openai_compat.chat = real_chat

# ------------------------------------------------------------------------------------------------ Q6: the defects of the limiter
if section('q6'):
    # 1. a clear() made by one process is not written back by another that never saw it
    shared = tmp('q6') / 'out.json'
    A, B = limiter.Limiter(path=shared), limiter.Limiter(path=shared)
    A._mark_out('groq', 'k', 'm', errors.ProviderError('quota', 429, 3000, 'x'))
    seen_by_b = B.is_out('groq', 'm')
    n = A.clear()
    B._mark_out('cerebras', 'k', 'm2', errors.ProviderError('quota', 429, 3000, 'y'))
    ok('Q6.1 clear() of one process is not undone by another one writing the file', seen_by_b and n == 1 and not A.is_out('groq', 'm') and not B.is_out('groq', 'm')
       and A.is_out('cerebras', 'm2'), (seen_by_b, n, A.blocks(), B.blocks()))

    # 2. two payments do not make every later error block the whole host
    lim = limiter.Limiter()
    for m in ('m1', 'm2'):
        lim._mark_out('cohere', 'k', m, errors.ProviderError('payment', 402))
    lim.clear()
    lim._mark_out('cohere', 'k', 'm3', errors.ProviderError('not_found', 404, None, 'model m3 not found'))
    ok('Q6.2 after two payments a later 404 on one model blocks that model only, not the host', lim.is_out('cohere', 'm3') and not lim.is_out('cohere', 'm4'), lim.blocks())
    if hasattr(limiter, 'PAID_S'):
        paid = lim.paid[('cohere', limiter.fingerprint('k'))]
        for m in paid:
            paid[m] = time.time() - 1                     # what the host asked long ago is forgotten
        lim.clear()
        lim._mark_out('cohere', 'k', 'm5', errors.ProviderError('payment', 402))
        ok('Q6.2 what a host asked for money long ago stops counting', lim.is_out('cohere', 'm5') and not lim.is_out('cohere', 'm6'), lim.blocks())

    # 3. a 403 that talks of quota or credits is not a quota until midnight
    for text in ('Your credits quota is exhausted', 'You are out of credits', 'quota exceeded'):
        e = errors.classify(403, text)
        ok(f'Q6.3 403 "{text}" is not a quota', e.kind != 'quota', e.kind)
    ok('Q6.3 a 403 that says its day is over still is', errors.classify(403, "daily limit reached, quota used up today's").kind == 'quota')

    # 4. a long Retry-After closes the route for that long, for who asks and for who waits, whatever the status
    calls, stop = [], threading.Event()
    guard(20, stop)
    lim = limiter.Limiter()

    def overloaded():
        calls.append(1)
        raise errors.ProviderError('overloaded', 503, 3600.0, 'busy')
    try:
        lim.run('mistral', 'k', 'm', overloaded, stop)
        kind, left = 'no error', None
    except errors.ProviderError as e:
        kind, left = e.kind, e.retry_after
    ok('Q6.4 a 503 with Retry-After 3600 closes the route at once (one request, not a wait of an hour)', kind == 'quota' and len(calls) == 1 and not stop.is_set(), (kind, len(calls), stop.is_set()))
    later = []
    try:
        lim.run('mistral', 'k', 'm', lambda: later.append(1), stop)
    except errors.ProviderError as e:
        left2 = e.retry_after
        ok('Q6.4 the next request fails without calling the host and says in how many seconds to come back', not later and e.kind == 'quota' and left2 is not None and 3000 < left2 <= 3600, (e.kind, left2))
    ok('Q6.4 the threshold is 60 seconds, as free-claude-code', getattr(limiter, 'LONG_RETRY', None) == 60.0, getattr(limiter, 'LONG_RETRY', None))
    # a request that waits in the lane when the route closes fails at once too
    lim2, stop2, order = limiter.Limiter(), threading.Event(), []
    guard(20, stop2)
    gate, first_in = threading.Event(), threading.Event()

    def slow_fail():
        first_in.set()
        gate.wait(20)
        raise errors.ProviderError('rate_limit', 429, 900.0, 'wait')

    def waiter():
        try:
            lim2.run('cohere', 'k', 'x', lambda: order.append('called'), stop2)
        except errors.ProviderError as e:
            order.append(e.kind)
    lane = lim2._lane('cohere', 'k', 'x')
    lane.concurrency = 1
    first = threading.Thread(target=lambda: order.append(_run_catch(lim2, slow_fail, stop2)))
    first.start()
    first_in.wait(20)
    w = threading.Thread(target=waiter)
    w.start()
    while not stop2.is_set() and len(lim2.cond._waiters) < 1:       # the waiter is in the lane's wait (an event, not a time)
        threading.Event().wait(0.01)
    gate.set()
    first.join(30), w.join(30)
    ok('Q6.4 who waits for the lane when the route closes fails at once, without calling the host', 'called' not in order and order.count('quota') == 2, order)

# ------------------------------------------------------------------------------------------------ Q7: a problem of the account
if section('q7') and hasattr(errors, 'account_of'):
    cases = [(429, 'Insufficient balance or no resource package. Please recharge.', 'balance'),
             (429, '{"error":{"code":"1113","message":"余额不足或无可用资源包,请充值。"}}', 'balance'),
             (404, 'No endpoints found matching your data policy (Free model publication)', 'privacy'),
             (404, 'No endpoints found matching your data policy (Free model training)', 'privacy'),
             (403, 'The Free plan is temporarily disabled due to abuse', 'plan'),
             (403, 'Please verify your phone number to use free models', 'verify'),
             (429, 'Free models need an account with a linked GitHub account', 'github'),
             (403, 'Insufficient credits', 'balance')]
    for status, text, todo in cases:
        e = errors.classify(status, text)
        ok(f'Q7 {status} "{text[:48]}" is an account problem: {todo}', e.kind == 'account' and e.todo == todo and e.action == 'next_host', (e.kind, e.todo))
    # LEAD #28: an ordinary 429 that mentions a plan, credits or an account tier is still a rate limit or a quota, not an account problem
    for status, text, headers, kind in [
            (429, 'Rate limit exceeded. Please retry in 20s, or upgrade to a paid plan', {'retry-after': '20'}, 'rate_limit'),
            (429, 'Too many requests per minute. Upgrade to Pro to increase your limits.', None, 'rate_limit'),
            (429, 'Your daily free credits are depleted. They reset tomorrow.', None, 'quota'),
            (429, 'Rate limit reached for model: tokens per minute (TPM): Limit 6000, Used 5900. Please verify your account tier.', None, 'rate_limit'),
            (429, 'Please upgrade to Pro to continue.', None, 'rate_limit')]:
        e = errors.classify(status, text, headers)
        ok(f'Q7 an ordinary {status} "{text[:44]}" stays {kind}, not an account problem', e.kind == kind and not e.todo, (e.kind, e.todo))
    ok('Q7 a 403 "upgrade to Pro" is still a plan problem (only a 429 reads it as a rate)', errors.classify(403, 'Upgrade to Pro to use this model').todo == 'plan')
    ok('Q7 a 402 stays a payment, a plain 429 a rate limit, a 404 a missing model',
       errors.classify(402, 'Insufficient balance').kind == 'payment' and errors.classify(429, 'rate limit exceeded: 5 per minute').kind == 'rate_limit'
       and errors.classify(404, 'model foo not found').kind == 'not_found')
    from i18n import tr
    for lang in ('en', 'it'):
        hints = [tr(lang, f'spawn.account.{t}', host='zai_api') for t in ('balance', 'verify', 'github', 'privacy', 'plan')]
        ok(f'Q7 every account problem has its what-to-do text ({lang}), with the host named', all('zai_api' in h and len(h) > 30 for h in hints), hints)
    lim, calls = limiter.Limiter(), []

    def acct():
        calls.append(1)
        raise errors.classify(429, 'Insufficient balance or no resource package. Please recharge.')
    try:
        lim.run('zai_api', 'k', 'glm', acct)
    except errors.ProviderError as e:
        ok('Q7 an account problem is not retried and not counted as a quota', len(calls) == 1 and e.kind == 'account' and not lim.route('zai_api', 'glm')['recent_429'], (len(calls), e.kind))
    until = max(u for *_, u in lim.blocks())
    ok('Q7 and it is not remembered for long: minutes, never until midnight', 0 < until - time.time() <= limiter.OUT_SHORT + 5, until - time.time())
    ok('Q7 what to do is said by the error itself', 'zai_api' in errors.classify(429, 'Insufficient balance').hint('zai_api'))
    # the second key of the host is another account: an account problem of the first moves to it, in one complete()
    from spawn import keys as keystore
    from spawn.providers import openai_compat, recovery
    used, real_chat, real_load = [], openai_compat.chat, keystore.load_all

    def two_keys_chat(provider, model, msgs, tools=None, key=None, **kw):
        used.append(key)
        if key == 'fake-a':
            raise errors.classify(429, 'Insufficient balance or no resource package. Please recharge.')
        return {'message': {'role': 'assistant', 'content': 'OK'}, 'text': 'OK', 'reasoning': '', 'tool_calls': [], 'finish': 'stop', 'usage': {}}
    openai_compat.chat, keystore.load_all = two_keys_chat, lambda p: [{'key': 'fake-a', 'extra': None}, {'key': 'fake-b', 'extra': None}]
    try:
        got = recovery.complete('zai_api', 'glm', [{'role': 'user', 'content': 'hi'}], limiter=limiter.Limiter(), max_tokens=16)
        ok('Q7 an account problem of one key moves to the host\'s second key', got['text'] == 'OK' and used == ['fake-a', 'fake-b'], used)
    finally:
        openai_compat.chat, keystore.load_all = real_chat, real_load


# ------------------------------------------------------------------------------------------------ fake hosts, for Q3 to Q10
import httpx  # noqa: E402
from urllib.parse import urlparse  # noqa: E402
from spawn import consult as sc  # noqa: E402
from spawn.catalog import catalog as ccat  # noqa: E402
from spawn.providers import catalog as pcat, openai_compat, recovery  # noqa: E402

LONG = 'answer ' * 120                                      # 840 characters: above consult.MIN_CHARS
HOST_NAME = {urlparse(pcat.base_url(p)).hostname: p for p in ('groq', 'cerebras', 'mistral')}
QUIET = lambda *_: None  # noqa: E731


def mk_model(name, hosts, aa=50, **extra):
    return {'canonical': name, 'aa': aa, 'routes': [{'adapter': h, 'model_id': f'{h}/{name}', 'free': True, **extra} for h in hosts]}


def got(text=LONG, finish='stop', calls=None):
    msg = {'role': 'assistant', 'content': text or None, **({'tool_calls': calls} if calls else {})}
    return {'message': msg, 'text': text, 'tool_calls': calls or [], 'finish': finish, 'usage': {'prompt_tokens': 10, 'completion_tokens': 5}, 'reasoning': ''}


def attempt(name, fn):
    """a check that runs code: an exception (an option the 1.3.6 scripts do not have) fails the check instead of ending the run"""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        ok(name, False, f'{type(exc).__name__}: {exc}')


def plain(text=LONG, finish='stop'):
    return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': text}, 'finish_reason': finish}],
                                     'usage': {'prompt_tokens': 5, 'completion_tokens': 4, 'total_tokens': 9}})


def call_json(name, arguments):
    return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': 'c1', 'type': 'function', 'function': {'name': name, 'arguments': arguments}}]}, 'finish_reason': 'tool_calls'}]})


def world(handler):
    """a client whose answers are made by handler(host, body, n), n = how many requests that host has had; and the count per host"""
    counts, lock = {}, threading.Lock()

    def route(request):
        host = HOST_NAME.get(request.url.host, '?')
        body = json.loads(request.content) if request.content else {}
        with lock:
            counts[host] = counts.get(host, 0) + 1
            n = counts[host]
        return handler(host, body, n)
    return httpx.Client(transport=httpx.MockTransport(route)), counts


def direct(budget_n, handler, tools=None, max_tokens=8000):
    """one recovery.complete() on the fake host groq with a Budget of budget_n: (outcome, requests the host got, the Budget)"""
    client, counts = world(handler)
    b = limiter.Budget(budget_n)
    try:
        recovery.complete('groq', 'm', [{'role': 'user', 'content': 'hi'}], tools=tools, key='k', client=client, limiter=limiter.Limiter(), budget=b, max_tokens=max_tokens)
        return 'ok', counts.get('groq', 0), b
    except errors.ProviderError as e:
        return e.kind, counts.get('groq', 0), b


def run_consult(budget, handler, models, **kw):
    """a whole consult over the fake hosts (the real recovery, limiter and openai_compat; only the network is fake):
    (the Consult, requests the hosts got, the lines said, the rows)"""
    client, counts = world(handler)
    lim, lines, d = limiter.Limiter(), [], tmp('consult')

    def complete(host, mid, msgs, **k):
        return recovery.complete(host, mid, msgs, key='fake-key', client=client, limiter=lim, **k)
    c = sc.Consult('question', d / 'out', lambda h: True, complete, say=lines.append, mem=d / 'mem.json', limiter=lim, budget=budget, workers=1, **kw)
    rows = c.run([('', m) for m in models])
    return c, counts, lines, rows


_DRY = {}


def dry_env():
    """what chat.py spawn consult --dry needs: a catalog of seven models on three hosts, a (fake) key for each in the temporary
    config dir, a room folder and a question file"""
    from spawn import keys as keystore
    models = [mk_model(f'S{i}', ['groq'], aa=90 - i) for i in range(5)] + [mk_model('W1', ['cerebras'], aa=40), mk_model('W2', ['mistral'], aa=39)]
    cat = ccat.load()
    cat['models'] = models
    ccat.save(cat)
    if not _DRY:
        for h in ('groq', 'cerebras', 'mistral'):
            keystore.save(h, f'fake-key-{h}')
        (Path(CFG) / 'room').mkdir(exist_ok=True)
        (Path(CFG) / 'q.txt').write_text('a question', encoding='utf-8')
        _DRY['room'] = str(Path(CFG) / 'room')
    return _DRY['room'], str(Path(CFG) / 'q.txt')


def chat_py(*args):
    room, q = dry_env()
    cmd = [sys.executable, '-X', 'utf8', str(HERE / 'chat.py'), '--room', room, '--as', 'T', *[a.replace('QFILE', q) for a in args]]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=120)
    return p.returncode, p.stdout + p.stderr


STRONG = [mk_model(f'S{i}', ['groq'], aa=90 - i) for i in range(5)]
WEAK = [mk_model('W1', ['cerebras'], aa=40), mk_model('W2', ['mistral'], aa=39), mk_model('W3', ['cerebras'], aa=38), mk_model('W4', ['mistral'], aa=37)]

# ------------------------------------------------------------------------------------------------ Q3: the hosts alternate
if section('q3'):
    def q3():
        asked, lock = [], threading.Lock()

        def fake(host, mid, msgs, **kw):
            with lock:
                asked.append(host)
            return got()
        d = tmp('q3a')
        rows = sc.council('question', d / 'out', [('', m) for m in STRONG + WEAK], lambda h: True, fake, n=5, say=QUIET, mem=d / 'mem.json')
        done = {r['model'] for r in rows if r['status'] == 'ok'}
        ok('Q3 five strong models on one host: the council of 5 is answered', len(done) == 5, sorted(done))
        ok('Q3 and it goes to more than one host: all three (1.3.6: the one of the strong five)', set(asked) == {'groq', 'cerebras', 'mistral'}, sorted(asked))
        ok('Q3 the host of the strong five is not given more than two of the five', asked.count('groq') <= 2, sorted(asked))
        ok('Q3 the smartest model is still asked', 'S0' in done, sorted(done))
        order, assigned = sc.spread([(i + 1, '', m) for i, m in enumerate(STRONG + WEAK)], lambda m: [m['routes'][0]['adapter']])
        ok('Q3 spread: the first three asked are on three different hosts', len({assigned[x[2]['canonical']] for x in order[:3]}) == 3, [(x[2]['canonical'], assigned[x[2]['canonical']]) for x in order])
        ok('Q3 spread: nobody is lost or doubled', sorted(x[2]['canonical'] for x in order) == sorted(m['canonical'] for m in STRONG + WEAK))
        # a consult (no `need`): four models that each have two routes are shared over the two hosts, not all sent to the first route
        first = {}

        def fake2(host, mid, msgs, **kw):
            with lock:
                first.setdefault(mid.split('/')[1], host)
            return got()
        two = [mk_model(f'T{i}', ['groq', 'cerebras'], aa=80 - i) for i in range(4)]
        sc.consult('question', d / 'out2', [('', m) for m in two], lambda h: True, fake2, say=QUIET, mem=d / 'mem2.json')
        per = {h: list(first.values()).count(h) for h in set(first.values())}
        ok('Q3 consult: four models with two routes each go two to each host (1.3.6: four to the first)', per == {'groq': 2, 'cerebras': 2}, per)
        # the route that answered before keeps its place: a model that answered on cerebras is asked there first
        mem = {'routes': {'cerebras|cerebras/T0': {'ok': True, 'at': time.time()}}}
        rs, _ = sc.ranked(two[0], lambda h: True, mem['routes'])
        ok('Q3 a route that answered before stays first, whatever the round gave', rs[0][1]['adapter'] == 'cerebras' and rs[0][0] == 0, rs)
    attempt('Q3 the hosts alternate', q3)
    def q3_proof():
        # H6 of HOST: a route that answered a real try is asked before one never tried or one that failed (catalog.proof_rank, when the catalog has it)
        had = hasattr(ccat, 'proof_rank')
        old = getattr(ccat, 'proof_rank', None)
        ccat.proof_rank = lambda m, r: {'groq': 2, 'cerebras': 1, 'mistral': 0}[r['adapter']]
        try:
            m = mk_model('P', ['groq', 'cerebras', 'mistral'], aa=60)
            rs, _ = sc.ranked(m, lambda h: True, {})
            ok('Q3 consult: of routes of one class the one with the better proof is first, the failed one last', [r['adapter'] for _, r in rs] == ['mistral', 'cerebras', 'groq'], [r['adapter'] for _, r in rs])
            rs, _ = sc.ranked(m, lambda h: True, {}, pref='groq')
            ok('Q3 the host the round gave the model stays first (the hosts take turns), the proof orders the rest', [r['adapter'] for _, r in rs] == ['groq', 'mistral', 'cerebras'], [r['adapter'] for _, r in rs])
            rs, _ = sc.ranked(m, lambda h: True, {'mistral|mistral/P': {'ok': False, 'kind': 'short', 'at': time.time()}})
            ok('Q3 and what this consult saw of a route comes before the proof of the catalog', [r['adapter'] for _, r in rs][-1] == 'mistral', [r['adapter'] for _, r in rs])
        finally:
            if had:
                ccat.proof_rank = old
            else:
                del ccat.proof_rank
        rs, _ = sc.ranked(mk_model('P', ['groq', 'cerebras']), lambda h: True, {})
        ok('Q3 without a proof in the catalog the routes keep their order', [r['adapter'] for _, r in rs] == ['groq', 'cerebras'], [r['adapter'] for _, r in rs])
    attempt('Q3 the proof of a route', q3_proof)

# ------------------------------------------------------------------------------------------------ Q4: one cap of requests per question
if section('q4'):
    def q4():
        old = limiter.BASE_DELAY, limiter.JITTER
        limiter.BASE_DELAY, limiter.JITTER = 0.0, 0.0                 # no pause between tries: a check counts requests, not seconds
        try:
            b = limiter.Budget(3)
            for _ in range(3):
                b.spend('groq')
            try:
                b.spend('groq')
                spent = False
            except errors.ProviderError as e:
                spent = e.kind == 'budget' and e.action == 'stop'
            ok('Q4 the Budget lets n requests through and refuses the next with a stop', spent and b.total == 3 and b.hosts == {'groq': 3})
            b.refill()
            b.spend('groq')
            ok('Q4 refill(): a search round starts the count again, the total and the hosts keep growing', b.used == 1 and b.total == 4)
            free = limiter.Budget(None)
            for _ in range(50):
                free.spend('groq')
            ok('Q4 Budget(None): no cap, still counted', free.left() is None and free.total == 50)
            # every reason a request is sent beyond the first is in the count
            def tpm_h(host, body, n):
                if body.get('max_completion_tokens', 0) > 5000:
                    return httpx.Response(413, json={'error': {'message': 'Request too large: tokens per minute (TPM): Limit 6000, Requested 9000, please reduce',
                                                               'type': 'tokens', 'code': 'rate_limit_exceeded'}})
                return plain()
            kind, n, bud = direct(5, tpm_h)
            ok('Q4 a refused body corrected and sent again is a second request, in the count', kind == 'ok' and n == 2 and bud.total == 2, (kind, n, bud.total))
            kind, n, bud = direct(1, tpm_h)
            ok('Q4 with one request allowed the correction is not sent', kind == 'budget' and n == 1, (kind, n))

            def cut_h(host, body, n):
                if n == 1:
                    return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                          content='data: ' + json.dumps({'choices': [{'delta': {'content': 'half an ans'}}]}) + chr(10) * 2)
                return plain('half an answer, now whole')
            kind, n, bud = direct(5, cut_h)
            ok('Q4 the resume of a cut stream is a second request, in the count', kind == 'ok' and n == 2 and bud.total == 2, (kind, n, bud.total))
            kind, n, bud = direct(1, cut_h)
            ok('Q4 with one request allowed the cut stream is not resumed', kind == 'budget' and n == 1, (kind, n))

            empty_h = lambda host, body, n: plain('') if n == 1 else plain()  # noqa: E731
            kind, n, bud = direct(5, empty_h)
            ok('Q4 an empty answer asked again is a second request, in the count', kind == 'ok' and n == 2 and bud.total == 2, (kind, n, bud.total))
            kind, n, bud = direct(1, empty_h)
            ok('Q4 with one request allowed the empty answer is not asked again', kind == 'budget' and n == 1, (kind, n))

            schema = {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}
            tools = [{'type': 'function', 'function': {'name': 'chat_post', 'parameters': schema}}]
            broken_h = lambda host, body, n: call_json('chat_post', '{"te') if n == 1 else plain('xt": "hi"}')  # noqa: E731
            kind, n, bud = direct(5, broken_h, tools=tools)
            ok('Q4 the repair of a broken tool call is a second request, in the count', kind == 'ok' and n == 2 and bud.total == 2, (kind, n, bud.total))
            kind, n, bud = direct(1, broken_h, tools=tools)
            ok('Q4 with one request allowed the tool call is not repaired', kind == 'budget' and n == 1, (kind, n))
            down = lambda host, body, n: httpx.Response(503, json={'error': {'message': 'The service is overloaded, try again'}})  # noqa: E731
            kind, n, bud = direct(None, down)
            ok('Q4 reference: with no cap a host that is down gets the limiter\'s ten tries (the 1.3.6 way)', kind == 'overloaded' and n == 10 and bud.total == 10, (kind, n))
            kind, n, bud = direct(5, down)
            ok('Q4 a host that is down gets five requests, not ten', kind == 'budget' and n == 5 and bud.total == 5, (kind, n))
            # a whole consult: one model with three routes, all three down; the host counts what it really got
            three = mk_model('M', ['groq', 'cerebras', 'mistral'], aa=80)
            c, counts, lines, rows = run_consult(None, down, [three])
            ok('Q4 reference: with no cap the three routes get two requests each (attempts 2)', sum(counts.values()) == 6, counts)
            c, counts, lines, rows = run_consult(5, down, [three])
            ok('Q4 a consult question sends at most 5 requests, whatever the routes it has', sum(counts.values()) == 5, counts)
            ok('Q4 and says why the rest was not tried', any(t['kind'] == 'budget' for t in rows[0]['tries']) and rows[0]['status'] == 'failed', rows[0]['tries'])
            ok('Q4 and the Consult counted the same requests as the hosts got', c.requests == counts, (c.requests, counts))
            c, counts, lines, rows = run_consult(1, down, [three])
            ok('Q4 --once: exactly one request to the hosts, no try, no second route', sum(counts.values()) == 1 and sum(c.requests.values()) == 1, counts)
            # a search is the same question going on: three requests under --once (two searches, then the answer)
            impl = {'search_web': lambda q: 'result for ' + q, 'search_arxiv': lambda q: 'papers', 'read_page': lambda u: 'page'}
            search_h = lambda host, body, n: call_json('search_web', json.dumps({'query': f'q{n}'})) if n <= 2 else plain()  # noqa: E731
            c, counts, lines, rows = run_consult(1, search_h, [mk_model('Sx', ['groq'])], web=True, tools_impl=impl)
            ok('Q4 a search round is not a retry: --once with two searches is three requests and an answer', rows[0]['status'] == 'ok' and counts.get('groq') == 3 and rows[0]['searches'] == 2, (counts, rows[0]['status'], rows[0]['searches']))
        finally:
            limiter.BASE_DELAY, limiter.JITTER = old
    attempt('Q4 the cap of requests', q4)

# ------------------------------------------------------------------------------------------------ Q5: requests per host, before and after
if section('q5'):
    def q5():
        picked = [('', m) for m in STRONG + WEAK]                 # 5 on groq, 2 on cerebras, 2 on mistral
        per = sc.estimate_requests(picked, lambda h: True, 5)
        ok('Q5 the estimate counts models and requests per host: groq 5 models, 5 to 25', per['groq'] == {'models': 5, 'lo': 5, 'hi': 25}, per)
        ok('Q5 and the other hosts', per['cerebras'] == {'models': 2, 'lo': 2, 'hi': 10} and per['mistral'] == {'models': 2, 'lo': 2, 'hi': 10}, per)
        lines = sc.estimate_lines(per, 5)
        text = chr(10).join(lines)
        ok('Q5 the lines say the host, its models and its requests', 'groq' in lines[1] and 'models 5' in lines[1] and 'requests 5 to 25' in lines[1], lines)
        ok('Q5 and the whole: 9 models on 3 hosts, 9 to 45 requests', 'models 9' in lines[-1] and 'hosts 3' in lines[-1] and 'requests 9 to 45' in lines[-1], lines)
        once = sc.estimate_lines(sc.estimate_requests(picked, lambda h: True, 1), 1)
        ok('Q5 --once: one request each, said as a number and not as a range', 'requests 5' in once[1] and ' to ' not in once[1] and 'requests 9' in once[-1] and ' to ' not in once[-1], once)
        nocap = sc.estimate_lines(sc.estimate_requests(picked, lambda h: True, None), None)
        ok('Q5 no cap: "no cap" instead of a number', 'no cap' in nocap[1] and 'no cap' in nocap[0], nocap)
        need = sc.estimate_lines(sc.estimate_requests(picked, lambda h: True, 5, need=5), 5, 5)
        ok('Q5 a council of 5 counts only the first 5 models, spread over the hosts, and says so', 'models 5' in need[-1] and 'hosts 3' in need[-1] and 'first 5' in need[0], need)
        none = sc.estimate_requests([('', m) for m in STRONG], lambda h: h == 'cerebras', 5)
        ok('Q5 a model with no route here is left out of the estimate', none == {}, none)
        # the same on the terminal: chat.py spawn consult --dry prints it
        rc, out = chat_py('--top', '20', '--dry', 'spawn', 'consult', 'QFILE', str(Path(CFG) / 'out'))
        ok('Q5 --dry prints the estimate before launch', rc == 0 and 'groq: models 5, requests 5 to 25' in out and 'requests 7 to 35' in out, out[-600:])
        rc, out = chat_py('--top', '20', '--dry', '--once', 'spawn', 'consult', 'QFILE', str(Path(CFG) / 'out'))
        ok('Q5 --dry --once: one request per model', rc == 0 and 'groq: models 5, requests 5' in out and 'to' not in out.splitlines()[-1], out[-400:])
        rc, out = chat_py('--top', '20', '--dry', '--budget', '3', 'spawn', 'consult', 'QFILE', str(Path(CFG) / 'out'))
        ok('Q5 --dry --budget 3: the cap is 3', rc == 0 and 'at most 3' in out and 'requests 5 to 15' in out, out[-500:])
        rc, out = chat_py('--dry', '--n', '3', 'spawn', 'council', 'a question', str(Path(CFG) / 'cout'))
        ok('Q5 the council --dry says how many of the models it asks and the hosts they are on', rc == 0 and 'first 3' in out and 'models 3, hosts 3' in out, out[-500:])
        # what was really sent, host by host, at the end of a real round (the real recovery and limiter on a fake network)
        old = limiter.BASE_DELAY, limiter.JITTER
        limiter.BASE_DELAY, limiter.JITTER = 0.0, 0.0
        try:
            def groq_down(host, body, n):
                return httpx.Response(503, json={'error': {'message': 'The service is overloaded, try again'}}) if host == 'groq' else plain()
            c, counts, lines, rows = run_consult(5, groq_down, [mk_model('M', ['groq', 'cerebras'], aa=80)])
            import i18n
            want = i18n.say('spawn.consult.requests', hosts='groq 2, cerebras 1', n=3)
            ok('Q5 the end of the round says the requests of each host: groq 2, cerebras 1, 3 in all', counts == {'groq': 2, 'cerebras': 1} and want in lines, (counts, lines[-2:]))
            ok('Q5 and the line is the host count, not a guess: the Consult says what the host got', c.requests == counts, (c.requests, counts))
            ok('Q5 and the estimate came before the table of answers', lines[0] == i18n.say('spawn.consult.est.head', n=5), lines[:2])
            # every model answers at once: the host got what the estimate said at least
            c, counts, lines, rows = run_consult(5, lambda host, body, n: plain(), STRONG[:3] + WEAK[:2])
            low = sc.estimate_requests([('', m) for m in STRONG[:3] + WEAK[:2]], lambda h: True, 5)
            ok('Q5 when every model answers the first time the hosts got exactly the low estimate', counts == {h: d['lo'] for h, d in low.items()}, (counts, low))
        finally:
            limiter.BASE_DELAY, limiter.JITTER = old
    attempt('Q5 the estimate and the count', q5)

# ------------------------------------------------------------------------------------------------ Q8: credits over, not free, with an expiry
if section('q8'):
    def q8():
        ok('Q8 a route marked not free comes back after a day', ccat.NOT_FREE_S == 86400)
        cat = ccat.load()
        cat['models'] = [mk_model('X', ['groq', 'cerebras'])]
        ccat.save(cat)
        t0 = time.time()
        ccat.mark_not_free('X', 'groq')
        routes = {r['adapter']: r for r in ccat.load()['models'][0]['routes']}
        g = routes['groq']
        ok('Q8 mark_not_free: free is false and the time is written', g['free'] is False and abs(g['not_free_at'] - t0) < 60, g)
        ok('Q8 the other route is untouched', routes['cerebras']['free'] is True and 'not_free_at' not in routes['cerebras'])
        ok('Q8 a route marked not free is not free now', not ccat.is_free(g))
        ok('Q8 and it is free again after the day', ccat.is_free(g, now=g['not_free_at'] + ccat.NOT_FREE_S + 1) and not ccat.is_free(g, now=g['not_free_at'] + ccat.NOT_FREE_S - 60))
        ok('Q8 a route a list calls paid (no time) stays paid', not ccat.is_free({'adapter': 'x', 'free': False}) and not ccat.is_free({'adapter': 'x', 'free': False}, now=time.time() + 10 ** 9))
        has = lambda h: True  # noqa: E731
        m = {'canonical': 'X', 'routes': [{'adapter': 'groq', 'model_id': 'g/X', 'free': False, 'not_free_at': time.time() - ccat.NOT_FREE_S - 10},
                                          {'adapter': 'cerebras', 'model_id': 'c/X', 'free': False, 'not_free_at': time.time() - 100}]}
        ok('Q8 the consult tries the route again when its day has gone, not before', [r['adapter'] for r in sc._routes(m, has)] == ['groq'], sc._routes(m, has))
        fresh = {'canonical': 'Z', 'routes': [{'adapter': 'groq', 'model_id': 'g/Z', 'free': False, 'not_free_at': time.time() - 100}]}
        ok('Q8 the catalog pick leaves a model out while its only route is not free, and takes it back after the day',
           [x[1]['canonical'] for x in sc.pick(5, catalog_models=[fresh, m], has_key=has)] == ['X'])
        # the consult's memory of "asked money" lapses the same way
        now = time.time()
        mm = mk_model('Y', ['groq'])
        key = 'groq|groq/Y'
        rs, skipped = sc.ranked(mm, has, {key: {'ok': False, 'kind': 'not_free', 'at': now - 100}})
        ok('Q8 an answer "not free" of 100 seconds ago is remembered: the route is left out and said', not rs and skipped and skipped[0]['kind'] == 'not_free', (rs, skipped))
        rs, skipped = sc.ranked(mm, has, {key: {'ok': False, 'kind': 'not_free', 'at': now - ccat.NOT_FREE_S - 5}})
        ok('Q8 the same answer of more than a day ago is forgotten: the route is tried again', len(rs) == 1 and not skipped, (rs, skipped))
        rs, skipped = sc.ranked(mm, has, {key: {'ok': False, 'kind': 'not_found', 'at': now - ccat.NOT_FREE_S - 5}})
        ok('Q8 what will not change (a model that does not exist) is still remembered', not rs and skipped, (rs, skipped))
        # and the whole way: a 402 marks the route, and the memory of the consult has the time
        marked = []
        cat_mod = type('Cat', (), {'mark_not_free': staticmethod(lambda c, a: marked.append((c, a)))})
        client, counts = world(lambda host, body, n: httpx.Response(402, json={'error': {'message': 'Insufficient credits'}}))
        d = tmp('q8')
        c = sc.Consult('question', d / 'out', has, lambda h, mid, msgs, **k: recovery.complete(h, mid, msgs, key='k', client=client, limiter=limiter.Limiter(), **k),
                       say=QUIET, mem=d / 'mem.json', catalog_mod=cat_mod, workers=1)
        c.run([('', mm)])
        last = c.mem['routes'].get(key) or {}
        ok('Q8 a 402 marks the route not free and the memory has its time', marked == [('Y', 'groq')] and last.get('kind') == 'not_free' and abs(last.get('at', 0) - time.time()) < 60, (marked, last))
    attempt('Q8 not free with an expiry', q8)

# ------------------------------------------------------------------------------------------------ Q9: tokens per minute
if section('q9'):
    def q9():
        body = {'model': 'm', 'max_completion_tokens': 8000, 'messages': []}
        fixed = openai_compat.correct(body, 413, 'Request too large: tokens per minute (TPM): Limit 6000, Requested 9000', set())
        ok('Q9 a refusal with the TPM marker is corrected: the output is cut by what was over', fixed is not None and fixed['max_completion_tokens'] == 5000, fixed)
        ok('Q9 a refusal with the ITPM marker (input tokens a minute) is not corrected: cutting the output cannot fix it',
           openai_compat.correct(body, 413, 'rate limit: input tokens per minute (ITPM): Limit 6000, Requested 9000', set()) is None)
        ok('Q9 neither is one with another marker', openai_compat.correct(body, 429, 'Request too large: output tokens per minute (OTPM): Limit 6000, Requested 9000', set()) is None)
        ok('Q9 a known starting limit: groq 8000 tokens a minute', limiter.tpm_start('groq') == 8000 and limiter.tpm_start('no_such_host') is None)
        lim = limiter.Limiter()
        ok('Q9 the limiter says it before the host has answered', lim.tpm_of('groq', 'm') == 8000 and lim.tpm_of('no_such_host', 'm') is None)
        lim.observe('groq', 'k', 'm', httpx.Headers({'x-ratelimit-limit-tokens': '6000', 'x-ratelimit-remaining-tokens': '5900'}))
        ok('Q9 and what the headers say replaces it', lim.tpm_of('groq', 'm', 'k') == 6000, lim.tpm_of('groq', 'm', 'k'))
        # the check before sending
        asked = []

        def fake(host, mid, msgs, **kw):
            asked.append((host, kw.get('max_tokens')))
            return got()
        d = tmp('q9')
        big = 'word ' * 5760                                        # 28800 characters: about 9000 tokens, more than a minute of groq
        m = mk_model('B', ['groq', 'cerebras'], aa=70)
        rows = sc.consult(big, d / 'out', [('', m)], lambda h: True, fake, say=QUIET, mem=d / 'mem.json')
        ok('Q9 a question a host cannot take in a minute is not sent there, and it goes to the next route', [h for h, _ in asked] == ['cerebras'] and rows[0]['status'] == 'ok', (asked, rows[0]['tries']))
        ok('Q9 and says why', any(t['kind'] == 'too_large' and 'not sent' in t['detail'] and 'a minute' in t['detail'] for t in rows[0]['tries']), rows[0]['tries'])
        asked.clear()
        rows = sc.consult(big, d / 'out1', [('', mk_model('A', ['groq']))], lambda h: True, fake, say=QUIET, mem=d / 'mem1.json')
        ok('Q9 a model only on that host is not sent at all, and fails with the reason', not asked and rows[0]['status'] == 'failed' and rows[0]['tries'][0]['kind'] == 'too_large', (asked, rows[0]['tries']))
        mid = 'word ' * 4480                                        # about 7000 tokens: a minute holds it, but only with a short answer
        tin = sc.estimate(mid)
        asked.clear()
        rows = sc.consult(mid, d / 'out2', [('', mk_model('C', ['groq']))], lambda h: True, fake, say=QUIET, mem=d / 'mem2.json')
        ok('Q9 a question that fits leaves the answer the room of the minute: max_tokens is asked so, not refused and corrected', asked == [('groq', 8000 - tin)] and rows[0]['status'] == 'ok', (asked, tin))
        asked.clear()
        rows = sc.consult('short question', d / 'out3', [('', mk_model('D', ['groq']))], lambda h: True, fake, say=QUIET, mem=d / 'mem3.json')
        ok('Q9 a short question leaves nearly the whole minute for the answer', asked == [('groq', 8000 - sc.estimate('short question'))], asked)
        asked.clear()
        rows = sc.consult(big, d / 'out4', [('', mk_model('E', ['cerebras']))], lambda h: True, fake, say=QUIET, mem=d / 'mem4.json')
        ok('Q9 a host with no known minute is not held back', asked == [('cerebras', sc.MAX_OUT)] and rows[0]['status'] == 'ok', asked)
    attempt('Q9 tokens per minute', q9)

# ------------------------------------------------------------------------------------------------ Q10: reasoning time, --effort, counters
if section('q10'):
    def q10():
        ok('Q10 the read timeout of a reasoning role is long: 900 s', openai_compat.READ_THINK == 900.0 and openai_compat.READ_THINK > openai_compat.READ)
        seen, real = [], httpx.Client

        def spy(*a, **k):
            seen.append(k.get('timeout'))
            return real(transport=httpx.MockTransport(lambda r: plain('hi')))
        msgs = [{'role': 'user', 'content': 'hi'}]
        httpx.Client = spy
        try:
            openai_compat.chat('groq', 'm', msgs, key='k', effort='high')
            openai_compat.chat('groq', 'm', msgs, key='k', effort='low')
            openai_compat.chat('groq', 'm', msgs, key='k')
            openai_compat.chat('groq', 'm', msgs, key='k', effort='max', read=30)
        finally:
            httpx.Client = real
        reads = [t.read for t in seen]
        ok('Q10 effort high waits 900 s for a byte, the others the short time, an explicit read wins', reads == [900.0, openai_compat.READ, openai_compat.READ, 30], reads)
        # --effort of consult and council
        efforts = []

        def fake(host, mid, msgs, **kw):
            efforts.append(kw.get('effort'))
            return got()
        d = tmp('q10')
        sc.consult('question', d / 'o1', [('', mk_model('F', ['groq']))], lambda h: True, fake, say=QUIET, mem=d / 'm1.json')
        sc.consult('question', d / 'o2', [('', mk_model('F', ['groq']))], lambda h: True, fake, say=QUIET, mem=d / 'm2.json', effort='xhigh')
        ok('Q10 the consult asks with effort high by default and with the one it is given', efforts == ['high', 'xhigh'], efforts)
        rc, out = chat_py('--dry', '--effort', 'max', '--top', '20', 'spawn', 'consult', 'QFILE', str(Path(CFG) / 'out'))
        ok('Q10 chat.py spawn consult takes --effort', rc == 0, (rc, out[-300:]))
        rc, out = chat_py('--dry', '--effort', 'bogus', '--top', '20', 'spawn', 'consult', 'QFILE', str(Path(CFG) / 'out'))
        ok('Q10 and refuses one that does not exist', rc == 2 and 'invalid choice' in out, (rc, out[-200:]))
        # xKiro /usage: numbers only
        payload = {'user': {'id': 'u-123', 'email': 'someone@example.org', 'name': 'Some One', 'limit_per_day': 1000, 'used': 3, 'remaining': 997},
                   'plan_name': 'Pro', 'account_id': 4455, 'windows': [{'label': 'daily', 'limit_per_day': 1000, 'used': 3, 'remaining': 997, 'reset_s': 60, 'owner': 'x'}],
                   'phone': '3331234567', 'ok': True}
        c = openai_compat.counters(payload)
        text = json.dumps(c)
        ok('Q10 counters(): no name, e-mail, id, plan label, phone or owner survives', not any(x in text for x in ('u-123', 'someone', 'Some One', 'Pro', '4455', 'daily', '3331234567', '"x"')), text)
        ok('Q10 counters(): the numbers survive, nested ones too', c['user']['used'] == 3 and c['windows'][0]['remaining'] == 997 and c['windows'][0]['reset_s'] == 60, c)
        ok('Q10 and what reads them (quota_left) says the same as on the whole answer', openai_compat.quota_left(c) == openai_compat.quota_left(payload) and openai_compat.quota_left(c), openai_compat.quota_left(c))
        client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
        got_usage = openai_compat.usage('xkiro', 'k', client=client)
        ok('Q10 usage() of xKiro returns the counters, not the answer', got_usage == c and 'someone' not in json.dumps(got_usage), got_usage)
        ok('Q10 a usage that fails is None', openai_compat.usage('xkiro', 'k', client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))) is None)
    attempt('Q10 reasoning time and counters', q10)

# ------------------------------------------------------------------------------------------------ Q1: the cap of one host, from the terminal
if section('q1'):
    def q1caps():
        rc, out = chat_py('spawn', 'caps')
        ok('Q1 spawn caps says the default: one request at a time on a host', rc == 0 and '(the other hosts: 1)' in out, (rc, out[-300:]))
        rc, out = chat_py('spawn', 'caps', 'groq', '2')
        limiter._CAPS[0] = 0                                       # read the file again, as a new process does
        ok('Q1 spawn caps groq 2 sets the cap, lists it as the user\'s, and the limiter reads it', rc == 0 and 'groq' in out and 'yours' in out and limiter.host_cap('groq') == 2 and limiter.user_caps().get('groq') == 2, (rc, out[-300:], limiter.host_cap('groq')))
        rc, out = chat_py('spawn', 'caps', 'groq', 'zero')
        limiter._CAPS[0] = 0
        ok('Q1 a cap that is not a number of 1 or more is refused with the usage, and nothing changes', rc != 0 and 'usage' in out and limiter.host_cap('groq') == 2, (rc, out[-200:]))
        rc, out = chat_py('spawn', 'caps', 'groq', 'default')
        limiter._CAPS[0] = 0
        ok('Q1 spawn caps groq default takes the setting off', rc == 0 and 'groq' not in limiter.user_caps() and limiter.host_cap('groq') == limiter.HOST_CAP.get('groq', limiter.DEFAULT_CAP), (rc, out[-200:], limiter.user_caps()))
    attempt('Q1 spawn caps', q1caps)


print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
