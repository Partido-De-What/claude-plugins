# Adattato da free-claude-code (Alishahryar1), AGPL-3.0-only, commit 707b6dd: src/free_claude_code/providers/admission.py,
# admission_capacity.py, admission_policy.py e core/rate_limit.py (StrictSlidingWindowLimiter)
"""The one limiter of the spawn mode: every request of every role of the room passes here, in the viewer's process.

Per lane (provider, key and, where the provider counts per model, the model): a strict sliding window (at most rpm
starts in any 60 s), a cap on requests in flight, and free-claude-code's recovery episode: after a retryable failure
(429, overload, 5xx, timeout, network) the lane waits max(backoff, Retry-After) and lets ONE probe through while the
others wait; the probe's success reopens the lane for all, its failure starts a longer wait. A request has at most 10
attempts, with backoff from 2 to 60 s plus jitter. Errors that a wait cannot fix (auth, payment, quota, context...) go
straight back to the caller, which moves to another host or stops the role.

The limits are the free tiers' (FREE_LIMITS), so the room never causes a 429 itself; Retry-After and the probe handle
the rest. snapshot() is what the Hangar's tanks and doors read: per provider the free quota left (when known) and
whether it is down.

Quota per route (provider and model): every answer's x-ratelimit-* headers (observe(), called by the adapter, 429s
included) say what is left in each of the provider's windows (requests and tokens, per minute or per day) and when it
resets; OpenRouter's /key adds the free daily requests (refresh_openrouter, called explicitly: no hidden network call),
counted down with the requests started today. route() gives, for one route, the share left in its tightest window, the
requests and tokens left, when that window resets and the 429s of the last 10 minutes: what the runner uses to pick a
host, and what the cards show. Nothing is known about a route before its first answer."""
import contextlib
import email.utils
import hashlib
import json
import math
import os
import random
import re
import threading
import time
from collections import deque
from pathlib import Path

import machine
from spawn import errors

ATTEMPTS, BASE_DELAY, MAX_DELAY, JITTER = 10, 2.0, 60.0, 1.0
WINDOW = 60.0
GONE_S = 3600.0                                      # a 404 or a 403 on a route: an hour, not one try per item of the job
OUT_SHORT = 900.0                                    # a quota with no word on how long: a quarter of an hour, then one try again
LONG_RETRY = 60.0                                    # Q6: a Retry-After past this (any retryable kind) closes the route for that long, as free-claude-code does: who waits fails at once and changes host; 60 itself is still a backoff
CROWD_S = 1.0                                        # C5: a 429 "too many concurrent requests" is waited for this long when the host names no wait: the host is crowded, not out of rate
PAID_S = 3600.0                                      # Q6: how long "this model asked for money" counts toward "the whole host asks for money"
# requests per minute, in flight at once, and whether the provider counts per model ('model') or per key ('key').
# shortcut: published free-tier figures as of 10/2026, a 429 with Retry-After still corrects them; when a provider
# publishes per-model limits in its model list, read them from there.
FREE_LIMITS = {'open_router': (20, 16, 'key'), 'nvidia_nim': (40, 4, 'key'), 'groq': (30, 4, 'model'), 'gemini': (10, 2, 'model'),
               'mistral': (60, 2, 'key'), 'cerebras': (30, 4, 'model'), 'sambanova': (20, 2, 'model'), 'cohere': (20, 2, 'key'),
               'cloudflare': (300, 4, 'key'), 'huggingface': (30, 2, 'key')}
DEFAULT = (20, 2, 'key')
# Q9: tokens a minute one request may hold (input and output together) before any answer's headers have said it: the highest of the chat
# models of the host, so that "this question does not fit" means no model of the host could take it. Groq: console.groq.com/docs/rate-limits
# (read 29/11/2026: the Developer plan's base limits, chat models 2K to 8K a minute; the free plan's own figures are on the account's limits
# page). A host added in the catalog says its own with 'tpm'. Once an answer's x-ratelimit-limit-tokens is seen, that one counts instead
TPM_START = {'groq': 8000}
HOST_CAP = {'gemini': 1, 'zai_api': 1}                # Q1: requests in flight on one host, whatever the model or the key (Gemini and Z.ai count per model or per account: one in all)
DEFAULT_CAP = 1                                       # every other host: one at a time too; `spawn caps HOST N` or CHATROOM_HOST_CAP=groq=2 raises it
MIXED ={'xkiro', 'open_router', 'kilo', 'huggingface', 'cloudflare', 'zai_api', 'tokenrouter', 'orcarouter'}   # hosts that list free and paid models side by side
RECENT = 600.0                                      # the 429s that count against a route: the last 10 minutes
_RL = re.compile(r'x-ratelimit-(limit|remaining|reset)(?:-(.+))?', re.I)
_DURATION = re.compile(r'(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?')


def reset_seconds(value, now=None):
    """seconds until a window resets, from what providers write: seconds ("7.66"), a duration ("1m26.4s", "120ms"),
    an epoch in seconds or milliseconds, or an HTTP date; None when it is none of these"""
    v, now = str(value or '').strip(), time.time() if now is None else now
    m = _DURATION.fullmatch(v)
    if v and m and any(m.groups()) and not v.replace('.', '').isdigit():
        h, mi, s, ms = (float(x) if x else 0.0 for x in m.groups())
        return h * 3600 + mi * 60 + s + ms / 1000
    try:
        n = float(v)
    except ValueError:
        try:
            n = email.utils.parsedate_to_datetime(v).timestamp() - now
        except (TypeError, ValueError, OverflowError):
            return None
        return max(0.0, n)
    if not math.isfinite(n):
        return None
    return max(0.0, n / 1000 - now if n > 1e12 else n - now if n > 1e9 else n)


