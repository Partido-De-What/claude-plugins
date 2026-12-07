"""The roles of the spawn mode: agents of the room that run on external models, one thread each inside the room's viewer
server (chat.py serve), all through the one limiter of PORTE (spawn.limiter).

A role is a name, a mission, its tools, and its current road: a model (canonical id of the catalog) on one host
(provider and model id). The model can change; the role, its history and its notes stay. ROOM/spawn/roles.json holds the
roles, ROOM/spawn/history-NAME.json the conversation of each, so a restart of serve picks them up where they were.

One step: spawn.providers.complete() with the room's own tools (the MCP tools of chat.py, run as the role with
mcp_call, so a role posts, waits, takes tasks and writes its notebook like any agent; shell only for the roles the user
gives it, in a folder of their own, through RTK). An answer without a tool call ends the turn: the role waits for the
room (chat_wait) and goes on with what arrives. The system prompt is the same bytes on every call and the session id is
fixed per road, so the provider's cache works.

In this order, when things go wrong:
1. the context passes 80% of the road's window (estimated with tiktoken) or the provider says it is full: the role
   writes its handover (task, decisions, open points), it goes to its notebook, and the history starts again from it;
2. quota over, model gone from the host, or a host that keeps failing after the limiter's 10 attempts: the same model on
   another host of its card (the cache is lost, the reasoning does not cross: the adapter keeps only text and tool calls);
3. no host left: the role is "without tokens" (state notokens), its name blinks in the viewer and the Hangar, and a
   message tags the user, who picks the replacement on the Sostituisci card (replace()). Never a different model by itself.
401/402/403 stop the role with a message (the key or the account needs the user)."""
import copy
import hashlib
import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

from spawn import context, errors
from spawn.consult import RATE_SWITCH, STALL     # S4 C2, only for a role that has another host: a silent stream and a long wait are left

ATTEMPTS_WITH_ALTERNATIVE = 3
CTX_SHARE, DEFAULT_CTX, MAX_TOKENS, WAIT, BRAKE, JOIN_READ, TURN = 0.8, 32768, 4096, 540, 30, 30, 2000   # TURN: what a turn adds to the input, roughly
REASONING_TOKENS = 12000     # a model that reasons spends max_tokens on it first: at 2500 Gemini gave 200 characters, Nemotron nothing; at 12000 whole answers
# shortcut: one measure (118 KB did not end in 260 s on NVIDIA, 1/11), the tokens of input a host holds in time; a table when there are more
HOST_INPUT = {'nvidia_nim': 25000}
LOOP_WINDOW, LOOP_REPEAT, WAITED = 10, 5, 5   # S6: one call seen more than 5 times in the last 10 is a loop; a call that took 5 s or more was a wait, not a burn of the quota
MAX_HANDOVERS = 3       # S9: handovers in a row with no step that worked between them, then the role stops
TAIL_TOKENS, TOOL_CUT = 20000, 1000    # S9: the tail a handover is written from (pi keeps about 20000), and what a tool answer keeps when the host said even that is too much
NAME =re.compile(r'[A-Z][A-Z0-9_]{1,19}\Z')
STATES = ('service', 'switch', 'notokens', 'stopped')
SHELL = {'type': 'function', 'function': {'name': 'shell', 'description': 'Run a shell command in your own folder (120 s at most). '
                                                                          'Long output comes back compressed: chat_expand gives it whole.',
                                         'parameters': {'type': 'object', 'properties': {'command': {'type': 'string'}},
                                                        'required': ['command']}}}
PROMPT = '''You are {name}, a role in the chat room "{title}", working with: {others}. Your mission: {mission}

You act only through your tools. chat_read reads the room (focus: what concerns you in full, the rest as a digest),
chat_wait waits for someone (up to 540 s), chat_post writes (a message; status=true with your percentage "60%";
idle=true once when you wait for someone; reply=N answers #N), board and task are the shared plan (take a task before
working on it, close it with a proof that names an artifact), notebook keeps notes that survive when your context is
renewed, chat_expand gives back a text marked ⟨compressed: ID⟩.{shell}

Rules: short messages, tag who must answer (@NAME), answer the user first, every fact with its source (#n, file:line,
command and exit code), a vote is the first line of its message ("VOTE v2: yes, checked <what>"). Do not stop: when you
have nothing to do, chat_wait.

STYLE: caveman ultra. Terse like a smart caveman: no articles, filler, pleasantries or hedging; fragments are fine; one
word when one word is enough; every fact said once. Keep all technical substance: exact numbers, names, errors.

Write in {language}.'''
START = 'Start: read the room with chat_read, then do your mission.'
NUDGE = '⏳'                # the first character of the one reminder a text-only turn gets (exp-context, Fable #2)
LOOP_NOTICE = ('You are repeating {name} with the same arguments and getting the same answer. Change what you do, '
               'or write in the room what blocks you.')
# S3: what the message of a 400 says when the request itself is wrong (the history, the parameters, the schema): another host refuses the same
# request. Only words that name the fault: the type (invalid_request_error) and the keys of the body (param: messages) are on every 400
_REQUEST = re.compile(r'\bmessages?[\[.]\d+|tool[_ ](?:message|call|use|result)s?\b[^.\n]{0,60}\b(?:without|no (?:matching|corresponding)|preceding|must (?:be|follow)|missing)|'
                      r'\b(?:without|no (?:matching|corresponding)|preceding|missing)\b[^.\n]{0,30}\btool[_ ](?:message|call|use|result)|tool_call_id\b|function[_ ]call turn|'
                      r'roles? must alternate|must alternate|invalid[_ ](?:parameter|param|argument|schema)s?\s*[:\'"`]\s*\S|invalid (?:value|type) for [\'"`]?\w|'
                      r'unknown (?:field|parameter)|unexpected (?:field|key|property)|extra (?:fields?|inputs?) not permitted|'
                      r'\bschema\b[^.\n]{0,40}\b(?:invalid|not valid)|\b(?:invalid|malformed)\b[^.\n]{0,20}\bschema\b', re.I)
_HOST_SIDE = re.compile(r"not supported|unsupported|(?:does not|doesn't) support|not enabled|not available|not allowed", re.I)
HANDOVER = ('Your context is almost full and will be renewed. Write your handover for yourself, at most 300 words: your '
            'task and where it is, the decisions taken (with #n), the open points, the files and commands that matter. '
            'Text only, no tool.')
TEXT = {  # shortcut: the room's own words for the notices, until the i18n pass of F8 moves them to locales (spawn.role.*)
    'en': {'idle': '{pct}%: waiting for the room (no request to my model until a message comes)',
           'nudge': '⏳ nothing new in the room. You hold {ids}: go on with it, or post idle=true saying what you wait for and from whom.',
           'switch': '🚪 {name}: change of door {old} → {new} (the provider cache is lost)',
           'notokens': '📟 {name} has no tokens left: every host of {model} is used up. @{user} pick the replacement (Sostituisci card).',
           'stopped': '⛔ {name} stopped: {kind} on {provider}. @{user} the key or the account needs you.',
           'replaced': '🔁 {name} now runs on {model} ({provider}).',
           'handover': '🧳 {name}: context renewed from its handover.',
           'refused': '⛔ {name} stopped: {provider} refused the request itself ({detail}), and another host would refuse it too. @{user} the role\'s history or tools need a look.',
           'loop': '⛔ {name} stopped: it repeats {tool} and gets the same answer. @{user} look at what it is stuck on.',
           'handover_failed': '🧳 {name}: the handover failed ({kind}), its history stays as it is.',
           'stuck': '⛔ {name} stopped: its context does not shrink ({n} handovers, none worked). @{user} the role needs a smaller task or a model with a bigger window.'},
    'it': {'idle': '{pct}%: in attesa della stanza (nessuna richiesta al mio modello finché non arriva un messaggio)',
           'nudge': '⏳ niente di nuovo nella stanza. Hai {ids}: prosegui, oppure scrivi idle=true dicendo cosa aspetti e da chi.',
           'switch': '🚪 {name}: cambio porta {old} → {new} (la cache del provider si perde)',
           'notokens': '📟 {name} senza token: tutte le strade di {model} sono esaurite. @{user} scegli il sostituto (scheda Sostituisci).',
           'stopped': '⛔ {name} fermo: {kind} su {provider}. @{user} la chiave o l\'account chiedono te.',
           'replaced': '🔁 {name} ora gira su {model} ({provider}).',
           'handover': '🧳 {name}: contesto rinnovato dalle sue consegne.',
           'refused': '⛔ {name} fermo: {provider} ha rifiutato la richiesta stessa ({detail}) e un altro host la rifiuterebbe uguale. @{user} guarda la cronologia o gli strumenti del ruolo.',
           'loop': '⛔ {name} fermo: ripete {tool} e ottiene la stessa risposta. @{user} guarda dove è incastrato.',
           'handover_failed': '🧳 {name}: handover non riuscito ({kind}), la cronologia resta com\'è.',
           'stuck': '⛔ {name} fermo: il contesto non si accorcia ({n} handover, nessuno riuscito). @{user} serve un compito più piccolo o un modello con finestra più grande.'}}
