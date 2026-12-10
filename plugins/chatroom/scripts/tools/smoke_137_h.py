"""1.3.7 HOST: catalog of hosts (H1 no key, H2 new hosts, H5 not free any more, H6 free = pair host+model), privacy notice (H3),
the function index (H7), the CLI arm (H4, H8). No network: fake hosts (httpx.MockTransport) and fake executables.
Run: python -X utf8 smoke_137_h.py"""
import atexit
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPTS = os.environ.get('CHATROOM_SCRIPTS') or str(Path(__file__).resolve().parent.parent)
BASE = Path(tempfile.mkdtemp(prefix='smoke137h_'))
atexit.register(__import__('_cleanup').rmtree, BASE)   # 1.4.3 I1: the folder goes at the end, also when the test fails
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_SECRETS'] = str(BASE / 'secrets')
os.environ['CHATROOM_RELAUNCHED'] = '1'
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
sys.path.insert(0, SCRIPTS)
import httpx  # noqa: E402
from spawn import keys  # noqa: E402
from spawn.providers import catalog as providers  # noqa: E402
from spawn.providers import openai_compat as oc  # noqa: E402
from spawn.catalog import catalog  # noqa: E402

for p in providers.ALL.values():                      # a key of the real environment must not leak into the test
    os.environ.pop(p.get('env') or '_', None)

fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:700]}]'), flush=True)
    fails += not cond


