# Adattato da free-claude-code (Alishahryar1), AGPL-3.0-only, commit 707b6dd: src/free_claude_code/providers/openai_chat/
# (transport.py, profiles.py, reasoning.py, reasoning_details.py, usage.py, tool_calls.py), providers/groq/tpm.py,
# providers/google_openai/thought_signatures.py, providers/nvidia_nim/client.py (retry_request_body)
"""One adapter for every provider of the spawn mode: they all speak OpenAI Chat Completions.

chat() sends the role's messages as they are (no Anthropic conversion: the roles already speak this format), streams the
answer and returns it as the assistant message to append to the history, with what the next request must carry back
intact: reasoning_content, OpenRouter's reasoning_details (merged by index and type, as free-claude-code does) and each
tool call's extra_content (Gemini's thought signatures). max_tokens is always set.

What differs between providers is data (PROFILES): the name of the max-tokens field, how reasoning is asked for and with
which words, names stripped from messages, extra headers. A request the provider refuses for one of these fields is
corrected once and sent again: without the reasoning fields, without the reasoning carried in the history, without the
usage option, or (Groq) with the output budget cut to its tokens-per-minute allowance.

list_models() returns the provider's models as plain dicts, with free when the provider says so."""
import copy
import json
import queue
import re
import threading
import time

import httpx

from spawn import errors, corrections
from spawn.providers import catalog

ATTRIBUTION = {'HTTP-Referer': 'https://github.com/ArtyomITA/claude-plugins', 'X-OpenRouter-Title': 'Chatroom (ArtyomITA)'}
CONNECT, READ = 10.0, 180.0
READ_THINK = 900.0         # Q10: seconds without a byte for a model that reasons (effort medium or more) or a host that answers whole: a role was cut at 180 s while it thought
LIST_ATTEMPTS = 2          # a model list is tried twice, not ten times: a host down (xKiro 521, 9/12) cost 5 minutes of a refresh
EFFORTS = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')
VOCAB = {'all': {e: e for e in EFFORTS},
         'lmh': {'minimal': 'low', 'low': 'low', 'medium': 'medium', 'high': 'high', 'xhigh': 'high', 'max': 'high'},
         'lmhmax': {'minimal': 'low', 'low': 'low', 'medium': 'medium', 'high': 'high', 'xhigh': 'max', 'max': 'max'},
         'gemini': {'minimal': 'minimal', 'low': 'low', 'medium': 'medium', 'high': 'high', 'xhigh': 'high', 'max': 'high'}}
GOOGLE_SKIP_SIGNATURE = 'skip_thought_signature_validator'

# per provider: mt = the max-tokens field; reasoning = how effort travels: ('effort', vocab) reasoning_effort,
# ('object', vocab) a reasoning object, 'thinking' Z.ai's thinking object, ('template', field) chat_template_kwargs,
# ('flag', field) a top-level boolean; names = strip message names; ua = User-Agent
PROFILES = {
    'open_router': {'reasoning': ('object', 'all')},
    'nvidia_nim': {'reasoning': ('effort', 'all')},
    'groq': {'mt': 'max_completion_tokens', 'reasoning': ('effort', 'lmh'), 'names': True},
    # Google's stream keeps the connection open some 20 s after the last token: one plain answer is far faster (3,7 s
    # against 26,6 s measured on the same body); the roles do not need the tokens as they come
    'gemini': {'reasoning': ('effort', 'gemini'), 'stream': False},
    'mistral': {}, 'mistral_codestral': {},
    'cerebras': {'mt': 'max_completion_tokens', 'reasoning': ('effort', 'lmh')},
    'sambanova': {'reasoning': ('effort', 'lmh')},
    'cohere': {'reasoning': ('effort', {e: 'high' for e in EFFORTS}), 'names': True},
    'cloudflare': {'mt': 'max_completion_tokens', 'reasoning': ('template', 'thinking'), 'flat': True},   # flat: content as a string
    'huggingface': {}, 'siliconflow': {}, 'tokenrouter': {}, 'llm7': {},
    'ollama_cloud': {'reasoning': ('effort', 'lmhmax')},
    'kilo': {'reasoning': ('object', 'all')},
    'opencode_zen': {'ua': 'opencode'},
    'vercel': {'reasoning': ('object', 'all')},
    'zenmux': {'mt': 'max_completion_tokens', 'reasoning': ('object', 'all')},
    'orcarouter': {'reasoning': ('effort', 'lmh')},
    'nararoute': {'reasoning': ('effort', 'lmh')},
    'xkiro': {'reasoning': ('effort', 'all')},
    'zai_api': {'reasoning': 'thinking'},
    'agnes': {'reasoning': ('template', 'enable_thinking')},
    'poolside': {'reasoning': ('template', 'enable_thinking')},
    'novita': {'reasoning': ('flag', 'enable_thinking')},
    'ovhcloud': {}, 'requesty': {}, 'inferbase': {}, 'routeway': {}, 'tokenharbor': {}, 'opentyphoon': {}, 'cheapllm': {}, 'freeinference': {},   # 1.3.7
}
REASONING_FIELDS = ('reasoning_effort', 'reasoning', 'thinking', 'chat_template_kwargs', 'enable_thinking')
HISTORY_REASONING = ('reasoning_content', 'reasoning_details', 'reasoning')


# ------------------------------------------------------------------ the request
def profile(provider):
    """what differs for this host: its PROFILES entry, else the 'profile' of its catalog entry (a host added there only), else nothing"""
    got = PROFILES.get(provider)
    if got is None:
        try:
            got = catalog.get(provider).get('profile')
        except Exception:
            got = None
    return got or {}


