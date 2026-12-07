"""Bench 2 (experimental, context): one spawn-style agent on a document-research task with known answers, under a hard context
budget, with four ways of managing its context. Like the paper's OfficeQA setup, small: 24 invented city reports (~1k tokens
each), 6 questions whose answers need numbers spread over many reports; a hard budget (12K or 20K, both under what the task needs) on every request.

Strategies (the ones of PROPOSTE.md and FACTCHECK.md):
  today    at 80% of the budget the model writes a 300-word handover, the history restarts from it (runner.py today)
  tail     the same handover, plus the last turns kept word for word up to 35% of the budget (A4 reduced)
  address  at 70% the harness swaps old document reads for a one-line pointer (reopen with read_doc), no model call (I1);
           still over 80%: tail
  model    the model gets context_collapse(from, to, summary) on tagged events, a usage line in every tool answer, "only from
           85%", a warning at 92%; at 95% tail (A1-A3 reduced)
Every request is a real one to a free host through the plugin's provider layer (limiter, retries); keys never leave it.
Measures per episode: score (correct of 6), requests, declared input tokens (sum), managements, collapses, re-reads.
Run: python ctx_bench_spawn.py OUT.jsonl provider:model [provider:model ...] [--budgets 12000,20000] [--seeds 1]
     [--strategies today,tail,address,model] [--dry]   (--dry: a fake model, no request, checks the plumbing)"""
import json
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

CITIES = ['Arvena', 'Belmonte', 'Corvaro', 'Dolcedo', 'Esine', 'Fiumara']   # the last one is a distractor
YEARS = [2021, 2022, 2023, 2024]
FIELDS = {'acqua': 'spesa per l\'acqua', 'scuole': 'spesa per le scuole', 'strade': 'spesa per le strade',
          'verde': 'spesa per il verde pubblico', 'trasporti': 'spesa per i trasporti', 'personale': 'spesa per il personale'}
FILLER = ('Il consiglio comunale ha discusso a lungo le priorità dell\'anno, con interventi delle commissioni e dei '
          'cittadini. ', 'La relazione dei revisori conferma la regolarità delle procedure e segnala alcuni ritardi nei '
          'pagamenti ai fornitori. ', 'Sono proseguiti i lavori di manutenzione ordinaria e la digitalizzazione degli '
          'archivi, con un progetto pilota negli uffici anagrafe. ', 'Le associazioni locali hanno ricevuto contributi per '
          'attività culturali e sportive, distribuiti secondo il regolamento vigente. ')
TASK = ('Hai una raccolta di rapporti finanziari comunali (strumenti list_docs e read_doc). Rispondi alle domande con i '
        'numeri esatti dei rapporti (migliaia di euro). Quando hai tutte le risposte chiama answer con un JSON '
        '{{"q1": ..., "q6": ...}}.\n{questions}')
SYSTEM = 'Sei un agente di ricerca. Lavori con strumenti; ogni rapporto si può rileggere quando serve.'
MODEL_RULES = ('\nGestione del contesto: ogni messaggio della harness ha un tag [eN]. Con context_collapse(from, to, summary) '
               'sostituisci gli eventi da "from" a "to" con un tuo riassunto (tieni i numeri che ti servono); un rapporto '
               'compresso si rilegge con read_doc. Ogni risposta di strumento dice quanto contesto usi. Comprimi solo quando '
               "l'uso supera l'85%; puoi chiamare context_collapse insieme ad altri strumenti.")
HANDOVER = ('Il tuo contesto è quasi pieno e sarà rinnovato. Scrivi le tue consegne per te stesso, al massimo 300 parole: '
            'il compito, i numeri trovati finora con il rapporto da cui vengono, cosa manca.')