def _window_name(suffix):
    return (suffix or 'requests').lower()


def fingerprint(key):
    """a short name for a key in memory and in the snapshot: never the key itself"""
    return hashlib.sha256(str(key).encode()).hexdigest()[:12]


def limits_of(provider):
    """(rpm, in flight per lane, 'key'|'model') of a host: FREE_LIMITS, else the 'limits' of its catalog entry (a host added
    there), else DEFAULT"""
    got = FREE_LIMITS.get(provider)
    if got:
        return got
    try:
        from spawn.providers import catalog
        return tuple(catalog.get(provider).get('limits') or DEFAULT)
    except Exception:                                   # an unknown host, or the catalog not loadable here: the default
        return DEFAULT


def tpm_start(provider):
    """Q9: the tokens a minute known for a host before it has answered: TPM_START, else the 'tpm' of its catalog entry, else None"""
    got = TPM_START.get(provider)
    if got:
        return got
    try:
        from spawn.providers import catalog
        return catalog.get(provider).get('tpm') or None
    except Exception:
        return None


def caps_path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'caps.json'


def slots_dir():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'slots'


_CAPS = [0.0, {}]                                       # when the user's caps were read, and what they say


def user_caps():
    """what the user set: CHATROOM_HOST_CAP="gemini=1,groq=2" and spawn/caps.json ({"groq": 2}); read again every two seconds"""
    if time.time() - _CAPS[0] > 2:
        got = {}
        try:
            for x in str(os.environ.get('CHATROOM_HOST_CAP') or '').split(','):
                k, _, v = x.partition('=')
                if k.strip() and v.strip().isdigit():
                    got[k.strip()] = int(v)
            file = json.loads(caps_path().read_text(encoding='utf-8'))
            got.update({k: int(v) for k, v in file.items() if str(v).isdigit()} if isinstance(file, dict) else {})
        except (OSError, ValueError, TypeError):
            pass
        _CAPS[:] = [time.time(), got]
    return _CAPS[1]


def host_cap(provider):
    """requests in flight at once on one host: the user's setting, then the 'cap' of its catalog entry, then HOST_CAP, then 1"""
    got = user_caps().get(provider) or HOST_CAP.get(provider)
    if not got:
        try:
            from spawn.providers import catalog
            got = catalog.get(provider).get('cap')
        except Exception:
            got = None
    return max(1, int(got or DEFAULT_CAP))


class HostSlots:
    """Q1: at most `cap` requests in flight on a host, counted across every process of this user (the viewer, a consult, a
    script). A slot is an OS lock on a file of its own (machine.py's way: msvcrt or fcntl, which the system lets go when its
    process dies, so a dead process holds nothing). In one process the waiters of a host stand in one line, first come first
    served, so forty models waiting for one host do not push each other aside. A folder that cannot be written costs the
    cross-process part only: the count in this process stays."""

    def __init__(self, folder, cap=None, poll=0.2):
        self.dir, self.cap, self.poll = Path(folder), cap or host_cap, poll
        self.cond = threading.Condition()
        self.line, self.held = {}, {}                   # host -> tickets waiting, first at the front; host -> slots this process holds

    def _try(self, host, cap):
        """the descriptor of a slot file of the host that nobody holds; -1 when all are held; None when files cannot be used here"""
        name = re.sub(r'[^A-Za-z0-9_.-]', '_', str(host))[:60] or 'host'
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            for i in range(cap):
                fd = os.open(str(self.dir / f'{name}.{i}.flock'), os.O_RDWR | os.O_CREAT)
                if machine._try(fd):
                    return fd
                os.close(fd)
        except OSError:
            return None
        return -1

    def acquire(self, host, stop=None):
        """wait for a slot of the host; returns what release() takes. `stop` (an Event) ends the wait with 'stopped'"""
        ticket = object()
        with self.cond:
            self.line.setdefault(host, deque()).append(ticket)
        try:
            while True:
                if stop is not None and stop.is_set():
                    raise errors.ProviderError('stopped', None, None, 'the role was stopped')
                cap = self.cap(host)
                with self.cond:
                    mine = self.line[host][0] is ticket and self.held.get(host, 0) < cap
                    if mine:
                        self.held[host] = self.held.get(host, 0) + 1
                if mine:
                    fd = self._try(host, cap)
                    if fd != -1:
                        return host, fd
                    with self.cond:
                        self.held[host] -= 1
                with self.cond:
                    self.cond.wait(self.poll)
        finally:
            with self.cond:
                self.line[host].remove(ticket)
                self.cond.notify_all()

    def release(self, slot):
        host, fd = slot
        if fd is not None:
            machine._release(fd)
        with self.cond:
            self.held[host] = max(0, self.held.get(host, 1) - 1)
            self.cond.notify_all()

    def waiting(self, host):
        """how many requests of this process stand in the line of the host (the ones in flight are not in it)"""
        with self.cond:
            return len(self.line.get(host, ()))