def build_body(provider, model, messages, tools=None, max_tokens=4096, effort=None, session_id=None):
    """the Chat Completions body for one provider; messages are deep-copied, never changed in place"""
    p = profile(provider)
    msgs = prepare_history(messages, provider)
    if p.get('names'):
        for m in msgs:
            m.pop('name', None)
    if provider == 'gemini':
        _gemini_signatures(msgs)
    body = {'model': model, 'messages': msgs, 'stream': True, 'stream_options': {'include_usage': True},
            p.get('mt', 'max_tokens'): int(max_tokens)}
    if p.get('stream') is False:
        body['stream'] = False
        del body['stream_options']
    if tools:
        body['tools'] = tools
    how = p.get('reasoning')
    if effort == 'off' and how:                      # thinking off where the provider has a switch (an empty answer, asked again)
        kind = how if isinstance(how, str) else how[0]
        if kind == 'object':
            body['reasoning'] = {'enabled': False}
        elif kind == 'template':
            body['chat_template_kwargs'] = {how[1]: False}
        elif kind == 'flag':
            body[how[1]] = False
        effort = None
    if effort and how:
        if how == 'thinking':
            body['thinking'] = {'type': 'enabled', 'clear_thinking': False}
        else:
            kind, arg = how
            word = (VOCAB[arg] if isinstance(arg, str) and arg in VOCAB else arg).get(effort) if kind in ('effort', 'object') else None
            if kind == 'effort' and word:
                body['reasoning_effort'] = word
            elif kind == 'object' and word:
                body['reasoning'] = {'effort': word}
            elif kind == 'template':
                body['chat_template_kwargs'] = {arg: True}
            elif kind == 'flag':
                body[arg] = True
    if provider == 'open_router':                    # decision D4: providers that keep the prompts are never used
        # decision D12 (only free models): a host that would charge is never chosen, whatever the model id says
        body['provider'] = {'data_collection': 'deny', 'max_price': {'prompt': 0, 'completion': 0},
                            **({'require_parameters': True} if tools else {})}
        if session_id:
            body['session_id'] = str(session_id)[:128]
    elif session_id and provider in ('kilo', 'zenmux', 'vercel'):
        body['user'] = str(session_id)[:128]
    return body


def prepare_history(messages, provider):
    """a copy of the history for this provider (prepare_history of free-claude-code, simplified): an assistant message
    written on another host (its _origin) loses what only that host can read, its reasoning, reasoning_details and the
    tool calls' extra_content (signatures), and keeps its text and tool calls; _origin itself never travels"""
    out = copy.deepcopy(messages)
    flat = profile(provider).get('flat')
    for m in out:
        origin = m.pop('_origin', None)
        c = m.get('content')
        if flat and c is None:                       # Cloudflare: "'array' not in 'string'", and null refused too
            m['content'] = ''
        elif flat and isinstance(c, list) and all(isinstance(p, dict) and p.get('type') == 'text' for p in c):
            m['content'] = ''.join(p.get('text', '') for p in c)
        if m.get('role') == 'assistant' and origin is not None and origin != provider:
            for f in HISTORY_REASONING:
                m.pop(f, None)
            for c in m.get('tool_calls') or []:
                if isinstance(c, dict):
                    c.pop('extra_content', None)
    return out


def _gemini_signatures(msgs):
    """Gemini wants the thought signature back on the first tool call of each assistant step of the current turn:
    the ones it gave are carried in extra_content; a step without one gets Google's documented skip value"""
    last_user = max((i for i, m in enumerate(msgs) if m.get('role') == 'user'), default=-1)
    for m in msgs[last_user + 1:]:
        calls = m.get('tool_calls') if m.get('role') == 'assistant' else None
        if calls and isinstance(calls[0], dict):
            google = calls[0].setdefault('extra_content', {}).setdefault('google', {})
            google.setdefault('thought_signature', GOOGLE_SKIP_SIGNATURE)


def headers(provider, key):
    h = {'Content-Type': 'application/json', 'Accept': 'application/json' if profile(provider).get('stream') is False else 'text/event-stream',
         **catalog.auth_headers(provider, key)}
    if provider == 'open_router':
        h.update(ATTRIBUTION)
    if profile(provider).get('ua'):
        h['User-Agent'] = profile(provider)['ua']
    return h


# ------------------------------------------------------------------ corrections after a refusal (once each)
_TPM = re.compile(r'tokens\s+per\s+minute\s*\(\s*tpm\s*\)\s*:\s*limit\s+(\d{1,19})\s*,\s*requested\s+(\d{1,19})', re.I)
_CAP = re.compile(r'max[_ ]?(?:completion[_ ])?tokens?\b[^0-9]{0,60}?(?:less than or equal to|<=|at most)\s*(\d{2,7})', re.I)


def correct(body, status, text, used):
    """a corrected copy of body for a refusal we know how to fix, or None; used: the corrections already made"""
    low = text.lower()
    mt = 'max_completion_tokens' if 'max_completion_tokens' in body else 'max_tokens'
    cap = _CAP.search(text)
    if status == 400 and cap and 'cap' not in used and isinstance(body.get(mt), int) and body[mt] > int(cap[1]):
        used.add('cap')                              # Cohere: "max tokens must be less than or equal to 8192"
        return {**body, mt: int(cap[1])}
    if (status == 413 or (status == 429 and 'request too large' in low)) and 'tpm' not in used:
        m = _TPM.search(text)
        mt = 'max_completion_tokens' if 'max_completion_tokens' in body else 'max_tokens'
        if m and int(m[2]) > int(m[1]) and isinstance(body.get(mt), int):
            new = body[mt] - (int(m[2]) - int(m[1]))
            if 0 < new < body[mt]:
                used.add('tpm')
                return {**body, mt: new}
    if status != 400:
        return None
    if 'usage' not in used and ('stream_options' in low or 'include_usage' in low) and 'stream_options' in body:
        used.add('usage')
        return {k: v for k, v in body.items() if k != 'stream_options'}
    if 'history' not in used and any(f in low for f in ('reasoning_content', 'reasoning_details')):
        used.add('history')
        out = copy.deepcopy(body)
        for m in out['messages']:
            for f in HISTORY_REASONING:
                m.pop(f, None)
        return out
    if 'reasoning' not in used and any(f in body for f in REASONING_FIELDS) and re.search(
            r'reasoning|thinking|chat_template|enable_thinking', low):
        used.add('reasoning')
        return {k: v for k, v in body.items() if k not in REASONING_FIELDS}
    return None


LEARN = ('usage', 'history', 'reasoning', 'cap')         # S1: the corrections worth keeping (the tpm one depends on the question)