class Host:
    """a fake host: records every request, answers a model list on /models and a streamed OK on /chat/completions"""

    def __init__(self, models=None):
        self.seen, self.models = [], models or []
        self.client = httpx.Client(transport=httpx.MockTransport(self.answer))

    def answer(self, request):
        self.seen.append(request)
        if request.url.path.endswith('/models'):
            return httpx.Response(200, json={'data': self.models})
        chunk = {'choices': [{'delta': {'content': 'OK'}, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 3, 'completion_tokens': 1}}
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n')


MSG = [{'role': 'user', 'content': 'Reply with OK'}]
priced = lambda i, pin, pout: {'id': i, 'pricing': {'prompt': str(pin / 1e6), 'completion': str(pout / 1e6)}}

# ---------------------------------------------------------------- H5: hosts that are not free any more
NOT_FREE = ('cerebras', 'huggingface', 'opencode_zen', 'poolside')
ok('H5 the four hosts say why they are not free', all(providers.not_free(p) for p in NOT_FREE), [providers.not_free(p) for p in NOT_FREE])
ok('H5 free_hosts() leaves them out and keeps the free ones', not set(NOT_FREE) & set(providers.free_hosts()) and 'groq' in providers.free_hosts())
for p in NOT_FREE:
    keys.save(p, 'key-saved-before-1234')
ok('H5 a key saved before is never used by a free route', all(keys.load(p) is None and keys.load_all(p) == [] for p in NOT_FREE))
st = keys.status()
ok('H5 but the setup card still sees the key and the reason', all(len(st[p]['keys']) == 1 and st[p]['not_free'] for p in NOT_FREE), st['cerebras'])
ok('H5 scrub still hides those keys', 'key-saved-before-1234' not in keys.scrub('x key-saved-before-1234 y'))
old = {'providers': {}, 'models': [{'canonical': 'm', 'name': 'm', 'routes': [{'adapter': 'cerebras', 'model_id': 'm', 'free': True},
                                                                              {'adapter': 'groq', 'model_id': 'm', 'free': True}]}]}
new = catalog.refresh(old, [], lambda pid: [], now=1000.0)
ok('H5 an older catalog loses the routes of a host that is not free any more', [r['adapter'] for r in new['models'][0]['routes']] == ['groq'], new['models'])
ok('H5 SambaNova stays free, for its two models only', not providers.not_free('sambanova') and 'all_free' not in providers.get('sambanova'))
h = Host([priced('gpt-oss-120b', 0.22, 0.8), priced('gemma-4-31B-it', 0.1, 0.3), priced('Meta-Llama-3.3-70B-Instruct', 0.6, 1.2)])
got = oc.list_models('sambanova', key='k', client=h.client)
ok('H5 its free models are named by id even where the list has prices', [m['free'] for m in got] == [True, True, False], got)
ok('H5 and the daily cap is written', providers.get('sambanova')['daily'] == 20 and providers.get('sambanova')['limits'][0] == 20)

# ---------------------------------------------------------------- H1: a host with no key
ok('H1 OVHcloud needs no key', providers.get('ovhcloud').get('nokey') is True and providers.get('ovhcloud')['base'].startswith('https://oai.endpoints.kepler.ai.cloud.ovh.net/v1'))
ok('H1 keys.load gives an empty key, so every free route sees a key', keys.load('ovhcloud') == {'key': '', 'extra': {}, 'slot': None}, keys.load('ovhcloud'))
ok('H1 only the hosts that need no key get one', [p for p in providers.free_hosts() if keys.load(p)] == ['ovhcloud'], [p for p in providers.free_hosts() if keys.load(p)])
ok('H1 the setup card says it needs none', keys.status()['ovhcloud']['nokey'] is True and keys.status()['ovhcloud']['keys'] == [])
h = Host([{'id': 'gpt-oss-120b'}, {'id': 'Qwen3-32B'}])
got = oc.list_models('ovhcloud', client=h.client)
ok('H1 the model list goes out with no Authorization header, every model free by the host', 'authorization' not in h.seen[0].headers and all(m['free'] and m['free_basis'] == 'host' for m in got), got)
h = Host()
res = oc.chat('ovhcloud', 'gpt-oss-120b', MSG, client=h.client)
ok('H1 a chat goes out with no key, to the OVH address', res['text'] == 'OK' and 'authorization' not in h.seen[0].headers
   and str(h.seen[0].url) == 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1/chat/completions', [str(r.url) for r in h.seen])
os.environ['OVH_AI_ENDPOINTS_ACCESS_TOKEN'] = 'ovh-token-123456'
h = Host()
oc.chat('ovhcloud', 'gpt-oss-120b', MSG, client=h.client)
ok('H1 a token in the environment is used when there is one', h.seen[0].headers.get('authorization') == 'Bearer ovh-token-123456')
os.environ.pop('OVH_AI_ENDPOINTS_ACCESS_TOKEN')
cat = catalog.refresh({'providers': {}, 'models': []}, [p for p in providers.free_hosts() if keys.load(p)],
                      lambda pid: oc.list_models(pid, client=Host([{'id': 'gpt-oss-120b'}]).client), now=1000.0)
ok('H1 the catalog reads it like any other host', [r['adapter'] for m in cat['models'] for r in m['routes']] == ['ovhcloud'], cat['models'])

# ---------------------------------------------------------------- H2: hosts with a key and only a registration
NEW = ('requesty', 'inferbase', 'routeway', 'tokenharbor', 'opentyphoon', 'cheapllm', 'freeinference')
for p in NEW:
    e = providers.get(p)
    ok(f'H2 {p}: an entry with address, sign-up page, variable, limits and a privacy field',
       e['base'].startswith('https://') and e['signup'].startswith('https://') and e['env'] and len(e['limits']) == 3 and 'privacy' in e and e['terms'].startswith('https://'), e)
    ok(f'H2 {p}: no key, no free route', keys.load(p) is None)
    keys.save(p, 'k-' + p + '-123456')
    h = Host()
    res = oc.chat(p, 'some-model', MSG, client=h.client)
    ok(f'H2 {p}: a chat reaches its address with the key as a bearer token', res['text'] == 'OK' and str(h.seen[0].url) == e['base'].rstrip('/') + '/chat/completions'
       and h.seen[0].headers.get('authorization') == 'Bearer k-' + p + '-123456', [str(r.url) for r in h.seen])
free_of = lambda pid, rows: [m['free'] for m in oc.list_models(pid, key='k', client=Host(rows).client)]
ok('H2 Requesty: only its 13 free ids (here three of them and one paid)', free_of('requesty', [{'id': 'google/gemma-4-31b-it'}, {'id': 'poolside/laguna-xs.2'}, {'id': 'openai/gpt-5'}, {'id': 'nvidia/nemotron-3.5-lightning-30b-a3b'}]) == [True, True, False, True])
ok('H2 Requesty: and a price of 0 counts too', free_of('requesty', [priced('x/free-by-price', 0, 0)]) == [True])
ok('H2 Inferbase: managed models up to $2 per 1M output tokens', free_of('inferbase', [priced('a', 0.1, 1.5), priced('b', 1, 2.0), priced('c', 3, 8)]) == [True, True, False])
ok('H2 Token Harbor: the two free routes by id', free_of('tokenharbor', [{'id': 'deepseek-v4.1-flash'}, {'id': 'MiMo-V2.6-Flash'}, {'id': 'qwen3.7-max'}]) == [True, True, False])
ok('H2 OpenTyphoon: the typhoon models', free_of('opentyphoon', [{'id': 'typhoon-v2.5-30b-a3b-instruct'}, {'id': 'typhoon-v2.1-12b-instruct'}, {'id': 'other'}]) == [True, True, False])
ok('H2 Routeway: the models priced 0', free_of('routeway', [priced('minimax-m3.1-flash', 0, 0), priced('kimi-k2.7-code', 1, 3)]) == [True, False])
ok('H2 cheapllm.shop and FreeInference: the whole list', free_of('cheapllm', [{'id': 'deepseek-v4.1-flash-1017'}]) == [True] and free_of('freeinference', [{'id': 'glm-5.3'}]) == [True])
ok('H2 Routeway: the ids ending in :free count too', free_of('routeway', [{'id': 'minimax-m3.1:free'}, {'id': 'other'}]) == [True, False])

# ---------------------------------------------------------------- H3: the setup card says what each host does with the prompts, before the key
from spawn import cards_spawn  # noqa: E402
st = keys.status()
card = cards_spawn.prepare(st, {'headroom': True, 'rtk': True}, set(), full=True)
rows_ = {r['key']: r for blk in card['blocks'] if blk['t'] == 'rows' for r in blk['rows'] if r['key'] in providers.FREE}
txt = json.dumps(card, ensure_ascii=False)
ok('H3 OVHcloud: ready with no key field, a note that none is needed', rows_['ovhcloud']['state'] == 'ok' and 'fields' not in rows_['ovhcloud'] and rows_['ovhcloud']['actions'] == []
   and 'no key needed' in rows_['ovhcloud']['value'], rows_.get('ovhcloud'))
ok('H3 the hosts whose pages leave something open say it in the card', all('not confirmed' in rows_[p]['value'] for p in NEW if providers.get(p).get('unconfirmed')), {p: rows_[p]['value'] for p in NEW})
ok('H3 at least the key hosts without a confirmed point list them (Inferbase path, Routeway, OpenTyphoon)', all(providers.get(p).get('unconfirmed') for p in ('inferbase', 'routeway', 'opentyphoon')))
ok('H3 a host with a privacy value shows it in the card', all('Privacy:' in rows_[p]['value'] for p in rows_ if providers.get(p).get('privacy') in ('logs', 'trains', 'staff')), {p: rows_[p]['value'] for p in rows_})
ok('H3 the older hosts checked on their pages carry a value or a doubt, with the page', all(providers.get(p).get('terms') for p in ('gemini', 'groq', 'cloudflare', 'ollama_cloud', 'nvidia_nim', 'mistral', 'cohere', 'open_router'))
   and providers.get('gemini')['privacy'] == 'staff' and providers.get('cloudflare')['privacy'] == 'none' and providers.get('mistral').get('unconfirmed'))
ok('H3 the card says in a line that free hosts often keep what you send, and a host with a note shows the note', 'send no secrets' in txt and 'EEA' in rows_['gemini']['value'], rows_['gemini']['value'])
ok('H3 the privacy values are only the four known ones', {providers.get(p).get('privacy', '') for p in providers.FREE} <= {'', 'logs', 'trains', 'staff', 'none'})
ok('H3 a host that is not free any more has no row and is not counted as missing', not any(p in rows_ for p in NOT_FREE) and card['note'])
keys.save('cerebras', 'k-cerebras-123456')
st2 = keys.status()
card2 = cards_spawn.prepare(st2, {'headroom': True, 'rtk': True}, set(), full=True)
ok('H3 a key saved before the host stopped being free: a text says it, and no row asks for a key', 'Not free any more' in json.dumps(card2) and 'cerebras' not in {r['key'] for blk in card2['blocks'] if blk['t'] == 'rows' for r in blk['rows']}
   and keys.load('cerebras') is None and keys.status()['cerebras']['keys'], json.dumps(card2)[:400])

ok('H2 the host with one request at a time says so in its limits', providers.get('cheapllm')['limits'][1] == 1 and providers.get('routeway')['limits'][1] == 1)
ok('H2 the daily caps are written', providers.get('requesty')['daily'] == 200 and providers.get('routeway')['daily'] == 200 and providers.get('inferbase')['daily'] == 100)
ok('H2 the profile table has every host of the catalog', set(oc.PROFILES) == set(providers.FREE), set(oc.PROFILES) ^ set(providers.FREE))

# ---------------------------------------------------------------- H6: free is a pair (host, model), and its last real try shows
rows = [{'id': 'a:free'}, {'id': 'b', 'is_free': True}, priced('c', 0, 0), {'id': 'zai-flash'}, {'id': 'plain'}]
got = {m['id']: m['free_basis'] for m in oc.list_models('open_router', key='k', client=Host(rows).client)}
ok('H6 each free model says on what it rests: flag, flag, price, none, none', [got.get(i) for i in ('a:free', 'b', 'c', 'plain')] == ['flag', 'flag', 'price', None], got)
got = {m['id']: m['free_basis'] for m in oc.list_models('zai_api', key='k', client=Host([{'id': 'glm-flash'}, {'id': 'glm-5.3'}]).client)}
ok('H6 a host\'s own ids give "ids"', got == {'glm-flash': 'ids', 'glm-5.3': None}, got)
ok('H6 a host whose whole free plan is assumed gives "host", the weakest', {m['free_basis'] for m in oc.list_models('groq', key='k', client=Host([{'id': 'x'}]).client)} == {'host'})
cat = catalog.refresh({'providers': {}, 'models': []}, ['groq'], lambda pid: oc.list_models(pid, key='k', client=Host([{'id': 'x'}]).client), now=1000.0)
r0 = cat['models'][0]['routes'][0]
ok('H6 the catalog keeps the basis on the route', r0.get('free_basis') == 'host', r0)
ok('H6 the ping a list read leaves is not a try: the route is "never"', catalog.route_proof(cat['models'][0], r0)['state'] == 'never', r0)
m = {'canonical': 'm', 'routes': [{'adapter': 'a', 'ping': {'ok': True, 'ms': 5, 'at': 100.0, 'real': True}},
                                  {'adapter': 'b', 'ping': {'ok': True, 'ms': 1, 'at': 100.0}},
                                  {'adapter': 'c', 'ping': {'ok': False, 'ms': 1, 'at': 100.0, 'real': True}},
                                  {'adapter': 'd', 'ping': {'ok': True, 'ms': 1, 'at': 50.0, 'real': True}}],
     'probe': {'at': 200.0, 'tries': {'d': 'quota', 'e': 'ok'}}}
proof = [catalog.route_proof(m, r) for r in m['routes']]
ok('H6 a real ping gives ok or failed, with its time', proof[0] == {'state': 'ok', 'at': 100.0, 'why': ''} and proof[2]['state'] == 'failed' and proof[2]['why'] == 'ping', proof)
ok('H6 the later of ping and probe wins (the probe at 200 saw d fail after its ping at 50 succeeded)', proof[3] == {'state': 'failed', 'at': 200.0, 'why': 'quota'}, proof[3])
ok('H6 proof_rank: ok 0, never 1, failed 2', [catalog.proof_rank(m, r) for r in m['routes']] == [0, 1, 2, 2])
from spawn import runner  # noqa: E402
cat_ = {'models': [{**m, 'canonical': 'm', 'routes': [{**r, 'free': True, 'tools': True, 'model_id': 'm'} for r in m['routes']]}]}
order = [r['adapter'] for r in runner.routes_of('m', cat=cat_)]
ok('H6 routes_of: the route that answered first, the never tried next, the failed last', order == ['a', 'b', 'c', 'd'], order)

# the sheet and the panel say what the last real try of each route was
import time as _t  # noqa: E402
now_ = _t.time()
mm = {**m, 'canonical': 'm', 'routes': [{**r, 'free': True, 'model_id': 'm', 'free_basis': 'host'} for r in m['routes']]}
sh = cards_spawn.sheet({'models': [mm]}, 'm')
rr = [r for blk in sh['blocks'] if blk['t'] == 'rows' for r in blk['rows'] if r.get('key', '').endswith(':m')]
vals = {r['label']: (r['state'], r['value']) for r in rr}
ok('H6 the sheet: answered for real -> ok, never tried -> wait with its words, failed -> bad with the reason', vals['a'][0] == 'ok' and 'answered for real' in vals['a'][1], vals)
ok('H6 the sheet words: "never tried for real" shows on route b, the reason shows on route c', 'never tried for real' in vals['b'][1] and vals['b'][0] == 'wait' and 'failed' in vals['c'][1] and vals['c'][0] == 'bad', vals)
ok('H6 a route that answered a real try long ago says how long ago', 'ago' in cards_spawn.route_proof_text({'probe': {}}, {'adapter': 'x', 'ping': {'ok': True, 'real': True, 'at': now_ - 7200}}, now_)[1])

from spawn import panel  # noqa: E402
class _Room:                                     # the panel only asks a room for its config
    dir = tempfile.mkdtemp()
    atexit.register(__import__('_cleanup').rmtree, dir)   # 1.4.3 I1: the folder goes at the end, also when the test fails
    config = staticmethod(lambda: {})


for k_ in keys._stored('poolside'):             # no key left for it: the panel does not list it any more
    keys.remove('poolside', k_['slot'])
panel._update = lambda r, force=False: None      # a stale catalog must not start a real update here
pst = panel.state(_Room())
pp = {x['id']: x for x in pst['providers']} if isinstance(pst.get('providers'), list) else {}
ok('H3 the panel lists OVHcloud as ready with no key, carries privacy, hides a not-free host without a key, keeps the one with a key', pp.get('ovhcloud', {}).get('state') == 'ok' and pp['ovhcloud'].get('nokey')
   and pp['gemini']['privacy'] == 'staff' and 'poolside' not in pp and 'cerebras' in pp, {k: pp.get(k, {}).get('state') for k in ('ovhcloud', 'gemini', 'poolside', 'cerebras')})
# ---------------------------------------------------------------- H7: the index of what the plugin does
import inspect  # noqa: E402
import subprocess  # noqa: E402
import chat  # noqa: E402
import features  # noqa: E402
CHAT = Path(chat.__file__).resolve()
PLUGIN = CHAT.parent.parent
# every command of chat.py: those argparse knows, and those main() takes before it (manifest, recover, merge, alerts with several rooms)
tokens = set(chat.CLI_COMMANDS) | {w for line in inspect.getsource(chat._main).splitlines() if 'argv[:1]' in line for w in re.findall(r"\['([a-z-]+)'\]", line)}
tokens |= {'spawn ' + w for line in inspect.getsource(chat.cmd_spawn).splitlines() if 'a.pairs[:1]' in line for w in re.findall(r"\['([a-z]+)'\]", line)}
ok('H7 every command and every word after spawn is in a line of the index', not tokens - features.covered(), sorted(tokens - features.covered()))
ok('H7 the check works: a command added to chat.py and not to the index would be named', 'zz-new' in (tokens | {'zz-new'}) - features.covered())
ok('H7 no line names a command that does not exist', not {c for c in features.covered() if ' ' not in c} - tokens, sorted({c for c in features.covered() if ' ' not in c} - tokens))
ok('H7 the place to read each line exists: a file of the plugin or a help page', all(w.split(' ', 1)[1] in chat.HELP_TOPICS if w.startswith('help ') else (PLUGIN / w).is_file() for _, _, w in features.FEATURES), features.FEATURES)
loc = {lg: json.loads((PLUGIN / 'locales' / f'{lg}.json').read_text(encoding='utf-8-sig')) for lg in ('en', 'it')}
ok('H7 every line and the head have a text in English and in Italian', all(f'features.{i}' in loc[lg] for i, _, _ in features.FEATURES for lg in loc) and all('features.head' in loc[lg] for lg in loc))
run = lambda *args: subprocess.run([sys.executable, '-X', 'utf8', str(CHAT), *args], capture_output=True, text=True, encoding='utf-8', timeout=60)
got = run('help', 'features')
ok('H7 `chat.py help features` needs no room, prints the head and one line per function, consult and council among them',
   got.returncode == 0 and len(got.stdout.strip().splitlines()) == 1 + len(features.FEATURES) and '- spawn consult:' in got.stdout and '- spawn council:' in got.stdout, got.stderr[-300:] or got.stdout[:300])
ok('H7 the index is short: under 4 kB', len(got.stdout.encode('utf-8')) < 4000, len(got.stdout))
room_dir = Path(tempfile.mkdtemp()) / 'r'
got = run('init', '--room', str(room_dir))
ok('H7 init prints the index after "room ready"', got.returncode == 0 and 'room ready' in got.stdout and '- spawn council:' in got.stdout and 'help features' in got.stdout, got.stderr[-300:] or got.stdout[:300])
ok('H7 the topic list of help names features', 'features' in chat.HELP_TOPICS and run('help', 'nonsense', '--room', str(room_dir)).stdout.count('features') >= 1)
ok('H7 spawn prints the index when it opens (read in its code: it needs the viewer to run for real)', 'features.index()' in inspect.getsource(chat.cmd_spawn))
mcp = subprocess.run([sys.executable, '-X', 'utf8', str(CHAT), 'mcp'], input=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}) + '\n',
                     capture_output=True, text=True, encoding='utf-8', timeout=60)