class Budget:
    """Q4: the requests one question may send upstream, in one count: the first, the tries after a 429 or an overload, the
    corrections of a refused body, the resume of a cut stream, the empty answer asked again, the repairs of a tool call. When it
    is spent the next one is not sent: ProviderError 'budget'. n None: no cap, still counted. refill(): a new round of the
    same question (the model asked for a search and gets the result): a search is not counted as a retry. count(host) is told
    of every request, so a consult can say at the end how many went to each host."""

    def __init__(self, n=5, count=None):
        self.n, self.used, self.total, self.hosts, self.count = n, 0, 0, {}, count
        self.lock = threading.Lock()

    def spend(self, host='', why='request'):
        with self.lock:
            if self.n is not None and self.used >= self.n:
                raise errors.ProviderError('budget', None, None, f'the question has used its {self.n} requests to the hosts: the next ({why}) was not sent')
            self.used += 1
            self.total += 1
            self.hosts[host] = self.hosts.get(host, 0) + 1
        if self.count:
            self.count(host)

    def left(self):
        with self.lock:
            return None if self.n is None else max(0, self.n - self.used)

    def refill(self):
        with self.lock:
            self.used = 0


class _Lane:
    def __init__(self, rpm, concurrency):
        self.rpm, self.concurrency, self.base_rpm, self.slow_until = rpm, concurrency, rpm, 0.0   # slow_until: a 429 with no word halved rpm
        self.starts, self.inflight = deque(), 0
        self.ready_at, self.probe, self.failures, self.last_error = 0.0, False, 0, None   # the recovery episode