def apply_lessons(body, learnt):
    """S1: body as the host took it last time: the corrections it taught, made before the request instead of after its refusal"""
    if learnt.get('usage'):
        body = {k: v for k, v in body.items() if k != 'stream_options'}
    if learnt.get('history'):
        body = copy.deepcopy(body)
        for m in body['messages']:
            for f in HISTORY_REASONING:
                m.pop(f, None)
    if learnt.get('reasoning'):
        body = {k: v for k, v in body.items() if k not in REASONING_FIELDS}
    mt = 'max_completion_tokens' if 'max_completion_tokens' in body else 'max_tokens'
    if isinstance(learnt.get('cap'), int) and isinstance(body.get(mt), int) and body[mt] > learnt['cap']:
        body = {**body, mt: learnt['cap']}
    return body


# ------------------------------------------------------------------ the answer
def merge_detail(details, slots, d):
    """one streamed reasoning_details item into the list: same (index or id, type) means the same item, whose text
    fields are appended to (as reasoning_details.py does)"""
    d = copy.deepcopy(dict(d))
    ident = d.get('index', d.get('id'))
    key = (ident, d.get('type'))
    if isinstance(ident, (str, int)) and key in slots:
        cur = details[slots[key]]
        for name, part in d.items():
            if name in ('text', 'summary', 'content', 'reasoning', 'data', 'signature') and isinstance(part, str) \
                    and isinstance(cur.get(name), str):
                cur[name] += part
            else:
                cur[name] = part
    else:
        if isinstance(ident, (str, int)):
            slots[key] = len(details)
        details.append(d)


class Answer:
    """what a stream has said so far; partial() is what a cut-off stream leaves for the resume"""

    def __init__(self, on_delta=None, origin=None):
        self.origin = origin
        self.text, self.reasoning, self.details, self.slots = [], [], [], {}
        self.calls, self.finish, self.usage, self.on_delta, self.reasoning_field = {}, None, {}, on_delta, None
        self.done = False                           # the stream said [DONE]: its own end, whatever it left out

    def size(self):
        """how much real content has come (text, thought, a call's name or arguments): what C1 calls progress; a keep-alive or an empty chunk adds none"""
        return len(self.text) + len(self.reasoning) + len(self.details) + sum(len(c['args']) + bool(c['name']) for c in self.calls.values())

    def feed(self, chunk):
        if isinstance(chunk.get('error'), (dict, str)):
            err = chunk['error'] if isinstance(chunk['error'], dict) else {'message': chunk['error']}
            raise errors.classify(int(err.get('code')) if str(err.get('code', '')).isdigit() else 500, json.dumps(err))
        if isinstance(chunk.get('usage'), dict):
            self.usage = chunk['usage']
        for choice in chunk.get('choices') or []:
            delta = choice.get('delta') or choice.get('message') or {}
            content = delta.get('content')
            if isinstance(content, list):          # Mistral: [{"type": "thinking", ...}, {"type": "text", ...}]
                for part in content:
                    if part.get('type') == 'thinking':
                        think = part.get('thinking')
                        self._reason(''.join(t.get('text', '') for t in think) if isinstance(think, list) else str(think or ''), 'reasoning_content')
                    elif isinstance(part.get('text'), str):
                        self._text(part['text'])
            elif isinstance(content, str):
                self._text(content)
            elif isinstance(content, (int, float)) and not isinstance(content, bool):
                self._text(str(content))            # a number alone in a chunk: digits lost from a fact-check otherwise
            for f in ('reasoning_content', 'reasoning'):
                if isinstance(delta.get(f), str) and delta[f]:
                    self._reason(delta[f], f)
                    break
            for d in delta.get('reasoning_details') or []:
                if isinstance(d, dict):
                    merge_detail(self.details, self.slots, d)
            for tc in delta.get('tool_calls') or []:
                self._call(tc)
            if choice.get('finish_reason'):
                self.finish = choice['finish_reason']

    def _text(self, t):
        if t:
            self.text.append(t)
            if self.on_delta:
                self.on_delta('text', t)

    def _reason(self, t, field):
        if t:
            self.reasoning.append(t)
            self.reasoning_field = self.reasoning_field or field
            if self.on_delta:
                self.on_delta('reasoning', t)

    def _call(self, tc):
        i = tc.get('index')
        i = i if isinstance(i, int) else next((k for k, c in self.calls.items() if tc.get('id') and c['id'] == tc.get('id')), len(self.calls))
        c = self.calls.setdefault(i, {'id': None, 'name': '', 'args': [], 'extra': None})
        if tc.get('id'):
            c['id'] = tc['id']
        fn = tc.get('function') or {}
        if isinstance(fn.get('name'), str) and fn['name']:
            c['name'] = fn['name'] if not c['name'] or fn['name'].startswith(c['name']) else c['name'] + fn['name']
        if isinstance(fn.get('arguments'), str):
            c['args'].append(fn['arguments'])
        if isinstance(tc.get('extra_content'), dict):
            c['extra'] = tc['extra_content']

    def message(self):
        """the assistant message for the history, with what must travel back intact; <think>/<thought> blocks a model
        wrote in its text go to the reasoning"""
        text, thought = split_thoughts(''.join(self.text))
        m = {'role': 'assistant', 'content': text or None, **({'_origin': self.origin} if self.origin else {})}
        reason = ''.join(self.reasoning) + thought
        if reason:
            m[self.reasoning_field or 'reasoning_content'] = reason
        if self.details:
            m['reasoning_details'] = self.details
        if self.calls:
            m['tool_calls'] = []
            for i in sorted(self.calls):
                c = self.calls[i]
                call = {'id': c['id'] or f'call_{i}', 'type': 'function', 'function': {'name': c['name'], 'arguments': ''.join(c['args'])}}
                if c['extra']:
                    call['extra_content'] = c['extra']
                m['tool_calls'].append(call)
        return m

    def result(self):
        msg = self.message()
        text = msg['content'] or ''
        out = int((self.usage or {}).get('completion_tokens') or 0)
        return {'message': msg, 'text': text, 'reasoning': msg.get(self.reasoning_field or 'reasoning_content', ''),
                'tool_calls': msg.get('tool_calls', []), 'finish': self.finish, 'usage': self.usage,
                'usage_suspect': bool(self.usage) and len(text) > 40 and out * 20 < len(text)}   # 1 token out for 5 KB: the count, or the text, is wrong