def corpus(seed):
    rnd = random.Random(seed)
    data = {(c, y): {f: rnd.randint(800, 9800) for f in FIELDS} for c in CITIES for y in YEARS}
    docs = {}
    for (c, y), v in data.items():
        parts = [f'RAPPORTO FINANZIARIO DEL COMUNE DI {c.upper()}, ESERCIZIO {y}\n']
        for f, label in FIELDS.items():
            parts.append(''.join(rnd.sample(FILLER, 2)))
            parts.append(f'Nel {y} la {label} è stata di {v[f]} migliaia di euro. ')
        parts.append(''.join(rnd.sample(FILLER, 3)))
        docs[f'{c.lower()}-{y}'] = ''.join(parts)
    main = CITIES[:5]
    qs, ans = [], {}
    a, b, c3, d, e = rnd.sample(main, 5)
    f1, f2, f3, f4, f5, f6 = rnd.sample(list(FIELDS), 6)
    qs.append(f'q1: somma della {FIELDS[f1]} di {a} nei quattro anni 2021-2024.'); ans['q1'] = sum(data[(a, y)][f1] for y in YEARS)
    qs.append(f'q2: in che anno {b} ha avuto la {FIELDS[f2]} più alta?'); ans['q2'] = max(YEARS, key=lambda y: data[(b, y)][f2])
    y3 = rnd.choice(YEARS)
    qs.append(f'q3: quale comune fra {", ".join(main)} ha avuto la {FIELDS[f3]} più alta nel {y3}?'); ans['q3'] = max(main, key=lambda c: data[(c, y3)][f3])
    qs.append(f'q4: differenza fra la {FIELDS[f4]} di {c3} nel 2024 e nel 2021 (2024 meno 2021).'); ans['q4'] = data[(c3, 2024)][f4] - data[(c3, 2021)][f4]
    qs.append(f'q5: {FIELDS[f5]} di {d} nel 2022.'); ans['q5'] = data[(d, 2022)][f5]
    qs.append(f'q6: somma della {FIELDS[f6]} di tutti e cinque i comuni ({", ".join(main)}) nel 2023.'); ans['q6'] = sum(data[(c, 2023)][f6] for c in main)
    return docs, '\n'.join(qs), ans


def tokens(msgs):
    return sum(len(json.dumps(m, ensure_ascii=False)) for m in msgs) // 3      # shortcut: ~3 characters a token for Italian JSON, fine for a relative bench


def tool_defs(strategy):
    fn = lambda name, desc, props, req: {'type': 'function', 'function': {'name': name, 'description': desc, 'parameters': {
        'type': 'object', 'properties': props, 'required': req}}}
    out = [fn('list_docs', 'Elenco dei rapporti.', {}, []),
           fn('read_doc', 'Testo di un rapporto.', {'name': {'type': 'string'}}, ['name']),
           fn('answer', 'Risposta finale, JSON con q1..q6.', {'json': {'type': 'string'}}, ['json'])]
    if strategy == 'model':
        out.append(fn('context_collapse', 'Sostituisce gli eventi da from a to (tag eN) con il tuo riassunto.',
                      {'from': {'type': 'string'}, 'to': {'type': 'string'}, 'summary': {'type': 'string'}}, ['from', 'to', 'summary']))
    return out


def score(text, ans):
    try:
        got = json.loads(re.search(r'\{.*\}', text, re.S).group(0))
    except (AttributeError, ValueError):
        return 0
    ok = 0
    for k, v in ans.items():
        g = str(got.get(k, '')).replace('.', '').replace(',', '').strip().lower()
        ok += g == str(v).lower() or (isinstance(v, int) and re.sub(r'[^\d-]', '', g) == str(v))
    return ok


