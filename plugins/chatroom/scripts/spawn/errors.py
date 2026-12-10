# Adattato da free-claude-code (Alishahryar1), AGPL-3.0-only, commit 707b6dd: src/free_claude_code/providers/failure_policy.py
# e src/free_claude_code/providers/admission.py (_retry_after_seconds)
"""What went wrong with a provider, as a kind the rest of the spawn mode acts on.

A ProviderError carries a kind, the HTTP status, the seconds the provider asked to wait (Retry-After) and a short detail
with every key scrubbed. The kind decides the action (ACTION): retry the same host after a wait, move to another host of
the same model, hand over the context, or stop the role and show a card. The texts the user reads are the card's (locales
spawn.err.<kind>), not these."""
import email.utils
import math
import re
import time

KINDS = ('rate_limit', 'quota', 'overloaded', 'upstream', 'timeout', 'network', 'stream_cut', 'auth', 'payment', 'forbidden',
         'context', 'too_large', 'bad_request', 'not_found', 'tool_json', 'no_output', 'stopped', 'account', 'budget', 'stall')
ACTION = {'rate_limit': 'retry', 'overloaded': 'retry', 'upstream': 'retry', 'timeout': 'retry', 'network': 'retry',
          'stream_cut': 'resume', 'tool_json': 'repair',
          'quota': 'next_host', 'not_found': 'next_host', 'no_output': 'next_host',
          'account': 'next_host',                   # Q7: the account of this host needs something done by the user (balance, verification, GitHub, privacy, plan): not a quota, not retried, shown with what to do
          'budget': 'stop',                         # Q4: the question has used its requests to the hosts
          'stall': 'next_host',                     # C1: the host opened the stream and said nothing (or only keep-alives) for too long, and another route is free: not retried on the same one
          'context': 'handover',
          'stopped': 'none',                        # the role was stopped while it waited: nothing to retry, nothing to switch
          'auth': 'stop', 'payment': 'stop', 'forbidden': 'stop', 'too_large': 'stop', 'bad_request': 'stop'}
RETRYABLE = frozenset(k for k, a in ACTION.items() if a == 'retry')

_CONTEXT = re.compile(r'context[_ ]length[_ ]exceeded|context[_ ]window|maximum context length|'
                      r'prompt is too long|input is too long|reduce the length', re.I)
# S7: the same overflow in the words of other hosts (Google "input token count ... exceeds the maximum", xAI "maximum prompt length",
# llama.cpp "exceeds the available context size", DashScope "Range of input length", Copilot "prompt token count ... exceeds the limit").
# Not when the text is a rate limit (a throttling "too many tokens" is not an overflow)
_OVERFLOW = re.compile(r"input token count[^.\n]{0,60}exceeds? the maximum|maximum prompt length|exceeds? the available context size|"
                       r"range of input length should be|prompt token count[^.\n]{0,40}exceeds? the limit|"
                       r"(?:request|prompt|input)[^.\n]{0,30}exceeds? the (?:model's )?(?:context|maximum) (?:size|length|limit)", re.I)
_THROTTLE = re.compile(r'rate[_ ]limit|too many requests|throttl|per[- ](?:minute|second|hour)|[tr]pm\b', re.I)
# C5: a 429 that says too many requests at once is a crowded host, not a pace to keep: a second later it may let one in
_CONCURRENT = re.compile(r'concurren', re.I)
# C7: a 400 (or 403, 404) that says the model is retired, and a 400 that says the key is not valid: neither is an error of the request
_RETIRED = re.compile(r'decommissioned|(?:model|endpoint)[^.\n]{0,80}(?:retired|discontinued|sunset|shut down)|'
                      r'(?:model|endpoint)[^.\n]{0,80}(?:no longer (?:available|supported|served|exists?)|has been removed|was removed)|'
                      r'deprecated[^.\n]{0,60}(?:no longer|shut ?down|removed|retired)', re.I)