THOUGHT = re.compile(r'<(think|thinking|thought)>(.*?)(?:</\1>|\Z)', re.S | re.I)


def split_thoughts(text):
    """(text without its thinking blocks, the thinking): Gemma and some distilled models write it inline"""
    found = [m[2].strip() for m in THOUGHT.finditer(text or '')]
    return (THOUGHT.sub('', text).strip(), '\n'.join(found)) if found else (text, '')


def _lines(r, stall, tick):
    """the lines of a stream. With stall (C1) they are read in a thread and handed over here with a None whenever `tick` seconds pass with
    none, so that the silence can be measured and a stop heard; without, as httpx gives them (only its read timeout ends a silent stream)"""
    if not stall:
        yield from r.iter_lines()
        return
    box, end = queue.Queue(), object()

    def pump():
        try:
            for line in r.iter_lines():
                box.put(line)
        except BaseException as exc:  # noqa: BLE001  what stopped the reading goes to who waits for the lines
            box.put(exc)
        box.put(end)
    threading.Thread(target=pump, daemon=True).start()
    while True:
        try:
            item = box.get(timeout=tick)
        except queue.Empty:
            yield None
            continue
        if item is end:
            return
        if isinstance(item, BaseException):
            raise item
        yield item


def _stream(client, url, hdrs, body, answer, seen=None, stop=None, stall=None):
    """one request, its answer fed into `answer`. stall (C1): (first, quiet) in seconds, only for a caller that has another route to
    go to: a stream that sends no byte at all for `first` seconds, or nothing but keep-alives and empty chunks (no text, no thought, no
    call) for `quiet`, is left (ProviderError 'stall', with what had come as .partial). Without it a silent route is waited for as long as
    the read timeout says"""
    with client.stream('POST', url, headers=hdrs, json=body) as r:
        if seen:
            seen(r.headers)                        # the provider's x-ratelimit-* windows, a refusal's too
        if r.status_code >= 400:
            raise errors.classify(r.status_code, r.read().decode('utf-8', 'replace'), r.headers)
        if 'json' in r.headers.get('content-type', '') and 'event-stream' not in r.headers.get('content-type', ''):
            answer.feed(json.loads(r.read()))      # a provider that ignored stream=true
            return
        first, quiet = stall or (None, None)
        last = moved = time.monotonic()            # last: any byte; moved: real content
        grown = 0
        for line in _lines(r, stall, max(0.01, min(1.0, min(stall) / 4)) if stall else None):
            if stop is not None and stop.is_set():  # the caller's time is up: the stream ends here, not at its own pace
                raise errors.ProviderError('stopped', None, None, 'stopped during the stream', answer.result() if answer.text else None)
            now = time.monotonic()
            if line is not None:
                last = now
            if stall and (now - last > first or now - moved > quiet):
                what = f'no byte for {now - last:.1f} s' if now - last > first else f'only keep-alives, no text or thought for {now - moved:.1f} s'
                raise errors.ProviderError('stall', None, None, f'{what} after the stream opened',
                                           answer.result() if answer.text or answer.reasoning or answer.calls else None)
            if line is None or not line.startswith('data:'):
                continue
            data = line[5:].strip()
            if data == '[DONE]':
                answer.done = True
                return
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            answer.feed(chunk)
            if answer.size() > grown:
                grown, moved = answer.size(), now
            if answer.finish and answer.usage:
                return                             # all is said: some providers keep the stream open long after it


def _learn(provider, model, learnt, body):
    """S1: the request that was corrected got its answer: what the correction did is kept for this model of this host"""
    mt = 'max_completion_tokens' if 'max_completion_tokens' in body else 'max_tokens'
    for name in learnt & set(LEARN):
        try:
            corrections.learn(provider, model, name, body.get(mt) if name == 'cap' else True)
        except Exception:                          # never lose an answer for a lesson
            pass


def chat(provider, model, messages, *, tools=None, max_tokens=4096, effort=None, key=None, extra=None, session_id=None,
         on_delta=None, client=None, stop=None, read=None, budget=None, stall=None):
    """one completion, streamed; returns {'message', 'text', 'reasoning', 'tool_calls', 'finish', 'usage'} or raises
    errors.ProviderError. A stream that breaks after some output raises 'stream_cut' with .partial = the result so far.
    budget (limiter.Budget): spent at every request sent beyond the first, the one the limiter counts: a corrected body sent again,
    a resend without the key (Q4). stall: see _stream (C1). What a refusal taught about this model on this host (S1) is kept for the next call"""
    if key is None:
        from spawn import keys
        k = keys.load(provider)
        if not k:
            raise errors.ProviderError('auth', None, None, f'no key for {provider}')
        key, extra = k['key'], extra or k['extra']
    url = catalog.base_url(provider, extra).rstrip('/') + '/chat/completions'
    body, used = build_body(provider, model, messages, tools, max_tokens, effort, session_id), set()
    body = apply_lessons(body, corrections.get(provider, model))      # S1: what the host refused before is not sent again
    learnt = set()
    from spawn.limiter import LIMITER
    own = client is None
    thinks = effort in ('medium', 'high', 'xhigh', 'max') or profile(provider).get('stream') is False
    client = client or httpx.Client(timeout=httpx.Timeout(read or (READ_THINK if thinks else READ), connect=CONNECT))     # read: seconds without a byte (a consult waits far longer)
    try:
        while True:
            answer = Answer(on_delta, provider)
            try:
                _stream(client, url, headers(provider, key), body, answer, lambda h: LIMITER.observe(provider, key, model, h), stop, stall)
            except errors.ProviderError as e:
                if e.kind == 'auth' and key and catalog.get(provider).get('anon'):
                    if budget is not None:
                        budget.spend(provider, 'without the key')
                    key = ''                         # a refused key on a provider whose free models need none: once more without it
                    continue
                before = set(used)
                fixed = correct(body, e.status, e.detail, used) if e.status in (400, 413, 429) else None
                if fixed is None:
                    raise
                learnt |= used - before
                if budget is not None:
                    budget.spend(provider, 'correction')      # Q4: a corrected resend is a request to the host: it counts
                body = fixed                         # at most 4 per call, on a 400/413
                continue
            except httpx.HTTPError as exc:
                if answer.finish:                    # S2: the stop reason had come: the answer is whole, what fell after it is not asked for again
                    _learn(provider, model, learnt, body)
                    return answer.result()
                e = errors.from_exception(exc)
                if answer.text or answer.reasoning or answer.calls:
                    e.kind, e.partial = 'stream_cut', answer.result()
                raise e
            if answer.finish is None and (answer.text or answer.calls) and not (answer.done and answer.usage):   # [DONE] and the usage: the stream's own end, a host that leaves the reason out
                raise errors.ProviderError('stream_cut', None, None, 'stream ended without a finish reason', answer.result())
            _learn(provider, model, learnt, body)
            return answer.result()
    finally:
        if own:
            client.close()