instr = json.loads(mcp.stdout.splitlines()[0])['result']['instructions']
ok('H7 the MCP instructions name consult, council and the command that lists everything', 'consult' in instr and 'council' in instr and 'help features' in instr, instr)
desc = lambda s: re.search(r'^description: (.*)$', (PLUGIN / 'skills' / s / 'SKILL.md').read_text(encoding='utf-8-sig'), re.M).group(1)
ok('H7 the descriptions of start, init and spawn name spawn consult and spawn council', all('spawn consult' in desc(s) and 'spawn council' in desc(s) or ('consult' in desc(s) and 'council' in desc(s)) for s in ('start', 'init', 'spawn')), {s: desc(s)[-160:] for s in ('start', 'init', 'spawn')})

# ---------------------------------------------------------------- H4, H8: the official-CLI arm of consult and council
from spawn import cli_arm  # noqa: E402
fake_which = lambda have: (lambda exe, path=None: f'/bin/{cli_arm.GENERIC.get(exe, exe)}/{exe}' if exe in have else None)   # a path that names the CLI, as the real ones do
every = {e for c in cli_arm.TABLE.values() for e in c['exe']}
Q = 'a b "c" %d%\nline'
ok('H4 no CLI of the table has a flag that approves tools by itself', all(not cli_arm.FORBIDDEN & set(c['args']('the question')) for c in cli_arm.TABLE.values()),
   {n: sorted(cli_arm.FORBIDDEN & set(c['args']('q'))) for n, c in cli_arm.TABLE.items()})