_BADKEY = re.compile(r'api[_ ]key[_ ]invalid|api key not valid|invalid api[_ ]key|incorrect api key', re.I)
_QUOTA = re.compile(r'quota|credits?|daily limit|free[- ]tier limit|per[- ]day|requests per day|insufficient[_ ]balance', re.I)
_DAILY = re.compile(r"today'?s|\bdaily\b|per[- ]day|used up your|PerDay|limit:\s*0\b", re.I)     # over until tomorrow, whatever Retry-After says
_RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"')        # Gemini says the wait in its body, not in a header
_OVERLOAD = re.compile(r'overloaded|capacity|resource[_ ]?exhausted|temporarily unavailable|degraded function', re.I)
_RATE = re.compile(r'rate[_ ]limit|too many requests', re.I)
# Q7: a problem of the account, not of the model or of the rate. todo = what the user does (the card says it, locales spawn.account.<todo>).
# Texts seen in the wild: Z.ai answers 429 "Insufficient balance or no resource package. Please recharge." (code 1113), ModelScope 429
# "insufficient balance", OpenRouter 404 "No endpoints found matching your data policy (Free model publication)", NavyAI 403 "The Free
# plan is temporarily disabled due to abuse", AIHubMix "accounts that have not been recharged"; Orcarouter's free models need an
# established GitHub link (its own text not seen: the pattern is wide on purpose, and a miss falls back to the status's kind)
_ACCOUNT = (('privacy', re.compile(r'data[- ]policy|data[- ]collection|privacy settings?|free model (?:publication|training)', re.I)),
            ('github', re.compile(r'(?:link|connect|bind|verif)\w*\b[^.\n]{0,40}github|github[^.\n]{0,40}(?:(?:link|connect|bind|verif)\w*|required)', re.I)),
            ('verify', re.compile(r'\bkyc\b|(?:verify|verification|verified)\b[^.\n]{0,40}(?:account|phone|identity|e-?mail|card|age)|'
                                  r'(?:account|phone|identity|e-?mail|card)[^.\n]{0,30}\bnot (?:been )?verified|complete (?:the )?verification', re.I)),
            ('plan', re.compile(r'\b(?:plan|account|subscription) (?:is|has been|was) (?:temporarily )?(?:disabled|suspended|banned|deactivated)\b|'
                                r'due to abuse|requires? (?:an? )?(?:active )?(?:subscription|plan)', re.I)),
            ('balance', re.compile(r'insufficient[_ ](?:balance|credits?|funds)|out of credits|no (?:remaining )?credits|not been recharged|please recharge|'
                                   r'resource package|(?:balance|credits?)[^.\n]{0,20}(?:too low|exhausted|depleted)|余额不足', re.I)))
# "upgrade to Pro" is a plan problem on a refusal (403) but only an advertisement on a 429 (a rate limit that sells a plan); and a
# 429 that speaks of a pace (per minute, tokens, rate limit) is a rate, whatever else it says (LEAD's challenge on 1de383d)
_UPGRADE = re.compile(r'(?:upgrade|subscribe) to (?:a )?(?:pro|paid)', re.I)
_PACE = re.compile(r'rate[_ ]limit|too many requests|per[- ](?:minute|second|hour)|[tr]pm|(?:requests?|tokens?) per', re.I)
# a route that wants money whatever the status (xKiro answers 403 for its premium models, Hugging Face 402): not a quota
_PAID_TEXT = re.compile(r'pay-as-you-go|deposited balance|pre-?paid credits|purchase (?:pre-?paid )?credits|'
                        r'requires? (?:a )?(?:real )?(?:deposit|positive balance|paid plan)|not available (?:on|for) (?:the )?free', re.I)


class ProviderError(Exception):
    def __init__(self, kind, status=None, retry_after=None, detail='', partial=None, todo=''):
        assert kind in KINDS, kind
        self.kind, self.status, self.retry_after, self.partial, self.todo = kind, status, retry_after, partial, todo
        self.detail = _scrub(str(detail))[:500]
        super().__init__(f'{kind} ({status}): {self.detail}')

    @property
    def action(self):
        return ACTION[self.kind]

    def hint(self, host=''):
        """Q7: what the user does about an account problem, in their language (a card or a consult line says it beside the host's own text); '' for the other kinds"""
        from i18n import say
        if self.todo == 'balance':
            return say('spawn.account.balance', host=host)
        if self.todo == 'verify':
            return say('spawn.account.verify', host=host)
        if self.todo == 'github':
            return say('spawn.account.github', host=host)
        if self.todo == 'privacy':
            return say('spawn.account.privacy', host=host)
        if self.todo == 'plan':
            return say('spawn.account.plan', host=host)
        return ''

    @property
    def model_gone(self):
        """the host no longer has this model: a 410, or a 404 whose text says the model does not exist (a 404 of a wrong
        address does not say it, and takes nothing off the list)"""
        return self.kind == 'not_found' and (self.status == 410 or bool(_NO_MODEL.search(self.detail)))