# ------------------------------------------------------------------ the models
def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _gemini_models(payload, next_page, pages=10):
    """Google's native list (models/NAME, token limits, generation methods, thinking), every page, as list_models rows;
    only what generates text"""
    out = []
    for _ in range(pages):
        for m in payload.get('models') or []:
            methods = m.get('supportedGenerationMethods') or []
            name = str(m.get('name') or '')
            if 'generateContent' not in methods or not name:
                continue
            mid = name.split('/', 1)[1] if name.startswith('models/') else name
            out.append({'id': mid, 'name': str(m.get('displayName') or mid), 'ctx': m.get('inputTokenLimit'),
                        'max_out': m.get('outputTokenLimit'), 'tools': True if mid.startswith('gemini-') else None,
                        'reasoning': m.get('thinking') if isinstance(m.get('thinking'), bool) else None,
                        'free': True, 'free_basis': 'host', 'price_in': None, 'price_out': None, 'modalities': None})   # Google's list does not say
        token = payload.get('nextPageToken')
        if not token:
            break
        payload = next_page(token)
    return out


def estimate_tokens(messages, tools=None):
    """the input tokens of a request, prudently: 3.2 characters a token (above what cl100k counts on prose and JSON)"""
    # shortcut: no tokenizer here (tiktoken would download its tables at first use); use FCC's bundled cl100k file if it must be exact
    text = json.dumps([messages, tools or []], ensure_ascii=False)
    images = len(IMAGE.findall(text))                # the base64 of a picture is not its tokens: 1.8 MB counted as 563k
    return int(len(IMAGE.sub('', text)) / 3.2) + IMAGE_TOKENS * images + 1


IMAGE = re.compile(r'data:image/[\w.+-]+;base64,[A-Za-z0-9+/=]+')
IMAGE_TOKENS = 1600        # shortcut: a fixed cost per picture; width x height when a provider bills by tiles


def quota_open(payload):
    """True when a /usage answer shows a free quota with something left: a limit_per_day above 0 (anywhere in the answer), and no
    `remaining` of 0 or `used` at the limit beside it"""
    if isinstance(payload, list):
        return any(quota_open(x) for x in payload)
    if not isinstance(payload, dict):
        return False
    lim = _num(payload.get('limit_per_day'))
    if lim:
        left, used = _num(payload.get('remaining')), _num(payload.get('used'))
        return lim > 0 and (left is None or left > 0) and (used is None or used < lim)
    return any(quota_open(v) for v in payload.values() if isinstance(v, (dict, list)))


def quota_left(payload):
    """the tokens left today in a quota host's /usage answer, or None when it does not say"""
    if isinstance(payload, list):
        got = [quota_left(v) for v in payload]
    elif isinstance(payload, dict):
        lim, left, used = _num(payload.get('limit_per_day')), _num(payload.get('remaining')), _num(payload.get('used'))
        if lim:
            return left if left is not None else (max(0.0, lim - used) if used is not None else lim)
        got = [quota_left(v) for v in payload.values() if isinstance(v, (dict, list))]
    else:
        return None
    got = [g for g in got if g is not None]
    return sum(got) if got else None


_WHO = re.compile(r'(?:^|_|-)(?:id|uid|user|users|account|email|mail|phone|token|key|secret|name|owner|org|team|plan_?name)(?:s|_|-|$)', re.I)
_COUNT = re.compile(r'-?\d+(?:\.\d+)?')


def counters(payload):
    """Q10: the numbers of a usage answer and nothing else. A host's /usage may say who the account is (a name, an e-mail, ids,
    a plan's label): only what counts (limit, used, remaining, a reset in seconds) is kept, so what leaves this module and reaches a
    line, a card or a log has no person in it. Lists and nested answers keep their numbers, a scalar under a key that names who (id, user, email, name...) is dropped, whatever it holds"""
    if isinstance(payload, list):
        got = [counters(v) for v in payload]
        return [g for g in got if g not in (None, {}, [])]
    if isinstance(payload, dict):
        out = {}
        for k, v in payload.items():
            if isinstance(v, (dict, list)):
                got = counters(v)
                if got:
                    out[k] = got
            elif not _WHO.search(str(k)) and not isinstance(v, bool) and (isinstance(v, (int, float)) or (isinstance(v, str) and _COUNT.fullmatch(v.strip()))):
                out[k] = v
        return out
    return None


def usage(provider, key, extra=None, client=None):
    """the counters of the /usage answer of a quota host (catalog 'quota_usage'; counters(): numbers only), or None"""
    url = catalog.base_url(provider, extra).rstrip('/') + catalog.get(provider)['quota_usage']
    h = {'Accept': 'application/json', **catalog.auth_headers(provider, key)}
    try:
        if client is None:
            with httpx.Client(timeout=20) as c:
                r = c.get(url, headers=h)
        else:
            r = client.get(url, headers=h)
        return counters(r.json()) if r.status_code < 400 else None
    except (httpx.HTTPError, ValueError):
        return None