ok('H4 the question is one argument of its own, whole', all(Q in c['args'](Q) for c in cli_arm.TABLE.values()))
ok('H8 kiro and cursor are off by default, the others on', {n for n, c in cli_arm.TABLE.items() if c.get('off')} == {'kiro', 'cursor'})
ok('H4 the CLIs with no safe run are named with a reason in both languages', set(cli_arm.EXCLUDED) == {'kilo', 'opencode', 'cline', 'hermes'} and not set(cli_arm.EXCLUDED) & set(cli_arm.TABLE)
   and all(f'spawn.cli.why.{n}' in loc[lg] for n in cli_arm.EXCLUDED for lg in loc))
ok('H8 the commands are the ones their docs show: kiro-cli chat --no-interactive, cursor agent -p --mode ask',
   cli_arm.TABLE['kiro']['args']('q') == ['chat', '--no-interactive', 'q'] and cli_arm.TABLE['cursor']['args']('q')[:1] == ['-p'] and '--mode' in cli_arm.TABLE['cursor']['args']('q'))
names, notes = cli_arm.pick('all', fake_which(every))
ok('H8 `all` never includes kiro or cursor, even installed', names == ['copilot', 'pi', 'codebuddy', 'qoder'] and not notes, (names, notes))
names, notes = cli_arm.pick('kiro,cursor,copilot', fake_which(every))
ok('H8 named, kiro and cursor are asked', names == ['kiro', 'cursor', 'copilot'], names)
names, notes = cli_arm.pick('copilot,pi', fake_which({'pi'}))
ok('H4 a CLI that is not installed is left out and said, nothing is installed', names == ['pi'] and len(notes) == 1 and 'copilot' in notes[0] and 'installs nothing' in notes[0], (names, notes))
names, notes = cli_arm.pick('all', fake_which(set()))
ok('H4 no CLI at all: nothing to ask, said', names == [] and any('no CLI' in n for n in notes), notes)
names, notes = cli_arm.pick('opencode,kilo,pi', fake_which(every))
ok('H4 a CLI without a safe run is left out with its reason when named: opencode, and kilo whose tools are allowed by default', names == ['pi'] and 'approves by itself' in notes[0] and 'kilo.ai/docs' in notes[1], (names, notes))
try:
    cli_arm.pick('copilot,nonsense', fake_which(every))
    ok('H4 an unknown name is an error that lists the known ones', False)
