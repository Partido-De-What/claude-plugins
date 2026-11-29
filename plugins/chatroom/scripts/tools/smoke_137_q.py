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
    for text in ('Your credits quota is exhausted', "Out of credits for today's free tier", 'quota exceeded'):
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


print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