def free_quota(provider, key, extra=None, client=None):
    """does the key of a quota provider (catalog 'quota_usage') have a free quota open now? An answer that does not come is no"""
    url = catalog.base_url(provider, extra).rstrip('/') + catalog.get(provider)['quota_usage']
    h = {'Accept': 'application/json', **catalog.auth_headers(provider, key)}
    try:
        if client is None:
            with httpx.Client(timeout=20) as c:
                r = c.get(url, headers=h)
        else:
            r = client.get(url, headers=h)
        return r.status_code < 400 and quota_open(r.json())
    except (httpx.HTTPError, ValueError):
        return False


def list_models(provider, key=None, client=None, extra=None):
    """[{'id', 'name', 'ctx', 'max_out', 'tools', 'reasoning', 'free', 'price_in', 'price_out', 'modalities'}]: None
    where the provider does not say. Prices in dollars per million tokens"""
    if key is None:
        from spawn import keys
        k = keys.load(provider)
        key, extra = (k['key'], k['extra']) if k else (None, None)
    own = catalog.get(provider).get('models')        # a provider whose OpenAI-compatible /models does not answer
    if own:
        try:
            url, shape = own[0].format(**(extra or {})), own[1]
        except (KeyError, IndexError):
            raise errors.ProviderError('auth', None, None, f'{provider} needs: {", ".join(catalog.get(provider).get("extra", ()))}')
    else:
        url, shape = catalog.base_url(provider, extra).rstrip('/') + '/models', 'openai'
    h = {'Accept': 'application/json', **(catalog.auth_headers(provider, key, verify=shape == 'gemini') if key else {})}

    def get(page=None):
        try:
            u = url + (f'&pageToken={page}' if page else '')
            if client is None:
                with httpx.Client(timeout=20) as c:
                    r = c.get(u, headers=h)
            else:
                r = client.get(u, headers=h)
        except httpx.HTTPError as exc:
            raise errors.from_exception(exc)
        LIMITER.observe(provider, key or '', '', r.headers)
        if r.status_code >= 400:
            raise errors.classify(r.status_code, r.text, r.headers)
        return r.json()
    from spawn.limiter import LIMITER                 # the model list counts against the same free limits
    payload = LIMITER.run(provider, key or '', '', get, attempts=LIST_ATTEMPTS)
    if shape == 'gemini':
        return _gemini_models(payload, lambda token: LIMITER.run(provider, key or '', '', lambda: get(token), attempts=LIST_ATTEMPTS))
    rows = payload.get('data') if isinstance(payload, dict) else payload
    if isinstance(payload, dict) and rows is None and isinstance(payload.get('result'), list):
        rows = payload['result']                    # Cloudflare's own envelope, when the OpenRouter format is not honoured
    out, quota = [], None
    for m in rows if isinstance(rows, list) else []:
        if not isinstance(m, dict) or not m.get('id'):
            continue
        price = m.get('pricing') if isinstance(m.get('pricing'), dict) else {}
        pin, pout = _num(price.get('prompt')), _num(price.get('completion'))
        params = m.get('supported_parameters') if isinstance(m.get('supported_parameters'), list) else None
        arch = m.get('architecture') if isinstance(m.get('architecture'), dict) else {}
        top = m.get('top_provider') if isinstance(m.get('top_provider'), dict) else {}
        spec = catalog.get(provider)
        # H6: free is a pair (host, model), and says on what it rests: the provider's own flag, a price of 0 both ways, the
        # host's free-model ids, a quota that is open, or only "the host's free plan covers its catalog" ('host', the weakest)
        tier = str(m.get('access_tier') or '').lower()      # xKiro: free, paid, premium per model; only free is free, whatever the quota says
        basis = ('flag' if str(m['id']).endswith(':free') or m.get('free') or m.get('is_free') or tier == 'free' else
                 None if tier else
                 'price' if (pin == 0 and pout == 0) or (spec.get('free_max_out') is not None and pout is not None
                                                          and pout * 1e6 <= spec['free_max_out']) else
                 'ids' if spec.get('free_ids') and re.search(spec['free_ids'], str(m['id']), re.IGNORECASE) else
                 'host' if spec.get('all_free') else None)
        if basis is None and not tier and pin is None and pout is None and not spec.get('free_ids') and spec.get('quota_usage') and key:
            quota = free_quota(provider, key, extra, client) if quota is None else quota     # a list with no prices: the quota says
            basis = 'quota' if quota else None
        free = basis is not None
        out.append({'id': str(m['id']), 'name': str(m.get('name') or m['id']), 'free_basis': basis,
                    'ctx': m.get('context_length') or m.get('context_window') or m.get('max_context_length'),
                    'max_out': top.get('max_completion_tokens') or m.get('max_completion_tokens') or m.get('max_output_tokens'),
                    'tools': ('tools' in params) if params is not None else (m.get('capabilities') or {}).get('function_calling') if isinstance(m.get('capabilities'), dict) else None,
                    'reasoning': ('reasoning' in params) if params is not None else None,
                    'free': free, 'price_in': None if pin is None else pin * 1e6, 'price_out': None if pout is None else pout * 1e6,
                    'modalities': arch.get('input_modalities') or ['text'],
                    'benchmarks': m.get('benchmarks') if isinstance(m.get('benchmarks'), dict) else None})   # OpenRouter's AA and Design Arena
    return out