except ValueError as exc:
    ok('H4 an unknown name is an error that lists the known ones', 'nonsense' in str(exc) and 'copilot' in str(exc) and 'kiro' in str(exc), str(exc))

# a recording runner: what the CLI would have been started with and where
seen = []
long_text = 'An answer with enough words to count as one. ' * 12


def runner_of(code=0, out=long_text, err=''):
    def run_(argv, cwd, timeout):
        seen.append(dict(argv=argv, cwd=cwd, empty=not os.listdir(cwd), timeout=timeout))
        return code, out, err
    return run_


have = fake_which(every)
o = BASE / 'cli-out'
row = cli_arm.ask('copilot', 'What is 2+2?', o, runner=runner_of(), which=have)
ok('H4 an answer is saved as cli-NAME.md with its header, the row says so', row['status'] == 'ok' and row['file'] == 'cli-copilot.md' and (o / 'cli-copilot.md').read_text(encoding='utf-8').startswith('# cli:copilot'), row)
ok('H4 it runs in an empty temp folder that is gone afterwards, not in the working folder',
   seen[-1]['empty'] and Path(seen[-1]['cwd']).resolve() != Path.cwd().resolve() and not Path(seen[-1]['cwd']).exists() and Path(seen[-1]['cwd']).name.startswith('cli-arm-copilot'), seen[-1])
