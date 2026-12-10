"""The campaign of a research room: many experiments, each with its own question, command, metric and threshold, run on the
machines the user has (a GTX 1080 here, a Blackwell over SSH, the CPU), for hours or days, tracked in git and never cut.

The research kernel improves one file against one evaluator. A campaign is the other shape of research: a table of ideas and
tests (dozens to hundreds), heterogeneous, with dependencies, decided one by one against a threshold written before the run.
Everything of it is written by this module, never by an agent's hand: the experiments come from the user's table, the state
and the briefs are rewritten at each event, so a compaction or a restart loses nothing.

  chat.py research campaign import TABLE.md [--update]     the experiments of a Markdown table (# | Idea | Area | ... columns)
  chat.py research campaign status | table [--csv] | show ID | brief ID | hours
  chat.py research campaign prereg ID key=value ...       metric, direction (min|max), threshold, hypothesis, command, cwd
                                                            (repo|worktree|DIR), resource, items, deps, data, artifacts, baseline
  chat.py research campaign run ID [--seed N]             queued: it starts when its resource is free; never dropped
  chat.py research campaign tick                          the scheduler (the relay runs it every minute)
  chat.py research campaign decide ID [N]                 the outcome against the pre-registered threshold, with its error
  chat.py research campaign assign ID NAME | note ID TEXT | supersede ID NEW --reason R | stop ID | drain on|off
  chat.py research campaign resource NAME kind=local|ssh slots=1 host=user@ip workdir=/x ssh=ssh
  chat.py research campaign policy key=value             stall_min, artifacts_dir, artifacts_max_mb, worktree_pool

Layout: ROOM/research/campaign/campaign.json (the experiments, their runs, the resources, the policy), log.jsonl (every change),
STATO.md, TABLE.md, TABLE.csv, imports/<sha>.md (each table imported), exp/<ID>/{PREREG.md, BRIEF.md, OUTCOME.md, NOTES.md,
runs/<N>/{log.txt, result.json, env.json}}. Standard library only."""
import csv
import hashlib
import io
import json
import math
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from i18n import say  # noqa: E402

STATES = ('planned', 'ready', 'queued', 'running', 'ran', 'passed', 'failed', 'inconclusive', 'error', 'superseded')
POLICY = {'stall_min': 60.0, 'artifacts_dir': '', 'artifacts_max_mb': 0, 'worktree_pool': 6, 'log_tail_kb': 64}
RESOURCES = {'gtx1080': {'kind': 'local', 'slots': 1}, 'cpu': {'kind': 'local', 'slots': 2}}
PREREG_KEYS = ('metric', 'direction', 'threshold', 'hypothesis', 'command', 'cwd', 'resource', 'items', 'deps', 'data', 'artifacts',
               'baseline', 'test', 'needs')
IDENT = 'chatroom-campaign'


def _t(key, **kw):
    return say(f'campaign.{key}', **kw)


def _dir(room):
    return (Path(room.dir) / 'research' / 'campaign').resolve()


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _load(room):
    p = _dir(room) / 'campaign.json'
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _need(room):
    c = _load(room)
    if c is None:
        raise ValueError(_t('none'))
    return c


def _write(room, c):
    d = _dir(room)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / 'campaign.json.tmp'
    tmp.write_text(json.dumps(c, ensure_ascii=False, indent=1, sort_keys=True), encoding='utf-8')
    os.replace(tmp, d / 'campaign.json')


def _log(room, by, action, detail):
    d = _dir(room)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / 'log.jsonl', 'a', encoding='utf-8') as f:
        f.write(json.dumps({'ts': _now(), 'by': by, 'action': action, 'detail': detail}, ensure_ascii=False) + '\n')


def _edit(room, fn):
    """change campaign.json under the room's lock: fn(c) changes it in place and returns a value (never a long job inside)"""
    def run():
        c = _need(room)
        out = fn(c)
        _write(room, c)
        return out
    return room.locked(run)


def _lead(room):
    return (room.config().get('self_names') or ['LEAD'])[0]


def _is_lead(room, name):
    return name in room.user_names()


def _exp(c, eid):
    e = c['experiments'].get(str(eid))
    if not e:
        raise ValueError(_t('no_exp', id=eid))
    return e


def _post(room, text, owner=None, by=None):
    line = f'🧪 {text}' + (f' @{owner}' if owner and owner != by else '')
    room.append(by or _lead(room), line, 'board')
    return line


# ------------------------------------------------------------------ import of a Markdown table
COLUMNS = (('id', ('#', 'id', 'n')), ('title', ('idea', 'test', 'esperimento', 'experiment')), ('area', ('area',)),
           ('training', ('training', 'addestramento')), ('hardware', ('hardware', 'risorsa', 'resource')),
           ('decides', ('cosa decide', 'decide', 'decides')), ('proposed_by', ('proposta', 'proposed')),
           ('source', ('fonte', 'source')), ('ref', ('rif', 'ref')))


def _plain(s):
    return ''.join(ch for ch in unicodedata.normalize('NFKD', s) if not unicodedata.combining(ch)).lower().strip()


def _cells(line):
    line = line.strip()
    if not (line.startswith('|') and line.endswith('|')):
        return None
    return [x.strip() for x in re.split(r'(?<!\\)\|', line[1:-1])]


def guess_resource(hw):
    """the resource a hardware cell names first: blackwell, gtx1080 or cpu ('' when it names none)"""
    low = _plain(hw)
    found = [(low.find(w), r) for w, r in (('blackwell', 'blackwell'), ('1080', 'gtx1080'), ('cpu', 'cpu'), (' pc', 'cpu'), ('pc,', 'cpu'))
             if low.find(w) >= 0]
    if low.startswith('pc'):
        found.append((0, 'cpu'))
    return min(found)[1] if found else ''


def planned_hours(hw):
    """the hours a hardware cell plans (the middle of a range, 'minuti' 0.2, 'mezza giornata' 4), None when it says none"""
    low = _plain(hw).replace(',', '.')
    m = re.search(r'(\d+(?:\.\d+)?)\s*(?:-|–|/)\s*(\d+(?:\.\d+)?)\s*h\b', low)
    if m:
        return round((float(m[1]) + float(m[2])) / 2, 2)
    m = re.search(r'(\d+(?:\.\d+)?)\s*h\b', low)
    if m:
        return float(m[1])
    if 'mezza giornata' in low or 'half a day' in low:
        return 4.0
    if 'minut' in low:
        return 0.2
    return None