def _prova():
    """no network: a fake provider (httpx.MockTransport) streams answers and refusals. python -m spawn.providers.openai_compat"""
    import os
    import tempfile
    os.environ['CLAUDE_CONFIG_DIR'] = tempfile.mkdtemp(prefix='openai_compat_')      # S1: what a refusal teaches is written to the config dir: not the user's
    sse = lambda *chunks: ''.join(f'data: {json.dumps(c)}\n\n' for c in chunks) + 'data: [DONE]\n\n'
    seen, seen_headers, gemini_hdrs, cf_urls, lingered = [], [], [], [], []

    def answer(request):
        body = json.loads(request.content) if request.content else {}
        seen.append(body)
        seen_headers.append(request.headers)
        model = body.get('model', '')
        if 'v1beta/models' in str(request.url):
            gemini_hdrs.append(request.headers)
            if 'pageToken=p2' in str(request.url):
                return httpx.Response(200, json={'models': [{'name': 'models/gemma-4-31b-it', 'supportedGenerationMethods': ['generateContent']}]})
            return httpx.Response(200, json={'models': [
                {'name': 'models/gemini-3-flash', 'displayName': 'Gemini 3 Flash', 'inputTokenLimit': 1048576, 'outputTokenLimit': 65536,
                 'supportedGenerationMethods': ['generateContent', 'countTokens'], 'thinking': True},
                {'name': 'models/text-embedding-5', 'supportedGenerationMethods': ['embedContent']}], 'nextPageToken': 'p2'})
        if 'models/search' in str(request.url):
            cf_urls.append(str(request.url))
            return httpx.Response(200, json={'data': [{'id': '@cf/meta/llama-4-scout', 'name': 'Llama 4 Scout', 'context_length': 131072}]})
        if request.url.path.endswith('/models'):
            return httpx.Response(200, json={'data': [
                {'id': 'a/free-one:free', 'name': 'Free One', 'context_length': 131072, 'pricing': {'prompt': '0', 'completion': '0'},
                 'supported_parameters': ['tools', 'reasoning'], 'top_provider': {'max_completion_tokens': 8192},
                 'benchmarks': {'artificial_analysis': {'intelligence_index': 61.2}}},
                {'id': 'b/paid', 'pricing': {'prompt': '0.000002', 'completion': '0.000008'}, 'supported_parameters': ['max_tokens']}]})
        if model == 'refuses-reasoning' and 'reasoning_effort' in body:
            return httpx.Response(400, json={'error': {'message': 'reasoning_effort is not supported for this model'}})
        if model == 'refuses-history' and any('reasoning_content' in m or 'reasoning' in m for m in body['messages']):
            return httpx.Response(400, json={'error': {'message': 'unknown field reasoning_content in messages'}})
        if model == 'tpm' and body.get('max_completion_tokens', 0) > 5000:
            return httpx.Response(413, json={'error': {'message': 'Request too large: tokens per minute (TPM): Limit 6000, Requested 9000, please reduce',
                                                       'type': 'tokens', 'code': 'rate_limit_exceeded'}})
        if model == 'plain':
            return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': 'plain answer'}, 'finish_reason': 'stop'}],
                                             'usage': {'prompt_tokens': 5, 'completion_tokens': 4, 'total_tokens': 9}})
        if model == 'lingers':
            def body_stream():
                yield ('data: ' + json.dumps({'choices': [{'delta': {'content': 'done'}, 'finish_reason': 'stop'}],
                                               'usage': {'prompt_tokens': 3, 'completion_tokens': 1}}) + '\n\n').encode()
                lingered.append('read past the end')          # a stream still open after its last word
                yield b'data: [DONE]\n\n'
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=body_stream())
        if model == 'busy':
            return httpx.Response(429, headers={'retry-after': '3', 'x-ratelimit-limit-requests': '30', 'x-ratelimit-remaining-requests': '0',
                                                'x-ratelimit-reset-requests': '3s'}, json={'error': {'message': 'rate limit'}})
        if model == 'cut':
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                  content='data: ' + json.dumps({'choices': [{'delta': {'content': 'half an ans'}}]}) + '\n\n')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=sse(
            {'choices': [{'delta': {'reasoning': 'let me ', 'reasoning_details': [{'type': 'reasoning.text', 'index': 0, 'text': 'let me '}]}}]},
            {'choices': [{'delta': {'reasoning': 'think', 'reasoning_details': [{'type': 'reasoning.text', 'index': 0, 'text': 'think', 'signature': 'sig'}]}}]},
            {'choices': [{'delta': {'content': 'Hello'}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'call_1', 'function': {'name': 'chat_post', 'arguments': '{"te'},
                                                    'extra_content': {'google': {'thought_signature': 'S1'}}}]}}]},
            {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': 'xt": "hi"}'}}]}, 'finish_reason': 'tool_calls'}]},
            {'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 7, 'cost': 0}}))
    client = httpx.Client(transport=httpx.MockTransport(answer))
    msgs = [{'role': 'system', 'content': 'x', 'name': 'sys'}, {'role': 'user', 'content': 'hi'}]
    deltas = []
    r = chat('open_router', 'm', msgs, tools=[{'type': 'function', 'function': {'name': 'chat_post', 'parameters': {}}}], max_tokens=100,
             effort='high', key='k', session_id='room-ROLE', on_delta=lambda kind, t: deltas.append(kind), client=client)
    b = seen[-1]
    assert b['max_tokens'] == 100 and b['reasoning'] == {'effort': 'high'}
    assert b['provider'] == {'data_collection': 'deny', 'max_price': {'prompt': 0, 'completion': 0}, 'require_parameters': True}
    assert seen_headers[-1]['x-openrouter-title'] == 'Chatroom (ArtyomITA)' and seen_headers[-1]['http-referer'].endswith('/claude-plugins')
    assert b['session_id'] == 'room-ROLE' and b['stream_options'] == {'include_usage': True} and msgs[0]['name'] == 'sys'
    m = r['message']
    assert m['content'] == 'Hello' and m['reasoning'] == 'let me think' and r['finish'] == 'tool_calls' and r['usage']['prompt_tokens'] == 12
    assert m['reasoning_details'] == [{'type': 'reasoning.text', 'index': 0, 'text': 'let me think', 'signature': 'sig'}], m['reasoning_details']
    assert m['tool_calls'] == [{'id': 'call_1', 'type': 'function', 'function': {'name': 'chat_post', 'arguments': '{"text": "hi"}'},
                                'extra_content': {'google': {'thought_signature': 'S1'}}}], m['tool_calls']
    assert deltas.count('text') == 1 and deltas.count('reasoning') == 2
    chat('groq', 'm', msgs, max_tokens=50, effort='xhigh', key='k', client=client)
    b = seen[-1]
    assert b['max_completion_tokens'] == 50 and b['reasoning_effort'] == 'high' and 'name' not in b['messages'][0] and 'provider' not in b
    r = chat('groq', 'refuses-reasoning', msgs, effort='low', key='k', client=client)
    assert 'reasoning_effort' not in seen[-1] and r['text'] == 'Hello'
    hist = msgs + [m, {'role': 'tool', 'tool_call_id': 'call_1', 'content': 'ok'}]
    chat('open_router', 'refuses-history', hist, key='k', client=client)
    assert 'reasoning' in seen[-2]['messages'][2] and '_origin' not in seen[-2]['messages'][2]     # same host: carried back, then refused
    assert not any(f in x for x in seen[-1]['messages'] for f in HISTORY_REASONING) and 'reasoning' in hist[2]
    chat('groq', 'tpm', msgs, max_tokens=8000, key='k', client=client)
    assert seen[-1]['max_completion_tokens'] == 5000, seen[-1]
    try:
        chat('groq', 'busy', msgs, key='k', client=client)
        raise AssertionError('429 not raised')
    except errors.ProviderError as e:
        assert e.kind == 'rate_limit' and e.retry_after == 3.0 and e.action == 'retry'
    from spawn.limiter import LIMITER
    r = LIMITER.route('groq', 'busy')
    assert r['quota'] == 0.0 and r['remaining_requests'] == 0 and r['limit_requests'] == 30, r       # a 429's headers reach the limiter
    try:
        chat('groq', 'cut', msgs, key='k', client=client)
        raise AssertionError('cut stream not raised')
    except errors.ProviderError as e:
        assert e.kind == 'stream_cut' and e.partial['text'] == 'half an ans'
    g = build_body('gemini', 'g', [{'role': 'user', 'content': 'q'}, {'role': 'assistant', 'tool_calls': [{'id': 'a', 'function': {'name': 'x', 'arguments': '{}'}}]}],
                   effort='medium')
    assert g['messages'][1]['tool_calls'][0]['extra_content']['google']['thought_signature'] == GOOGLE_SKIP_SIGNATURE and g['reasoning_effort'] == 'medium'
    assert build_body('zai_api', 'z', msgs, effort='high')['thinking']['type'] == 'enabled'
    assert g['stream'] is False and 'stream_options' not in g and headers('gemini', 'k')['Accept'] == 'application/json'
    r = chat('gemini', 'plain', msgs, key='gk', client=client, on_delta=lambda kind, x: deltas.append(kind))
    assert r['text'] == 'plain answer' and r['finish'] == 'stop' and r['usage']['total_tokens'] == 9 and seen[-1]['stream'] is False
    r = chat('groq', 'lingers', msgs, key='k', client=client)                  # finish and usage seen: the lingering rest is not waited for
    assert r['text'] == 'done' and r['usage']['completion_tokens'] == 1 and lingered == []
    assert build_body('poolside', 'p', msgs, effort='high')['chat_template_kwargs'] == {'enable_thinking': True}
    assert build_body('novita', 'n', msgs, effort='high')['enable_thinking'] is True and 'enable_thinking' not in build_body('novita', 'n', msgs)
    assert set(PROFILES) <= set(catalog.FREE), set(PROFILES) - set(catalog.FREE)      # a host of the catalog may have no entry here: its 'profile' of the catalog counts (profile())
    ms = list_models('open_router', key='k', client=client)
    assert ms[0] == {'id': 'a/free-one:free', 'name': 'Free One', 'free_basis': 'flag', 'ctx': 131072, 'max_out': 8192, 'tools': True, 'reasoning': True,
                     'free': True, 'price_in': 0.0, 'price_out': 0.0, 'modalities': ['text'],
                     'benchmarks': {'artificial_analysis': {'intelligence_index': 61.2}}}, ms[0]
    assert ms[1]['free'] is False and ms[1]['tools'] is False and abs(ms[1]['price_out'] - 8.0) < 1e-9
    assert all(m['free'] for m in list_models('groq', key='k', client=client))       # a free tier without prices: every model free
    xk = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=(
        {'data': [{'id': 'q/max:free', 'access_tier': 'free'}, {'id': 'c/command-a', 'access_tier': 'free'}, {'id': 'm/kimi-k3', 'access_tier': 'premium'},
                  {'id': 'd/flash', 'access_tier': 'paid'}, {'id': 'o/old'}]} if req.url.path.endswith('/models') else {'limit_per_day': 100, 'used': 0}))))
    assert {m['id']: m['free_basis'] for m in list_models('xkiro', key='xk', client=xk)} == {
        'q/max:free': 'flag', 'c/command-a': 'flag', 'm/kimi-k3': None, 'd/flash': None, 'o/old': 'quota'}   # a declared tier wins over the open quota
    gm = list_models('gemini', key='gk', client=client)
    assert [m['id'] for m in gm] == ['gemini-3-flash', 'gemma-4-31b-it'] and gm[0]['ctx'] == 1048576 and gm[0]['tools'] is True
    assert gm[0]['reasoning'] is True and gm[1]['tools'] is None and all(m['free'] for m in gm)
    assert gemini_hdrs and all(h.get('x-goog-api-key') == 'gk' and 'authorization' not in h for h in gemini_hdrs)
    cm = list_models('cloudflare', key='ck', client=client, extra={'account_id': 'acc1'})
    assert cm[0]['id'] == '@cf/meta/llama-4-scout' and cm[0]['free'] is True and cf_urls[-1].endswith('/accounts/acc1/ai/models/search?format=openrouter')
    chat('gemini', 'g', msgs, key='gk', client=client)
    assert seen_headers[-1]['authorization'] == 'Bearer gk' and 'x-goog-api-key' not in seen_headers[-1]   # chat: the OpenAI layer's bearer
    assert m['_origin'] == 'open_router'
    moved = prepare_history(hist, 'groq')
    assert not any(f in moved[2] for f in HISTORY_REASONING) and 'extra_content' not in moved[2]['tool_calls'][0] and '_origin' not in moved[2]
    same = prepare_history(hist, 'open_router')
    assert same[2]['reasoning_details'] and same[2]['tool_calls'][0]['extra_content'] and '_origin' not in same[2]
    print('openai_compat ok')


if __name__ == '__main__':
    _prova()