ok('H4 what it is started with: the question and the deny flags, no auto-approve flag', 'What is 2+2?' in seen[-1]['argv'] and '--deny-tool=shell' in seen[-1]['argv'] and not cli_arm.FORBIDDEN & set(seen[-1]['argv']), seen[-1]['argv'])
n_run = len(seen)
row = cli_arm.ask('copilot', 'What is 2+2?', o, runner=runner_of(), which=have)
ok('H4 the same command again keeps the answer saved and does not ask the CLI again', row['status'] == 'ok' and row.get('kept') and len(seen) == n_run, row)
row = cli_arm.ask('pi', '-y please', o, runner=runner_of(), which=have)
ok('H4 a question that begins with a dash is never read as an option', row['status'] == 'ok' and '-y please' not in seen[-1]['argv'] and any('-y please' in a and not a.startswith('-') for a in seen[-1]['argv']), seen[-1]['argv'])
n_seen = len(seen)
row = cli_arm.ask('codebuddy', 'x' * (cli_arm.MAX_ARG + 1), o, runner=runner_of(), which=have)
ok('H4 a question too long for an argument is refused, the CLI is not started', row['status'] == 'failed' and row['tries'][0]['kind'] == 'too_long' and len(seen) == n_seen, row)
row = cli_arm.ask('codebuddy', 'q', o, runner=runner_of(1, '', 'Error: not logged in. Run codebuddy login'), which=have)
ok('H4 a CLI that is not logged in says so, with who to log in with', row['status'] == 'failed' and row['tries'][0]['kind'] == 'login' and 'codebuddy' in row['tries'][0]['detail'], row)
row = cli_arm.ask('codebuddy', 'q', o, runner=runner_of(0, 'OK'), which=have)
ok('H4 a short answer is not an answer', row['status'] == 'failed' and row['tries'][0]['kind'] == 'short', row)
row = cli_arm.ask('codebuddy', 'q', o, runner=runner_of(2, '', 'permission request rejected'), which=have)
ok('H4 a rejected permission (a non-zero exit) is a failure with its text, not an answer', row['status'] == 'failed' and row['tries'][0]['kind'] == 'exit' and 'rejected' in row['tries'][0]['detail'], row)