CAVEMAN_FACTOR = 1.5     # shortcut: caveman ultra cuts about 60% of an answer's tokens, so a role that wrote N saved ~1.5 N; an estimate, said so in /spawn.json
RUNNERS = {}                                             # (room folder, name) -> Runner
_RTK_SAVED = {}                                          # room folder -> (when, tokens): `rtk gain` asked at most every 30 s
RTK_RECENT = deque(maxlen=200)                           # when the roles' shell commands went through RTK (the Hangar's funnel)
_lock = threading.Lock()


# ------------------------------------------------------------------ the roles' file
def _dir(room):
    d = Path(room.dir) / 'spawn'
    d.mkdir(exist_ok=True)
    return d


def roles(room):
    try:
        return json.loads((_dir(room) / 'roles.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _write(path, data):
    import chat     # write_atomic tries again: Windows refuses the swap while another process has the file open
    chat.write_atomic(path, json.dumps(data, ensure_ascii=False))


def update(room, name, **changes):
    """change one role under the room's lock; returns it"""
    def run():
        rs = roles(room)
        rs[name].update(changes)
        _write(_dir(room) / 'roles.json', rs)
        return rs[name]
    return room.locked(run)


def _history_path(room, name):
    return _dir(room) / f'history-{name}.json'


def _say(room, key, **f):
    c = room.config()
    lang = 'it' if c.get('lang') == 'it' else 'en'
    return TEXT[lang][key].format(user=c.get('user_name', 'USER'), **f)


# ------------------------------------------------------------------ catalog and tokens
def routes_of(canonical, cat=None, need=None):
    """the hosts of a model in the catalog, free ones with tools first, the fastest fresh ping first; need='image': only
    hosts that read pictures (said by the provider, or by spawn ping --vision)"""
    from spawn.catalog import catalog
    cat = cat or catalog.load()
    m = next((m for m in cat['models'] if m['canonical'] == canonical), None)
    tries = ((m or {}).get('probe') or {}).get('tries') or {}      # a host the probe found refusing (no credits, gone): never
    rs = [r for r in (m or {}).get('routes', []) if catalog.is_free(r) and r.get('tools') is not False and tries.get(r['adapter']) not in catalog.DEAD
          and (not need or need in (r.get('modalities') or []) or (r.get('vision') or {}).get('ok'))]
    fresh = lambda p: p if p and time.time() - float(p.get('at') or time.time()) < 86400 else {}   # a ping of last week says little
    return sorted(rs, key=lambda r: (catalog.proof_rank(m or {}, r), not fresh(r.get('ping')).get('ok'), fresh(r.get('ping')).get('ms') or 10 ** 6))   # H6: a route that never answered for real goes last


def best_route(room, canonical, name=None, exclude=()):
    """the host for a role on this model, among the free ones with tools and a key: hosts down, cooling down or with no
    quota left go last; then the ones no other role of the room uses for the same model (two roles do not eat one quota);
    then the most quota left (the limiter's figures from the provider's headers, unknown counts as half), the fewest
    429 in the last minutes, the best ping. None when no host has a key"""
    from spawn import keys
    from spawn.limiter import LIMITER
    others = {f"{r['route']['adapter']}:{r['route']['model_id']}" for n, r in roles(room).items()
              if n != name and r.get('canonical') == canonical and r.get('state') != 'stopped' and r.get('route')}
    seen = LIMITER.routes() if hasattr(LIMITER, 'routes') else {}

    def score(r):
        k = f"{r['adapter']}:{r['model_id']}"
        q, ping = seen.get(k) or {}, r.get('ping') or {}
        quota = q.get('quota')
        return (bool(q.get('down')) or (q.get('cooldown_s') or 0) > 0 or quota == 0, k in others,
                -(0.5 if quota is None else quota), q.get('recent_429') or 0, not ping.get('ok'), ping.get('ms') or 10 ** 6)
    out = getattr(LIMITER, 'is_out', lambda *a: False)
    rs = [r for r in routes_of(canonical) if f"{r['adapter']}:{r['model_id']}" not in exclude and keys.load(r['adapter']) and not out(r['adapter'], r['model_id'])]
    return min(rs, key=score, default=None)


_ENC = []


def _encoder():
    """cl100k_base from the copy in spawn/data (never downloaded), as free-claude-code does
    (Adattato da free-claude-code (Alishahryar1), AGPL-3.0-only, commit 707b6dd: src/free_claude_code/core/token_estimation.py;
    the tokenizer data is OpenAI tiktoken's, MIT, spawn/data/TIKTOKEN-LICENSE); None: 4 characters a token"""
    try:
        from tiktoken import Encoding
        from tiktoken.load import load_tiktoken_bpe
        ranks = load_tiktoken_bpe(str(Path(__file__).parent / 'data' / 'cl100k_base.tiktoken'),
                                  expected_hash='223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7')
        return Encoding(name='cl100k_base', mergeable_ranks=ranks,
                        pat_str=r"""'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+| ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s""",
                        special_tokens={'<|endoftext|>': 100257, '<|fim_prefix|>': 100258, '<|fim_middle|>': 100259,
                                        '<|fim_suffix|>': 100260, '<|endofprompt|>': 100276})
    except Exception:
        return None


def tokens(messages):
    """an estimate of the tokens of a history: tiktoken's cl100k when it loads, else 4 characters a token"""
    from spawn.providers.openai_compat import IMAGE, IMAGE_TOKENS
    text = json.dumps(messages, ensure_ascii=False)
    images, text = len(IMAGE.findall(text)), IMAGE.sub('', text)    # a picture is not its base64: that faked a full context
    if not _ENC:
        _ENC.append(_encoder())
    return (len(_ENC[0].encode(text, disallowed_special=())) if _ENC[0] else len(text) // 4) + IMAGE_TOKENS * images


def said(detail):
    """the message a host gave for its refusal: that of its JSON body (error.message), or the text itself when it is no JSON; '' when a JSON
    has no message. The 500 characters of an error detail can cut the JSON: the first "message" is then read as it stands"""
    try:
        d = json.loads(detail)
    except ValueError:
        m = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)', detail)
        return m[1] if m else detail
    d = d.get('error', d) if isinstance(d, dict) else d
    d = (d.get('message') or d.get('msg') or d.get('detail')) if isinstance(d, dict) else d
    return d if isinstance(d, str) else ''


def request_refused(e):
    """S3: a 400 whose message names a fault of the request itself (a tool message without its call, messages[3], roles that must alternate, a
    named parameter or schema): another host refuses the same history. Not when the host says it does not support or allow something: that
    one is the host's own. In doubt the role changes host, as it did before"""
    text = said(e.detail)
    return e.kind == 'bad_request' and not _HOST_SIDE.search(text) and bool(_REQUEST.search(text))


# ------------------------------------------------------------------ the tools
def research_room(room):
    return room is not None and (Path(room.dir) / 'research' / 'contract.json').is_file()


def tool_defs(role, room=None, compact=False):
    """the room's MCP tools as OpenAI tools (without room and as: the runner fills them), plus shell when given. In a
    research room (mode C) also the research kernel's tool, whose roles the kernel enforces. compact: for a host whose
    limits do not hold the full prefix (see Runner.compact): first sentences only, no property texts, no check"""
    import chat
    out = []
    for t in chat.MCP_TOOLS:
        if (compact and t['name'] == 'check') or (t['name'] == 'research' and not research_room(room)):
            continue
        params = copy.deepcopy(t['inputSchema'])
        for k in ('room', 'as'):
            params['properties'].pop(k, None)
        desc = t['description']
        if compact:
            for v in params['properties'].values():
                v.pop('description', None)
            desc = desc.split(': ')[0].split('. ')[0][:160]
        out.append({'type': 'function', 'function': {'name': t['name'], 'description': desc, 'parameters': params}})
    return out + ([SHELL] if 'shell' in role.get('tools', []) else [])


def run_shell(room, role, command):
    """a command of a role that has the shell, in ROOM/spawn/work-NAME, through RTK when it is there"""
    import chat
    from activity import rtk_path
    work = _dir(room) / f"work-{role['name']}"
    work.mkdir(exist_ok=True)
    exe = rtk_path()
    os.environ.setdefault('RTK_SUPPRESS_HOOK_WARNING', '1')   # its "run rtk init -g" is not for roles
    if exe and not re.search(r'(^|[^|])\|(?!\|)', command):  # inside a pipe rtk changes what the next stage counts
        code, out = chat.run_tree(f'"{exe}" rewrite {json.dumps(command)}', str(work), 10)
        out = out.strip().splitlines()[-1] if out.strip() else ''
        if code in (0, 3) and out and out != command:     # the rewrite calls rtk by name: every call gets the full path
            command = re.sub(r'(^|&&|\|\||;|\|)(\s*)rtk ', lambda m: f'{m[1]}{m[2]}"{exe}" ', out)
            RTK_RECENT.append(time.time())
    code, out = chat.run_tree(command, str(work), 120)
    out = f'exit {code if code is not None else "timeout (120 s)"}\n{out}'
    try:
        import compress
        return compress.shrink(room, out)
    except Exception:
        return out[-20000:]


def run_tool(room, role, call, stop):
    import chat
    name = call['function']['name']
    try:
        args = json.loads(call['function']['arguments'] or '{}')
    except ValueError:
        return 'error: the arguments are not JSON'
    if name == 'shell' and 'shell' in role.get('tools', []):
        return run_shell(room, role, str(args.get('command', '')))
    if not isinstance(args, dict) or name not in {t['name'] for t in chat.MCP_TOOLS} or (name == 'research' and not research_room(room)):
        return f'error: no tool {name}'
    if name == 'chat_wait':
        args['timeout'] = min(int(args.get('timeout') or 100), WAIT)
    text, _ = chat.mcp_call(room, role['name'], name, {k: v for k, v in args.items() if k not in ('room', 'as')}, stop)
    return text or ('stopped' if stop.is_set() else 'ok')


# ------------------------------------------------------------------ the loop
class Runner(threading.Thread):
    def __init__(self, room, name, complete=None):
        super().__init__(daemon=True, name=f'role-{name}')
        self.room, self.name, self.stop, self.wake = room, name, threading.Event(), threading.Event()
        self.complete = complete                          # tests give a fake one
        self.pending = []                                 # exp-context: digests of messages for others, kept for the next message
        self.known = None                                 # S8: (prompt tokens the host declared, messages it was given, its road) of the last answer
        self.sigs, self.loops, self.quiet = deque(maxlen=LOOP_WINDOW), 0, 0     # S6: the last calls as signatures, the loops told, the calls since the last

    def _complete(self, *a, **kw):
        if self.complete:
            return self.complete(*a, **kw)
        from spawn.providers import complete
        return complete(*a, **kw)

    def system(self, role):
        c = self.room.config()
        others = ', '.join(n for n in c.get('participants', []) if n != self.name) or '-'
        return PROMPT.format(name=self.name, title=c.get('title') or c.get('topic', ''), others=others,
                             mission=role.get('mission', ''), language='Italian' if c.get('lang') == 'it' else 'English',
                             shell=('\nshell runs a command in your own folder.' if 'shell' in role.get('tools', []) else '')) + (
            context.RULES if context.mode(self.model(role), c) == 'model' else '')

    def history(self, role):
        try:
            h = json.loads(_history_path(self.room, self.name).read_text(encoding='utf-8'))
            if isinstance(h, list) and h:
                h[0] = {'role': 'system', 'content': self.system(role)}
                return h
        except (OSError, ValueError):
            pass
        return [{'role': 'system', 'content': self.system(role)}, {'role': 'user', 'content': START}]

    def save(self, h):
        _write(_history_path(self.room, self.name), h)

    def compact(self, role):
        """the compact tools, only on a host whose known limits (tokens per minute from its headers, the context window)
        do not hold the full prefix plus a turn with a margin (Groq's free gpt-oss-120b: ~8000 tokens a minute)"""
        from spawn.limiter import LIMITER
        r = role['route']
        q = (LIMITER.route(r['adapter'], r['model_id']) if hasattr(LIMITER, 'route') else None) or {}
        limits = [x for x in (q.get('limit_tokens'), r.get('ctx')) if isinstance(x, (int, float)) and x > 0]
        if not limits:
            return False
        full = tokens([{'role': 'system', 'content': self.system(role)}]) + tokens(tool_defs(role, self.room))
        return full + self.budget(role) + TURN > 0.8 * min(limits)

    def budget(self, role):
        """what one answer may spend; a route that reasons gets room for its thinking too"""
        r, mt = role['route'], role.get('max_tokens') or MAX_TOKENS
        return max(mt, min(REASONING_TOKENS, r.get('max_out') or REASONING_TOKENS)) if r.get('reasoning') else mt

    def model(self, role):
        """the model the context counts and the gate are kept for: its canonical name, else its route"""
        return role.get('canonical') or self.road(role)

    def useful(self, role):
        """exp-context I5 and FACTCHECK 2.2: what the history may fill: the soft budget (config spawn_budget, a role's 'budget',
        64k) or the window when smaller, less the answer's room, the host's tokens a minute and its cap on one request"""
        from spawn.limiter import LIMITER
        r, out = role['route'], self.budget(role)
        soft = max(8000, int(role.get('budget') or self.room.config().get('spawn_budget') or context.SOFT_BUDGET))   # under 8k nothing works (the paper's Fig. 3)
        q = (LIMITER.route(r['adapter'], r['model_id']) if hasattr(LIMITER, 'route') else None) or {}
        lims = [min(r.get('ctx') or DEFAULT_CTX, soft) - out, HOST_INPUT.get(r['adapter'], 10 ** 12)]
        if isinstance(q.get('limit_tokens'), (int, float)) and q['limit_tokens'] > 0:
            lims.append(q['limit_tokens'] - out)
        return max(1, int(min(lims)))                    # a window smaller than the answer's room: any history is full

    def call(self, role, h, tools=True, max_tokens=None):
        r = role['route']
        compact = self.compact(role)
        if bool(role.get('compact')) != compact:          # per host, again at every change of door; the role's line says it
            role = update(self.room, self.name, compact=compact)
        defs = tool_defs(role, self.room, compact) if tools else None
        if defs is not None:                              # exp-context: the model's own tools, when its gate lets it manage
            if context.mode(self.model(role), self.room.config()) == 'model':
                defs = defs + [context.COLLAPSE]
            if role.get('archived'):
                defs = defs + [context.RECALL]
        mt = max_tokens or self.budget(role)
        here = f"{r['adapter']}:{r['model_id']}"        # another free host of the model: give this one 3 tries, not the limiter's 10
        alt = role.get('canonical') and best_route(self.room, role['canonical'], self.name, exclude=(here, *role.get('tried', [])))
        # S4 C2: with another host to go to a silent stream and a long wait are left, not waited for (an hour of a role is an hour of the room)
        left = {'stall': STALL, 'max_wait': RATE_SWITCH} if alt else {}
        return self._complete(r['adapter'], r['model_id'], h, tools=defs, max_tokens=mt, effort=role.get('effort'),
                              session_id=f"{self.name}-{r['adapter']}", stop=self.stop,
                              tokens=tokens(h) + (tokens(defs) if defs else 0) + mt,   # the limiter waits until the host's tokens a minute hold it
                              attempts=ATTEMPTS_WITH_ALTERNATIVE if alt else None, **left)

    def over(self):
        """the role left the room (chat.py remove) or the user or the lead closed it (CLOSED): the thread ends"""
        import chat
        c = self.room.config()
        if self.name not in c.get('participants', []):
            return True
        users = self.room.user_names()
        return any(m.get('from') in users and not m.get('kind') and chat.closing(m.get('text', ''))[0]
                   for m in self.room.messages()[-200:])

    def run(self):
        role = roles(self.room).get(self.name) or {}
        if self.complete is None and (role.get('route') or {}).get('adapter') == 'open_router':
            try:                                          # OpenRouter's daily free requests into the limiter: one GET /key
                from spawn import keys
                from spawn.limiter import LIMITER
                k = keys.load('open_router')
                if k:
                    LIMITER.refresh_openrouter(k['key'])
            except Exception:
                pass
        while not self.stop.is_set() and not self.over():
            role = roles(self.room).get(self.name)
            if not role or role.get('state') in ('notokens', 'stopped'):
                self.loops, self.known = 0, None                  # the user replaces it: its counts start again
                self.sigs.clear()
                self.wake.wait(5)
                self.wake.clear()
                continue
            try:
                try:
                    self.step(role)
                except errors.ProviderError as e:
                    if self.stop.is_set():                # stopped during a call: the limiter's 'stopped' is no fault of the host
                        break
                    self.fail(role, e)
            except Exception as e:                        # a bug, or a failure while handling one: the role stops and says why
                if self.stop.is_set():
                    break
                kind = e.kind if isinstance(e, errors.ProviderError) else type(e).__name__
                update(self.room, self.name, state='stopped', error=f'{kind}: {str(e)[:200]}')
                self.room.append(self.name, _say(self.room, 'stopped', name=self.name, kind=kind, provider=role['route']['adapter']))

    def pct(self):
        """the percentage of the role's last status in the room, 0 without one"""
        for m in reversed(self.room.messages()):
            st = m.get('state') if m.get('from') == self.name else None
            if isinstance(st, dict) and 'pct' in st:
                return re.sub(r'[^\d]', '', str(st['pct'])) or 0
        return 0

    def on_quiet(self, text, t0):
        """what the harness does with a wait that brought no message, with no request: an idle status at the silence timer,
        a digest of messages for others kept for the next message (the cursor moved: they would be lost), a brake"""
        import chat
        if text.lstrip().startswith('*** TIMER'):
            chat.mcp_call(self.room, self.name, 'chat_post', {'text': _say(self.room, 'idle', pct=self.pct()), 'status': True, 'idle': True}, self.stop)
            return
        if re.search(r'#\d+', text):
            self.pending = (self.pending + [text.strip()])[-3:]
        if time.time() - t0 < 5:                         # back at once with nothing new: a brake
            self.stop.wait(BRAKE)

    def with_pending(self, text):
        out, self.pending = '\n\n'.join(self.pending + [text]), []
        return out

    def nudge(self, h):
        """one reminder after a turn of text only, when the role holds a task (a free model often stops mid-work: 'now I read
        the file'); a second text-only turn right after it is a real pause, and waits with no request"""
        import chat
        if len(h) < 2 or h[-1].get('role') != 'assistant' or h[-1].get('tool_calls'):
            return None
        if NUDGE in str(h[-2].get('content') or '')[:30]:
            return None
        mine = [t['id'] for t in chat.Board(self.room).load()['tasks'] if t.get('owner') == self.name and t.get('state') == 'taken']
        return _say(self.room, 'nudge', ids=', '.join(mine)) if mine else None

    def wait_room(self, h, how):
        """exp-context I8: the role's turn is over and it waits for the room. Only a message goes into its history, and only
        then the next step asks the model; an empty wait asks nothing (before, every expired wait was one request with the
        whole history: about 160 a day for a role that waits), except one nudge for a role that holds a task"""
        import chat
        t0 = time.time()
        text, _ = chat.mcp_call(self.room, self.name, 'chat_wait', {'timeout': WAIT}, self.stop)
        text = text or ''
        if '--- #' not in text:
            self.on_quiet(text, t0)
            text = self.nudge(h)
            if not text:
                return False
        else:
            text = self.with_pending(text)
        h.append({'role': 'user', 'content': context.tagged(h, text) if how == 'model' else text})
        self.save(h)
        return True

    def until_message(self, role, out):
        """exp-context I8 for a chat_wait the model called itself: the harness keeps waiting, with no request, until the answer
        brings a message (or the role is stopped or leaves); the model gets that answer, with what came for others before it"""
        while '--- #' not in (out or '') and not self.stop.is_set() and not self.over():
            self.on_quiet(out or '', time.time())
            t0 = time.time()
            out = run_tool(self.room, role, {'function': {'name': 'chat_wait', 'arguments': json.dumps({'timeout': WAIT})}}, self.stop)
            if time.time() - t0 < 5 and '--- #' not in (out or ''):
                self.stop.wait(BRAKE)
        return self.with_pending(out or '')

    def step(self, role):
        from spawn.limiter import LIMITER
        last = self.history(role)
        if last[-1].get('role') == 'assistant' and not last[-1].get('tool_calls'):   # its turn is over: no request until a message comes
            if not self.wait_room(last, context.mode(self.model(role), self.room.config())):
                return
        r = role['route']
        q = LIMITER.route(r['adapter'], r['model_id']) if hasattr(LIMITER, 'route') else None
        if q and q.get('quota') == 0:                     # the provider said this host's quota is over: change door before calling
            raise errors.ProviderError('quota', None, None, 'no quota left on this host (limiter)')
        h = self.history(role)
        model, room_for = self.model(role), self.useful(role)
        how = context.mode(model, self.room.config())
        if role.get('ctx_model') != model:                # exp-context A5: a role counts once for its model's gate
            role = update(self.room, self.name, ctx_model=model, ctx_collapsed=False)
            context.count(model, roles=1)
        size, host = self.size(role, h), HOST_INPUT.get(role['route']['adapter'], 10 ** 12)
        if size > context.ADDRESS_AT * room_for or role.get('addr_now'):    # I1, and I3: after a change of host its cache is lost anyway
            h, n = context.address(h, self.room.user_names())
            if role.get('addr_now'):
                role = update(self.room, self.name, addr_now=False)
            if n:
                self.known = None
                self.save(h)
                size = self.size(role, h)
                context.count(model, address_passes=1)
        if room_for >= context.MIN_USEFUL:
            full_at = (context.MODEL_HANDOVER_AT if how == 'model' else context.HANDOVER_AT) * room_for
        else:                                             # too small a budget: planned handovers would come at every step; the host's refusal decides, as in 1.3.7
            full_at = CTX_SHARE * (role['route'].get('ctx') or DEFAULT_CTX)
        if size > full_at or size > host:
            h = self.handover(role, h, full=size > host)
        asked = len(h)
        r = self.call(role, h)
        used = role.get('usage') or {}
        u = r.get('usage') or {}
        declared = int(u.get('prompt_tokens') or 0)
        cached = int((u.get('prompt_tokens_details') or {}).get('cached_tokens') or 0)    # A7: what the host kept in its cache
        self.known = (declared, asked, self.road(role)) if declared > 0 else None
        role = update(self.room, self.name, state='service', handovers=0, refused=0,        # a step that worked: the counts of S3 and S9 start again
                      usage={'in': used.get('in', 0) + declared, 'out': used.get('out', 0) + int(u.get('completion_tokens') or 0),
                             'cost': used.get('cost', 0) + float(u.get('cost') or 0), 'cached': used.get('cached', 0) + cached})
        if declared:
            context.count(model, prompt_tokens=declared, cached_tokens=cached)
        h.append(r['message'])
        if r['tool_calls']:
            looped = ''
            for c in r['tool_calls']:
                t0 = time.time()
                name = (c.get('function') or {}).get('name')
                try:
                    args = json.loads((c.get('function') or {}).get('arguments') or '{}')
                except ValueError:
                    args = {}
                if name == 'context_collapse' and how == 'model':
                    h, out = self.collapse(role, h, args if isinstance(args, dict) else {}, room_for, model)
                    role = roles(self.room).get(self.name) or role     # a second collapse in the same turn sees the first
                elif name == 'recall' and role.get('archived'):
                    out = context.recall(self.room, role, args if isinstance(args, dict) else {}, self.complete, self.stop)
                    context.count(model, reopens=1)
                else:
                    out = run_tool(self.room, role, c, self.stop)
                    if name == 'chat_wait':               # I8: an empty wait the model asked for costs no request either
                        out = self.until_message(role, out)
                    if name == 'chat_expand' and isinstance(args, dict) and str(args.get('id', '')).strip('#') in (role.get('archived') or []):
                        context.count(model, reopens=1)       # an archived range opened again: the paper's Fig. 6, right
                        cap = int(0.2 * room_for * 3)          # characters: a fifth of the budget, or the role hands over at once
                        if len(out) > cap:
                            out = out[:cap // 2] + f'\n[... {len(out) - cap} characters cut: ask recall a question about this archive ...]\n' + out[-cap // 2:]
                raw = out
                if how == 'model':                        # the tag and the usage line are saved with the answer: the prefix stays cached
                    out = context.tagged(h, out) + context.usage_line((self.size(role, h) + tokens([{'role': 'tool', 'content': out}])) / room_for, room_for, h)
                h.append({'role': 'tool', 'tool_call_id': c['id'], 'content': out})
                looped = self.repeats(c, raw, time.time() - t0) or looped
            if looped:
                h = self.loop(role, h, looped)
        self.save(h)                                     # a turn with no tool call is over: the next step waits for the room

    def collapse(self, role, h, args, room_for, model):
        """the role's own context_collapse: (history, answer). Counted for the gate and the paper's measures"""
        before = self.size(role, h)
        new, out, saved = context.collapse(self.room, h, args, before / room_for)
        if saved:
            self.known = None
            cur = roles(self.room).get(self.name) or role
            k = re.search(r'chat_expand ([0-9a-f]{12})', out)
            first = not cur.get('ctx_collapsed')
            update(self.room, self.name, ctx_collapsed=True, ctx_recorded=True,
                   archived=((cur.get('archived') or [])[-19:] + [k.group(1)]) if k else cur.get('archived'))
            context.count(model, collapses=1, factor=round(before / max(1, before - saved), 2),
                          **({'roles_collapsing': 1, 'first_use': round(before / room_for, 2)} if first else {}))
            if not cur.get('ctx_recorded'):               # the gate: this role met the pressure and managed it itself
                context.record(model, True)
        return new, out

    def road(self, role):
        return f"{role['route']['adapter']}:{role['route']['model_id']}"

    def size(self, role, h):
        """S8: the context in tokens, from what the host declared for the last answer (its own count of what it was given) plus an
        estimate of the messages added after it; with no declaration, or after a change of host or a handover, the estimate of all of it"""
        k = self.known
        if k and k[2] == self.road(role) and k[1] <= len(h):
            return k[0] + tokens(h[k[1]:])
        return tokens(h)

    def repeats(self, call, out, secs):
        """S6: the call as a signature (name, arguments in canonical JSON, and the result: the same call that gets a different
        answer each time is no loop): the name of the tool when this signature is more than LOOP_REPEAT of the last LOOP_WINDOW calls.
        A call that took WAITED seconds or more was a wait, which burns no quota"""
        if secs >= WAITED:
            return ''
        f = call['function']
        try:
            args = json.dumps(json.loads(f['arguments'] or '{}'), sort_keys=True)
        except ValueError:
            args = f['arguments'] or ''
        sig = hashlib.sha1('\0'.join((f['name'], args, out)).encode('utf-8', 'replace')).hexdigest()
        self.sigs.append(sig)
        self.quiet += 1
        if self.quiet >= LOOP_WINDOW:                     # a whole window without a loop: the role changed road
            self.loops = 0
        return f['name'] if self.sigs.count(sig) > LOOP_REPEAT else ''

    def loop(self, role, h, name):
        """S6: the first time a role loops it is told, the second it hands over, the third it stops with the loop as the reason"""
        self.loops += 1
        self.sigs.clear()
        self.quiet = 0
        if self.loops == 1:
            h.append({'role': 'user', 'content': LOOP_NOTICE.format(name=name)})
        elif self.loops == 2:
            self.save(h)                                  # the step's answer and tool results stay if the handover raises
            h = self.handover(role, h, keep=False)        # a loop: its turns are not worth keeping word for word
        else:
            self.halt(role, 'loop', 'loop', tool=name)
        return h

    def halt(self, role, key, error, **fields):
        """the role stops, with the reason and a message that tags the user"""
        update(self.room, self.name, state='stopped', error=error)
        context.count(self.model(role), stops=1)
        self.room.append(self.name, _say(self.room, key, name=self.name, provider=role['route']['adapter'], **fields))

    def tail(self, h, ctx, shrink=False):
        """S9: the system message and the last messages that fit in TAIL_TOKENS (at most half of the window), counted in tokens, not
        messages, and starting on a message that is not a tool answer (the provider refuses one without its call). shrink: half of
        that, and each tool answer cut to TOOL_CUT characters (the second try, when the host said the first was too much)"""
        limit = min(TAIL_TOKENS, ctx // 2) // (2 if shrink else 1)
        out, used = [], 0
        for m in reversed(h[1:]):
            if shrink and m.get('role') == 'tool' and isinstance(m.get('content'), str) and len(m['content']) > TOOL_CUT:
                m = {**m, 'content': m['content'][:TOOL_CUT] + ' ...[cut]'}
            used += tokens([m])
            if out and used > limit:
                break
            out.append(m)
        out.reverse()
        while out and out[0].get('role') == 'tool':
            out.pop(0)
        return [h[0]] + out

    def handover(self, role, h, full=False, keep=True):
        """the role writes its handover, which goes to its notebook and starts the new history; full: the provider said
        the context is full, so only the last messages (a tail by tokens) are given to write it. S9: when the host says even that
        is too much, once more with a shorter tail and the tool answers cut; if that fails too the history stays as it is
        (h itself comes back), the room is told, and the handovers in a row are counted: fail stops the role after MAX_HANDOVERS"""
        import chat
        ctx = role['route'].get('ctx') or DEFAULT_CTX
        update(self.room, self.name, handovers=((roles(self.room).get(self.name) or role).get('handovers') or 0) + 1)
        self.known = None
        big, notes = full or tokens(h) > ctx * 0.95, None
        for shrink in (False, True):
            short = self.tail(h, ctx, shrink) if big or shrink else h
            try:
                notes = self.call(role, short + [{'role': 'user', 'content': HANDOVER}], tools=False, max_tokens=1500)['text'].strip()
                break
            except errors.ProviderError as e:
                if e.kind not in ('context', 'too_large'):
                    raise
                failed = e
        if notes is None:
            self.room.append(self.name, _say(self.room, 'handover_failed', name=self.name, kind=failed.kind), 'board')
            return h
        chat.mcp_call(self.room, self.name, 'notebook', {'text': 'handover: ' + ' '.join(notes.split())[:1500]})
        update(self.room, self.name, handover=notes)
        chat.write_handoff(self.room, self.name, notes)
        self.room.append(self.name, _say(self.room, 'handover', name=self.name), 'board')
        import compress
        kept = self.tail(h, int(2 * context.TAIL_SHARE * self.useful(role)))[1:] if keep and not full else []   # exp-context A4: the last turns stay word for word (not when the host refused the size)
        gone = h[1:len(h) - len(kept)]
        k = compress.keep(self.room, json.dumps(gone, ensure_ascii=False), notes) if gone else None   # the rest stays in the archive
        note = f'{START}\n\nYour handover from the context before:\n{notes}' + (f'\n(the history before it: chat_expand {k}, or recall)' if k else '')
        if kept and kept[0].get('role') == 'user':      # two user messages in a row: some hosts refuse them
            note += '\n\n' + str(kept.pop(0).get('content') or '')
        h = [h[0], {'role': 'user', 'content': note}] + kept
        if k:
            update(self.room, self.name, archived=(((roles(self.room).get(self.name) or role).get('archived') or [])[-19:] + [k]))
        context.count(self.model(role), handovers=1)
        cur = roles(self.room).get(self.name) or role
        if context.mode(self.model(role), self.room.config()) == 'model' and not cur.get('ctx_recorded') and not full:
            update(self.room, self.name, ctx_recorded=True)    # the gate: it met the pressure and the harness had to hand it over
            context.record(self.model(role), False)
        self.save(h)
        return h

    def fail(self, role, e):
        route = role['route']
        if e.action == 'none':                            # stopped while waiting: no fault of the host
            return
        if e.action == 'handover':
            if (role.get('handovers') or 0) >= MAX_HANDOVERS:      # S9: the window does not hold this role whatever it writes
                self.halt(role, 'stuck', 'context', n=role['handovers'])
                return
            self.handover(role, self.history(role), full=True)
            return
        if request_refused(e):                                # S3 D3: another host would refuse the same request: one cleaning of the history, then stop
            if not role.get('refused'):
                update(self.room, self.name, refused=1)
                h = self.history(role)
                if self.handover(role, h, full=True) is not h:
                    return
            self.halt(role, 'refused', e.kind, detail=e.detail[:120])
            return
        if e.kind == 'no_output' and (role.get('max_tokens') or MAX_TOKENS) < REASONING_TOKENS:   # it thought until the budget ended, whatever the catalog says: again with more
            update(self.room, self.name, max_tokens=REASONING_TOKENS)
            return
        if e.model_gone and role.get('canonical'):    # end of life: this host is off the model's list
            from spawn.catalog import catalog
            catalog.mark_gone(role['canonical'], route['adapter'])
        if e.kind == 'account' and e.hint(route['adapter']):      # Q7: what the user does about this host, said beside the change of host
            self.room.append(self.name, e.hint(route['adapter']), 'board')
        if e.action in ('repair', 'resume'):              # a tool call or an answer that could not be mended: ask again
            h = self.history(role)
            h.append({'role': 'user', 'content': 'Your last answer was cut or its tool call arguments were broken: answer again.'})
            self.save(h)
            return
        tried = role.get('tried', []) + [f"{route['adapter']}:{route['model_id']}"]   # next_host, or retries used up
        nxt = role.get('canonical') and best_route(self.room, role['canonical'], self.name, exclude=tried)
        if e.action == 'stop' and not nxt:               # a key or an account of this host refuses: another free host first
            update(self.room, self.name, state='stopped', error=e.kind)
            self.room.append(self.name, _say(self.room, 'stopped', name=self.name, kind=e.kind, provider=route['adapter']))
            return
        if nxt:
            update(self.room, self.name, state='switch', route=nxt, tried=tried, addr_now=True)     # 'service' again at its first answer; the address pass runs (the cache is lost anyway)
            self.room.append(self.name, _say(self.room, 'switch', name=self.name, old=route['adapter'], new=nxt['adapter']), 'board')
        else:
            update(self.room, self.name, state='notokens', tried=tried)
            context.count(self.model(role), stops=1)
            self.room.append(self.name, _say(self.room, 'notokens', name=self.name, model=role['canonical']))   # the replacement is picked in the Spawn view


# ------------------------------------------------------------------ what the cards and serve call
def start(room, name, complete=None):
    with _lock:
        key = (str(Path(room.dir).resolve()), name)
        r = RUNNERS.get(key)
        if r and r.is_alive():
            r.wake.set()
            return r
        r = RUNNERS[key] = Runner(room, name, complete)
        r.start()
        return r


def start_all(room):
    """serve's start: every role of the room runs again (the ones without tokens wait for their replacement)"""
    for name in roles(room):
        start(room, name)


def stop(room, name):
    r = RUNNERS.get((str(Path(room.dir).resolve()), name))
    if r:
        r.stop.set()
        r.wake.set()


def create(room, name, mission, canonical, route, tools=(), effort=None, profile=None, complete=None):
    """a new role in the room: a participant with its desk, and its thread. route: a host of the catalog
    ({adapter, model_id, ctx, ...}); tools: 'shell' only when the user gives it (D1)"""
    if not NAME.match(name or ''):
        raise ValueError('a role name is 2-20 capitals, digits or _, starting with a letter')
    route = route or best_route(room, canonical, name)
    if not route or not route.get('adapter') or not route.get('model_id'):
        raise ValueError('a role needs a host: no free host of this model has a key')
    import importlib.util
    if room.config().get('mode') == 'spawn' and importlib.util.find_spec('headroom') is None:
        raise ValueError('a spawn room needs Headroom: install it from the Prepara spawn card first')

    def add(c):
        if name in c.get('participants', []) or name in {c.get('user_name'), *c.get('self_names', [])}:
            raise ValueError(f'{name} is already in the room')
        c.setdefault('participants', []).append(name)
        c.setdefault('profiles', {}).setdefault(name, {}).update({'emoji': '🤖', 'color': '#16a085', **(profile or {}),
                                                                  'role': mission[:120], 'model': route['model_id'][-24:]})
    room.edit_config(add)

    def write():
        rs = roles(room)
        rs[name] = {'name': name, 'mission': mission[:2000], 'canonical': canonical, 'route': route,
                    'tools': [t for t in tools if t == 'shell'], 'effort': effort, 'state': 'service', 'tried': [], 'usage': {}}
        _write(_dir(room) / 'roles.json', rs)
    room.locked(write)
    items = room.messages()                       # a role joining a long room reads its last 30 messages, not the whole history
    room.set_cursor(name, items[-JOIN_READ]['n'] - 1 if len(items) > JOIN_READ else 0)
    return start(room, name, complete)


def replace(room, name, canonical, route, complete=None):
    """the Sostituisci card: the role goes on with another model, chosen by the user; its history stays (what the new
    host cannot read is left out by the adapter), its tried hosts start again; route None: the best host (best_route)"""
    route = route or best_route(room, canonical, name)
    if not route:
        raise ValueError('no free host of this model has a key')
    role = update(room, name, canonical=canonical, route=route, tried=[], state='service', error=None, handovers=0, refused=0)
    room.update_config(profiles={name: {'model': route['model_id'][-24:]}})
    room.append(name, _say(room, 'replaced', name=name, model=canonical, provider=route['adapter']), 'board')
    start(room, name, complete)
    return role


def rtk_saved(room):
    """the tokens RTK saved on the commands the roles ran in their folders (rtk gain -p counts a folder and those inside)"""
    from activity import rtk_path
    key, now = str(Path(room.dir).resolve()), time.time()
    hit = _RTK_SAVED.get(key)
    if hit and now - hit[0] < 30:
        return hit[1]
    saved, exe = 0, rtk_path()
    if exe:
        import subprocess
        try:
            r = subprocess.run([exe, 'gain', '-p', '-f', 'json'], cwd=_dir(room), capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
            saved = int(json.loads(r.stdout.decode('utf-8', 'replace') or '{}').get('summary', {}).get('total_saved') or 0)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    _RTK_SAVED[key] = (now, saved)
    return saved


def snapshot(room):
    """what GET /spawn.json gives the Hangar (contract #104 #134 of the 0.13 room)"""
    from spawn.catalog import catalog
    from spawn.limiter import LIMITER
    from spawn.providers import catalog as providers
    cat, lim = catalog.load(), LIMITER.snapshot()
    cards = {m['canonical']: m for m in cat['models']}
    out = []
    for r in roles(room).values():
        m = cards.get(r.get('canonical')) or {}
        st = m.get('strengths') or []
        out.append({'name': r['name'], 'provider': r['route']['adapter'], 'model': r.get('canonical') or r['route']['model_id'],
                    'host': r['route']['adapter'], 'state': r.get('state', 'service'), 'compact': bool(r.get('compact')),
                    'trophy': next((s['bench'] for s in st if s.get('trophy')), None), 'aa': m.get('aa'),
                    'strong': [s['bench'] for s in st[:3]]})     # strengths come in order already: trophies, then strength (strengths.py)
    used = {r['provider'] for r in out} | set(lim)
    provs = [{'id': p, 'name': providers.ALL.get(p, {}).get('name', p), 'quota': (lim.get(p) or {}).get('quota'),
              'down': bool((lim.get(p) or {}).get('down'))} for p in sorted(used)]
    try:
        import compress
        cs = compress.stats(room)
    except Exception:
        cs = {'saved': 0, 'recent': 0}
    now = time.time()
    out_tokens = sum(int((r.get('usage') or {}).get('out', 0)) for r in roles(room).values())
    return {'providers': provs, 'roles': out, 'saved': {'headroom': cs['saved'], 'rtk': rtk_saved(room),
                                                         'caveman': int(out_tokens * CAVEMAN_FACTOR)}, 'caveman_estimated': True,
            'press': cs['recent'], 'funnel': sum(1 for t in RTK_RECENT if now - t < 10)}


def _prova():
    """a room in a temporary HOME and a fake provider: a role posts, waits, changes host, runs out of tokens, renews its
    context, is replaced, is stopped by a 402. python -m spawn.runner (from scripts/)"""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        os.environ['USERPROFILE'] = os.environ['HOME'] = tmp
        import chat
        from spawn import keys
        from spawn.catalog import catalog
        room = chat.Room(Path(tmp) / 'room')
        room.dir.mkdir()
        room.save_config({'topic': 't', 'title': 'Hangar', 'participants': ['A'], 'lang': 'it', 'user_name': 'USER',
                          'self_names': ['LEAD'], 'heartbeat': 120})
        r1 = {'adapter': 'open_router', 'model_id': 'x/m:free', 'ctx': 100000, 'free': True, 'tools': True, 'ping': {'ok': True, 'ms': 5}}
        r2 = {'adapter': 'kilo', 'model_id': 'x/m', 'ctx': 100000, 'free': True, 'tools': True, 'ping': {'ok': True, 'ms': 9}}
        catalog.save({'updated': 1, 'providers': {}, 'models': [{'canonical': 'm', 'name': 'M', 'routes': [r2, r1], 'aa': 40.0,
                      'strengths': [{'bench': 'swe-bench', 'rank': 1, 'trophy': True}, {'bench': 'gpqa', 'rank': 3}]}]})
        real_load, keys.load = keys.load, (lambda p: {'key': 'k', 'extra': None})
        import spawn.providers as providers_mod
        providers_mod.complete = lambda *a, **k: (_ for _ in ()).throw(AssertionError('a real provider was called'))   # never the network here
        script, seen, box = [], [], {}

        def fake(provider, model, msgs, tools=None, **kw):
            seen.append((provider, model, copy.deepcopy(msgs), tools, kw))
            step = script.pop(0)
            if isinstance(step, Exception):
                raise step
            if step == 'stop':
                (box.get('runner') or RUNNERS[(str(room.dir.resolve()), 'ARCH')]).stop.set()   # the thread may ask before create returns
                step = {'text': 'fatto'}
            calls = step.get('calls', [])
            return {'message': {'role': 'assistant', 'content': step.get('text'), **({'tool_calls': calls} if calls else {})},
                    'text': step.get('text', ''), 'reasoning': '', 'tool_calls': calls, 'finish': 'stop',
                    'usage': {'prompt_tokens': 10, 'completion_tokens': 3}}
        try:
            for bad in ('ab', 'A B', ''):
                try:
                    create(room, bad, 'x', 'm', r1)
                    raise AssertionError(bad)
                except ValueError:
                    pass
            post = {'id': 'c1', 'type': 'function', 'function': {'name': 'chat_post', 'arguments': '{"text": "ciao @A"}'}}
            script[:] = [{'calls': [post]}, 'stop']
            box['runner'] = runner = create(room, 'ARCH', 'progetta', 'm', r1, profile={'emoji': '🛠'}, complete=fake)
            runner.join(15)
            assert not runner.is_alive(), 'the role did not stop'
            posted = [m for m in room.messages() if m['from'] == 'ARCH']
            assert posted and posted[0]['text'] == 'ciao @A', room.messages()
            assert 'ARCH' in room.config()['participants'] and room.config()['profiles']['ARCH']['model'] == 'x/m:free'
            assert room.config()['participants'][0] == 'A' and 'A' not in room.config().get('profiles', {}) and room.roster() == {}   # mode B: the others untouched
            p, m, msgs, tools, kw = seen[0]
            assert p == 'open_router' and msgs[0]['role'] == 'system' and 'caveman ultra' in msgs[0]['content'] and 'Italian' in msgs[0]['content']
            names = {t['function']['name'] for t in tools}
            assert kw['tokens'] > kw['max_tokens'] > 0                                       # the input estimate goes to the limiter
            assert kw['attempts'] == ATTEMPTS_WITH_ALTERNATIVE                               # kilo serves the same model: 3 tries, then change door
            script[:] = [{'text': 'x'}]
            Runner(room, 'ARCH', fake).call({**roles(room)['ARCH'], 'tried': ['kilo:x/m']}, [{'role': 'user', 'content': 'q'}])
            assert seen[-1][4]['attempts'] is None                                           # no other host: the limiter's full 10 tries
            assert kw['session_id'] == 'ARCH-open_router' and names >= {'chat_post', 'chat_wait', 'board', 'task'} and not names & {'shell', 'research'}
            assert seen[1][2][0] == msgs[0] and seen[1][2][-1]['role'] == 'tool'          # the same system bytes, the tool's answer carried
            assert roles(room)['ARCH']['usage'] == {'in': 20, 'out': 6, 'cost': 0.0, 'cached': 0}, roles(room)['ARCH']['usage']
            r = Runner(room, 'ARCH', fake)
            before = roles(room)['ARCH']
            r.fail(before, errors.ProviderError('stopped'))                                 # stopped while waiting: nothing happens
            assert roles(room)['ARCH']['route'] == before['route'] and roles(room)['ARCH']['state'] == before['state']
            r.fail(roles(room)['ARCH'], errors.ProviderError('quota', 429))                # quota: the same model on another host
            role = roles(room)['ARCH']
            assert role['route']['adapter'] == 'kilo' and role['state'] == 'switch' and 'cambio porta open_router → kilo' in room.messages()[-1]['text']
            r.fail(role, errors.ProviderError('rate_limit', 429))                           # the limiter gave up: no host left
            last = [m for m in room.messages() if m['from'] == 'ARCH' and not m.get('kind')][-1]
            assert roles(room)['ARCH']['state'] == 'notokens' and '@USER' in last['text'] and 'senza token' in last['text'] and not last.get('kind')
            snap = snapshot(room)['roles'][0]
            assert snap == {'name': 'ARCH', 'provider': 'kilo', 'model': 'm', 'host': 'kilo', 'state': 'notokens', 'compact': False,
                            'trophy': 'swe-bench', 'aa': 40.0, 'strong': ['swe-bench', 'gpqa']}, snap
            box['runner'], script[:] = None, ['stop']                                          # the thread replace() starts: one step, then it stops
            room.append('A', '@ARCH riprendi')                                             # its turn was over: a message gives it that step (I8)
            replace(room, 'ARCH', 'm', r1, complete=fake)
            RUNNERS[(str(room.dir.resolve()), 'ARCH')].join(15)
            assert roles(room)['ARCH']['state'] == 'service' and 'ora gira su m' in room.messages()[-1]['text']
            stop(room, 'ARCH')
            role = update(room, 'ARCH', route={**r1, 'ctx': 300})                           # a tiny window: the next step renews the context
            box['runner'] = r = Runner(room, 'ARCH', fake)
            script[:] = [{'text': 'task T3 a metà, deciso #4'}, 'stop']
            room.append('A', '@ARCH come va?')                                           # its turn was over: a message wakes it (I8)
            r.step(role)
            h = json.loads(_history_path(room, 'ARCH').read_text(encoding='utf-8'))
            assert len(h) >= 3 and '@ARCH come va?' in h[1]['content'] and 'task T3 a metà' in h[1]['content'] and seen[-2][3] is None, h   # the handover is asked without tools
            assert 'handover: task T3' in (room.dir / 'notes' / 'ARCH.md').read_text(encoding='utf-8')
            assert 'task T3 a metà' in (room.dir / 'handoff' / 'ARCH.md').read_text(encoding='utf-8')     # the handover also as a page
            r.fail(roles(room)['ARCH'], errors.ProviderError('payment', 402))                # another host left: it moves there
            assert roles(room)['ARCH']['route']['adapter'] == 'kilo' and roles(room)['ARCH']['state'] == 'switch'
            r.fail(roles(room)['ARCH'], errors.ProviderError('payment', 402))                # none left: it stops and says why
            assert roles(room)['ARCH']['state'] == 'stopped' and '⛔ ARCH fermo: payment' in room.messages()[-1]['text']
            shell_role = {**roles(room)['ARCH'], 'tools': ['shell']}
            assert 'shell' in {t['function']['name'] for t in tool_defs(shell_role)}
            assert 'research' not in {t['function']['name'] for t in tool_defs(shell_role, room)}
            (room.dir / 'research').mkdir()
            (room.dir / 'research' / 'contract.json').write_text('{}', encoding='utf-8')     # mode C: the kernel's tool, its roles enforced by it
            assert 'research' in {t['function']['name'] for t in tool_defs(shell_role, room)}
            out = run_tool(room, shell_role, {'function': {'name': 'shell', 'arguments': json.dumps({'command': 'echo hello'})}}, threading.Event())
            assert out.startswith('exit 0') and 'hello' in out and (room.dir / 'spawn' / 'work-ARCH').is_dir(), out
            no = run_tool(room, roles(room)['ARCH'], {'function': {'name': 'shell', 'arguments': '{"command": "echo x"}'}}, threading.Event())
            assert no.startswith('error'), no                                               # no shell unless the user gave it
            assert 'sk-' not in json.dumps(roles(room))
            for i in range(40):
                room.append('A', f'old {i}')
            want = room.messages()[-JOIN_READ]['n'] - 1
            create(room, 'LATE', 'x', 'm', r1, complete=lambda *a, **k: (_ for _ in ()).throw(errors.ProviderError('payment', 402)))
            stop(room, 'LATE')
            RUNNERS[(str(room.dir.resolve()), 'LATE')].join(10)
            assert room.cursor('LATE') == want > 0, (room.cursor('LATE'), want)          # a late role reads only the last 30 messages
            assert _encoder() is not None and tokens([{'role': 'user', 'content': 'hello world'}]) > 0      # cl100k from spawn/data, offline
            # the host by quota (T31): a fake limiter that says what the providers' headers said
            from spawn.limiter import LIMITER
            ra, rb, rc, rd = ({'adapter': a, 'model_id': f'q-{a}', 'ctx': 100000, 'free': True, 'tools': True, 'ping': {'ok': True, 'ms': ms}}
                              for a, ms in (('open_router', 50), ('kilo', 90), ('groq', 1), ('cerebras', 5)))
            cat = catalog.load()
            cat['models'].append({'canonical': 'q', 'name': 'Q', 'routes': [ra, rb, rc, rd], 'aa': None, 'strengths': []})
            catalog.save(cat)
            seen_q = {'open_router:q-open_router': {'quota': 0.9, 'recent_429': 0}, 'kilo:q-kilo': {'quota': 0.2, 'recent_429': 0},
                      'groq:q-groq': {'quota': 0.8, 'down': True}, 'cerebras:q-cerebras': {'quota': 0.0}}
            LIMITER.routes = lambda: seen_q
            LIMITER.route = lambda a, m: seen_q.get(f'{a}:{m}')
            try:
                assert best_route(room, 'q')['adapter'] == 'open_router'                     # most quota; down and empty ones last
                assert best_route(room, 'q', exclude=('open_router:q-open_router',))['adapter'] == 'kilo'
                rs = roles(room)
                rs['BETA'] = {'name': 'BETA', 'canonical': 'q', 'route': ra, 'state': 'service'}
                _write(_dir(room) / 'roles.json', rs)
                assert best_route(room, 'q', 'GAMMA')['adapter'] == 'kilo'                   # another role holds open_router: a different host
                assert best_route(room, 'q', 'BETA')['adapter'] == 'open_router'             # its own host does not count against it
                seen_q['kilo:q-kilo'] = {'quota': 0.9, 'recent_429': 3}
                seen_q['open_router:q-open_router'] = {'quota': 0.9, 'recent_429': 1}
                assert best_route(room, 'q', 'BETA')['adapter'] == 'open_router'           # equal quota: fewer recent 429
                beta = roles(room)['BETA']
                seen_q['open_router:q-open_router'] = {'quota': 0.9, 'limit_tokens': 8000}       # Groq-like: 8000 tokens a minute
                rb_ = Runner(room, 'BETA', fake)
                assert rb_.compact(beta) is True and 'check' not in {x['function']['name'] for x in tool_defs(beta, room, True)}
                seen_q['open_router:q-open_router'] = {'quota': 0.9, 'limit_tokens': 200000}
                assert rb_.compact(beta) is False and 'check' in {x['function']['name'] for x in tool_defs(beta, room)}
                full, small = (tokens(tool_defs(beta, room, c)) for c in (False, True))
                assert small < full * 0.7, (small, full)                                        # the compact tools: a real cut
                seen_q['open_router:q-open_router'] = {'quota': 0.0}
                try:
                    Runner(room, 'BETA', fake).step(roles(room)['BETA'])                      # quota over before the call: change door, no request
                    raise AssertionError('called a host with no quota')
                except errors.ProviderError as e:
                    assert e.kind == 'quota'
            finally:
                del LIMITER.routes, LIMITER.route
            import spawn.limiter as limiter_mod                                              # the same choice with PORTE's real limiter
            real_lim, limiter_mod.LIMITER = limiter_mod.LIMITER, limiter_mod.Limiter()
            try:
                limiter_mod.LIMITER.observe('kilo', 'k', 'q-kilo', {'x-ratelimit-remaining-requests': '90', 'x-ratelimit-limit-requests': '100'})
                limiter_mod.LIMITER.observe('open_router', 'k', 'q-open_router', {'x-ratelimit-remaining-requests': '5', 'x-ratelimit-limit-requests': '100'})
                assert best_route(room, 'q', 'BETA')['adapter'] == 'kilo', limiter_mod.LIMITER.routes()
            finally:
                limiter_mod.LIMITER = real_lim
            update(room, 'ARCH', state='service', route={**r1, 'ctx': 100000})        # a failure inside fail(): the handover fails too
            script[:] = [errors.ProviderError('context', 400), errors.ProviderError('payment', 402)]
            box['runner'] = r2 = Runner(room, 'ARCH', fake)
            room.append('A', '@ARCH ancora una cosa')                                    # its turn was over: a message wakes it (I8)
            r2.start()
            for _ in range(100):
                if roles(room)['ARCH']['state'] == 'stopped':
                    break
                time.sleep(0.05)
            r2.stop.set()
            r2.join(10)
            assert roles(room)['ARCH']['state'] == 'stopped' and '⛔ ARCH fermo: payment' in room.messages()[-1]['text'] and not r2.is_alive()
            h = [{'role': 'system', 'content': 's'}] + [{'role': 'tool', 'tool_call_id': 'x', 'content': 'y'}] * 3 + [{'role': 'user', 'content': 'u'}] * 9
            script[:] = [{'text': 'notes'}]
            Runner(room, 'ARCH', fake).handover(roles(room)['ARCH'], h, full=True)
            assert [m['role'] for m in seen[-1][2]][:2] == ['system', 'user'], seen[-1][2][:3]      # no tool answer without its call
            update(room, 'ARCH', state='service')
            room.edit_config(lambda c: c.update(participants=[n for n in c['participants'] if n != 'ARCH']))
            r3 = Runner(room, 'ARCH', fake)
            r3.start()
            r3.join(5)
            assert not r3.is_alive()                                                        # removed from the room: the thread ends
            room.edit_config(lambda c: c['participants'].append('ARCH'))
            room.append('LEAD', 'CLOSED v1: fine')
            r4 = Runner(room, 'ARCH', fake)
            r4.start()
            r4.join(5)
            assert not r4.is_alive()                                                        # the lead closed the room: the thread ends
            s = snapshot(room)
            assert s['saved']['caveman'] == int(roles(room)['ARCH']['usage']['out'] * CAVEMAN_FACTOR) > 0 and s['caveman_estimated'], s
            assert isinstance(s['saved']['rtk'], int) and s['saved']['rtk'] >= 0, s
        finally:
            keys.load = real_load
    print('runner ok')


if __name__ == '__main__':
    _prova()