LEVEL_RESOURCE = {0: 'gtx1080', 1: 'gtx1080', 2: 'blackwell', 3: 'blackwell', 4: 'blackwell'}   # the table's own legend: levels 0-1 on the 1080, 2-4 on the Blackwell
REF = re.compile(r'^\s*(?:come|dentro|dopo|as|within|after)\s+(\d+\.\d+[a-z]?)\b', re.I)


def parse_table(text):
    """{id: experiment} from the tables of a Markdown file whose header has an id column ('#') and an idea column, and the
    notes of what was not read: tables without those columns, cells left empty or '—'. Columns not known are kept as they are
    (extra), nothing of a row is dropped; a hardware cell that names no machine takes the one of the row it points to ("come 0.1",
    "dentro 2.1") or of its level (the table's legend)"""
    exps, notes, level, header = {}, [], None, None
    for raw in text.splitlines():
        m = re.match(r'\s*#{1,6}\s.*?\b(?:livello|level)\s+(\d+)', raw, re.I)
        if m:
            level, header = int(m[1]), None
            continue
        if re.match(r'\s*#{1,6}\s', raw):             # another section (alternatives, parked ideas): no level of its own
            level, header = None, None
            continue
        cells = _cells(raw)
        if cells is None:
            header = None if not raw.strip() else header
            continue
        if all(re.fullmatch(r':?-{2,}:?', x) for x in cells if x):
            continue
        if header is None:
            header = []
            for h in cells:
                key = next((k for k, words in COLUMNS if any((_plain(h) == w) if k == 'id' else _plain(h).startswith(w) for w in words)), None)   # 'Idea' is no id
                header.append(key or f'extra:{h}')       # a column not known is kept under its own name
            if 'id' not in header or 'title' not in header:
                notes.append(_t('import.no_id', cols=' | '.join(cells)[:120]))
                header = ['-'] * len(cells)
            continue
        if '-' in header:
            continue
        row = {k: v for k, v in zip(header, cells) if k and not k.startswith('extra:')}
        extra = {k[6:]: v for k, v in zip(header, cells) if k.startswith('extra:') and v}
        eid = row.get('id', '').strip()
        if not eid:
            continue
        title = row.get('title', '')
        e = {'id': eid, 'title': re.sub(r'\*\*(.+?)\*\*', r'\1', title).replace('★', '').strip(), 'starred': '★' in title,
             'level': level if level is not None else (int(eid.split('.')[0]) if re.match(r'\d+\.', eid) else None),
             **{k: row.get(k, '') for k in ('area', 'training', 'hardware', 'decides', 'proposed_by', 'source', 'ref')}, **({'extra': extra} if extra else {})}
        e['resource'] = guess_resource(e['hardware'])
        e['planned_h'] = planned_hours(e['hardware'])
        ref = REF.match(e['hardware'])
        if ref:
            e['refers'] = ref[1]                         # "come 0.1", "dentro 2.1", "dopo 3.1": said, never turned into a dependency by itself
        empty = [k for k in ('title', 'area', 'hardware', 'decides') if not e.get(k) or e[k] in ('—', '-')]
        if empty:
            notes.append(_t('import.empty_cells', id=eid, cols=', '.join(empty)))
        if eid in exps:
            notes.append(_t('import.duplicate', id=eid))
        exps[eid] = e
    for eid, e in exps.items():                         # no machine named: the row it points to, else its level
        if not e['resource'] and e.get('refers') in exps and exps[e['refers']].get('resource'):
            e['resource'], e['resource_from'] = exps[e['refers']]['resource'], e['refers']
        if not e['resource'] and e.get('level') in LEVEL_RESOURCE:
            e['resource'], e['resource_from'] = LEVEL_RESOURCE[e['level']], 'level'
        if not e['resource']:
            notes.append(_t('import.no_resource', id=eid, hw=e['hardware'][:60]))
    return exps, notes


def cmd_import(room, by, path, update=False):
    if not _is_lead(room, by):
        raise ValueError(_t('lead_only'))
    text = Path(path).read_text(encoding='utf-8-sig')
    sha = hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]
    exps, notes = parse_table(text)
    if not exps:
        raise ValueError(_t('import.nothing', path=path))
    d = _dir(room)
    (d / 'imports').mkdir(parents=True, exist_ok=True)
    (d / 'imports' / f'{sha}.md').write_text(text, encoding='utf-8')
    c = _load(room)
    if c is not None and not update:
        raise ValueError(_t('import.exists'))
    if c is None:
        c = {'created': _now(), 'by': by, 'tag': time.strftime('c%m%d-%H%M'), 'experiments': {}, 'runs': {}, 'resources': dict(RESOURCES),
             'policy': dict(POLICY), 'imports': [], 'drain': False}
    added, changed, frozen, gone = [], [], [], []
    for eid, e in exps.items():
        old = c['experiments'].get(eid)
        if old is None:
            c['experiments'][eid] = {**e, 'status': 'planned', 'runs': [], 'owner': None, 'prereg': None, 'notes': []}
            added.append(eid)
            continue
        diff = {k: e[k] for k in e if old.get(k) != e[k]}
        if not diff:
            continue
        if old.get('runs'):                            # F10: an experiment that ran keeps the text it ran with
            old.setdefault('table_changes', []).append({'import': sha, 'ts': _now(), 'diff': diff})
            frozen.append(eid)
        else:
            old.update(diff)
            changed.append(eid)
    gone = [eid for eid in c['experiments'] if eid not in exps and c['experiments'][eid]['status'] != 'superseded']
    c['imports'].append({'sha': sha, 'path': str(path), 'ts': _now(), 'by': by, 'added': len(added), 'changed': len(changed)})
    room.locked(lambda: _write(room, c))
    _log(room, by, 'import', {'sha': sha, 'added': added, 'changed': changed, 'frozen': frozen, 'not_in_table': gone, 'notes': notes})
    write_views(room)
    out = [_t('import.done', n=len(exps), added=len(added), changed=len(changed), frozen=len(frozen), sha=sha, dir=d)]
    if gone:
        out.append(_t('import.not_in_table', ids=', '.join(gone[:20])))
    out += [f'  · {n}' for n in notes[:40]] + ([_t('import.more_notes', n=len(notes) - 40)] if len(notes) > 40 else [])
    out.append(_t('import.next'))
    return '\n'.join(out)