def timed_out(argv, cwd, timeout):
    raise subprocess.TimeoutExpired(argv, timeout)


row = cli_arm.ask('codebuddy', 'q', o, runner=timed_out, which=have, timeout=3)
ok('H4 a CLI that does not answer in time is given up', row['status'] == 'failed' and row['tries'][0]['kind'] == 'timeout', row)
row = cli_arm.ask('copilot', 'q', BASE / 'cli-none', runner=runner_of(), which=fake_which(set()))
ok('H4 asked but not installed: a failed row, no run', row['status'] == 'failed' and row['tries'][0]['kind'] == 'missing', row)

# the first-use warning of kiro and cursor
warned, lines = BASE / 'warned.txt', []
cli_arm.run(['kiro'], 'q', o, say=lines.append, runner=runner_of(), which=have, warned=warned)
ok('H8 the first time kiro is asked, the warning from its FAQ comes first and the row after', len(lines) == 2 and 'kiro.dev/faq' in lines[0] and lines[1].startswith('cli:kiro'), lines)
lines.clear()
cli_arm.run(['kiro', 'cursor'], 'q', o, say=lines.append, runner=runner_of(), which=have, warned=warned)
ok('H8 it is said once: kiro does not warn again, cursor warns its first time', sum('Said once' in x for x in lines) == 1 and lines[1].startswith('Cursor'), lines)
lines.clear()
cli_arm.run(['copilot'], 'q', o, say=lines.append, runner=runner_of(), which=have, warned=warned)
ok('H8 the on-by-default CLIs never warn', len(lines) == 1 and lines[0].startswith('cli:copilot'), lines)
ok('H8 the warnings exist in English and Italian and name the page they come from', all(f'spawn.cli.warn.{n}' in loc[lg] for n in ('kiro', 'cursor') for lg in loc) and 'kiro.dev/faq' in loc['it']['spawn.cli.warn.kiro'])

# a fake executable, really started: where it ran, with what, and the shim of a Node CLI on Windows
fake = BASE / 'fakebin'
fake.mkdir()
(fake / 'fake.py').write_text("import json, os, sys\nopen(os.environ['FAKE_LOG'], 'w').write(json.dumps(dict(argv=sys.argv[1:], cwd=os.getcwd(), files=os.listdir('.'), color=os.environ.get('NO_COLOR'))))\nprint('A real answer, long enough to be kept. ' * 12)\n", encoding='utf-8')
if sys.platform == 'win32':
    (fake / 'copilot.cmd').write_bytes(f'@echo off\r\n"{sys.executable}" "%~dp0fake.py" %*\r\n'.encode())
else:
    (fake / 'copilot').write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}/fake.py" "$@"\n')
    (fake / 'copilot').chmod(0o755)
os.environ['FAKE_LOG'] = str(BASE / 'fake.json')
exe = str(next(fake.glob('copilot*')))
row = cli_arm.ask('copilot', 'Reply with OK in a few words', BASE / 'cli-real', which=lambda e, path=None: exe if e == 'copilot' else None)
got = json.loads((BASE / 'fake.json').read_text(encoding='utf-8')) if (BASE / 'fake.json').is_file() else {}
ok('H4 a real process: answered, started in an empty temp folder, with the question and the deny flags, colors off',
   row['status'] == 'ok' and got.get('files') == [] and Path(got['cwd']).name.startswith('cli-arm-copilot') and got['argv'][:2] == ['-p', 'Reply with OK in a few words']
   and '--available-tools=' in got['argv'] and got.get('color') == '1', (row, got))