class Limiter:
    def __init__(self, sleep=time.sleep, clock=time.monotonic, path=None, slots=None):
        self.cond = threading.Condition()
        self.slots = slots                              # Q1: HostSlots (one request in flight per host, across processes), or None: no queue
        self.path, self.path_seen = path, None          # path: hosts out of quota, shared by every process of this user
        self.lanes, self.quota, self.sleep, self.clock = {}, {}, sleep, clock
        self.windows, self.hits, self.seen = {}, {}, set()       # lane name -> {window: {limit, remaining, reset_at}}; route -> 429 times
        self.daily, self.today = {}, {}                          # (provider, key) -> free requests a day; -> [UTC day, requests started]
        self.out, self.paid = {}, {}                             # name (or provider, key, model) -> wall clock when it comes back; (provider, key) -> {model: when it stops counting} that asked for money

    def _name(self, provider, key, model):
        scope = limits_of(provider)[2]
        return (provider, fingerprint(key), model if scope == 'model' else '*')

    def _lane(self, provider, key, model):
        rpm, conc, _ = limits_of(provider)
        return self.lanes.setdefault(self._name(provider, key, model), _Lane(rpm, conc))

    def _blocked(self, names):
        """a route that said its quota is over (or sent a long Retry-After) fails at once, for who asks and for who already waits:
        said with the time it ends and the seconds left, so a caller knows when to come back (free-claude-code's "retry this route in N s")"""
        with self.cond:
            self._sync()
            until = max((self.out.get(n, 0) for n in names), default=0)
            left = until - time.time()
            if left > 0:
                raise errors.ProviderError('quota', None, left, 'this host said its quota is over (limiter), blocked until '
                                           + time.strftime('%Y-%m-%d %H:%M', time.localtime(until)) + f': retry this route in {int(left)} s')

    def _admit(self, lane, stop, names=()):
        """wait for a start in the window, a free slot and (during an episode) the probe's turn; True when this one is
        the probe. A host out of quota fails here at once, who already waits for its lane too"""
        with self.cond:
            while True:
                if stop is not None and stop.is_set():
                    raise errors.ProviderError('stopped', None, None, 'the role was stopped')
                self._sync()
                if lane.slow_until and self.clock() >= lane.slow_until:
                    lane.rpm, lane.slow_until = lane.base_rpm, 0.0
                self._blocked(names)
                now = self.clock()
                while lane.starts and lane.starts[0] <= now - WINDOW:
                    lane.starts.popleft()
                wait = 0.0
                if lane.failures and (lane.probe or now < lane.ready_at):
                    wait = max(0.05, lane.ready_at - now) if not lane.probe else 0.5
                elif len(lane.starts) >= lane.rpm:
                    wait = lane.starts[0] + WINDOW - now
                elif lane.inflight >= lane.concurrency:
                    wait = 0.5
                else:
                    lane.starts.append(now)
                    lane.inflight += 1
                    probe = bool(lane.failures)
                    lane.probe = lane.probe or probe
                    return probe
                self.cond.wait(min(max(wait, 0.01), 1.0))

    def _done(self, lane, probe, error, neutral=False):
        """neutral: an answer that says nothing of the lane (402, 400...): it only frees the slot. A success closes the
        episode only when it is the probe's (a request admitted before the failure proves nothing about now)"""
        with self.cond:
            lane.inflight -= 1
            if probe:
                lane.probe = False
            if neutral:
                pass
            elif error is None:
                if probe or not lane.failures:
                    lane.failures, lane.last_error = 0, None
            elif probe or not lane.failures:            # the first failure opens the episode, the probe's failure prolongs it
                lane.failures += 1
                lane.last_error = error.kind
                backoff = min(BASE_DELAY * 2 ** (lane.failures - 1), MAX_DELAY) + random.uniform(0, JITTER)
                lane.ready_at = self.clock() + max(backoff, error.retry_after or 0.0)
            self.cond.notify_all()

    def _tokens(self, provider, key, model, tokens, stop):
        """wait until the provider's token window (x-ratelimit-remaining-tokens) holds this request, then take its tokens
        at once so that two roles do not both pass on the same remainder. A request larger than the whole window waits for a
        full window (the provider then refuses it and the adapter cuts its max_tokens to fit); a window never seen does not wait"""
        name = self._name(provider, key, model)
        with self.cond:
            while True:
                if stop is not None and stop.is_set():
                    raise errors.ProviderError('stopped', None, None, 'the role was stopped')
                now = self.clock()
                wins = [w for k, w in self.windows.get(name, {}).items() if 'token' in k and w.get('limit') and w.get('remaining') is not None]
                for w in wins:                          # a window past its reset is full again
                    if w.get('reset_at') is not None and w['reset_at'] <= now:
                        w['remaining'], w['reset_at'] = w['limit'], now + WINDOW     # shortcut: the next reset is unknown until an answer says it; a minute, as TPM windows are
                short = [w for w in wins if w['remaining'] < min(tokens, w['limit']) and w.get('reset_at')]
                if not short:
                    for w in wins:
                        w['remaining'] = max(0.0, w['remaining'] - tokens)
                    return
                self.cond.wait(min(max(0.05, min(w['reset_at'] for w in short) - now), 1.0))

    def _pause(self, seconds, stop):
        """wait this long; a stop ends it at once (the next admission then says the role was stopped)"""
        if stop is not None:
            stop.wait(seconds)
        else:
            self.sleep(seconds)

    def run(self, provider, key, model, fn, stop=None, tokens=None, attempts=ATTEMPTS, budget=None, on_turn=None, max_wait=None):
        """fn() under the limiter, attempted up to 10 times while the failure is one a wait can fix. fn raises
        errors.ProviderError (or an httpx error); anything else goes straight up. stop: a threading.Event that ends the
        waiting (the role was stopped). tokens: what the request will count against the provider's tokens per minute
        (its input and its max_tokens): it waits for the window to hold them. attempts: fewer than 10 when the caller has
        another host to go to (the last error is raised after them). budget: a Budget, spent at every request sent (Q4).
        on_turn: called once, when the request has its turn on the host (its slot is taken): what a timer that must not
        count the wait in the line starts from (ping, probe).
        max_wait (C2): the longest wait the host asks (Retry-After) that is worth waiting for: a longer one is not waited for, the
        route is out for that long and the error comes at once, for a caller that has another route to go to (None: it waits,
        up to LONG_RETRY). A 429 that says too many concurrent requests (C5) is waited for a second, not counted as a failure of the lane
        With slots (Q1) a request holds its host's slot while it is in flight and not while it waits to try again"""
        lane = self._lane(provider, key, model)
        names = (self._name(provider, key, model), (provider, fingerprint(key), model))
        last, told, pause = None, False, 0.0
        for n in range(max(1, int(attempts or ATTEMPTS))):
            if pause:                                          # C5: outside the slot, so the other models of the host go on
                self._pause(pause, stop)
                pause = 0.0
            slot = None
            try:
                try:
                    if tokens:
                        self._tokens(provider, key, model, tokens, stop)
                    self._blocked(names)                       # before the line: a host out of quota is not waited for
                    if self.slots is not None:
                        slot = self.slots.acquire(provider, stop)
                    if on_turn and not told:
                        told = True
                        on_turn()
                    probe = self._admit(lane, stop, names)
                except errors.ProviderError as e:
                    if e.kind == 'stopped' and last:           # the cause, not "stopped": what the host said the tries before
                        raise errors.ProviderError('stopped', last.status, None, f'stopped after {n + 1} tries, the last: {last.kind} {last.status or ""} {last.detail[:200]}')
                    raise
                if budget is not None:
                    try:
                        budget.spend(provider, 'retry' if n else 'request')
                    except errors.ProviderError:
                        self._done(lane, probe, None, neutral=True)
                        raise
                self._count(provider, key, model)
                try:
                    out = fn()
                except Exception as exc:
                    err = errors.from_exception(exc) if not isinstance(exc, errors.ProviderError) else exc
                    if err.kind in errors.RETRYABLE and (err.retry_after or 0) > LONG_RETRY:
                        err = errors.ProviderError('quota', err.status, err.retry_after, err.detail)   # Q6: a long Retry-After closes the route for that long, whatever the status
                    if err.kind in ('rate_limit', 'quota'):
                        with self.cond:
                            self.hits.setdefault((provider, model), deque(maxlen=200)).append(self.clock())
                    if err.kind in ('quota', 'payment', 'account', 'not_found', 'forbidden'):
                        self._mark_out(provider, key, model, err)
                    if err.kind == 'rate_limit' and err.retry_after is None:
                        with self.cond:                        # a 429 with no Retry-After: the free tier is tighter than written, half the pace for 10 minutes
                            lane.rpm, lane.slow_until = max(1, lane.base_rpm // 2), self.clock() + 600
                    if max_wait is not None and err.kind in errors.RETRYABLE and (err.retry_after or 0) > max_wait:
                        self._mark_out(provider, key, model, err)           # C2: another route is free: this one is out for the time it asked, and not waited for
                        self._done(lane, probe, None, neutral=not probe)
                        raise err
                    if err.kind == 'overloaded' and err.status == 429:      # C5: crowded, not over its rate: a second's pause, no episode, no half pace
                        self._done(lane, probe, None, neutral=not probe)
                        last, pause = err, err.retry_after or CROWD_S
                        continue
                    if err.kind != 'stream_cut' and err.kind not in errors.RETRYABLE:
                        self._done(lane, probe, None, neutral=not probe)    # not the lane's fault; a probe that got an answer reopens it
                        raise err
                    self._done(lane, probe, err)
                    if err.kind == 'stream_cut':
                        raise err                        # the caller resumes from the partial answer, it is not resent whole
                    last = err
                    continue
                self._done(lane, probe, None)
                return out
            finally:
                if slot is not None:
                    self.slots.release(slot)
        raise last

    def _mark_out(self, provider, key, model, err):
        """no more requests until it is back: to this model, to the whole host when it said its day is over (a host that
        counts per model: that model) or when a second model asks for money (one alone may be paid only). Written to the
        shared file under its lock, so every process of the user sees it. Q6: only a payment error counts toward "the whole
        host asks for money" (before, any later error did), and what counts is forgotten after PAID_S"""
        wall, wide, one = time.time(), self._name(provider, key, model), (provider, fingerprint(key), model)
        until = (int(wall // 86400) + 1) * 86400 if errors.daily(err) else wall + (GONE_S if err.kind in ('not_found', 'forbidden') else err.retry_after or OUT_SHORT)
        with self.cond:
            host_wide = (err.kind == 'quota' and errors.daily(err)) or str(err.detail).startswith('an HTML error page')   # M2: a gateway down is the host's
            if err.kind in ('payment', 'account'):
                paid = self.paid.setdefault(wide[:2], {})
                paid[model] = wall + PAID_S
                for m in [m for m, gone in paid.items() if gone <= wall]:
                    del paid[m]
                host_wide = host_wide or (len(paid) > 1 and provider not in MIXED) or getattr(err, 'todo', '') in ('github', 'verify')   # MIXED: free and paid models on one host: money for one says nothing of the others
            name = wide if host_wide else one
            self._edit_out(lambda out: out.__setitem__(name, max(until, out.get(name, 0))))
            self.cond.notify_all()

    def _sync(self):
        """what other processes found out (the viewer, a script of the user): the shared file is the truth, read again when it changed.
        Q6: it replaces what this process held, so a clear() made by another process is not undone by one that never saw it"""
        if not self.path:
            return
        try:
            st = self.path.stat()
        except OSError:
            return
        sig = (st.st_mtime_ns, st.st_size)
        if sig == self.path_seen:
            return
        self.path_seen = sig
        try:
            got = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        now = time.time()
        self.out = {tuple(k.split('|', 2)): u for k, u in got.items() if len(k.split('|', 2)) == 3 and isinstance(u, (int, float)) and u > now}

    @contextlib.contextmanager
    def _file_lock(self):
        """the OS lock of the shared file for one read-change-write (best effort: five seconds, then without it)"""
        fd = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.path.with_suffix('.flock')), os.O_RDWR | os.O_CREAT)
            end = time.time() + 5
            while not machine._try(fd) and time.time() < end:
                time.sleep(0.02)
        except OSError:
            pass
        try:
            yield
        finally:
            if fd is not None:
                machine._release(fd)

    def _edit_out(self, fn):
        """fn(out) changes the blocks in place; with a shared file: read it, change, write it whole, all under its lock (two
        processes do not lose each other's change). Returns what fn returns"""
        with self.cond:
            if not self.path:
                return fn(self.out)
            with self._file_lock():
                self._sync()
                got = fn(self.out)
                now = time.time()
                data = {'|'.join(n): u for n, u in self.out.items() if u > now}
                try:
                    tmp = self.path.with_suffix(f'.{os.getpid()}.tmp')
                    tmp.write_text(json.dumps(data), encoding='utf-8')
                    os.replace(tmp, self.path)
                    st = self.path.stat()
                    self.path_seen = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
                return got

    def blocks(self):
        """[(provider, key fingerprint, model or '*', until)] still in force, the soonest end first: `spawn blocks`"""
        wall = time.time()
        with self.cond:
            self._sync()
            return sorted(((n[0], n[1], n[2], u) for n, u in self.out.items() if u > wall), key=lambda x: x[3])

    def clear(self, provider=None):
        """take the blocks off (of one provider, or all) to try again on purpose; returns how many"""
        def drop(out):
            gone = [n for n in out if provider is None or n[0] == provider]
            for n in gone:
                del out[n]
            return len(gone)
        return self._edit_out(drop)

    def is_out(self, provider, model, key=None):
        """the host said its quota is over, or wants money"""
        scoped = model if limits_of(provider)[2] == 'model' else '*'
        wall = time.time()
        with self.cond:
            self._sync()
            return any(until > wall and n[0] == provider and n[2] in (scoped, model) and (key is None or n[1] == fingerprint(key))
                       for n, until in self.out.items())

    def _count(self, provider, key, model):
        """one request started today on this key (OpenRouter counts the free requests per UTC day)"""
        day = time.strftime('%Y-%m-%d', time.gmtime())
        with self.cond:
            self.seen.add((provider, model))
            c = self.today.setdefault((provider, fingerprint(key)), [day, 0])
            if c[0] != day:
                c[:] = [day, 0]
            c[1] += 1

    def observe(self, provider, key, model, headers):
        """what an answer's x-ratelimit-* headers say of the provider's windows (any answer, a 429 too)"""
        got = {}
        for name, value in (headers.items() if hasattr(headers, 'items') else []):
            m = _RL.fullmatch(str(name).strip())
            if not m:
                continue
            w = got.setdefault(_window_name(m[2]), {})
            if m[1].lower() == 'reset':
                s = reset_seconds(value)
                if s is not None:
                    w['reset_at'] = self.clock() + s
            else:
                try:
                    w[m[1].lower()] = float(str(value).strip())
                except ValueError:
                    pass
        if got:
            with self.cond:
                self.seen.add((provider, model))
                wins = self.windows.setdefault(self._name(provider, key, model), {})
                for wname, vals in got.items():             # an answer may give only some fields of a window: merge them
                    wins.setdefault(wname, {}).update(vals)

    def note_daily(self, provider, key, limit):
        """a daily limit of free requests (OpenRouter /key free_model_daily_requests)"""
        if isinstance(limit, (int, float)) and limit > 0:
            with self.cond:
                self.daily[(provider, fingerprint(key))] = float(limit)

    def refresh_openrouter(self, key, client=None):
        """OpenRouter's /key into the quota (credits) and the daily free requests: one GET, only when called"""
        from spawn import keys
        info = keys.openrouter_limits(key, client)
        self.note_quota('open_router', key, info.get('limit_remaining'), info.get('limit'))
        self.note_daily('open_router', key, info.get('free_model_daily_requests'))
        return info

    def tpm_of(self, provider, model, key=None):
        """Q9: the tokens a minute one request of this route may hold: the limit its headers showed (the window the limiter keeps),
        else what is known of the host at the start; None when neither"""
        seen = self.route(provider, model, key).get('limit_tokens')
        return seen or tpm_start(provider)

    def route(self, provider, model, key=None):
        """what is left on one route: {quota 0..1|None, remaining_requests, limit_requests, remaining_tokens, limit_tokens,
        reset_s (of the tightest window), recent_429 (10 min), cooldown_s, down, inflight}. key None: the best key seen"""
        now, wall = self.clock(), time.time()
        with self.cond:
            scope = limits_of(provider)[2]
            names = [n for n in set(self.windows) | set(self.lanes) | {(p, f, '*') for p, f in self.daily}
                     if n[0] == provider and n[2] == (model if scope == 'model' else '*')
                     and (key is None or n[1] == fingerprint(key))]
            best = None
            for name in names:
                wins = {k: dict(v) for k, v in self.windows.get(name, {}).items()}
                limit = self.daily.get(name[:2])
                if limit:
                    day = time.strftime('%Y-%m-%d', time.gmtime())
                    used = self.today.get(name[:2], [day, 0])
                    midnight = (int(wall // 86400) + 1) * 86400
                    wins['requests-day-free'] = {'limit': limit, 'remaining': max(0.0, limit - (used[1] if used[0] == day else 0)),
                                                 'reset_at': now + midnight - wall}
                for w in wins.values():                     # a window past its reset is full again
                    if w.get('reset_at') is not None and w['reset_at'] <= now and w.get('limit'):
                        w['remaining'] = w['limit']
                rated = [(w['remaining'] / w['limit'], k, w) for k, w in wins.items()
                         if w.get('limit') and w.get('remaining') is not None]
                tight = min(rated, key=lambda x: x[0]) if rated else None
                req = min(((s, w) for s, k, w in rated if 'token' not in k), key=lambda x: x[0], default=(None, {}))[1]
                tok = min(((s, w) for s, k, w in rated if 'token' in k), key=lambda x: x[0], default=(None, {}))[1]
                lane = self.lanes.get(name)
                d = {'quota': round(max(0.0, min(1.0, tight[0])), 3) if tight else None,
                     'remaining_requests': req.get('remaining'), 'limit_requests': req.get('limit'),
                     'remaining_tokens': tok.get('remaining'), 'limit_tokens': tok.get('limit'),
                     'reset_s': round(max(0.0, tight[2]['reset_at'] - now), 1) if tight and tight[2].get('reset_at') is not None else None,
                     'cooldown_s': round(max(0.0, lane.ready_at - now)) if lane and lane.failures else 0,
                     'down': bool(lane and lane.failures >= 3), 'inflight': lane.inflight if lane else 0}
                if best is None or (d['quota'] if d['quota'] is not None else -1) > (best['quota'] if best['quota'] is not None else -1):
                    best = d
            best = best or {'quota': None, 'remaining_requests': None, 'limit_requests': None, 'remaining_tokens': None,
                            'limit_tokens': None, 'reset_s': None, 'cooldown_s': 0, 'down': False, 'inflight': 0}
            best['recent_429'] = sum(1 for x in self.hits.get((provider, model), ()) if now - x <= RECENT)
            best['down'] = best['down'] or self.is_out(provider, model, key)
            return best

    def routes(self):
        """{"provider:model": route()} of every route that has been used or has answered"""
        with self.cond:
            seen = sorted(self.seen)
        return {f'{p}:{m}': self.route(p, m) for p, m in seen if m}

    def note_quota(self, provider, key, left=None, limit=None):
        """what the provider says of its free quota (OpenRouter /key: limit_remaining, limit)"""
        with self.cond:
            self.quota[(provider, fingerprint(key))] = (left, limit, time.time())

    def snapshot(self):
        """{provider: {'quota': 0..1 or None, 'down': bool, 'cooldown_s': seconds}} for the Hangar and the role cards"""
        out, now = {}, self.clock()
        with self.cond:
            for (provider, _, _), lane in self.lanes.items():
                d = out.setdefault(provider, {'quota': None, 'down': False, 'cooldown_s': 0})
                if lane.failures:
                    d['cooldown_s'] = max(d['cooldown_s'], round(max(0.0, lane.ready_at - now)))
                    d['down'] = d['down'] or lane.failures >= 3
            for (provider, _), (left, limit, _) in self.quota.items():
                if isinstance(left, (int, float)) and isinstance(limit, (int, float)) and limit > 0:
                    d = out.setdefault(provider, {'quota': None, 'down': False, 'cooldown_s': 0})
                    d['quota'] = round(max(0.0, min(1.0, left / limit)), 3)
            credits = {p for p, _ in self.quota}
        for name, r in self.routes().items():               # no credits figure: the best route of the provider
            p = name.split(':', 1)[0]
            d = out.setdefault(p, {'quota': None, 'down': False, 'cooldown_s': 0})
            if r['quota'] is not None and p not in credits:
                d['quota'] = max(d['quota'] or 0.0, r['quota'])
        return out


def out_path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'out.json'


LIMITER = Limiter(path=out_path(), slots=HostSlots(slots_dir()))   # one per process; what is out of quota and who is in flight on a host are shared through files


def _prova():
    """a fake clock and fake calls: the window, the in-flight cap, the single probe, Retry-After, 10 attempts.
    python -m spawn.limiter"""
    t = [1000.0]
    lim = Limiter(sleep=lambda s: None, clock=lambda: t[0])
    lane = lim._lane('open_router', 'k', 'm')
    assert lim._lane('open_router', 'k', 'other') is lane and lim._lane('groq', 'k', 'a') is not lim._lane('groq', 'k', 'b')
    for _ in range(20):
        lim._admit(lane, None)
        lane.inflight -= 1
    threading.Timer(0.2, lambda: t.__setitem__(0, t[0] + 61)).start()
    lim._admit(lane, None)                               # the 21st waits for the window (the timer moves the clock)
    assert t[0] >= 1061
    lane.inflight -= 1
    calls = []

    def flaky():
        calls.append(t[0])
        if len(calls) < 3:
            raise errors.ProviderError('rate_limit', 429, 0.0 if len(calls) == 1 else 5.0, 'x')
        return 'ok'

    def tick():
        while not done.is_set():
            t[0] += 1
            time.sleep(0.005)
    done = threading.Event()
    threading.Thread(target=tick, daemon=True).start()
    assert lim.run('groq', 'k', 'm1', flaky) == 'ok' and len(calls) == 3
    assert calls[2] - calls[1] >= 5, calls             # Retry-After 5 s respected
    try:
        lim.run('groq', 'k', 'm2', lambda: (_ for _ in ()).throw(errors.ProviderError('payment', 402)))
        raise AssertionError('402 retried')
    except errors.ProviderError as e:
        assert e.kind == 'payment' and lim._lane('groq', 'k', 'm2').failures == 0
    n = []

    def always():
        n.append(1)
        raise errors.ProviderError('overloaded', 503)
    try:
        lim.run('groq', 'k', 'm3', always)
        raise AssertionError('no error after 10 attempts')
    except errors.ProviderError as e:
        assert e.kind == 'overloaded' and len(n) == ATTEMPTS
    n.clear()
    try:
        lim.run('groq', 'k', 'm4', always, attempts=3)
        raise AssertionError('no error after 3 attempts')
    except errors.ProviderError as e:
        assert e.kind == 'overloaded' and len(n) == 3                      # a role with another host does not wait for 10
    lane6 = lim._lane('mistral', 'k6', 'a')               # another request's 402 or late success does not close an open episode
    lane6.failures, lane6.ready_at, lane6.inflight = 1, t[0] + 100, 2
    lim._done(lane6, False, None, neutral=True)
    lim._done(lane6, False, None)
    assert lane6.failures == 1 and lane6.inflight == 0
    snap = lim.snapshot()
    assert snap['groq']['down'] is True and 'k' not in str(snap).replace('groq', '')
    # three roles on one key: during an episode only one probe goes, the others wait for its answer
    lane4 = lim._lane('nvidia_nim', 'shared', 'x')
    lane4.failures, lane4.ready_at = 1, t[0]
    seen, gate = [], threading.Event()

    def role(i):
        def call():
            seen.append(i)
            gate.wait(2)
            return i
        return lim.run('nvidia_nim', 'shared', 'x', call)
    ths = [threading.Thread(target=role, args=(i,)) for i in range(3)]
    [x.start() for x in ths]
    time.sleep(0.3)
    assert len(seen) == 1, seen                         # one probe in flight, two waiting
    gate.set()
    [x.join(5) for x in ths]
    assert sorted(seen) == [0, 1, 2] and lane4.failures == 0
    stop = threading.Event()
    lane5 = lim._lane('cohere', 'k', 'x')
    lane5.failures, lane5.ready_at = 1, t[0] + 10 ** 6
    threading.Timer(0.2, stop.set).start()
    try:
        lim.run('cohere', 'k', 'x', lambda: 1, stop)
        raise AssertionError('stop ignored')
    except errors.ProviderError:
        pass
    lim.note_quota('open_router', 'k', 30, 50)
    assert lim.snapshot()['open_router']['quota'] == 0.6
    # quota per route, from the headers of three providers
    import json
    now = time.time()
    assert abs(reset_seconds('1m26.4s') - 86.4) < 1e-9 and reset_seconds('120ms') == 0.12 and reset_seconds('7.66') == 7.66
    assert abs(reset_seconds(str(int((now + 30) * 1000)), now) - 30) < 0.01 and abs(reset_seconds(str(now + 45), now) - 45) < 0.01
    assert 29 <= reset_seconds(email.utils.formatdate(now + 30, usegmt=True)) <= 31 and reset_seconds('soon') is None
    q = Limiter(clock=lambda: t[0])
    q.observe('groq', 'g', 'llama', {'x-ratelimit-limit-requests': '1000', 'x-ratelimit-remaining-requests': '999',
                                     'x-ratelimit-reset-requests': '1m26.4s', 'x-ratelimit-limit-tokens': '6000',
                                     'x-ratelimit-remaining-tokens': '1500', 'x-ratelimit-reset-tokens': '7.66s', 'content-type': 'x'})
    r = q.route('groq', 'llama')
    assert r['quota'] == 0.25 and r['remaining_requests'] == 999 and r['limit_tokens'] == 6000 and abs(r['reset_s'] - 7.7) < 0.11, r
    assert q.route('groq', 'other')['quota'] is None                          # Groq counts per model
    q.observe('cerebras', 'c', 'qwen', {'X-RateLimit-Limit-Requests-Day': '14400', 'X-RateLimit-Remaining-Requests-Day': '7200',
                                        'X-RateLimit-Reset-Requests-Day': '33011.38', 'x-ratelimit-limit-tokens-minute': '60000',
                                        'x-ratelimit-remaining-tokens-minute': '59000'})
    r = q.route('cerebras', 'qwen')
    assert r['quota'] == 0.5 and r['remaining_requests'] == 7200 and r['remaining_tokens'] == 59000, r
    q.observe('open_router', 'o', 'a:free', {'X-RateLimit-Limit': '20', 'X-RateLimit-Remaining': '5',
                                             'X-RateLimit-Reset': str(int((time.time() + 30) * 1000))})
    r = q.route('open_router', 'b:free')                                        # OpenRouter counts per key: every model of it
    assert r['quota'] == 0.25 and 29 <= r['reset_s'] <= 31, r
    t[0] += 40
    assert q.route('open_router', 'a:free')['quota'] == 1.0                     # past its reset the window is full again
    q.note_daily('open_router', 'o', 50)
    for _ in range(10):
        q.run('open_router', 'o', 'a:free', lambda: 'ok')
    r = q.route('open_router', 'a:free')
    assert r['remaining_requests'] == 40 and r['quota'] == 0.8, r
    try:
        q.run('groq', 'g', 'llama', lambda: (_ for _ in ()).throw(errors.ProviderError('quota', 429)))
    except errors.ProviderError:
        pass
    assert q.route('groq', 'llama')['recent_429'] == 1 and set(q.routes()) >= {'groq:llama', 'cerebras:qwen', 'open_router:a:free'}
    t[0] += RECENT + 1
    assert q.route('groq', 'llama')['recent_429'] == 0
    assert q.snapshot()['cerebras']['quota'] == 0.5 and fingerprint('o') not in json.dumps([q.routes(), q.snapshot()])
    # tokens per minute: a request waits for the window to hold it, and takes its tokens at once
    tp = Limiter(clock=lambda: t[0])
    tp.observe('groq', 'g', 'oss', {'x-ratelimit-limit-tokens': '8000', 'x-ratelimit-remaining-tokens': '8000', 'x-ratelimit-reset-tokens': '60s'})
    tp.run('groq', 'g', 'oss', lambda: 'first', tokens=7000)
    assert tp.route('groq', 'oss')['remaining_tokens'] == 1000
    start = t[0]
    threading.Timer(0.3, lambda: t.__setitem__(0, t[0] + 61)).start()      # the window resets a minute later
    assert tp.run('groq', 'g', 'oss', lambda: 'second', tokens=7000) == 'second' and t[0] - start >= 61
    start = t[0]
    threading.Timer(0.3, lambda: t.__setitem__(0, t[0] + 61)).start()
    assert tp.run('groq', 'g', 'oss', lambda: 'huge', tokens=50000) == 'huge' and t[0] - start >= 61    # larger than the window: a full one
    stop2 = threading.Event()
    tp.observe('groq', 'g', 'oss', {'x-ratelimit-remaining-tokens': '10', 'x-ratelimit-reset-tokens': '600s'})
    threading.Timer(0.2, stop2.set).start()
    try:
        tp.run('groq', 'g', 'oss', lambda: 'x', stop=stop2, tokens=7000)
        raise AssertionError('stop ignored while waiting for tokens')
    except errors.ProviderError as e:
        assert e.kind == 'stopped' and e.action == 'none'      # not a failure of the host: the runner must not switch
    done.set()
    print('limiter ok')


if __name__ == '__main__':
    _prova()