# ------------------------------------------------------------------ pre-registration
def cmd_prereg(room, by, eid, pairs, reason=None):
    kv = {}
    for p in pairs:
        k, sep, v = p.partition('=')
        if not sep or k not in PREREG_KEYS:
            raise ValueError(_t('prereg.bad', pair=p, keys=', '.join(PREREG_KEYS)))
        kv[k] = v.strip()
    if 'direction' in kv and kv['direction'] not in ('min', 'max'):
        raise ValueError(_t('prereg.direction'))
    if 'threshold' in kv:
        kv['threshold'] = float(kv['threshold'].replace(',', '.'))
    if 'items' in kv:
        kv['items'] = int(kv['items'])
    for k in ('deps', 'data', 'artifacts'):
        if k in kv:
            kv[k] = [x.strip() for x in kv[k].split(',') if x.strip()]

    def fn(c):
        e = _exp(c, eid)
        if not (_is_lead(room, by) or e.get('owner') in (None, by)):
            raise ValueError(_t('not_yours', id=eid, owner=e.get('owner')))
        for d in kv.get('deps', []):
            _exp(c, d)
        old = e.get('prereg') or {}
        if e.get('runs') and any(old.get(k) != kv[k] for k in kv if k in ('metric', 'direction', 'threshold', 'items', 'test', 'baseline')):
            if not (reason or '').strip():
                raise ValueError(_t('prereg.after_run', id=eid))
            e.setdefault('amendments', []).append({'ts': _now(), 'by': by, 'reason': reason.strip(), 'before': {k: old.get(k) for k in kv}, 'after': kv})
        new = {**old, **kv}
        new['sha'] = hashlib.sha256(json.dumps({k: new.get(k) for k in PREREG_KEYS}, sort_keys=True).encode('utf-8')).hexdigest()[:12]
        e['prereg'] = new
        if 'resource' in kv:
            if kv['resource'] not in c['resources']:
                raise ValueError(_t('no_resource', r=kv['resource'], have=', '.join(c['resources'])))
            e['resource'] = kv['resource']
        if 'deps' in kv:
            e['deps'] = kv['deps']
            if _cycle(c, eid):
                raise ValueError(_t('prereg.cycle', id=eid))
        return new
    new = _edit(room, fn)
    _log(room, by, 'prereg', {'id': eid, 'set': kv, 'reason': reason})
    write_views(room)
    return _t('prereg.done', id=eid, sha=new['sha'], keys=', '.join(sorted(kv)))


def _cycle(c, start):
    seen, stack = set(), [(start, ())]
    while stack:
        eid, path = stack.pop()
        for d in c['experiments'].get(eid, {}).get('deps') or []:
            if d == start:
                return True
            if d not in seen:
                seen.add(d)
                stack.append((d, path + (d,)))
    return False


def _deps_state(c, e):
    """'' when every dependency is decided as it needs (needs=passed by default: a failed prerequisite closes the branch), or
    the first dependency that is not"""
    need = ((e.get('prereg') or {}).get('needs') or 'passed').split(',')
    for d in e.get('deps') or []:
        st = c['experiments'].get(d, {}).get('status')
        if st not in need and not (st in ('passed', 'failed', 'inconclusive') and 'any' in need):
            return d
    return ''


# ------------------------------------------------------------------ runs
def cmd_run(room, by, eid, seed=None, note=''):
    def fn(c):
        e = _exp(c, eid)
        p = e.get('prereg') or {}
        if not p.get('command'):
            raise ValueError(_t('run.no_command', id=eid))
        if not (_is_lead(room, by) or e.get('owner') in (None, by)):
            raise ValueError(_t('not_yours', id=eid, owner=e.get('owner')))
        rid = f"{eid}#{len(e['runs']) + 1}"
        c['runs'][rid] = {'id': rid, 'exp': eid, 'n': len(e['runs']) + 1, 'by': by, 'state': 'queued', 'queued': time.time(),
                          'seed': seed if seed is not None else _seed(c, eid, len(e['runs']) + 1), 'note': note, 'prereg_sha': p.get('sha'),
                          'resource': e.get('resource') or p.get('resource') or 'cpu'}
        e['runs'].append(rid)
        if e['status'] in ('planned', 'ready', 'ran', 'error'):
            e['status'] = 'queued'
        return rid
    rid = _edit(room, fn)
    _log(room, by, 'run', {'run': rid, 'note': note})
    tick(room)
    return _t('run.queued', run=rid)


def _seed(c, eid, n):
    """N15: a seed every run of the campaign can be told again: from the campaign, the experiment and the run number"""
    return int(hashlib.sha256(f"{c.get('tag')}|{eid}|{n}".encode()).hexdigest()[:8], 16) % 2 ** 31


def _run_dir(room, rid):
    eid, n = rid.split('#')
    return _dir(room) / 'exp' / _safe(eid) / 'runs' / n


def _safe(eid):
    return re.sub(r'[^A-Za-z0-9._-]', '_', eid)


def _workdir(room, c, e):
    """where the command runs: the repository (as it is), a worktree of the experiment's own branch, or a folder"""
    p = e.get('prereg') or {}
    cwd = p.get('cwd') or 'repo'
    repo = c.get('repo') or str(Path(room.dir).resolve().parent)
    if cwd == 'repo':
        return repo
    if cwd == 'worktree':
        return _worktree(room, c, e)
    return cwd


def _git(cwd, *args, check=True):
    r = subprocess.run(['git', '-c', 'core.quotepath=false', '-c', f'user.name={IDENT}', '-c', f'user.email={IDENT}@chatroom.invalid',
                        '-c', 'commit.gpgsign=false', '-c', 'tag.gpgsign=false', *args], cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL,
                       timeout=float(os.environ.get('CHATROOM_GIT_TIMEOUT') or 1800))
    out = (r.stdout + r.stderr).decode('utf-8', 'replace').strip()
    if check and r.returncode:
        raise ValueError(f'git {" ".join(args)}: {out[:300]}')
    return out


def _worktree(room, c, e):
    """N8: the experiment's own branch, research/<tag>/exp-<id>, checked out in a worktree only when it runs code of its own"""
    repo = c.get('repo') or str(Path(room.dir).resolve().parent)
    top = _git(repo, 'rev-parse', '--show-toplevel')
    branch = f"research/{c['tag']}/exp-{_safe(e['id'])}"
    wt = _dir(room) / 'wt' / _safe(e['id'])
    if not wt.exists():
        live = [p for p in (_dir(room) / 'wt').glob('*')] if (_dir(room) / 'wt').exists() else []
        if len(live) >= int(c['policy'].get('worktree_pool') or 6):
            raise ValueError(_t('run.pool_full', n=len(live)))
        if _git(top, 'branch', '--list', branch):
            _git(top, 'worktree', 'add', str(wt), branch)
        else:
            _git(top, 'worktree', 'add', '-b', branch, str(wt), 'HEAD')
    e['branch'] = branch
    return str(wt)