class Episode:
    def __init__(self, complete, strategy, budget, seed):
        self.complete, self.strategy, self.budget = complete, strategy, budget
        self.docs, questions, self.ans = corpus(seed)
        self.read_once, self.n = set(), 0
        sys_ = SYSTEM + (MODEL_RULES if strategy == 'model' else '')
        self.task = self.tag(TASK.format(questions=questions))
        self.h = [{'role': 'system', 'content': sys_}, {'role': 'user', 'content': self.task}]
        self.st = {'requests': 0, 'input': 0, 'managements': 0, 'collapses': 0, 'reads': 0, 'rereads': 0, 'overflow': 0}

    def tag(self, text):
        if self.strategy != 'model':
            return text
        self.n += 1
        return f'[e{self.n}] {text}'

    def ask(self, msgs, tools=True, max_tokens=1500):
        while tokens(msgs) + max_tokens > self.budget:            # the paper's fallback: drop the oldest turns, count it
            self.st['overflow'] += 1
            cut = next((i for i in range(3, len(msgs)) if msgs[i]['role'] == 'assistant'), None)
            if cut is None:
                break
            msgs = msgs[:2] + msgs[cut:]
            self.h = msgs if tools else self.h
        self.st['requests'] += 1
        r = self.complete(msgs, tool_defs(self.strategy) if tools else None, max_tokens)
        self.st['input'] += int((r.get('usage') or {}).get('prompt_tokens') or tokens(msgs))
        return r

    def turns_tail(self, limit):
        out, used = [], 0
        for m in reversed(self.h[2:]):
            used += tokens([m])
            if out and used > limit:
                break
            out.append(m)
        out.reverse()
        while out and out[0]['role'] == 'tool':
            out.pop(0)
        return out

    def handover(self, keep_tail):
        self.st['managements'] += 1
        msgs = self.h[:2] + self.turns_tail(self.budget // 2) + [{'role': 'user', 'content': HANDOVER}]
        if msgs[-2]['role'] == 'user':                    # two user messages in a row: some hosts refuse them
            msgs[-2:] = [{'role': 'user', 'content': msgs[-2]['content'] + '\n\n' + HANDOVER}]
        notes = self.ask(msgs, tools=False, max_tokens=900)['text']
        tail = self.turns_tail(int(self.budget * 0.35)) if keep_tail else []
        task = self.task + f'\n\nLe tue consegne dal contesto precedente:\n{notes}'
        self.h = [self.h[0], {'role': 'user', 'content': task}] + tail

    def address(self):
        """old document reads become a pointer; the last two turns stay whole"""
        last = [i for i, m in enumerate(self.h) if m['role'] == 'assistant'][-2:]
        keep_from = last[0] if last else len(self.h)
        for i, m in enumerate(self.h[:keep_from]):
            if m['role'] == 'tool' and m.get('name') == 'read_doc' and not m['content'].startswith('[ptr]'):
                m['content'] = f"[ptr] rapporto {m['doc']} già letto: se ti serve di nuovo, read_doc {m['doc']}"
        self.st['managements'] += 1

    def collapse(self, a, b, summary):
        idx = lambda t: next((i for i, m in enumerate(self.h) if isinstance(m.get('content'), str) and m['content'].startswith(f'[{t}]')), None)
        i, j = idx(a), idx(b)
        if i is None or j is None or j < i or i < 2:
            return 'collapse rifiutato: tag sconosciuti o fuori ordine'
        start = next((k for k in range(i, -1, -1) if self.h[k]['role'] == 'assistant'), None)     # whole turns only
        end = next((k for k in range(j + 1, len(self.h)) if self.h[k]['role'] == 'assistant'), len(self.h))
        if start is None or start < 2 or end >= len(self.h) - 1:
            return 'collapse rifiutato: l\'intervallo deve finire prima del turno in corso'
        self.h[start - 1]['content'] += f'\n[{a}..{b} compresso] {summary}'
        del self.h[start:end]
        self.st['collapses'] += 1
        return f'compressi {a}..{b}'

    def usage(self):
        return tokens(self.h) / (self.budget - 1500)        # the useful budget: what is left once the answer's room is kept (FACTCHECK 2.2)

    def run(self, max_steps=45):
        for _ in range(max_steps):
            u = self.usage()
            if self.strategy in ('today', 'tail') and u > 0.8:
                self.handover(self.strategy == 'tail')
            elif self.strategy == 'address' and u > 0.7:
                self.address()
                if self.usage() > 0.8:
                    self.handover(True)
            elif self.strategy == 'model' and u > 0.97:
                self.handover(True)
            r = self.ask(self.h)
            self.h.append(r['message'])
            if not r['tool_calls']:
                self.h.append({'role': 'user', 'content': self.tag('Continua: usa gli strumenti, poi answer.')})
                continue
            for c in r['tool_calls']:
                name = c['function']['name']
                try:
                    args = json.loads(c['function'].get('arguments') or '{}')
                except ValueError:
                    args = {}
                if name == 'answer':
                    self.st['score'] = score(str(args.get('json', '')), self.ans)
                    return self.st
                if name == 'list_docs':
                    out, extra = ', '.join(sorted(self.docs)), {}
                elif name == 'read_doc':
                    d = str(args.get('name', '')).strip().lower()
                    out, extra = self.docs.get(d, f'nessun rapporto {d}'), {'name': 'read_doc', 'doc': d}
                    self.st['reads'] += 1
                    self.st['rereads'] += d in self.read_once
                    self.read_once.add(d)
                elif name == 'context_collapse':
                    out, extra = self.collapse(str(args.get('from', '')).strip('[]'), str(args.get('to', '')).strip('[]'), str(args.get('summary', ''))), {}
                else:
                    out, extra = f'strumento sconosciuto {name}', {}
                if self.strategy == 'model':                  # the usage once this answer is in: a report is ~9% of a 12K budget
                    u = (tokens(self.h) + len(out) // 3) / (self.budget - 1500)
                    out += f'\n[contesto: {u:.0%} di {self.budget // 1000}k]' + (" AVVISO: oltre l'85%, comprimi ora." if u >= 0.85 else '')
                self.h.append({'role': 'tool', 'tool_call_id': c['id'], 'content': self.tag(out), **extra})
        self.st['score'] = 0
        return self.st


def real(provider, model):
    from spawn.providers import complete
    clean = lambda msgs: [{k: v for k, v in m.items() if k not in ('name', 'doc')} for m in msgs]   # our bookkeeping keys never reach the host
    return lambda msgs, tools, mt: complete(provider, model, clean(msgs), tools=tools, max_tokens=mt)


def fake():
    """reads everything in order, collapses once when told, answers wrong: checks the plumbing, not a model"""
    state = {'i': 0}

    def go(msgs, tools, mt):
        state['i'] += 1
        last = msgs[-1].get('content') or ''
        if tools is None:
            return {'text': 'consegne finte', 'tool_calls': [], 'message': {'role': 'assistant', 'content': 'consegne'}, 'usage': {}}
        names = [t['function']['name'] for t in tools]
        k = state['i']
        if 'context_collapse' in names and 'AVVISO' in last:
            tags = re.findall(r'^\[(e\d+)\]', '\n'.join(m.get('content') or '' for m in msgs if m['role'] == 'tool'), re.M)
            if len(tags) > 4:
                c = {'id': f'c{k}', 'type': 'function', 'function': {'name': 'context_collapse', 'arguments': json.dumps({'from': tags[0], 'to': tags[-3], 'summary': 'letti alcuni rapporti'})}}
                return {'text': '', 'tool_calls': [c], 'message': {'role': 'assistant', 'content': None, 'tool_calls': [c]}, 'usage': {}}
        docs = [f'{c.lower()}-{y}' for c in CITIES for y in YEARS]
        if k > len(docs):
            c = {'id': f'c{k}', 'type': 'function', 'function': {'name': 'answer', 'arguments': json.dumps({'json': '{"q1": 1}'})}}
        else:
            c = {'id': f'c{k}', 'type': 'function', 'function': {'name': 'read_doc', 'arguments': json.dumps({'name': docs[k - 1]})}}
        return {'text': '', 'tool_calls': [c], 'message': {'role': 'assistant', 'content': None, 'tool_calls': [c]}, 'usage': {}}
    return go


def main(argv):
    opts = {'--budgets': '12000,20000', '--seeds': '1', '--strategies': 'today,tail,address,model'}
    pos, dry, i = [], '--dry' in argv, 0
    argv = [a for a in argv if a != '--dry']
    while i < len(argv):
        if argv[i] in opts:
            opts[argv[i]] = argv[i + 1]
            i += 2
        else:
            pos.append(argv[i])
            i += 1
    out, models = Path(pos[0]), pos[1:] or ['fake:fake']
    done = {(r['model'], r['strategy'], r['budget'], r['seed']) for r in map(json.loads, out.read_text(encoding='utf-8').splitlines())} if out.exists() else set()
    for seed in range(int(opts['--seeds'])):
        for budget in map(int, opts['--budgets'].split(',')):
            for strategy in opts['--strategies'].split(','):
                for pm in models:
                    if (pm, strategy, budget, seed) in done:
                        continue
                    t0 = time.time()
                    ep = Episode(fake() if dry else real(*pm.split(':', 1)), strategy, budget, 100 + seed)
                    try:
                        st = ep.run()
                    except Exception as e:                  # one failed episode is a result too (a refused history, a dead host)
                        st = {**ep.st, 'score': None, 'error': f'{type(e).__name__}: {str(e)[:200]}'}
                    row = {'model': pm, 'strategy': strategy, 'budget': budget, 'seed': seed, 'seconds': round(time.time() - t0), **st}
                    with out.open('a', encoding='utf-8') as f:
                        f.write(json.dumps(row, ensure_ascii=False) + '\n')
                    print(json.dumps(row, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main(sys.argv[1:])