_NO_MODEL = re.compile(r'model[^.]{0,80}(does not exist|not found|unknown|no longer|not available)|(does not exist|unknown model)|' + _RETIRED.pattern, re.I)


def _scrub(text):
    try:
        from spawn import keys
        return keys.scrub(text)
    except Exception:                               # never fail while reporting a failure
        return re.sub(r'sk-or-v1-[A-Za-z0-9]{8,}', 'sk-or-v1-***', text)


def retry_after(headers):
    """seconds from a Retry-After header (seconds or an HTTP date), or None"""
    value = (headers or {}).get('retry-after') if hasattr(headers, 'get') else None
    if not value or not str(value).strip():
        return None
    value = str(value).strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        seconds = when.timestamp() - time.time()
    return max(0.0, seconds) if math.isfinite(seconds) else None


def classify(status, body='', headers=None):
    """ProviderError for an HTTP answer that is not a success; body is its text (JSON or not)"""
    text = body if isinstance(body, str) else str(body)
    if re.match(r'\s*(?:<!doctype html|<html|<head|<body)', text, re.I):   # H6: a gateway's error page (xKiro 521): its title only, never the page
        title = re.search(r'<title>([^<]{0,120})', text, re.I)
        short = f"an HTML error page (status {status}{': ' + title[1].strip() if title else ''})"
        if status is None or status >= 500:          # M2: the host's own trouble; a 4xx keeps its meaning (auth, too large, not found, rate)
            ra = retry_after(headers)
            return ProviderError('overloaded' if status in (502, 503, 504, 520, 521, 522, 523, 524, 529) else 'upstream', status, 600.0 if ra is None else ra, short)
        text = short
    wait = retry_after(headers)
    if wait is None and _RETRY_DELAY.search(text):
        wait = float(_RETRY_DELAY.search(text)[1])
    if _CONTEXT.search(text) or (_OVERFLOW.search(text) and not _THROTTLE.search(text)):
        kind = 'context'
    elif _PAID_TEXT.search(text):
        kind = 'payment'
    elif (status != 402 and not wait and not _DAILY.search(text) and not (status == 429 and _PACE.search(text))      # a wait, a day's end or a pace is a rate or a quota
          and (todo := account_of(text, status))):
        return ProviderError('account', status, wait, text, todo=todo)
    elif 'tool_use_failed' in text:                 # Groq: the model wrote a tool call it could not finish; asked again, it can
        kind = 'tool_json'
    elif status == 429 and _CONCURRENT.search(text) and not _DAILY.search(text):      # C5: crowded, not over the rate: overloaded, a second's wait (the host's own when it says one)
        return ProviderError('overloaded', status, wait if wait is not None else 1.0, text)
    elif status in (400, 403, 404) and _RETIRED.search(text):                          # C7: the model is gone: this host's route is closed, the next host is tried
        kind = 'not_found'
    elif status == 400 and _BADKEY.search(text):                                       # C7: Google answers a bad key with a 400
        kind = 'auth'
    elif status == 401:
        kind = 'auth'
    elif status == 402:
        kind = 'payment'
    elif status == 403:                             # Q6: a 403 is a refusal of access, not a rate: quota only when the host says its day is over
        kind = 'quota' if _QUOTA.search(text) and (_DAILY.search(text) or wait) else 'forbidden'
    elif status in (404, 410):
        kind = 'not_found'
    elif status == 413:
        kind = 'too_large'
    elif status == 429:
        kind = 'quota' if _DAILY.search(text) or (_QUOTA.search(text) and not wait) else 'rate_limit'
    elif status in (408, 504):
        kind = 'timeout'
    elif status == 529 or (status and status >= 500 and _OVERLOAD.search(text)):
        kind = 'overloaded'
    elif status and status >= 500:
        kind = 'upstream'
    elif _RATE.search(text):
        kind = 'rate_limit'
    elif _OVERLOAD.search(text):
        kind = 'overloaded'
    else:
        kind = 'bad_request'
    return ProviderError(kind, status, wait, text)