def _snapshot(room, c, e, rid, cwd):
    """N12, N15: what the run is made of, to make it again: commit, its changes, the command, the seed, the data's hashes, the
    machine. In a worktree its changes are committed and tagged first"""
    env = {'run': rid, 'command': e['prereg']['command'], 'cwd': cwd, 'seed': c['runs'][rid]['seed'], 'prereg_sha': e['prereg'].get('sha'),
           'python': sys.version.split()[0], 'at': _now()}
    try:
        top = _git(cwd, 'rev-parse', '--show-toplevel')
        if (e.get('prereg') or {}).get('cwd') == 'worktree' and _git(top, 'status', '--porcelain'):
            _git(top, 'add', '-A')
            _git(top, 'commit', '-q', '-m', f'campaign {c["tag"]}: experiment {e["id"]} run {rid.split("#")[1]}')
        env['commit'] = _git(top, 'rev-parse', 'HEAD')
        env['dirty'] = hashlib.sha256(_git(top, 'diff', 'HEAD').encode('utf-8', 'replace')).hexdigest()[:12] if _git(top, 'status', '--porcelain') else ''
        if (e.get('prereg') or {}).get('cwd') == 'worktree':
            tag = f"research/{c['tag']}/exp-{_safe(e['id'])}/run-{rid.split('#')[1]}"
            _git(top, 'tag', '-f', tag)
            env['tag'] = tag
    except (ValueError, OSError, subprocess.SubprocessError):
        env['commit'] = None
    data = {}
    for d in (e.get('prereg') or {}).get('data') or []:
        p = Path(cwd) / d if not Path(d).is_absolute() else Path(d)
        if p.is_file():
            data[d] = {'size': p.stat().st_size, 'sha256': _file_sha(p) if p.stat().st_size < 2 * 1024 ** 3 else None, 'mtime': p.stat().st_mtime}
        elif p.is_dir():
            files = [f for f in p.rglob('*') if f.is_file()]
            data[d] = {'files': len(files), 'size': sum(f.stat().st_size for f in files), 'newest': max((f.stat().st_mtime for f in files), default=0)}
        else:
            data[d] = {'missing': True}
    env['data'] = data
    if shutil.which('nvidia-smi') and c['resources'].get(c['runs'][rid]['resource'], {}).get('kind', 'local') == 'local':
        try:
            env['gpu'] = subprocess.run(['nvidia-smi', '--query-gpu=name,driver_version,memory.total', '--format=csv,noheader'], capture_output=True,
                                        text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return env


def _file_sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _start(room, c, rid):
    """start a queued run, detached: it outlives this process, the app and a restart of the session (R16: the kernel's runs died
    with their caller). Local: a process of its own, writing runs/<N>/log.txt; ssh: nohup on the host, its own log there"""
    r, e = c['runs'][rid], c['experiments'][c['runs'][rid]['exp']]
    res = c['resources'][r['resource']]
    d = _run_dir(room, rid)
    d.mkdir(parents=True, exist_ok=True)
    cwd = _workdir(room, c, e) if res.get('kind', 'local') == 'local' else (res.get('workdir') or '.')
    env_info = _snapshot(room, c, e, rid, cwd) if res.get('kind', 'local') == 'local' else {'run': rid, 'command': e['prereg']['command'],
                                                                                              'seed': r['seed'], 'host': res.get('host'), 'at': _now()}
    (d / 'env.json').write_text(json.dumps(env_info, ensure_ascii=False, indent=1), encoding='utf-8')
    cmd = e['prereg']['command']
    if res.get('kind', 'local') == 'local':
        env = {**os.environ, 'CHATROOM_RESULT': str(d / 'result.json'), 'CHATROOM_SEED': str(r['seed']), 'CHATROOM_EXP': e['id'],
               'CHATROOM_RUN': rid, 'CHATROOM_RUN_DIR': str(d), 'PYTHONIOENCODING': 'utf-8'}
        log = open(d / 'log.txt', 'ab')
        kw = {'cwd': cwd, 'stdout': log, 'stderr': subprocess.STDOUT, 'stdin': subprocess.DEVNULL, 'env': env, 'shell': True}
        if os.name == 'nt':
            proc = subprocess.Popen(cmd, creationflags=0x08000000 | 0x00000200, **kw)
        else:
            proc = subprocess.Popen(cmd, start_new_session=True, **kw)
        log.close()
        r.update(state='running', pid=proc.pid, started=time.time(), cwd=cwd, log=str(d / 'log.txt'))
    else:
        rdir = f".campaign/{c['tag']}/{_safe(e['id'])}/{r['n']}"
        script = (f"cd {shlex.quote(res.get('workdir') or '.')} && mkdir -p {rdir} && "   # the run's folder inside the workdir
                  f"(CHATROOM_RESULT={rdir}/result.json CHATROOM_SEED={r['seed']} CHATROOM_EXP={shlex.quote(e['id'])} "
                  f"nohup sh -c {shlex.quote(cmd)} > {rdir}/log.txt 2>&1; echo $? > {rdir}/exit) > /dev/null 2>&1 & echo $!")
        out = _ssh(res, script)
        r.update(state='running', pid=int((out.strip().splitlines() or ['0'])[-1] or 0), started=time.time(), remote=rdir, log=str(d / 'log.txt'))
    e['status'] = 'running'
    return r


def _ssh(res, script, timeout=120):
    cmd = shlex.split(res.get('ssh') or 'ssh', posix=os.name != 'nt') + [res['host'], script]
    r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout)
    if r.returncode:
        raise ValueError(f"ssh {res['host']}: {(r.stdout + r.stderr).decode('utf-8', 'replace')[:300]}")
    return r.stdout.decode('utf-8', 'replace')


def _alive(room, c, r):
    """True while the run's process lives (local pid, or the host's pid with no exit file); False when it ended"""
    res = c['resources'].get(r['resource'], {})
    if res.get('kind', 'local') == 'local':
        from chat import pid_alive
        return bool(r.get('pid')) and pid_alive(int(r['pid'])) and not (Path(_run_dir(room, r['id'])) / 'exit').exists()
    try:
        out = _ssh(res, f"cd {shlex.quote(res.get('workdir') or '.')} && (test -f {r['remote']}/exit && echo ENDED || echo RUNNING); "
                        f"tail -c 4000 {r['remote']}/log.txt 2>/dev/null")
    except (ValueError, OSError, subprocess.SubprocessError):
        return True                                  # the host cannot be reached: the run is not given up for that
    head, _, tail = out.partition('\n')
    (Path(_run_dir(room, r['id'])) / 'log.txt').write_text(tail, encoding='utf-8')
    return head.strip() != 'ENDED'