if sys.platform == 'win32':
    row = cli_arm.ask('copilot', 'say "hi" & more', BASE / 'cli-unsafe', which=lambda e, path=None: exe if e == 'copilot' else None)
    ok('H4 a .cmd file that is not a Node shim and a question cmd.exe would read: left out, not run', row['status'] == 'failed' and row['tries'][0]['kind'] == 'unsafe_arg', row)
    node = shutil.which('node')
    shim = fake / 'node-cli.cmd'
    shim.write_bytes(b'@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n\r\nendLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\@x\\cli\\loader.js" %*\r\n')
    argv = cli_arm.argv_of(shim, ['-p', 'a "b" & %c%\nd'])
    ok('H4 the npm shim of a Node CLI is skipped: node runs the script, the question reaches it as one argument',
       node is None or (argv[0] == node and argv[1].endswith('node_modules\\@x\\cli\\loader.js') and argv[2:] == ['-p', 'a "b" & %c%\nd']), argv)
    real = shutil.which('copilot')
    if real and node:
        got = subprocess.run(cli_arm.argv_of(real, ['--version']), capture_output=True, text=True, timeout=60)
        ok('H4 the real Copilot shim on this computer runs through node, no request made (--version)', got.returncode == 0 and re.search(r'\d+\.\d+', got.stdout), got.stdout[:100] or got.stderr[:200])
# which program is run: never one in the working folder, a generic name only when it is the CLI
here = Path.cwd()
good, bad = BASE / 'pathdir', BASE / 'projectdir'
good.mkdir()
bad.mkdir()
for d in (good, bad):
    f = d / ('copilot.cmd' if sys.platform == 'win32' else 'copilot')
    f.write_text('@echo off\r\n' if sys.platform == 'win32' else '#!/bin/sh\n')
    f.chmod(0o755)
old_path = os.environ['PATH']
try:
    os.chdir(bad)
    os.environ['PATH'] = os.pathsep.join([str(bad), old_path])        # the working folder on PATH too: still not used
    found = cli_arm.exe_of('copilot', shutil.which)
    ok('H4 a copilot file in the working folder is never the one run, even on PATH', found is None or Path(found).resolve().parent != bad.resolve(), found)
    os.environ['PATH'] = os.pathsep.join([str(bad), str(good), old_path])
    found = cli_arm.exe_of('copilot', shutil.which)
    ok('H4 the one in a PATH folder that is not the working folder is found', found is not None and Path(found).resolve().parent == good.resolve(), found)
    ok('H4 a lookup that answers with a file of the working folder is thrown away', cli_arm.exe_of('copilot', lambda e, path=None: str(bad / 'copilot.cmd')) is None)
finally:
    os.chdir(here)
    os.environ['PATH'] = old_path
plain = BASE / 'generic'
plain.mkdir()
(plain / 'pi.cmd').write_text('@echo off\r\necho some other program\r\n')
(plain / 'agent.cmd').write_text('@echo off\r\necho some other agent\r\n')
(plain / 'pi2.cmd').write_text('@echo off\r\nnode node_modules\\@earendil-works\\pi-coding-agent\\dist\\cli.js %*\r\n')
ok('H4 a program that only has the name `pi` or `agent` is not taken for the CLI', not cli_arm.looks_like('pi', plain / 'pi.cmd') and not cli_arm.looks_like('agent', plain / 'agent.cmd') and not cli_arm.looks_like('qoder', plain / 'agent.cmd'))
ok('H4 the shim or the path that names the CLI is taken, a specific name needs no proof', cli_arm.looks_like('pi', plain / 'pi2.cmd') and cli_arm.looks_like('agent', '/home/u/.local/share/cursor-agent/agent') and cli_arm.looks_like('qoder', '/opt/qodercli/qoder') and cli_arm.looks_like('copilot', plain / 'pi.cmd'))
ok('H4 qoder runs with every built-in tool and every MCP server off, and never asks', cli_arm.TABLE['qoder']['args']('q') == ['-p', 'q', '--tools', '', '--strict-mcp-config', '--permission-mode', 'dont_ask'], cli_arm.TABLE['qoder']['args']('q'))
ok('H4 pi runs with --no-tools and codebuddy with an empty --tools', cli_arm.TABLE['pi']['args']('q') == ['--print', 'q', '--no-tools'] and cli_arm.TABLE['codebuddy']['args']('q') == ['-p', 'q', '--tools', ''])
src = inspect.getsource(chat.cmd_spawn)
ok('H4 the consult and council branch of chat.py takes --cli, validates it and runs the arm beside the free models',
   "'--cli'" in CHAT.read_text(encoding='utf-8') and 'cli_arm.pick(a.cli)' in src and 'cli_arm.run(' in src)

print(f'{"FAILED " + str(fails) if fails else "ALL PASSED"}', flush=True)
sys.exit(1 if fails else 0)
