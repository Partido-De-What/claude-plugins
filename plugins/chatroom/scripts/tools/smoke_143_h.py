"""1.4.3 H: spawn consult and council. A stream keeps its partial every 30 s, an HTML error page is the host's trouble, --ids for
several hosts with plain names, a usage the host did not give is said so, a block says how to clear it, the council asks the
user's priority first and writes the vote, the catalog keeps sizes apart and merges a name without sizes into its model.
Synthetic only, no network. Run: python -X utf8 smoke_143_h.py"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
BASE = Path(tempfile.mkdtemp(prefix='smoke143h_'))
atexit.register(__import__('_cleanup').rmtree, BASE)
os.environ['CLAUDE_CONFIG_DIR'] = str(BASE / 'claude')
os.environ['CHATROOM_RELAUNCHED'] = '1'
os.environ.pop('CHATROOM_DIR', None)
(BASE / 'claude' / 'chatroom').mkdir(parents=True)
CHAT = str(SCRIPTS / 'chat.py')
sys.path.insert(0, str(SCRIPTS))
fails = 0


def ok(name, cond, info=''):
    global fails
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else f'  [{str(info)[:700]}]'), flush=True)
    fails += not cond


from spawn import consult as sc  # noqa: E402
from spawn import errors  # noqa: E402
from spawn.catalog import catalog  # noqa: E402
from spawn.catalog.identity import canonical_id  # noqa: E402

QUIET = lambda *_: None  # noqa: E731
LONG = 'an answer long enough to count as one. ' * 20


def mk(name, hosts, aa=50):
    return {'canonical': name, 'aa': aa, 'routes': [{'adapter': h, 'model_id': f'{h}/{name}', 'free': True} for h in hosts]}


def got(text=LONG, usage=None, suspect=False):
    return {'message': {'role': 'assistant', 'content': text}, 'text': text, 'tool_calls': [], 'finish': 'stop',
            'usage': usage or {'prompt_tokens': 10, 'completion_tokens': 5}, 'reasoning': '', 'usage_suspect': suspect}


# H2: a stream that is cut keeps what it said as .partial.md
sc.PARTIAL_EVERY = 0


def streams_then_dies(host, mid, msgs, on_delta=None, **kw):
    for piece in ('first part of the answer, ', 'second part, ', 'third part'):
        on_delta('text', piece)
    raise errors.ProviderError('network', None, None, 'connection reset')


out = BASE / 'h2'
sc.consult('q', out, [('', mk('M1', ['groq']))], lambda h: True, streams_then_dies, say=QUIET, mem=BASE / 'mem.json')
part = out / 'M1.partial.md'
ok('H2 a stream cut half way left its partial', part.is_file() and 'third part' in part.read_text(encoding='utf-8'), list(out.glob('*')))


def answers(host, mid, msgs, on_delta=None, **kw):
    on_delta('text', 'some words, ')
    return got()


out = BASE / 'h2b'
sc.consult('q', out, [('', mk('M2', ['groq']))], lambda h: True, answers, say=QUIET, mem=BASE / 'mem2.json')
ok('H2 a whole answer: the .md stays, the partial goes', (out / 'M2.md').is_file() and not (out / 'M2.partial.md').exists(), list(out.glob('*')))

# H7: a usage the host did not give is said so
out = BASE / 'h7'
sc.consult('q', out, [('', mk('M3', ['cloudflare']))], lambda h: True, lambda *a, **k: got(usage={'prompt_tokens': 0, 'completion_tokens': 1}, suspect=True),
           say=QUIET, mem=BASE / 'mem3.json')
head = (out / 'M3.md').read_text(encoding='utf-8').splitlines()[2]
ok('H7 "usage in 0 out 1" for a long answer: said as not given, with an estimate', 'not given by the host' in head and 'in 0 out 1' not in head, head)

# H6: an HTML error page
e = errors.classify(521, '<!DOCTYPE html><html><head><title>Web server is down | xkiro.com</title></head><body>...</body></html>')
ok('H6 an HTML error page is the host\'s trouble, in one line', e.kind in ('overloaded', 'upstream') and '<html' not in e.detail and 'Web server is down' in e.detail and e.retry_after >= 600, (e.kind, e.detail))

# H9, H11: --ids for several hosts, names as the council's
p = sc.pick(ids='groq:m1,m2,cloudflare:@cf/qwen/qwen3.8-27b,open_router:qwen/qwen3:free')
ok('H9 several hosts in one --ids', [(m['routes'][0]['adapter'], m['routes'][0]['model_id']) for _, m in p]
   == [('groq', 'm1'), ('groq', 'm2'), ('cloudflare', '@cf/qwen/qwen3.8-27b'), ('open_router', 'qwen/qwen3:free')], p)
ok('H11 no host prefix in the file names', all(prefix == '' for prefix, _ in p))

# H15: the council asks the user's tiers first; the vote is in the index
prio = sc.parse_priority('1: muse-ember-1-1=9, minimax-m3-1-flash=8.5, step-5-preview=8; 2: nemotron-3-ultra=7, gemini-3-7-flash=7, qwen3-8-27b=6.5')
ok('H15 the priority text is read: two tiers and the votes', len(prio['tiers']) == 2 and prio['votes']['minimax-m3-1-flash'] == 8.5)
models = [mk('top-model', ['groq'], 80), mk('step-5-preview', ['nvidia_nim'], 44), mk('qwen3-8-27b', ['groq'], 34),
          mk('nemotron-3-ultra-550b-a55b', ['kilo'], 23), mk('muse-ember-1-1', ['kilo'], None)]
order = [m['canonical'] for _, m in sc.pick(10, catalog_models=models, has_key=lambda h: True, priority=prio)]
ok('H15 tier 1 first (Muse Ember without a score), then tier 2, then the rest', order[:4] == ['muse-ember-1-1', 'step-5-preview', 'nemotron-3-ultra-550b-a55b', 'qwen3-8-27b']
   and order[-1] == 'top-model', order)
env = dict(os.environ)
r = subprocess.run([sys.executable, CHAT, 'spawn', 'priority', 'set', '1: muse-ember-1-1=9, step-5-preview=8; 2: qwen3-8-27b=6.5'], capture_output=True, env=env, timeout=120)
o = (r.stdout + r.stderr).decode('utf-8', 'replace')
ok('H15 spawn priority set, without a room', r.returncode == 0 and 'muse-ember-1-1 (9)' in o and sc.load_priority()['tiers'][1] == ['qwen3-8-27b'], o)
out = BASE / 'h15'
sc.council('situation', out, [('', m) for m in sc.prioritize(models, sc.load_priority())], lambda h: True, lambda *a, **k: got(), n=2, say=QUIET, mem=BASE / 'mem4.json')
idx = (out / 'COUNCIL.md').read_text(encoding='utf-8')
ok('H15 the council index writes the user\'s vote', 'muse-ember-1-1' in idx and 'your vote 9' in idx, idx)
r = subprocess.run([sys.executable, CHAT, 'spawn', 'priority', 'clear'], capture_output=True, env=env, timeout=120)
ok('H15 spawn priority clear', r.returncode == 0 and sc.load_priority() == {})

# fact-check H, A1: in a council the priority wins over the balance between hosts
asked = []


def record(host, mid, msgs, **kw):
    asked.append(mid.split('/', 1)[1])
    return got()


hosts_models = [mk(f'strong{i}', [h], 90 - i) for i, h in enumerate(['groq', 'cerebras', 'gemini', 'mistral', 'cohere', 'groq', 'cerebras'])]
pri = [mk('p1', ['groq'], 30), mk('p2', ['groq'], 20), mk('p3', ['groq'], 10)]
prio2 = {'tiers': [['p1', 'p2', 'p3']], 'votes': {}}
cands = [('', m) for m in sc.prioritize(hosts_models + pri, prio2)]
sc.council('situation', BASE / 'a1', cands, lambda h: True, record, n=3, say=QUIET, mem=BASE / 'mem5.json')
ok('A1 the three priority models of one host are the three asked, not one per host', sorted(asked[:3]) == ['p1', 'p2', 'p3'], asked)

# M5: names as the catalog writes them, decimal commas
pp = sc.parse_priority('1: Muse Ember 1.1=9, minimax-m3-1-flash=8,5; 2: qwen3.8-27b=6,5')
ok('M5 "Muse Ember 1.1" and "qwen3.8-27b" become catalog names, "8,5" a vote', pp['tiers'] == [['muse-ember-1-1', 'minimax-m3-1-flash'], ['qwen3-8-27b']]
   and pp['votes']['minimax-m3-1-flash'] == 8.5, pp)

# M4: a stream that falls at once keeps its partial even before the 30 s mark
sc.PARTIAL_EVERY = 30
out = BASE / 'm4'
sc.consult('q', out, [('', mk('M9', ['groq']))], lambda h: True, streams_then_dies, say=QUIET, mem=BASE / 'mem6.json')
ok('M4 the partial is kept when the stream falls before 30 s', (out / 'M9.partial.md').is_file(), list(out.glob('*')))

# M2: a 4xx HTML page keeps its meaning; a 5xx one is the host's
e4 = errors.classify(401, '<html><head><title>401 Authorization Required</title></head></html>')
ok('M2 an HTML 401 stays auth, shortened', e4.kind == 'auth' and '<html' not in e4.detail, (e4.kind, e4.detail))

# H16: sizes stay apart; a name without sizes joins its only sized model
ok('H16 Ollama gpt-oss:20b and :120b are two models', canonical_id('gpt-oss:20b') == 'gpt-oss-20b' and canonical_id('gpt-oss:120b') == 'gpt-oss-120b')
ok('H16 :free is still no size', canonical_id('qwen/qwen3:free') == 'qwen3')
ms = {'nemotron-3-ultra-550b-a55b': mk('nemotron-3-ultra-550b-a55b', ['kilo', 'nvidia_nim']), 'nemotron-3-ultra': mk('nemotron-3-ultra', ['ollama_cloud']),
      'gpt-oss-20b': mk('gpt-oss-20b', ['groq']), 'gpt-oss-120b': mk('gpt-oss-120b', ['groq']), 'gpt-oss': mk('gpt-oss', ['x'])}
catalog.merge_sizeless(ms)
ok('H16 the sizeless Nemotron 3 Ultra joins the sized one with its route', {r['adapter'] for r in ms['nemotron-3-ultra-550b-a55b']['routes']} == {'kilo', 'nvidia_nim', 'ollama_cloud'}
   and not ms['nemotron-3-ultra']['routes'])
ok('H16 a sizeless name with two sized models stays as it is', ms['gpt-oss']['routes'])
ms = {'nemotron-3-5-super-vl': {**mk('nemotron-3-5-super-vl', ['open_router']), 'aa': 26.5, 'scores': [1, 2]}, 'nemotron-3-5-super-vl-120b-a12b': mk('nemotron-3-5-super-vl-120b-a12b', ['nvidia_nim'])}
ms['nemotron-3-5-super-vl-120b-a12b']['aa'] = None
catalog.merge_sizeless(ms)
ok('M1 the merge keeps the model that has the scores, with every route', ms['nemotron-3-5-super-vl']['aa'] == 26.5 and {r['adapter'] for r in ms['nemotron-3-5-super-vl']['routes']} == {'open_router', 'nvidia_nim'}
   and not ms['nemotron-3-5-super-vl-120b-a12b']['routes'])

print(f'\n{fails} FAIL' if fails else '\nall ok')
sys.exit(1 if fails else 0)