def _collect(room, c, rid):
    """a run that ended: its result (CHATROOM_RESULT, JSON), its exit, the artifacts it names; never judged here (decide does)"""
    r, e = c['runs'][rid], c['experiments'][c['runs'][rid]['exp']]
    res, d = c['resources'].get(r['resource'], {}), _run_dir(room, rid)
    result = None
    if res.get('kind', 'local') == 'local':
        p = d / 'result.json'
    else:
        try:
            text = _ssh(res, f"cd {shlex.quote(res.get('workdir') or '.')} && cat {r['remote']}/result.json 2>/dev/null; echo; echo EXIT=$(cat {r['remote']}/exit 2>/dev/null)")
            body, _, ex = text.rpartition('EXIT=')
            (d / 'result.json').write_text(body.strip() or '', encoding='utf-8')
            r['exit'] = int(ex.strip() or -1) if ex.strip().lstrip('-').isdigit() else None
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
        p = d / 'result.json'
    try:
        result = json.loads(p.read_text(encoding='utf-8')) if p.is_file() and p.read_text(encoding='utf-8').strip() else None
    except ValueError as exc:
        r['result_error'] = f'result.json is not JSON: {exc}'
    if isinstance(result, (int, float)):
        result = {'metric': float(result)}
    r.update(state='ended', ended=time.time(), result=result if isinstance(result, dict) else None)
    r['hours'] = round((r['ended'] - r.get('started', r['ended'])) / 3600, 3)
    r['artifacts'] = _artifacts(room, c, e, rid)
    ok = isinstance(r['result'], dict) and isinstance(r['result'].get('metric'), (int, float))
    e['status'] = 'ran' if ok else 'error'
    return r


def _artifacts(room, c, e, rid):
    """N13: the files the run names (prereg artifacts=...), indexed with size and hash, copied to policy artifacts_dir when it is
    set; never deleted, never pruned. On an ssh host they stay there (a slow line must not pull checkpoints home): listed only"""
    out, res = [], c['resources'].get(c['runs'][rid]['resource'], {})
    names = (e.get('prereg') or {}).get('artifacts') or []
    if not names:
        return out
    if res.get('kind', 'local') != 'local':
        try:
            listing = _ssh(res, f"cd {shlex.quote(res.get('workdir') or '.')} && ls -ld " + ' '.join(shlex.quote(n) for n in names) + ' 2>&1')
            return [{'remote': ln} for ln in listing.splitlines()[:50]]
        except (ValueError, OSError, subprocess.SubprocessError):
            return [{'remote': n, 'listed': False} for n in names]
    cwd, dest_root = Path(c['runs'][rid].get('cwd') or '.'), (c['policy'].get('artifacts_dir') or '').strip()
    cap = float(c['policy'].get('artifacts_max_mb') or 0) * 1024 * 1024
    total = 0
    for n in names:
        src = Path(n) if Path(n).is_absolute() else cwd / n
        files = [src] if src.is_file() else sorted(f for f in src.rglob('*') if f.is_file()) if src.is_dir() else []
        for f in files:
            size = f.stat().st_size
            item = {'path': str(f), 'size': size, 'sha256': _file_sha(f) if size < 4 * 1024 ** 3 else None}
            if dest_root:
                if cap and total + size > cap:
                    item['copied'] = False
                    item['why'] = f'over artifacts_max_mb ({int(cap // 1024 ** 2)} MB): left where it is'   # R5: said, never silent
                else:
                    to = Path(dest_root) / c['tag'] / _safe(e['id']) / rid.split('#')[1] / f.name
                    to.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, to)
                    item['copy'] = str(to)
                    total += size
            out.append(item)
    return out