def account_of(text, status=None):
    """the todo of an account problem in a host's answer ('balance', 'verify', 'github', 'privacy', 'plan'), or ''. Only the text is
    read here: classify() decides, with the status, the wait and the pace, whether it is one"""
    got = next((todo for todo, rx in _ACCOUNT if rx.search(text or '')), '')
    return got or ('plan' if status != 429 and _UPGRADE.search(text or '') else '')


def daily(err):
    """the host said this lasts until tomorrow, or wants money (an account problem lasts until the user acts: never until midnight)"""
    return err.kind == 'payment' or (err.kind != 'account' and bool(_DAILY.search(err.detail)))


def from_exception(exc):
    """ProviderError for a transport failure (httpx), or the error itself"""
    if isinstance(exc, ProviderError):
        return exc
    import httpx
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError('timeout', None, None, type(exc).__name__)
    if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError)):
        return ProviderError('stream_cut', None, None, type(exc).__name__)
    if isinstance(exc, httpx.TransportError):
        return ProviderError('network', None, None, type(exc).__name__)
    return ProviderError('upstream', None, None, f'{type(exc).__name__}: {exc}')


def _prova():
    """python -m spawn.errors"""
    c = lambda s, b='', h=None: classify(s, b, h).kind
    assert c(401) == 'auth' and c(402) == 'payment' and c(403) == 'forbidden' and c(404) == 'not_found'
    assert c(429, '{"error": "Rate limit exceeded"}', {'retry-after': '7'}) == 'rate_limit'
    assert classify(429, '', {'retry-after': '7'}).retry_after == 7.0
    assert c(429, '{"error": {"message": "free-models-per-day limit reached"}}') == 'quota'
    assert c(429, "You've reached today's free-model token quota", {'retry-after': '30'}) == 'quota'
    assert c(429, 'AiError: you have used up your daily free allocation') == 'quota' and c(410, 'Gone') == 'not_found'
    assert daily(classify(429, "today's quota")) and not daily(classify(429, 'quota')) and daily(classify(402))
    g = classify(429, '{"error": {"message": "quota", "details": [{"retryDelay": "17s"}]}}')
    assert g.kind == 'rate_limit' and g.retry_after == 17.0 and daily(classify(429, 'quota metric GenerateRequestsPerDay limit: 0'))
    assert c(500, '{"error": {"code": "tool_use_failed"}}') == 'tool_json' and c(400, 'max tokens must be less than or equal to 8192') == 'bad_request'
    assert c(400, '{"error": {"code": "context_length_exceeded"}}') == 'context' and c(400, 'bad field x') == 'bad_request'
    assert c(503, 'model overloaded') == 'overloaded' and c(500, 'boom') == 'upstream' and c(504) == 'timeout'
    assert c(413, 'tokens per minute') == 'too_large'
    assert 0 < retry_after({'retry-after': email.utils.formatdate(time.time() + 30, usegmt=True)}) <= 31
    assert retry_after({'retry-after': 'nan'}) is None and retry_after({}) is None
    e = classify(500, 'key sk-or-v1-' + 'b' * 40 + ' leaked')
    assert 'bbbbbbbb' not in str(e) and e.action == 'retry'
    assert ProviderError('context').action == 'handover' and ProviderError('payment').action == 'stop'
    assert ProviderError('stopped').action == 'none' and 'stopped' not in RETRYABLE
    import httpx
    assert from_exception(httpx.ReadTimeout('x')).kind == 'timeout' and from_exception(httpx.RemoteProtocolError('x')).kind == 'stream_cut'
    assert from_exception(httpx.ConnectError('x')).kind == 'network'
    print('errors ok')


if __name__ == '__main__':
    _prova()