# ------------------------------------------------------------------ the scheduler
def tick(room):
    """N4, N5, N11, R7, R15, R16: runs that ended are collected, stalled ones said (never killed), queued ones started when their
    resource has a free slot (never dropped), experiments whose dependencies are decided become ready; STATO.md and the briefs
    are written again. What changed is said in the chat under the lead's name, tagging the experiment's owner"""
    c = _load(room)
    if c is None:
        return []
    lines, now = [], time.time()
    stall = float(c['policy'].get('stall_min') or 60) * 60

    def fn(c):
        out = []
        for rid, r in c['runs'].items():
            if r['state'] != 'running':
                continue
            e = c['experiments'][r['exp']]
            if not _alive(room, c, r):
                _collect(room, c, rid)
                m = (r.get('result') or {}).get('metric')
                out.append(('ended', _t('tick.ended', run=rid, metric=('-' if m is None else f'{m:.6g}'), h=r['hours'], why=r.get('result_error') or ''), e.get('owner')))
                continue
            log = Path(r.get('log') or '')
            moved = log.stat().st_mtime if log.is_file() else r.get('started', now)
            if now - moved > stall and r.get('stall_said') != int(moved):
                r['stall_said'] = int(moved)
                out.append(('stalled', _t('tick.stalled', run=rid, minutes=int((now - moved) // 60)), e.get('owner')))
        for eid, e in c['experiments'].items():   # N11: ready when the dependencies are decided as needed
            if e['status'] == 'planned' and e.get('prereg', {}) and (e.get('prereg') or {}).get('command') and not _deps_state(c, e):
                e['status'] = 'ready'
        if not c.get('drain'):
            used = {}
            for r in c['runs'].values():
                if r['state'] == 'running':
                    used[r['resource']] = used.get(r['resource'], 0) + 1
            for rid in sorted((k for k, r in c['runs'].items() if r['state'] == 'queued'), key=lambda k: c['runs'][k]['queued']):
                r = c['runs'][rid]
                e = c['experiments'][r['exp']]
                blocker = _deps_state(c, e)
                if blocker:
                    if r.get('waits') != blocker:
                        r['waits'] = blocker
                        out.append(('waits', _t('tick.waits_dep', run=rid, dep=blocker), e.get('owner')))
                    continue
                res = c['resources'].get(r['resource'])
                if res is None:
                    if r.get('waits') != 'resource':
                        r['waits'] = 'resource'
                        out.append(('no_resource', _t('tick.no_resource', run=rid, r=r['resource']), e.get('owner')))
                    continue
                if used.get(r['resource'], 0) >= int(res.get('slots') or 1):
                    continue                             # R7: it waits for its resource as long as it takes, it is never dropped
                try:
                    _start(room, c, rid)
                    used[r['resource']] = used.get(r['resource'], 0) + 1
                    out.append(('started', _t('tick.started', run=rid, r=r['resource'], pid=r.get('pid')), e.get('owner')))
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    if r.get('start_error') != str(exc)[:200]:
                        r['start_error'] = str(exc)[:200]
                        out.append(('start_failed', _t('tick.start_failed', run=rid, err=str(exc)[:200]), e.get('owner')))
        return out
    try:
        lines = room.locked(lambda: (lambda cc: (fn(cc), _write(room, cc))[0])(_need(room)))
    except ValueError:
        return []
    for kind, text, owner in lines:
        _post(room, text, owner)
    write_views(room)
    return [(kind, text) for kind, text, _ in lines]


# ------------------------------------------------------------------ deciding
def decide_values(values, threshold, direction):
    """N2, N3: (outcome, mean, stderr, low, high). With per-item values the 95% interval decides: all of it on the good side of the
    threshold passes, all of it on the other side fails, across it is inconclusive. One value alone decides on its own, said so"""
    vals = [float(v) for v in values if isinstance(v, (int, float)) and math.isfinite(float(v))]
    if not vals:
        return 'error', None, None, None, None
    mean = statistics.fmean(vals)
    se = statistics.stdev(vals) / math.sqrt(len(vals)) if len(vals) > 1 else None
    low, high = (mean - 1.96 * se, mean + 1.96 * se) if se is not None else (mean, mean)
    good = (lambda x: x <= threshold) if direction == 'min' else (lambda x: x >= threshold)
    if good(low) and good(high):
        return 'passed', mean, se, low, high
    if not good(low) and not good(high):
        return 'failed', mean, se, low, high
    return 'inconclusive', mean, se, low, high


def cmd_decide(room, by, eid, run=None):
    c = _need(room)
    e = _exp(c, eid)
    p = e.get('prereg') or {}
    if p.get('threshold') is None or p.get('direction') not in ('min', 'max'):
        raise ValueError(_t('decide.no_threshold', id=eid))
    done = [c['runs'][r] for r in e['runs'] if c['runs'][r]['state'] == 'ended' and isinstance((c['runs'][r].get('result') or {}).get('metric'), (int, float))]
    if run is not None:
        done = [r for r in done if r['n'] == int(run)]
    if not done:
        raise ValueError(_t('decide.no_run', id=eid))
    r = done[-1]
    items = r['result'].get('items')
    values = [x.get('value') if isinstance(x, dict) else x for x in items] if isinstance(items, list) and items else [r['result']['metric']]
    outcome, mean, se, low, high = decide_values(values, float(p['threshold']), p['direction'])
    if p.get('items') and isinstance(items, list) and len(items) < int(p['items']):
        outcome = 'inconclusive' if outcome != 'error' else outcome
        note = _t('decide.few_items', n=len(items), want=p['items'])
    else:
        note = '' if se is not None else _t('decide.one_value')
    redo = f'python "{Path(__file__).resolve().as_posix()}" decide-file "{(_run_dir(room, r["id"]) / "result.json").as_posix()}" {p["threshold"]} {p["direction"]}'

    def fn(cc):
        ee = _exp(cc, eid)
        ee['status'] = outcome
        ee['outcome'] = {'run': r['id'], 'outcome': outcome, 'mean': mean, 'se': se, 'ci95': [low, high], 'threshold': p['threshold'],
                         'direction': p['direction'], 'by': by, 'ts': _now(), 'prereg_sha': p.get('sha'), 'note': note, 'redo': redo}
        return ee['outcome']
    o = _edit(room, fn)
    d = _dir(room) / 'exp' / _safe(eid)
    d.mkdir(parents=True, exist_ok=True)
    (d / 'OUTCOME.md').write_text('\n'.join([f'# {eid}: {outcome}', '', f'- run {r["id"]}, prereg {p.get("sha")}',
                                             f'- metric {p.get("metric")}: mean {mean:.6g}' + (f', stderr {se:.3g}, 95% [{low:.6g}, {high:.6g}]' if se is not None else ''),
                                             f'- threshold {p["direction"]} {p["threshold"]}', f'- {note}' if note else '', '',
                                             f'Recompute from the files: `{redo}`', '']), encoding='utf-8')
    _log(room, by, 'decide', o)
    text = _t('decide.line', id=eid, outcome=outcome.upper(), mean=f'{mean:.6g}', se=(f' ± {se:.3g}' if se is not None else ''),
              dir='≤' if p['direction'] == 'min' else '≥', thr=p['threshold'])
    _post(room, text, e.get('owner'), by=by)        # under the name of who decided: the lead's relay never shows its own lines
    tick(room)
    return text + (f' · {note}' if note else '')


# ------------------------------------------------------------------ views (written by the kernel, never by hand)
def write_views(room):
    """N6, N9, N10: STATO.md (what is done, running, waiting for what), TABLE.md and TABLE.csv (every experiment), and each
    experiment's BRIEF.md (its card, prereg, runs, dependencies' outcomes, notes): what an agent reads after a compaction"""
    c = _load(room)
    if c is None:
        return
    d = _dir(room)
    exps = sorted(c['experiments'].values(), key=lambda e: _order(e['id']))
    count = {}
    for e in exps:
        count[e['status']] = count.get(e['status'], 0) + 1
    running = [r for r in c['runs'].values() if r['state'] == 'running']
    queued = [r for r in c['runs'].values() if r['state'] == 'queued']
    st = [f'# Campaign {c["tag"]} ({_now()})', '', ' · '.join(f'{k} {v}' for k, v in sorted(count.items())) + (' · DRAIN: no new run starts' if c.get('drain') else ''), '',
          '## Running', *([f"- {r['id']} on {r['resource']} since {time.strftime('%d/%m %H:%M', time.localtime(r.get('started', 0)))} (pid {r.get('pid')})" for r in running] or ['- none']),
          '', '## Queued', *([f"- {r['id']} for {r['resource']}" + (f" (waits for {r['waits']})" if r.get('waits') else '') for r in queued] or ['- none']),
          '', '## Decided', *([f"- {e['id']}: {e['status']} ({(e.get('outcome') or {}).get('mean')})" for e in exps if e['status'] in ('passed', 'failed', 'inconclusive')] or ['- none']),
          '', f'Every experiment: {d / "TABLE.md"}', '']
    (d / 'STATO.md').write_text('\n'.join(st), encoding='utf-8')
    cols = ['id', 'level', 'area', 'title', 'resource', 'status', 'owner', 'metric', 'threshold', 'mean', 'se', 'runs', 'hours', 'planned_h', 'commit', 'decides']
    rows = []
    for e in exps:
        o, p = e.get('outcome') or {}, e.get('prereg') or {}
        last = c['runs'].get(e['runs'][-1]) if e.get('runs') else None
        commit = ''
        if last:
            try:
                commit = json.loads((_run_dir(room, last['id']) / 'env.json').read_text(encoding='utf-8')).get('commit') or ''
            except (OSError, ValueError):
                pass
        rows.append({'id': e['id'], 'level': e.get('level'), 'area': e.get('area', ''), 'title': e.get('title', '')[:90], 'resource': e.get('resource', ''),
                     'status': e['status'], 'owner': e.get('owner') or '', 'metric': p.get('metric', ''), 'threshold': p.get('threshold', ''),
                     'mean': '' if o.get('mean') is None else f"{o['mean']:.6g}", 'se': '' if o.get('se') is None else f"{o['se']:.3g}",
                     'runs': len(e.get('runs') or []), 'hours': round(sum(c['runs'][x].get('hours') or 0 for x in e.get('runs') or []), 2),
                     'planned_h': e.get('planned_h') or '', 'commit': commit[:10], 'decides': e.get('decides', '')[:80]})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    (d / 'TABLE.csv').write_text(buf.getvalue(), encoding='utf-8')
    md = ['| ' + ' | '.join(cols) + ' |', '|' + '---|' * len(cols)] + ['| ' + ' | '.join(str(r[k]).replace('|', '/') for k in cols) + ' |' for r in rows]
    (d / 'TABLE.md').write_text(f'# Campaign {c["tag"]}: every experiment\n\n' + '\n'.join(md) + '\n', encoding='utf-8')
    for e in exps:
        if not (e.get('prereg') or e.get('runs') or e.get('owner') or e.get('notes')):
            continue
        ed = d / 'exp' / _safe(e['id'])
        ed.mkdir(parents=True, exist_ok=True)
        p = e.get('prereg') or {}
        deps = [f"- {x}: {c['experiments'].get(x, {}).get('status')} ({(c['experiments'].get(x, {}).get('outcome') or {}).get('mean')})" for x in e.get('deps') or []]
        runs = [f"- {x}: {c['runs'][x]['state']}, metric {(c['runs'][x].get('result') or {}).get('metric')}, {c['runs'][x].get('hours')} h" for x in e.get('runs') or []]
        (ed / 'BRIEF.md').write_text('\n'.join([f"# {e['id']} {e.get('title', '')}", '', f"level {e.get('level')} · {e.get('area', '')} · resource {e.get('resource')} · status {e['status']} · owner {e.get('owner') or '-'}",
                                                '', f"Decides: {e.get('decides', '')}", f"Proposed by: {e.get('proposed_by', '')}", f"Source: {e.get('source', '')} {e.get('ref', '')}",
                                                '', '## Pre-registration', *([f'- {k}: {p.get(k)}' for k in PREREG_KEYS if p.get(k) not in (None, '', [])] or ['- not written yet']),
                                                '', '## Dependencies', *(deps or ['- none']), '', '## Runs', *(runs or ['- none']),
                                                '', '## Notes', *([f'- {n}' for n in e.get('notes') or []] or ['- none']), '']), encoding='utf-8')


def _order(eid):
    return [(0, int(x), '') if x.isdigit() else (1, 0, x) for x in re.split(r'[.\-#]', str(eid))] if re.match(r'\d', str(eid)) else [(2, 0, str(eid))]   # 0.3 before 0.3x before B1


# ------------------------------------------------------------------ the rest of the commands
def cmd_status(room):
    c = _need(room)
    tick(room)
    c = _need(room)
    count = {}
    for e in c['experiments'].values():
        count[e['status']] = count.get(e['status'], 0) + 1
    return _t('status', n=len(c['experiments']), states=' · '.join(f'{k} {v}' for k, v in sorted(count.items())),
              running=sum(r['state'] == 'running' for r in c['runs'].values()), queued=sum(r['state'] == 'queued' for r in c['runs'].values()),
              path=_dir(room) / 'STATO.md')


def cmd_hours(room):
    """N16: hours planned by the table and used by the runs, per level and resource, and what is left at the pace so far"""
    c = _need(room)
    agg = {}
    for e in c['experiments'].values():
        key = (e.get('level'), e.get('resource') or '-')
        a = agg.setdefault(key, {'planned': 0.0, 'used': 0.0, 'n': 0, 'done': 0, 'used_done_plan': 0.0})
        a['n'] += 1
        a['planned'] += e.get('planned_h') or 0
        used = sum(c['runs'][x].get('hours') or 0 for x in e.get('runs') or [])
        a['used'] += used
        if e['status'] in ('passed', 'failed', 'inconclusive'):
            a['done'] += 1
            a['used_done_plan'] += e.get('planned_h') or 0
    out = ['level | resource | experiments | decided | planned h | used h | left at this pace h']
    for (lv, res), a in sorted(agg.items(), key=lambda kv: (kv[0][0] if kv[0][0] is not None else 99, kv[0][1])):
        pace = a['used'] / a['used_done_plan'] if a['used_done_plan'] else 1.0
        out.append(f"{lv} | {res} | {a['n']} | {a['done']} | {a['planned']:.1f} | {a['used']:.1f} | {(a['planned'] - a['used_done_plan']) * pace:.1f}")
    return '\n'.join(out)


def cmd_check(room):
    """N17: before the hours of GPU: commands written, dependencies known and without cycles, resources defined and reachable,
    room on the disk of the artifacts"""
    c = _need(room)
    out = []
    for eid, e in sorted(c['experiments'].items(), key=lambda kv: _order(kv[0])):
        p = e.get('prereg') or {}
        miss = [k for k in ('command', 'metric', 'direction', 'threshold') if p.get(k) in (None, '')]
        if miss and e['status'] not in ('superseded',):
            out.append(_t('check.missing', id=eid, keys=', '.join(miss)))
        for dep in e.get('deps') or []:
            if dep not in c['experiments']:
                out.append(_t('check.no_dep', id=eid, dep=dep))
        if e.get('deps') and _cycle(c, eid):
            out.append(_t('check.cycle', id=eid))
        if e.get('resource') and e['resource'] not in c['resources']:
            out.append(_t('no_resource', r=e['resource'], have=', '.join(c['resources'])))
    for name, res in c['resources'].items():
        if res.get('kind') == 'ssh':
            try:
                _ssh(res, 'echo ok', timeout=30)
                out.append(_t('check.ssh_ok', r=name, host=res.get('host')))
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                out.append(_t('check.ssh_bad', r=name, host=res.get('host'), err=str(exc)[:160]))
    ad = (c['policy'].get('artifacts_dir') or '').strip()
    if ad:
        try:
            free = shutil.disk_usage(ad if Path(ad).exists() else Path(ad).anchor).free / 1024 ** 3
            out.append(_t('check.disk', dir=ad, gb=f'{free:.0f}'))
        except OSError:
            out.append(_t('check.disk_bad', dir=ad))
    return '\n'.join(out or [_t('check.ok')])


def cmd_set_resource(room, by, name, pairs):
    if not _is_lead(room, by):
        raise ValueError(_t('lead_only'))
    kv = dict(p.split('=', 1) for p in pairs if '=' in p)
    if kv.get('kind', 'local') not in ('local', 'ssh') or (kv.get('kind') == 'ssh' and not kv.get('host')):
        raise ValueError(_t('resource.bad'))
    if 'slots' in kv:
        kv['slots'] = int(kv['slots'])

    def fn(c):
        c['resources'][name] = {**c['resources'].get(name, {}), **kv}
        return c['resources'][name]
    r = _edit(room, fn)
    _log(room, by, 'resource', {name: r})
    return _t('resource.done', r=name, spec=json.dumps(r, ensure_ascii=False))


def cmd_policy(room, by, pairs):
    """N12: the campaign's limits, in its file, set by the lead or the user only, each change logged"""
    if not _is_lead(room, by):
        raise ValueError(_t('lead_only'))
    kv = {}
    for p in pairs:
        k, sep, v = p.partition('=')
        if not sep or k not in POLICY:
            raise ValueError(_t('policy.bad', pair=p, keys=', '.join(POLICY)))
        kv[k] = type(POLICY[k])(v) if not isinstance(POLICY[k], str) else v

    def fn(c):
        c['policy'].update(kv)
        return dict(c['policy'])
    pol = _edit(room, fn)
    _log(room, by, 'policy', kv)
    return _t('policy.done', spec=json.dumps(pol, ensure_ascii=False))


def cmd_simple(room, by, act, rest, a):
    if act == 'assign':
        if not _is_lead(room, by) or len(rest) < 2:
            raise ValueError(_t('lead_only'))
        _edit(room, lambda c: _exp(c, rest[0]).__setitem__('owner', rest[1]))
        _log(room, by, 'assign', {'id': rest[0], 'to': rest[1]})
        write_views(room)
        return _post(room, _t('assigned', id=rest[0]), rest[1])
    if act == 'note':
        text = ' '.join(rest[1:]).strip() or (getattr(a, 'text', None) or '')
        if not text:
            raise ValueError(_t('note.empty'))
        _edit(room, lambda c: _exp(c, rest[0]).setdefault('notes', []).append(f'{_now()} {by}: {text[:600]}'))
        write_views(room)
        return _t('note.done', id=rest[0])
    if act == 'supersede':
        if not _is_lead(room, by):
            raise ValueError(_t('lead_only'))
        new = rest[1] if len(rest) > 1 else ''

        def fn(c):
            e = _exp(c, rest[0])
            e['status'], e['superseded_by'], e['superseded_why'] = 'superseded', new, getattr(a, 'reason', None) or ''
        _edit(room, fn)
        _log(room, by, 'supersede', {'id': rest[0], 'by': new})
        write_views(room)
        return _t('superseded', id=rest[0], new=new or '-')
    if act == 'stop':
        if not _is_lead(room, by):
            raise ValueError(_t('lead_only'))
        c = _need(room)
        rid = next((x for x in reversed(_exp(c, rest[0])['runs']) if c['runs'][x]['state'] in ('running', 'queued')), None)
        if not rid:
            raise ValueError(_t('stop.none', id=rest[0]))
        r = c['runs'][rid]
        if r['state'] == 'running' and c['resources'].get(r['resource'], {}).get('kind', 'local') == 'local':
            from research import _kill_tree
            _kill_tree(int(r['pid']))
        elif r['state'] == 'running':
            res = c['resources'][r['resource']]
            _ssh(res, f"kill {int(r.get('pid') or 0)} 2>/dev/null; echo stopped")

        def fn(cc):
            rr = cc['runs'][rid]
            rr.update(state='stopped', ended=time.time(), stopped_by=by)
            _exp(cc, rest[0])['status'] = 'error'
        _edit(room, fn)
        _log(room, by, 'stop', {'run': rid})
        return _t('stopped', run=rid)
    if act == 'drain':
        if not _is_lead(room, by):
            raise ValueError(_t('lead_only'))
        on = (rest[:1] or ['on'])[0] != 'off'
        _edit(room, lambda c: c.__setitem__('drain', on))
        _log(room, by, 'drain', {'on': on})
        return _t('drain_on' if on else 'drain_off')
    raise ValueError(_t('usage'))


def cmd(room, a, rest):
    """chat.py research campaign <act> ...: see the module's docstring"""
    act, rest = (rest[0] if rest else 'status'), rest[1:]
    by = a.name or _lead(room)
    if act == 'import' and rest:
        return print(cmd_import(room, by, rest[0], bool(getattr(a, 'update', False))))
    if act == 'status':
        return print(cmd_status(room))
    if act == 'tick':
        return print('\n'.join(t for _, t in tick(room)) or _t('tick.nothing'))
    if act == 'table':
        write_views(room)
        return print(_t('table', md=_dir(room) / 'TABLE.md', csv=_dir(room) / 'TABLE.csv'))
    if act in ('show', 'brief') and rest:
        write_views(room)
        p = _dir(room) / 'exp' / _safe(rest[0]) / 'BRIEF.md'
        return print(p.read_text(encoding='utf-8') if p.is_file() else json.dumps(_exp(_need(room), rest[0]), ensure_ascii=False, indent=1))
    if act == 'prereg' and rest:
        return print(cmd_prereg(room, by, rest[0], rest[1:], getattr(a, 'reason', None)))
    if act == 'run' and rest:
        seed = getattr(a, 'seed', None)
        return print(cmd_run(room, by, rest[0], int(seed) if seed not in (None, '') else None, getattr(a, 'note', None) or ''))
    if act == 'decide' and rest:
        return print(cmd_decide(room, by, rest[0], rest[1] if len(rest) > 1 else None))
    if act == 'hours':
        return print(cmd_hours(room))
    if act == 'check':
        return print(cmd_check(room))
    if act == 'resource' and rest:
        return print(cmd_set_resource(room, by, rest[0], rest[1:]))
    if act == 'policy':
        return print(cmd_policy(room, by, rest))
    if act in ('assign', 'note', 'supersede', 'stop', 'drain') and (rest or act == 'drain'):
        return print(cmd_simple(room, by, act, rest, a))
    raise ValueError(_t('usage'))


if __name__ == '__main__':
    if sys.argv[1:2] == ['decide-file']:              # N14: an outcome recomputed from the files alone, by anyone
        res = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
        items = res.get('items')
        vals = [x.get('value') if isinstance(x, dict) else x for x in items] if isinstance(items, list) and items else [res['metric']]
        print(decide_values(vals, float(sys.argv[3]), sys.argv[4]))
