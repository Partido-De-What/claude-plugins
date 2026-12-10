"""The research kernel of the chat room.

A research improves one file of a git repository against an evaluator nobody may touch. Agents propose; this kernel
decides and writes. Every change of the shared state goes through a command here, is checked, and is logged.

Phases: 0 contract (task.md, written with the user), 1 drafting (the evaluator and the program are written, smoke-run,
reviewed, then sealed), 2 investigation (ideas, attempts, evidence), 3 evidence (ablations, baselines, repeats on the
best), 4 final (the final evaluator, once, on the best), 5 report (written, audited), 6 closed. Each step forward is a
gate the kernel checks.

Roles (when the lead assigns them; without roles anyone may do anything, one worker at a time):
  PROPOSER  ideas only (research propose-idea), read-only on code
  WORKER    edits the program in its own worktree and runs research evaluate
  REGISTRAR curates evidence, sets the direction, writes conclusions
  AUDITOR   verdicts at the gates, revocations, the report check
  SEARCHER  literature and prior work as evidence with a link

Every attempt is committed with the kernel's identity and tagged research/<tag>/att-N, kept or not. One run at a time
holds the evaluation lock (one GPU): another is refused, not queued. A run cut off half way is recorded as a crash at
the next call and its evaluator process is stopped. Before each run every
untracked or ignored file is removed except the --keep folders, so only the committed program runs. With --repeats the
evaluator runs N times and the median counts; with --min-gain a change must beat the best by more than the noise.

Layout: ROOM/research/contract.json, state.json, log.jsonl (every change, run and refusal), results.tsv, runs/, findings-<worker>.md,
task.md, report.md, work/ (the main worktree, branch research/<tag>) and work-<worker>/ (one per worker). Standard
library only, like chat.py. Everything here runs as the user: the files are not protected from an agent that edits them
by hand; the seal is a check, not a wall."""
import hashlib
import json
import os
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from i18n import say  # noqa: E402

TSV_HEAD = 'n\tcommit\tmetric\tstatus\tseconds\tlines\tby\tdescription\tkind\tidea\tspread\tinfo\n'
NUMBER = r'([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)'
PHASES = ('contract', 'drafting', 'investigation', 'evidence', 'final', 'report', 'closed')
ROLES = ('PROPOSER', 'WORKER', 'REGISTRAR', 'AUDITOR', 'SEARCHER')
S_MAX = 5                 # attempts of one worker without any evidence proposed: then it proposes evidence or redirects
CRASH_MAX = 3             # crashes in a row of one worker: it pauses until the lead resumes it
CURATED_MAX = 60          # committed evidence kept at once (the registrar drops some to add more)
SIMILAR = 0.5             # an idea this close to an earlier one (word trigrams, Jaccard) is refused
VIEW_MAX = 3000           # characters of a role's view; research expand ID opens one record
AUX_KINDS = ('ablation', 'baseline', 'control', 'repeat')
ROUND_MAX = 10            # attempts in one round of phase 2: then results are read, searched on and the lead decides
REPLICA_GAIN = 0.10       # a keep that gains less than this is measured once more before it counts (noise gave 7% on equal code)
IDLE_ASSIGN_MIN = 20      # minutes after an assign with no run of that worker: the run never started
KERNEL = (0, 12, 0)      # written into the state: an older kernel (another install, an MCP server not restarted) refuses it
AUX_BASE, SMOKE_BASE = 100000, 200000   # numbers of evidence and smoke runs: never the same as an attempt's (at most 100000)
NO_HOOKS = str(Path(__file__).resolve().parent / '.no-git-hooks')   # a folder that does not exist: git finds no hooks there
POLICY = {'artifact_runs': 0, 'artifact_max_mb': 0, 'similar': 0.5, 'idea_rules': 1, 'queue_retry_max': 0, 's_max': S_MAX,
          'crash_max': CRASH_MAX, 'hold_max_min': 120, 'wait_minutes': 0, 'log_tail_mb': 64, 'machine_lock': 'machine'}
# R4: artifacts never pruned (0); R5: no cap (0), what is not copied is said; R6: similar ideas refused above 0.5 (0: a warning only),
# idea_rules 0 drops the gap/analogy turn and the three-method rule; R7: a queued run never dropped (0); R10: s_max 0 = off;
# R18: crash_max 0 = never paused; R17: a worker's device hold; R11: research wait until done (0); R20: the log tail read;
# R12: the lock a measure takes ('machine' for this PC, a name per resource, 'none' for a remote evaluator)
GIT_TIMEOUT = int(os.environ.get('CHATROOM_GIT_TIMEOUT') or 1800)   # R19: a worktree add on a big repository took more than 600 s


def _pol(c, key):
    """one limit of the kernel: the contract's policy, else its default"""
    v = (c or {}).get('policy', {}).get(key, POLICY[key])
    try:
        return type(POLICY[key])(v)
    except (TypeError, ValueError):
        return POLICY[key]


SECRET_ENV = ('OPENROUTER_API_KEY', 'ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'GITHUB_TOKEN', 'GH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN')


def phase_name(i):
    """the name of phase i in the room's language"""
    return say(f'kernel.phase.{PHASES[i]}')


def _dir(room):
    return (room.dir / 'research').resolve()          # absolute: git commands run in other folders


def _res(room):
    """H4: what the contract calls the one resource the runs and the holds queue for (--resource; the GPU when it says nothing)"""
    try:
        return _load(room, 'contract.json').get('resource') or 'GPU'
    except ValueError:
        return 'GPU'


def _clip(text, n):
    """H4: a reason cut to n characters says so (an ellipsis), not silently"""
    text = str(text)
    return text if len(text) <= n else text[:n - 1].rstrip() + '…'


def _git(cwd, *args, check=True, ident=None):
    """git with file names unquoted (modèle.py stays modèle.py), none of the repository's hooks (pre-commit, post-commit,
    post-checkout...) and, for the kernel's commits, an identity of its own and no signing"""
    pre = ['-c', 'core.quotepath=false', '-c', f'core.hooksPath={NO_HOOKS}', '-c', 'core.safecrlf=false']
    if args[:1] and args[0] in ('worktree', 'reset', 'checkout', 'submodule'):   # files written byte for byte: no CRLF from core.autocrlf
        pre += ['-c', 'core.autocrlf=false', '-c', 'core.eol=lf']
    if ident:
        pre += ['-c', f'user.name={ident}', '-c', f'user.email={re.sub(r"[^A-Za-z0-9]", "", ident).lower() or "kernel"}@chatroom.invalid',
                '-c', 'commit.gpgsign=false', '-c', 'tag.gpgsign=false']
    try:
        r = subprocess.run(['git', *pre, *args], cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ValueError(say('kernel._git.git_ran_over_s', args=' '.join(args)))
    out = (r.stdout + r.stderr).decode('utf-8', errors='replace').strip()
    if check and r.returncode != 0:
        raise ValueError(say('kernel._git.git_failed', args=' '.join(args), out=out[:400]))
    return out


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _shas(path):
    """the SHA-256 of a file as on disk, with LF and with CRLF endings: a stamp from any of them is this file"""
    data = Path(path).read_bytes()
    lf = data.replace(b'\r\n', b'\n')
    return {hashlib.sha256(x).hexdigest() for x in (data, lf, lf.replace(b'\n', b'\r\n'))}


def _seal_holds(work, rel, want):
    """a sealed file is unchanged: its git blob id matches the one sealed (as on disk, or after the line-ending
    conversion git would apply); a 64-character seal is the SHA-256 of the bytes, from a contract before blob ids"""
    path = Path(work) / rel
    if not path.is_file():
        return False
    if len(want) == 64:
        data = path.read_bytes()
        lf = data.replace(b'\r\n', b'\n')
        return want in (hashlib.sha256(data).hexdigest(), hashlib.sha256(lf).hexdigest(),
                        hashlib.sha256(lf.replace(b'\n', b'\r\n')).hexdigest())
    # blob ids computed here, not by git: the `-text` that _no_eol writes would switch off git's own CRLF conversion
    data = path.read_bytes()
    lf = data.replace(b'\r\n', b'\n')
    algo = hashlib.sha1 if len(want) == 40 else hashlib.sha256
    return want in {algo(b'blob %d\0' % len(x) + x).hexdigest() for x in (data, lf, lf.replace(b'\n', b'\r\n'))}


def _no_eol(top, rels):
    """K14: a sealed file is never converted by git (core.autocrlf, a .gitattributes of the project): `-text` for it in the
    repository's info/attributes, so the sha sealed is the sha on disk on every machine. Nothing tracked is touched; a failure
    to write is not fatal (the seal check still reads both endings)"""
    try:
        path = Path(_git(top, 'rev-parse', '--git-path', 'info/attributes'))
        path = path if path.is_absolute() else Path(top) / path
        have = path.read_text(encoding='utf-8') if path.is_file() else ''
        new = [line for line in (f'"/{r}" -text' if ' ' in r else f'/{r} -text' for r in rels) if line not in have.splitlines()]
        if new:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'a', encoding='utf-8', newline='\n') as f:
                f.write(('' if not have or have.endswith('\n') else '\n') + '\n'.join(new) + '\n')
    except (OSError, ValueError):
        pass


def _load(room, name):
    """a research file, read with the retries a file being replaced needs on Windows"""
    from chat import read_json
    path = _dir(room) / name
    if not path.is_file():
        raise ValueError(say('kernel._load.no_research_in_this'))
    return read_json(path, {})


def _write(room, name, data):
    from chat import write_atomic
    write_atomic(_dir(room) / name, json.dumps(data, indent=1, ensure_ascii=False))


def _save(room, name, data):
    """a whole file written under the room's lock"""
    room.locked(lambda: _write(room, name, data))


def _log(room, by, action, detail, ok=True):
    """one line per change of the research, refused ones too: who, what, and why not"""
    line = json.dumps({'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'by': by, 'action': action, 'ok': ok, 'detail': detail},
                      ensure_ascii=False)
    with open(_dir(room) / 'log.jsonl', 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    try:                                                  # the room's events too: a refusal seen seven times is a rule to change
        from chat import note_event
        what = detail.get('refused') if isinstance(detail, dict) and not ok else ''
        note_event(room, 'kernel' if ok else 'refusal', action if ok else f'research:{action}', by or '', detail=what or '')
    except Exception:
        pass


def _old_rows(c):
    """the attempts of a first-kernel research, from its results.tsv (n, commit, metric, status, seconds, lines, by, desc)"""
    path = Path(c['work']).parent / 'results.tsv'
    rows = []
    try:
        for line in path.read_text(encoding='utf-8').splitlines()[1:]:
            f = line.split('\t')
            if len(f) >= 8 and f[0].isdigit():
                rows.append({'n': int(f[0]), 'worker': '_main', 'commit': f[1], 'metric': float(f[2]) if f[2] else None,
                             'status': f[3], 'kind': 'attempt', 'idea': None, 'state': 'committed', 'parent_n': None,
                             'desc': f[7], 'lines': f[5], 'ts': 0})
    except (OSError, ValueError):
        pass
    return rows


def _migrate(c, st):
    """a state written by the first kernel (one worker, no phases) read as the current one, its runs and baseline included"""
    st.setdefault('phase', 2)
    st.setdefault('pending', None)
    if 'workers' not in st:
        st['workers'] = {'_main': {'work': c['work'], 'branch': c['branch'], 'head': st.get('head', c['base_commit']),
                                   'best': st.get('best'), 'since_evidence': 0, 'crashes': 0, 'paused': False,
                                   'programs': [], 'idea': None, 'type': 'explorer', 'parent': 'base'}}
        old = _old_rows(c)
        st.setdefault('attempts', old)
        first_keep = next((a for a in old if a['status'] == 'keep'), None)
        if first_keep and 'baseline' not in st:
            st['baseline'] = {'n': first_keep['n'], 'commit': first_keep['commit'], 'metric': first_keep['metric']}
    st.setdefault('best', None)
    if st['best'] is not None:
        st['best'].setdefault('worker', '_main')
    st.setdefault('baseline', st.get('best'))          # a first-kernel research with a best already has its baseline
    for key, default in (('ideas', []), ('evidence', []), ('history', []), ('gaps', []), ('verdicts', []),
                         ('attempts', []), ('assigns', []), ('conclusions', {}), ('direction', {}), ('aux', 0),
                         ('next_mode', 'gap'), ('final', None), ('seq', {'I': 0, 'E': 0}), ('protocol', None)):
        st.setdefault(key, default)
    return st


def _edit(room, fn):
    """read, change and write the research state under the room's lock: fn(contract, state) changes it in place and
    returns a value; nothing a long run computed overwrites what others wrote meanwhile"""
    def run():
        c = _load(room, 'contract.json')
        st = _migrate(c, _load(room, 'state.json'))
        if tuple(st.get('kernel') or (0,)) > KERNEL:
            raise ValueError(say('kernel.run.this_research_is_run', map='.'.join(map(str, st['kernel'])), map_='.'.join(map(str, KERNEL)), resolve=Path(__file__).resolve()))
        st['kernel'] = list(KERNEL)
        out = fn(c, st)
        _write(room, 'state.json', st)
        return out
    return room.locked(run)


def _check_kernel(room):
    """refuse before any git work when the state was written by a newer kernel"""
    try:
        k = tuple(_load(room, 'state.json').get('kernel') or (0,))
    except ValueError:
        return
    if k > KERNEL:
        raise ValueError(say('kernel._check_kernel.this_research_is_run', map='.'.join(map(str, k)), map_='.'.join(map(str, KERNEL)), resolve=Path(__file__).resolve()))


def _state(room):
    c = _load(room, 'contract.json')
    return c, _migrate(c, _load(room, 'state.json'))


def max_run_seconds(c):
    """the longest one evaluate call can take: the build, then every repeated measure at its limit, plus the git work"""
    build = (c.get('build_s') or 2 * c['budget_s']) if c.get('build') else 0
    measure = 2 * c['budget_s'] * max(1, int(c.get('repeats') or 1))
    return build + 2 * measure + 2 * c['budget_s'] + 120     # R15: a keep near the best is measured again (replica) and paired: a live run was killed


def _build_env(room, c):
    """one build folder for every worktree of the research (contract --build-dir), outside them, at a path that never
    changes: CMake and ninja keep absolute paths, so sources and build tree inside each worktree rebuilt everything for each
    worker (22 minutes) and for the final (16). The contract's build script puts both in CHATROOM_BUILD_DIR, and a run only
    recompiles what its patch changed. The runs are one at a time, so nobody shares it at the same moment"""
    if not c.get('build_dir'):
        return {}
    Path(c['build_dir']).mkdir(parents=True, exist_ok=True)
    return {'CHATROOM_BUILD_DIR': c['build_dir']}


def _build_dir(room, value):
    """the contract's build folder: a path, or `shared` for one beside the worktrees; '' for none"""
    if not value or value == 'off':
        return ''
    return str((_dir(room) / 'build-shared') if value == 'shared' else Path(value).resolve())


def _env(**extra):
    """the environment a build or an evaluator gets: the user's, without the keys of model providers and code hosts"""
    from chat import user_env                             # the kernel runs in the plugin's uv env: `python` in a build must be the user's
    env = {k: v for k, v in user_env().items() if k not in SECRET_ENV}
    env.pop('CHATROOM_RESULT', None)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def resolved_python():
    """the interpreter `python` is for a contract command: what the room's environment (no plugin venv) resolves it to"""
    path = next((v for k, v in _env().items() if k.upper() == 'PATH'), '')
    return shutil.which('python', path=path) or say('kernel.word.python_not_found')


def _submodules(work):
    """a worktree gets the repository's submodules too (CUTLASS, third-party kernels...): '' or a warning"""
    if not (Path(work) / '.gitmodules').is_file():
        return ''
    out = _git(work, 'submodule', 'update', '--init', '--recursive', check=False)
    return '' if 'fatal' not in out.lower() and 'error' not in out.lower() else say('kernel.word.submodules', out=out[:200])


def parse_guards(text):
    """--guard prefill_tps:max:3%,vram_mb:min:200,peak_mb:min:abs=9000 -> [{name, direction, tol}]: a secondary number the
    evaluator prints ("NAME: value") on every measure; its median may not be worse than the baseline's by more than tol, or
    (tol abs=X) than X itself. text: one string or the list of every --guard given"""
    if isinstance(text, (list, tuple)):
        text = ','.join(x or '' for x in text)
    out = []
    for item in [x.strip() for x in (text or '').split(',') if x.strip()]:
        m = re.fullmatch(r'([A-Za-z0-9_.-]+):(min|max):(\d+(?:\.\d+)?%?|abs=-?\d+(?:\.\d+)?)', item)
        if not m:
            raise ValueError(say('kernel.parse_guards.guard_name_min_max', v1=repr(item)))
        out.append({'name': m.group(1), 'direction': m.group(2), 'tol': m.group(3)})
    return out


def merge_guards(old, text):
    """amend --guard: the given ones are added or replace the one of the same name, NAME:off removes one, the others stay
    (one --guard once replaced the whole list without a word)"""
    if isinstance(text, (list, tuple)):
        text = ','.join(x or '' for x in text)
    items = [x.strip() for x in (text or '').split(',') if x.strip()]
    off = [x[:-4] for x in items if x.endswith(':off')]
    missing = [n for n in off if n not in [g['name'] for g in old]]
    if missing:
        raise ValueError(say('kernel.merge_guards.no_guard', names=', '.join(missing), have=_guards_text(old)))
    new = {g['name']: g for g in parse_guards([x for x in items if not x.endswith(':off')])}
    kept = [new.pop(g['name'], g) for g in old if g['name'] not in off]
    return kept + list(new.values())


def _guard_limit(g, base):
    """the value a guard's median may not pass: the absolute one, or the baseline's moved by the tolerance; None when
    the guard is relative and the baseline never measured it"""
    if g['tol'].startswith('abs='):
        return float(g['tol'][4:])
    if base is None:
        return None
    tol = abs(base) * float(g['tol'][:-1]) / 100 if g['tol'].endswith('%') else float(g['tol'])
    return base + tol if g['direction'] == 'min' else base - tol


def _guard_broken(g, value, base):
    """value is worse than the guard's limit (see _guard_limit)"""
    limit = _guard_limit(g, base)
    return limit is not None and (value > limit if g['direction'] == 'min' else value < limit)


def _guard_line(g, base):
    """one guard as status shows it: `mem <= 25` (the limit), with the baseline it came from when relative"""
    limit = _guard_limit(g, base)
    if limit is None:
        return f"{g['name']} {g['direction']} {g['tol']} ({say('kernel.status.guard_no_baseline')})"
    rel = '' if g['tol'].startswith('abs=') else f" (baseline {format(base, '.6g')} {g['tol']})"
    return f"{g['name']} {'<=' if g['direction'] == 'min' else '>='} {format(limit, '.6g')}{rel}"


def _guards_text(guards):
    """the contract's guards as one line: name direction tolerance"""
    return ', '.join(f"{g['name']} {g['direction']} {g['tol']}" for g in guards) or say('kernel.word.none')


def _rel(top, f):
    p = Path(f)
    return (p if not p.is_absolute() else p.resolve().relative_to(top)).as_posix()


def _role_of(c, name):
    for role, names in c.get('roles', {}).items():
        if name in names:
            return role
    return None


def _need(room, c, name, *roles):
    """a command for these roles (and always for the lead and the user); without roles assigned in the room, anyone"""
    if name in room.user_names():
        return
    if not c.get('roles'):
        return
    have = _role_of(c, name)
    if have not in roles:
        raise ValueError(say('kernel._need.is_this_is_for', name=name, v2=have or say('kernel.word.no_role'), roles=say('kernel.word.or').join(roles)))


def _not_worse(c, value, than):
    """value is at most the contract's minimal gain worse than than (a fix keeps a correction that costs nothing)"""
    gain = str(c.get('min_gain') or '0')
    margin = abs(than) * float(gain[:-1]) / 100 if gain.endswith('%') else float(gain)
    return value <= than + margin if c['direction'] == 'min' else value >= than - margin


def _better(c, value, than):
    """value beats than by more than the contract's minimal gain (absolute, or relative when it ends with %)"""
    if than is None:
        return True
    gain = str(c.get('min_gain') or '0')
    margin = abs(than) * float(gain[:-1]) / 100 if gain.endswith('%') else float(gain)
    return value < than - margin if c['direction'] == 'min' else value > than + margin


# ---------------------------------------------------------------------------------------------------------- contract
def init(room, by, program, evaluate, metric, direction='min', budget_min=5.0, max_evals=100, repo='.', sealed=(), tag=None,
         result_file=False, keep=(), draft=False, final=None, build=None, build_min=None, repeats=1, min_gain=None, guards=None,
         provenance=False, precheck=None, build_dir=None, final_dry=None, round_max=None, artifacts=None, resource=None, info=None, reference=None):
    """the lead or the user writes the contract: which file changes, how it is built and evaluated, what is sealed, the
    budget, how noise is handled. --draft starts at phase 1 (the evaluator is still being written, sealed later)"""
    if by not in room.user_names():
        raise ValueError(say('kernel.init.only_the_lead_or'))
    if (_dir(room) / 'contract.json').exists():
        raise ValueError(say('kernel.init.this_room_already_has', v1=_dir(room) / "contract.json"))
    if direction not in ('min', 'max'):
        raise ValueError(say('kernel.init.direction_is_min_lower'))
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', metric or ''):
        raise ValueError(say('kernel.init.metric_is_the_name'))
    if not (0 < float(budget_min) <= 1440):
        raise ValueError(say('kernel.init.budget_min_the_minutes'))
    if not (1 <= int(max_evals) <= 100000):
        raise ValueError(say('kernel.init.max_evals_how_many'))
    if not (1 <= int(repeats or 1) <= 50):
        raise ValueError(say('kernel.init.repeats_how_many_times'))
    if min_gain is not None and not re.fullmatch(r'\d+(\.\d+)?%?', str(min_gain)):
        raise ValueError(say('kernel.init.min_gain_a_number'))
    if build_min is not None and not (0 < float(build_min) <= 1440):
        raise ValueError(say('kernel.init.build_min_the_minutes'))
    if resource is not None and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _.-]{0,23}', str(resource).strip()):
        raise ValueError(say('kernel.init.resource_name'))
    info_names = _info_check(info, reference)
    guards = parse_guards(guards)
    task = _dir(room) / 'task.md'
    if not task.is_file() or not task.read_text(encoding='utf-8', errors='replace').strip():
        raise ValueError(say('kernel.init.write_the_contract_first', task=task))
    top = Path(_git(repo, 'rev-parse', '--show-toplevel')).resolve()
    if _git(top, 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError(say('kernel.init.has_uncommitted_changes_commit', top=top))
    rel_prog = _rel(top, program)
    if not (top / rel_prog).is_file() or not _git(top, 'ls-files', '--', rel_prog):
        raise ValueError(say('kernel.init.is_not_a_tracked', rel_prog=rel_prog, top=top))
    seals = {}
    for f in sealed:
        rel = _rel(top, f)
        if rel == rel_prog:
            raise ValueError(say('kernel.init.is_the_program_it', rel=rel))
        if not (top / rel).is_file():
            raise ValueError(say('kernel.init.is_not_a_file', rel=rel))
        if not _git(top, 'ls-files', '--', rel):
            raise ValueError(say('kernel.init.sealed_file_is_not', rel=rel, top=top))
        seals[rel] = _git(top, 'rev-parse', f'HEAD:{rel}')
    if not draft and not evaluate:
        raise ValueError(say('kernel.init.evaluate_is_needed_or'))
    keep = [k.strip().replace('\\', '/').strip('/') + '/' for k in keep if k.strip().strip('/.')]
    if any(k.split('/')[0] in ('..', '.git') or k == rel_prog + '/' for k in keep):
        raise ValueError(say('kernel.init.keep_names_folders_inside'))
    artifacts = _artifact_paths(artifacts)
    tag = tag or time.strftime('r%m%d-%H%M')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', tag):
        raise ValueError(say('kernel.init.tag_letters_digits_dot'))
    branch = f'research/{tag}'
    if _git(top, 'branch', '--list', branch):
        raise ValueError(say('kernel.init.the_branch_already_exists', branch=branch))
    d = _dir(room)
    work = d / 'work'
    if work.exists():
        raise ValueError(say('kernel.init.already_exists_a_research', work=work))
    (d / 'runs').mkdir(parents=True, exist_ok=True)
    _no_eol(top, seals)                                    # before the worktree is written: its sealed files come out as the repository has them
    _git(top, 'worktree', 'add', '-b', branch, str(work), 'HEAD')   # its own folder: the user's checkout is never touched
    subs = _submodules(work)
    try:                                                  # a room inside the project: out of the user's git status and git add
        inside = Path(room.dir).resolve().relative_to(top).as_posix()
        exclude = Path(_git(top, 'rev-parse', '--git-path', 'info/exclude'))
        exclude = exclude if exclude.is_absolute() else top / exclude
        if f'/{inside}/' not in (exclude.read_text(encoding='utf-8') if exclude.is_file() else ''):
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with open(exclude, 'a', encoding='utf-8') as f:
                f.write(f'\n/{inside}/\n')
    except ValueError:
        pass
    base = _git(work, 'rev-parse', 'HEAD')
    contract = {'program': rel_prog, 'evaluate': evaluate or '', 'metric': metric, 'direction': direction,
                'budget_s': max(1, int(float(budget_min) * 60)), 'max_evals': int(max_evals), 'repo': str(top), 'work': str(work),
                'branch': branch, 'tag': tag, 'base_commit': base, 'sealed': seals, 'by': by,
                'metric_source': 'file' if result_file else 'output', 'keep': keep, 'final': final or '',
                'build': build or '', 'build_s': max(1, int(float(build_min) * 60)) if build_min else 0,
                'repeats': int(repeats or 1), 'min_gain': str(min_gain) if min_gain is not None else '', 'roles': {}, 'guards': guards, 'provenance': bool(provenance),
                'precheck': precheck or '', 'build_dir': _build_dir(room, build_dir), 'final_dry': final_dry or '', 'task_sha': _sha(task), 'created': time.strftime('%Y-%m-%d %H:%M:%S'),
                'round_max': int(round_max or ROUND_MAX), 'artifacts': artifacts, 'resource': (resource or '').strip(),
                **({'info': info_names} if info_names is not None else {}), **({'reference': reference} if reference else {})}
    _save(room, 'contract.json', contract)
    st = _migrate(contract, {'evals': 0, 'best': None, 'head': base, 'pending': None, 'phase': 1 if draft else 2})
    _save(room, 'state.json', st)
    (d / 'results.tsv').write_text(TSV_HEAD, encoding='utf-8')
    _log(room, by, 'init', {'program': rel_prog, 'phase': st['phase'], 'task_sha': contract['task_sha'], 'contract': contract})
    noise = (say('kernel.init.median_of_measures', repeats=contract['repeats']) if contract['repeats'] > 1 else '') + \
            (say('kernel.init.a_keep_must_beat', min_gain=contract['min_gain']) if contract['min_gain'] else '') + \
            (say('kernel.init.guards_median_vs_baseline', v1=', '.join(g['name'] + ' ' + g['direction'] + ' ' + g['tol'] for g in guards)) if guards else '')
    return (say('kernel.init.research_open_at_phase', tag=tag, phase=st['phase'], PHASES=phase_name(st['phase']), rel_prog=rel_prog, work=work, branch=branch) + (say('kernel.init.build', build=build) if build else '') + (say('kernel.init.evaluator', evaluate=evaluate) if evaluate else say('kernel.init.evaluator_to_be_written'))
            + say('kernel.init.metric_is_better_read', metric=metric, v2=say('prompt.lower') if direction == 'min' else say('prompt.higher'), v3=say('kernel.word.from_result_file') if result_file else say('kernel.word.from_output_once'), noise=noise, budget_s=contract['budget_s'], max_evals=max_evals) + (say('kernel.init.sealed', seals=', '.join(seals)) if seals else '')
            + (say('kernel.init.kept_untouched_data', keep=', '.join(keep)) if keep else '')
            + (say('kernel.init.a_build_may_take', v1=contract['build_s'] or 2 * contract['budget_s']) if build else '')
            + (say('kernel.init.warning_the_build_output')
               if build and not keep else '') + subs
            + say('kernel.init.one_evaluate_call_can', max_run_seconds=max_run_seconds(contract))
            + say('kernel.init.budget_rule', budget_s=contract['budget_s'], kill=2 * contract['budget_s'], round=contract['round_max'])
            + (say('kernel.init.info', names=', '.join(info_names), reference=(', ' + say('kernel.amend.reference', name=reference)) if reference else '') if info_names else '')
            + (say('kernel.init.phase_write_and_smoke') if draft else say('kernel.init.the_first_run_is')))


def _info_check(info, reference, have=()):
    """K2b, for init and amend: --info as a clean list of names (None when not given), --reference checked to be one of
    the info names the contract will have (the new ones, else the ones it has)"""
    names = None
    if info is not None:
        names = [x.strip() for x in ','.join(info if isinstance(info, (list, tuple)) else [info]).split(',') if x.strip()]
        bad = [x for x in names if not re.fullmatch(r'[A-Za-z0-9_.-]+', x)]
        if bad:
            raise ValueError(say('kernel.amend.info_names', names=', '.join(bad)))
    if reference and reference not in (have if names is None else names):
        raise ValueError(say('kernel.amend.reference_not_info', name=reference))
    return names


def amend(room, by, evaluate=None, budget_min=None, max_evals=None, result_file=None, build=None, build_min=None,
          repeats=None, min_gain=None, final=None, guards=None, reason=None, provenance=None, precheck=None, build_dir=None, final_dry=None,
          artifacts=None, info=None, reference=None, policy=None, keep=None):
    """the lead changes the contract: budgets at any time; what is measured and how only before a baseline is kept (a
    crashed baseline is fixed this way, not by starting over)"""
    if by not in room.user_names():
        raise ValueError(say('kernel.amend.only_the_lead_or'))
    c, st = _state(room)
    said = []
    measured = any(x is not None for x in (evaluate, result_file, build, repeats))
    judged = any(x is not None for x in (min_gain, guards, provenance))   # how runs are judged: later only with a reason
    if measured and st['best'] is not None:
        raise ValueError(say('kernel.amend.how_runs_are_measured'))
    if judged and st['best'] is not None and not (reason or '').strip():
        raise ValueError(say('kernel.word.amend_needs_reason'))
    if guards is not None and st['best'] is not None:
        measured_g = (st.get('baseline') or {}).get('guards') or {}
        new = [g['name'] for g in merge_guards(c.get('guards', []), guards) if g['name'] not in measured_g and not g['tol'].startswith('abs=')]   # an absolute limit needs no baseline value
        if new:
            raise ValueError(say('kernel.word.guard_not_in_baseline', names=', '.join(new)))
    names = _info_check(info, reference, c.get('info', []))
    if info is not None:                                  # numbers the evaluator prints, recorded and shown, never judged
        c['info'] = names
        said.append(say('kernel.amend.info', names=', '.join(names) or say('kernel.word.none')))
    if reference is not None:                             # the info number that is the reference arm measured in every run
        c['reference'] = reference
        said.append(say('kernel.amend.reference', name=reference or say('kernel.word.none')))
    for key, value, label in (('evaluate', evaluate, say('kernel.word.evaluator')), ('build', build, say('kernel.word.build')), ('final', final, say('kernel.word.final_evaluator'))):
        if value is not None:
            c[key] = value
            said.append(f'{label} `{value}`')
    if result_file is not None:
        c['metric_source'] = 'file' if result_file else 'output'
        said.append(say('kernel.amend.metric_from', v1=say('kernel.word.result_file') if result_file else say('kernel.word.output')))
    if repeats is not None:
        if not (1 <= int(repeats) <= 50):
            raise ValueError(say('kernel.amend.repeats_to'))
        c['repeats'] = int(repeats)
        said.append(say('kernel.amend.median_of_measures', repeats=repeats))
    if guards is not None:
        old_guards, c['guards'] = c.get('guards', []), merge_guards(c.get('guards', []), guards)
        said.append(say('kernel.word.guards_changed', old=_guards_text(old_guards), new=_guards_text(c['guards'])))
    if min_gain is not None:
        if not re.fullmatch(r'\d+(\.\d+)?%?', str(min_gain)):
            raise ValueError(say('kernel.amend.min_gain_a_number'))
        c['min_gain'] = str(min_gain)
        said.append(say('kernel.amend.minimal_gain', min_gain=min_gain))
    if budget_min is not None:
        if not (0 < float(budget_min) <= 1440):
            raise ValueError(say('kernel.amend.budget_min_more_than'))
        c['budget_s'] = max(1, int(float(budget_min) * 60))
        said.append(say('kernel.amend.s_per_run', budget_s=c['budget_s']))
    if build_min is not None:
        if not (0 < float(build_min) <= 1440):
            raise ValueError(say('kernel.amend.build_min_more_than'))
        c['build_s'] = max(1, int(float(build_min) * 60))
        said.append(say('kernel.amend.s_per_build', build_s=c['build_s']))
    if max_evals is not None:
        if not (st['evals'] < int(max_evals) <= 100000):
            raise ValueError(say('kernel.amend.max_evals_must_be', evals=st['evals']))
        c['max_evals'] = int(max_evals)
        said.append(say('kernel.amend.runs_in_all', max_evals=max_evals))
    if provenance is not None:
        c['provenance'] = bool(provenance)
        said.append(say('kernel.word.provenance_on') if provenance else say('kernel.word.provenance_off'))
    if precheck is not None:                              # a machine check before each run: never judges a run, so at any time
        c['precheck'] = precheck.strip()
        said.append(say('kernel.precheck.set', cmd=c['precheck'] or '-'))
    if final_dry is not None:                             # it only checks the final can start: at any time
        c['final_dry'] = final_dry.strip()
        said.append(say('kernel.final_dry.set', cmd=c['final_dry'] or '-'))
    if policy:                                            # N12: the kernel's limits, in the contract; a limit never judges a run, so at any time
        for pair in policy:
            k, sep, v = str(pair).partition('=')
            if not sep or k not in POLICY:
                raise ValueError(say('kernel.policy.bad', pair=pair, keys=', '.join(POLICY)))
            try:
                val = type(POLICY[k])(v)
            except ValueError:
                raise ValueError(say('kernel.policy.bad', pair=pair, keys=', '.join(POLICY)))
            if (k == 'log_tail_mb' and val < 1) or (k == 'similar' and not 0 <= val <= 1) or (k != 'machine_lock' and isinstance(val, (int, float)) and val < 0) \
                    or (k == 'machine_lock' and not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', val)):   # L6
                raise ValueError(say('kernel.policy.bad', pair=pair, keys=', '.join(POLICY)))
            c.setdefault('policy', {})[k] = val
        said.append(say('kernel.policy.set', spec=json.dumps(c['policy'], ensure_ascii=False)))
    if keep is not None:                                  # R14: data folders the clean before and after each run leaves alone; at any time
        new = [k.strip().replace('\\', '/').strip('/') + '/' for k in keep if k.strip().strip('/.')]
        if any(k.split('/')[0] in ('..', '.git') or k == c['program'] + '/' for k in new):
            raise ValueError(say('kernel.init.keep_names_folders_inside'))
        c['keep'] = sorted(set(c.get('keep', [])) | set(new))
        said.append(say('kernel.policy.keep', keep=', '.join(c['keep'])))
    if artifacts is not None:                             # what is copied after a run never judges it: at any time
        c['artifacts'] = _artifact_paths(artifacts)
        said.append(say('kernel.artifacts.set', paths=', '.join(c['artifacts']) or '-'))
    if build_dir is not None:                             # where the build lives never judges a run: at any time
        c['build_dir'] = _build_dir(room, build_dir)
        said.append(say('kernel.build_dir.set', path=c['build_dir'] or '-'))
    if not said:
        raise ValueError(say('kernel.amend.research_amend_evaluate_build'))
    _save(room, 'contract.json', c)
    if judged and st['best'] is not None:                  # the runs before were judged with the old rule: the report says so
        rec = {'by': by, 'ts': time.strftime('%Y-%m-%d %H:%M'), 'after_run': st['evals'], 'what': ', '.join(said), 'reason': reason.strip()}
        _edit(room, lambda c2, s2: s2.setdefault('amends', []).append(rec))
    if measured:
        _edit(room, lambda c2, s2: s2.update(protocol=None))   # the next baseline (or smoke) records the protocol anew
    _log(room, by, 'amend', {'changes': said, 'reason': reason})
    return say('kernel.amend.research_contract_changed_by', tag=c['tag'], by=by) + ', '.join(said)


def roles(room, by, pairs):
    """the lead names who plays which research role: PROPOSER=P WORKER=W1,W2 REGISTRAR=R AUDITOR=A SEARCHER=S1,S2"""
    if by not in room.user_names():
        raise ValueError(say('kernel.roles.only_the_lead_or'))
    c, _ = _state(room)
    out = dict(c.get('roles', {}))
    for pair in pairs:
        role, _, names = pair.partition('=')
        role = role.strip().upper()
        if role not in ROLES:
            raise ValueError(say('kernel.roles.unknown_role_one_of', role=role, ROLES=", ".join(ROLES)))
        out[role] = [n.strip() for n in names.split(',') if n.strip()]
    seen = {}
    for role, names in out.items():
        for n in names:
            if n in seen and seen[n] != role:
                raise ValueError(say('kernel.roles.cannot_be_both_and', n=n, seen=seen[n], role=role))
            seen[n] = role
    c['roles'] = out
    _save(room, 'contract.json', c)
    _log(room, by, 'roles', out)
    return say('kernel.roles.research_roles') + '; '.join(f"{r} {', '.join(n)}" for r, n in out.items() if n)


# ---------------------------------------------------------------------------------------------------------- worktrees
def _check_work(c, wk):
    """the worktree is there and is this worker's own (its top folder and branch), so no git command ever lands in the
    user's checkout"""
    work = Path(wk['work'])
    if not work.is_dir():
        raise ValueError(say('kernel._check_work.the_research_worktree_is', work=work))
    top = _git(work, 'rev-parse', '--show-toplevel', check=False)
    if not top or Path(top).resolve() != work.resolve():
        raise ValueError(say('kernel._check_work.is_not_the_research', work=work, v2=top or say('kernel.word.nothing')))
    branch = _git(work, 'rev-parse', '--abbrev-ref', 'HEAD', check=False)
    if branch != wk['branch']:
        raise ValueError(say('kernel._check_work.the_research_worktree_is2', branch=branch, branch_=wk['branch']))
    return work


def _clean(work, c):
    """remove every untracked or ignored file but the kept data folders; never stops a run: a file still held by a
    leftover process (Windows) is reported, not fatal"""
    excl = [x for k in c.get('keep', []) for x in ('-e', '/' + k)]
    gone = _git(work, 'clean', '-nffdx', *excl, check=False)   # R14: what it is about to remove, written down first
    if gone.strip():
        try:
            with open(Path(c.get('work') or work).parent / 'runs' / 'cleaned.log', 'a', encoding='utf-8') as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {work}\n{gone}\n")
        except OSError:
            pass
    args = ['clean', '-ffdxq'] + excl
    out = _git(work, *args, check=False)
    if (Path(work) / '.gitmodules').is_file():         # nothing a run leaves inside a submodule reaches the next one
        sm = _git(work, 'submodule', 'foreach', '--quiet', '--recursive', 'git reset -q --hard && git clean -ffdxq', check=False)
        out += sm if 'failed to remove' in sm or 'fatal' in sm else ''
    return out if 'failed to remove' in out or 'error' in out.lower() else ''


def _excludes(work, c):
    """pathspecs that keep the data folders out of add and stash. An ignored folder is out anyway, and naming it makes
    git 2.53 exit 1 ('The following paths are ignored by one of your .gitignore files')"""
    keep = c.get('keep') or []
    if not keep:
        return []
    r = subprocess.run(['git', 'check-ignore', *keep], cwd=work, capture_output=True, stdin=subprocess.DEVNULL)
    ignored = {x.strip().rstrip('/') for x in r.stdout.decode('utf-8', errors='replace').splitlines()}
    return [f':(exclude){k}' for k in keep if k.rstrip('/') not in ignored]


def _commit_of(c, ref):
    """the commit of base, best (global), att-N, or a worker's best"""
    main = Path(c['work'])
    if ref in (None, '', 'base'):
        return c['base_commit']
    m = re.fullmatch(r'att-(\d+)', ref)
    if m:
        return _git(main, 'rev-list', '-n', '1', f"{c['branch']}/att-{m.group(1)}")
    return _git(main, 'rev-parse', ref)


def _round(st):
    """the open round of phase 2, or None"""
    r = (st.get('rounds') or [None])[-1]
    return r if r and not r.get('closed') else None


def stage(st, r):
    """where a round is: 1-2 analyse and search the web (no run yet), 3 tests, 4-6 read the results, search again, decide"""
    done = st['evals'] - r['start']
    return say('kernel.round.stage_start') if done <= 0 else say('kernel.round.stage_test', n=done, max=r['max']) if done < r['max'] \
        else say('kernel.round.stage_end')


def round_open(room, by, max_runs=None, goal=''):
    """the lead opens a round: a few short runs on the ideas of this round, then results, search, decision"""
    if by not in room.user_names():
        raise ValueError(say('kernel.round.only_lead'))
    c, st = _state(room)
    if st['phase'] != 2:
        raise ValueError(say('kernel.assign.cycles_are_assigned_in', phase=st['phase'], PHASES=phase_name(st['phase'])))
    if _round(st):
        raise ValueError(say('kernel.round.still_open', k=_round(st)['k']))
    m = int(max_runs or c.get('round_max') or ROUND_MAX)
    if not 1 <= m <= 50:
        raise ValueError(say('kernel.round.max_range'))
    r = {'k': len(st.get('rounds') or []) + 1, 'max': m, 'goal': ' '.join((goal or '').split())[:200], 'start': st['evals'],
         'opened': time.time(), 'closed': None}
    _edit(room, lambda c2, s2: s2.setdefault('rounds', []).append(r))
    _log(room, by, 'round', {'open': r['k'], 'max': m, 'goal': r['goal']})
    return say('kernel.round.opened', k=r['k'], max=m, goal=r['goal'] or '-')


def round_close(room, by, decision, text, max_runs=None):
    """the lead closes the round with what it showed and the decision: more (the next round opens) or done (phase 3 may follow)"""
    if by not in room.user_names():
        raise ValueError(say('kernel.round.only_lead'))
    c, st = _state(room)
    r = _round(st)
    if not r:
        raise ValueError(say('kernel.round.no_open'))
    if decision not in ('more', 'done'):
        raise ValueError(say('kernel.round.decision_word'))
    text = ' '.join((text or '').split())
    if len(text) < 30:
        raise ValueError(say('kernel.round.text_short'))
    if st.get('pending'):
        raise ValueError(say('kernel.round.run_going', n=st['pending']['n']))

    def apply(c2, s2):
        s2['rounds'][-1].update(closed=time.time(), decision=decision, text=text[:1500], runs=s2['evals'] - r['start'])
    _edit(room, apply)
    _log(room, by, 'round', {'close': r['k'], 'decision': decision, 'text': text[:1500]})
    out = say('kernel.round.closed', k=r['k'], decision=decision, n=st['evals'] - r['start'], text=text[:300])
    return out + ('\n' + round_open(room, by, max_runs or r['max']) if decision == 'more' else say('kernel.round.done_next'))


def relaunch(room):
    """after the session stopped (the network, a crash): who to spawn again, with which prompt, where its line stands"""
    c, st = _state(room)
    out = []
    for role, names in c.get('roles', {}).items():
        for k in names:
            p, w = Path(room.dir) / 'prompts' / f'{k}.md', st['workers'].get(k)
            out.append(f"{k} ({role}): " + (str(p) if p.is_file() else say('kernel.relaunch.no_prompt', k=k))
                       + (f" · {w['work']} @ {str(w.get('head', ''))[:7]}" + (f" · best att-{w['best']['n']}" if w.get('best') else '') if w else ''))
    r = _round(st)
    return '\n'.join(out or [say('kernel.relaunch.no_roles')]) + '\n' + say('kernel.relaunch.tail') + (
        '\n' + say('kernel.round.status', k=r['k'], stage=stage(st, r), goal=r['goal'] or '-') if r else '')


def _caches(c):
    """the CMake caches of the shared build folder (--build-dir), at most three levels down"""
    root = Path(c.get('build_dir') or '')
    if not c.get('build_dir') or not root.is_dir():
        return root, []
    return root, [p for pat in ('CMakeCache.txt', '*/CMakeCache.txt', '*/*/CMakeCache.txt') for p in root.glob(pat)]


def _cache_restore(room, c):
    """a patch with set(... FORCE) leaves its options in the shared cache (att-4 and att-5 built with KleidiAI inside):
    every build starts again from the baseline's cache"""
    snap = _dir(room) / 'cmake-cache'
    root = Path(c.get('build_dir') or '')
    for p in snap.rglob('CMakeCache.txt') if c.get('build_dir') and snap.is_dir() else []:
        dst = root / p.relative_to(snap)
        if dst.parent.is_dir():
            shutil.copyfile(p, dst)


def _cache_save(room, c):
    root, found = _caches(c)
    for p in found:
        dst = _dir(room) / 'cmake-cache' / p.relative_to(root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dst)


def assign(room, by, worker, idea=None, parent='best', kind='explorer', force=False):
    """the lead starts a cycle for a worker: from which state (base, best, att-N) and as an explorer (a fresh agent, one new
    idea) or an optimizer (the same agent, a few refinements). Each worker gets its own worktree and branch; the lead
    chooses the parent, never the idea"""
    if by not in room.user_names():
        raise ValueError(say('kernel.assign.only_the_lead_or'))
    if _state(room)[1].get('wait_go'):
        raise ValueError(say('kernel._seal.waits_for_go'))
    if kind not in ('explorer', 'optimizer'):
        raise ValueError(say('kernel.assign.type_explorer_or_optimizer'))
    _check_kernel(room)
    c, st = _state(room)
    if st['phase'] not in (1, 2):
        raise ValueError(say('kernel.assign.cycles_are_assigned_in', phase=st['phase'], PHASES=phase_name(st['phase'])))
    if st['phase'] == 1 and parent not in (None, '', 'best', 'base'):   # K15: the recon starts from the drafted state, there is no best yet
        raise ValueError(say('kernel.assign.recon_from_base'))
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', worker or ''):
        raise ValueError(say('kernel.assign.a_worker_name_letters'))
    if c.get('roles') and _role_of(c, worker) != 'WORKER':
        raise ValueError(say('kernel.assign.is_not_a_worker', worker=worker))
    if idea and not any(i['id'] == idea and i['status'] in ('accepted', 'tried') for i in st['ideas']):
        raise ValueError(say('kernel.assign.no_accepted_idea', idea=idea))
    parent = parent or 'best'
    if parent == 'best':
        parent = f"att-{st['best']['n']}" if st['best'] else 'base'
    if parent != 'base':
        if not re.fullmatch(r'att-\d+', parent):
            raise ValueError(say('kernel.assign.parent_base_best_or'))
        pa = next((x for x in st['attempts'] if f"att-{x['n']}" == parent), None)
        if not pa or pa['state'] == 'revoked' or pa['status'] != 'keep' or pa['kind'] != 'attempt':
            raise ValueError(say('kernel.assign.cannot_be_a_parent', parent=parent))
    if st.get('pending') and st['pending'].get('worker') in (worker, '_main'):
        if _run_alive(room):
            raise ValueError(say('kernel.assign.has_a_run_in', worker=worker))
        _reconcile(room, c, st)                        # a run cut off half way: recorded as a crash first
        c, st = _state(room)
    family = 'base' if parent in ('base', f"att-{(st.get('baseline') or {}).get('n')}") else _family(st, int(parent[4:]))
    recent = [a['family'] for a in st['assigns'][-4:]]
    if not force and len(recent) == 4 and family != 'base' and len(set(recent + [family])) == 1:
        raise ValueError(say('kernel.assign.the_last_four_cycles', family=family))
    commit = _commit_of(c, parent)
    d = _dir(room)
    work = d / f'work-{worker}'
    branch = f"{c['branch']}-{worker.lower()}"
    fresh = not work.exists()
    saved = ''
    if not fresh:
        _check_work(c, {'work': str(work), 'branch': branch})
        if _git(work, 'status', '--porcelain', '--', '.', *_excludes(work, c), check=False).strip():
            msg = f"chatroom assign {worker} {time.strftime('%Y-%m-%d %H:%M:%S')}"   # never wipe a worker's unsaved edit
            out = _git(work, 'stash', 'push', '-u', '-m', msg, '--', '.', *_excludes(work, c), check=False)
            if msg not in _git(work, 'stash', 'list', check=False):
                raise ValueError(say('kernel.assign.dirty_not_saved', work=work, out=out[:300]))
            saved = say('kernel.assign.saved_in_stash', msg=msg, work=work)
        _git(work, 'reset', '-q', '--hard', commit)
        _clean(work, c)
    else:
        _git(Path(c['repo']), 'worktree', 'add', '-B', branch, str(work), commit)
    subs = _submodules(work)

    def apply(c, st):
        old = st['workers'].get(worker, {})
        best = st.get('baseline')                          # from base, a line competes with the baseline
        if parent != 'base':
            n = int(parent[4:])
            a = next((x for x in st['attempts'] if x['n'] == n), None)
            if a and a.get('metric') is not None and a['state'] != 'revoked':
                best = {'n': n, 'commit': a['commit'], 'metric': a['metric']}
        st['workers'][worker] = {'work': str(work), 'branch': branch, 'head': commit, 'best': best,
                                 'since_evidence': 0, 'crashes': old.get('crashes', 0), 'paused': old.get('paused', False),
                                 'programs': old.get('programs', []),
                                 'deleted': old.get('deleted', []), 'idea': idea, 'type': kind, 'parent': parent}
        st['assigns'].append({'worker': worker, 'parent': parent, 'family': family, 'type': kind, 'idea': idea,
                              'ts': time.time()})
        if idea:
            for i in st['ideas']:
                if i['id'] == idea:
                    i['status'] = 'tried'
    _edit(room, apply)
    _log(room, by, 'assign', {'worker': worker, 'parent': parent, 'type': kind, 'idea': idea})
    keep = c.get('keep') or []
    old = st['workers'].get(worker, {})
    return (say('kernel.assign.cycle_for_from', worker=worker, kind=kind, parent=parent) + (say('kernel.assign.on_idea', idea=idea) if idea else '') + say('kernel.assign.worktree', work=work) + subs + saved
            + (say('kernel.assign.its_own_copies_of', keep=', '.join(keep))
               if keep and fresh else '')
            + (say('kernel.assign.crashes_in_a_row', get=old.get('crashes')) if old.get('crashes') else '')
            + (say('kernel.assign.still_paused_research_resume') + worker if old.get('paused') else ''))


def _family(st, n):
    """the first kept attempt after the baseline in the line an attempt grew from: the family of its approach (lines that
    start from base are families of their own)"""
    seen = set()
    root = (st.get('baseline') or {}).get('n')
    a = next((x for x in st['attempts'] if x['n'] == n), None)
    while a and a.get('parent_n') and a['parent_n'] != root and a['parent_n'] not in seen:
        seen.add(a['parent_n'])
        nxt = next((x for x in st['attempts'] if x['n'] == a['parent_n']), None)
        if not nxt:
            break
        a = nxt
    return f"att-{a['n']}" if a else f'att-{n}'


def _worker(st, name):
    """the worktree record of a worker: its own, or the main one when the research has a single worker"""
    if name in st['workers']:
        return name, st['workers'][name]
    if list(st['workers']) == ['_main'] or (st.get('phase') == 1 and '_main' in st['workers']):   # K15: a recon worker has its own, the drafters keep the shared one
        return '_main', st['workers']['_main']
    raise ValueError(say('kernel._worker.has_no_worktree_the', name=name))


# ---------------------------------------------------------------------------------------------------------- running
def _kill_tree(pid):
    """end a process and everything it started"""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)], capture_output=True, stdin=subprocess.DEVNULL)
    else:
        import signal
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def _run(cmd, cwd, log, limit, env, mode='wb', on_start=None):
    """run a command with its output in a file (never in anyone's context); kill the whole tree past the limit. on_start
    gets the process id, recorded so that a run whose caller was killed can still be stopped"""
    start = time.time()
    with open(log, mode) as out:
        kw = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
        p = subprocess.Popen(cmd, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, **kw)
        if on_start:
            on_start(p.pid)
        try:
            code = p.wait(timeout=limit)
            left = _descendants(p.pid)                    # still alive after the evaluator ended: a server it started
            if left:
                Path(log).with_name(f'pids-{Path(log).stem}.txt').write_text(
                    ''.join(f'{k} {v}\n' for k, v in left.items()), encoding='utf-8')
        except subprocess.TimeoutExpired:
            _kill_tree(p.pid)
            p.wait()
            code = None
    return code, time.time() - start


def _run_alive(room):
    """a live evaluation holds eval.lock with a live owner, within the longest a run can take"""
    from chat import lock_owner_alive
    lock = _dir(room) / 'eval.lock'
    try:
        age = time.time() - float((lock.read_text(errors='replace').split() + ['0', '0'])[1])
        return lock_owner_alive(lock) and age < max_run_seconds(_load(room, 'contract.json')) + 300
    except (OSError, ValueError, KeyError):
        return False


def _lines(stat):
    add = re.search(r'(\d+) insertion', stat or '')
    rem = re.search(r'(\d+) deletion', stat or '')
    return f"+{add.group(1) if add else 0} -{rem.group(1) if rem else 0}"


def _reason(out):
    """the line of a failed run's output that says why it stopped, for the board line: the last Python exception line, else
    the first line that names an error, else the last line. '' when the run printed nothing"""
    lines = [l.strip() for l in (out or '').splitlines() if l.strip() and not l.strip().startswith('File "')]
    py = [l for l in lines if re.match(r'^[\w.]*(Error|Exception)\b', l)]
    named = [l for l in lines if re.search(r'\b(error|exception|assert\w*|fail\w*|fatal|invalid|out of memory|oom|refused|cannot|busy)\b', l, re.I)]
    return ((py[-1:] or named[:1] or lines[-1:]) or [''])[0][:160]


def _row(room, n, commit, value, status, secs, lines, name, desc, kind='attempt', idea='', spread='', info=None):
    path = _dir(room) / 'results.tsv'
    with open(path, encoding='utf-8') as f:
        wide = f.readline().rstrip('\r\n').endswith('\tinfo')        # K2b: a room that began before the column keeps its rows as they were
    with open(path, 'a', encoding='utf-8') as f:
        f.write('\t'.join([str(n), commit, '' if value is None else f'{value:.6g}', status, f'{secs:.0f}', lines, name,
                           ' '.join(desc.split()), kind, idea or '', spread]
                          + ([';'.join(f'{k}={v:.6g}' for k, v in (info or {}).items())] if wide else [])) + '\n')


def _info_of(c, source):
    """the contract's info numbers found in an evaluator's output ("NAME: value", the last one of each): the absolute values
    behind a metric that is a ratio. Recorded and shown with the run, never judged; a missing one is simply not there"""
    out = {}
    for name in c.get('info') or []:
        got = re.findall(rf"^\s*{re.escape(name)}\s*:\s*{NUMBER}\s*$", source or '', re.MULTILINE)
        if got:
            out[name] = float(got[-1])
    return out


def _info_text(info):
    return ', '.join(f"{k} {format(v, '.6g')}" for k, v in (info or {}).items())


def _drift(c, st, info, than):
    """how far the reference arm of this run is from the reference of the attempt it is compared with (a fraction), or None.
    A ratio against a reference that moved between two runs compares two different things"""
    ref = c.get('reference')
    old = next((a.get('info') or {} for a in st['attempts'] if than and a['n'] == than.get('n')), {})
    if not ref or ref not in (info or {}) or not old.get(ref):
        return None
    return (info[ref] - old[ref]) / abs(old[ref])


def _built_mark(d, work):
    """the sha of the program the last kernel build in this worktree compiled"""
    return Path(d) / 'runs' / f'built-{Path(work).name}.sha'


DRIFT_SAY = 0.02          # a reference arm that moved this much since the compared run is said on the run's line


def stop_early(values, repeats, loses):
    """True when more than half of all the repeats already lost one by one: then the median loses whatever comes next.
    Not the median of the first two, which is their mean (att-5, 0.986 and 1.042 against 1.03, was a keep at 1.042)"""
    return sum(1 for v in values if loses(v)) >= repeats // 2 + 1




def _artifact_paths(items):
    """the contract's artifact paths (files or folders the evaluator writes: audio, plots, dumps) as clean relative paths"""
    items = items.split(',') if isinstance(items, str) else (items or [])
    out = [str(i).strip().replace('\\', '/').strip('/') for i in items if str(i).strip().strip('/.')]
    for p in out:
        if re.match(r'^[A-Za-z]:', p) or p.split('/')[0] in ('..', '.git') or '..' in p.split('/'):
            raise ValueError(say('kernel.artifacts.bad', path=p))
    return out


def _keep_artifacts(c, work, d, n, since):
    """after a run: what the evaluator wrote (since its start) in the contract's artifact paths is copied to
    runs/<n>/artifacts, so the next run's overwrite or clean does not lose it. A run already copied is not overwritten
    (a replica); it never fails a run"""
    dest, total = Path(d) / 'runs' / str(n) / 'artifacts', 0
    if not c.get('artifacts') or dest.exists():
        return
    try:
        for rel in c['artifacts']:
            src = Path(work) / rel
            for f in ([src] if src.is_file() else sorted(src.rglob('*')) if src.is_dir() else []):
                if f.is_symlink() or not f.is_file() or f.stat().st_mtime < since - 1:
                    continue
                total += f.stat().st_size
                cap = _pol(c, 'artifact_max_mb') * 1024 * 1024
                if cap and total > cap:                    # R5: said in the run's folder, never silent
                    dest.mkdir(parents=True, exist_ok=True)
                    (dest / 'NOT_COPIED.txt').write_text(f'over artifact_max_mb ({int(cap // 1024 ** 2)} MB) at {f}: this file and the ones after it were not copied; the clean before the next run removes them unless keep names their folder (research amend --keep)\n', encoding='utf-8')
                    return
                to = dest / f.relative_to(work)
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, to)
        keep = {r.split('\t')[0] for r in (Path(d) / 'results.tsv').read_text(encoding='utf-8').splitlines()[1:] if r.split('\t')[3:4] == ['keep']}
        old = sorted((p for p in (Path(d) / 'runs').glob('*/artifacts') if p.parent.name.isdigit()), key=lambda p: p.stat().st_mtime)
        keep_runs = _pol(c, 'artifact_runs')
        for p in old[:-keep_runs] if keep_runs else ():  # R4: 0 (the default) keeps every run's artifacts; N runs: the newest N and every keep
            if p.parent.name not in keep:
                shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass


def _tail(path, mb, start=0):
    """R20: the last mb MB of a log, from byte start on (a training log of hundreds of MB was read whole at every repeat)"""
    try:
        with open(path, 'rb') as f:
            size = f.seek(0, 2)
            f.seek(max(start, size - int(max(1, mb) * 1024 * 1024)))
            return f.read().decode('utf-8', errors='replace')
    except OSError:
        return ''


def _measure(c, work, d, n, env, log, on_start=None, enough=None):
    """_measure_free under the machine's lock: another room's build or test must not run beside a measure"""
    from machine import machine_lock
    since = time.time()
    import contextlib
    name = _pol(c, 'machine_lock')
    with (contextlib.nullcontext() if name == 'none' else machine_lock(f'research run {n} in {work}', name=name)):   # R12: per resource, or none for a remote evaluator
        out = _measure_free(c, work, d, n, env, log, on_start, enough)
    _keep_artifacts(c, work, d, n, since)                 # a crash too: its output is what the failure is read from
    return out


def _measure_free(c, work, d, n, env, log, on_start=None, enough=None):
    """build once (its own limit), then evaluate --repeats times; the median counts. Returns (value, why, secs, spread,
    protocol lines, all output)"""
    secs, text = 0.0, ''
    mark, sha = _built_mark(d, work), _sha(Path(work) / c['program'])
    if not mark.is_file() or mark.read_text(encoding='utf-8').strip() != sha:
        try:                                              # a copied file keeps its old mtime: a new program must look new to the build
            os.utime(Path(work) / c['program'], None)
        except OSError:
            pass
    if c.get('build'):
        mark.unlink(missing_ok=True)                      # a build cut off halfway proves nothing
        code, s = _run(c['build'], work, log, c.get('build_s') or 2 * c['budget_s'], env, on_start=on_start)
        secs += s
        text = _tail(log, _pol(c, 'log_tail_mb'))
        if code == 0:
            mark.write_text(sha, encoding='utf-8')        # the same program next time needs no forced rebuild
        if code != 0:
            return None, (say('kernel._measure.build_over_s_killed', v1=c.get('build_s') or 2 * c['budget_s']) if code is None else
                          say('kernel._measure.build_exit', code=code) + (f': {_reason(text)}' if _reason(text) else '')), secs, '', [], text
    values, protocol, envs, proved, gvals = [], [], [], [], {g['name']: [] for g in c.get('guards', [])}
    c['_env'] = envs                                      # filled as the repeats go: a crash keeps what was printed
    c['_slow'] = 0                                        # the longest single measure: over the budget it is said, over twice it is killed
    wants = _shas(Path(work) / c['program']) if env.get('CHATROOM_PROGRAM_SHA') else set()
    pattern = rf"^\s*{re.escape(c['metric'])}\s*:\s*{NUMBER}\s*$"
    for k in range(c.get('repeats', 1)):
        result = d / 'runs' / f'{n}.result'
        result.unlink(missing_ok=True)
        run_env = dict(env, CHATROOM_REPEAT=str(k + 1))
        if c.get('metric_source') == 'file':
            run_env['CHATROOM_RESULT'] = str(result)
        start = log.stat().st_size if (c.get('build') or k) and log.is_file() else 0
        code, s = _run(c['evaluate'], work, log, 2 * c['budget_s'], run_env, mode='ab' if (c.get('build') or k) else 'wb',
                       on_start=on_start)
        secs += s
        c['_slow'] = max(c['_slow'], s)
        text = _tail(log, _pol(c, 'log_tail_mb'))
        out = _tail(log, _pol(c, 'log_tail_mb'), start)      # A1: this repeat's own output, its last log_tail_mb at most
        for line in re.findall(r'^\s*protocol\s*:\s*(.+?)\s*$', out, re.MULTILINE | re.IGNORECASE):
            if line not in protocol:                          # the same protocol in every repeat counts once
                protocol.append(line)
        for line in re.findall(r'^[ \t]*env[ \t]*:[ \t]*(\S.*?)[ \t]*$', out, re.MULTILINE | re.IGNORECASE):
            envs.append(line[:200])                           # clocks, temperature, load: recorded, never compared
        if code is None:
            return None, say('kernel.word.killed_over', s=2 * c['budget_s']), secs, '', protocol, text
        if code != 0:
            return None, say('kernel.word.exit_code', code=code) + (f': {_reason(out)}' if _reason(out) else ''), secs, '', protocol, text
        built = re.findall(r'^[ \t]*built[ \t]*:[ \t]*([0-9a-fA-F]{8,64})[ \t]*$', out, re.MULTILINE | re.IGNORECASE)
        want = env.get('CHATROOM_PROGRAM_SHA', '')
        bad = [b for b in built if (c.get('provenance') or len(b) == 64) and not any(w.startswith(b.lower()) for w in wants)]
        if want and bad:
            return None, say('kernel.word.built_other', built=bad[0], want=want[:12]), secs, '', protocol, text
        label = re.findall(r'^[ \t]*built[ \t]*:[ \t]*(\S+)[ \t]*$', out, re.MULTILINE | re.IGNORECASE)
        proved.append(True if want and built else label[0][:40] if label and not built else False)   # a label: an official binary, declared
        if want and c.get('provenance') and not built:
            return None, say('kernel.word.built_missing'), secs, '', protocol, text
        source = (result.read_text(encoding='utf-8', errors='replace') if result.is_file() else '') if c.get('metric_source') == 'file' else out
        found = re.findall(pattern, source, re.MULTILINE)
        if len(found) > 1:
            return None, say('kernel._measure.lines_ambiguous_only_the', len_found=len(found), metric=c['metric']), secs, '', protocol, text
        if not found:
            return None, (say('kernel._measure.no_value_in_the', metric=c['metric']) if c.get('metric_source') == 'file'
                          else say('kernel.word.no_metric_line', metric=c['metric'])), secs, '', protocol, text
        v = float(found[0])
        if v != v or abs(v) == float('inf'):
            return None, say('kernel._measure.the_metric_is_not'), secs, '', protocol, text
        values.append(v)
        gots = {g: re.findall(rf"^\s*{re.escape(g)}\s*:\s*{NUMBER}\s*$", source, re.MULTILINE) for g in gvals}
        bad_g = [say('kernel._measure.guard_lines_exactly_one', g=g, len_got=len(got)) for g, got in gots.items() if len(got) != 1]
        if bad_g:                                         # every guard is looked at before the verdict: one report names them all
            return None, '; '.join(bad_g), secs, '', protocol, text
        for g, got in gots.items():
            gvals[g].append(float(got[0]))
        if enough and len(values) < c.get('repeats', 1) and stop_early(values, c.get('repeats', 1), enough):
            break                                         # the median can no longer win: the last repeats would only confirm a loss
    value = statistics.median(values)
    spread = f'{min(values):.6g}..{max(values):.6g}' if len(values) > 1 else ''
    c['_guards'] = {g: statistics.median(v) for g, v in gvals.items()}   # read by the caller right after
    c['_info'] = _info_of(c, source)
    c['_values'] = values
    c['_built'] = (bool(proved) and all(x is True for x in proved)) or next((x for x in proved if isinstance(x, str)), False)
    return value, '', secs, spread, protocol, text


def _diff_kinds(work, parent, head, program):
    """what an attempt's change is made of: lines added that the line had deleted before (cycling), and whether it only
    changed numbers (tuning)"""
    diff = _git(work, 'diff', '-U0', parent, head, '--', program, check=False)
    added = [l[1:] for l in diff.splitlines() if l.startswith('+') and not l.startswith('+++')]
    removed = [l[1:] for l in diff.splitlines() if l.startswith('-') and not l.startswith('---')]
    num = lambda x: re.sub(r'\d+(\.\d+)?([eE][-+]?\d+)?', '#', x.strip())
    tuning = bool(added) and sorted(map(num, added)) == sorted(map(num, removed))
    return added, removed, tuning


def env_pairs(text):
    """K=V,K2=V2 (or a dict) as a dict: the environment a probe or an explore run is registered with"""
    if isinstance(text, dict):
        return {str(k): str(v) for k, v in text.items()}
    return dict(p.split('=', 1) for p in (text or '').split(',') if '=' in p)


def _check_env(kind, extra_env):
    """a registered environment goes with a probe or an explore run (a planned ablation sets its own through plan): never
    the kernel's own variables, a secret, or a value that is not short text"""
    if not extra_env:
        return
    if kind not in ('probe', 'explore', *AUX_KINDS):
        raise ValueError(say('kernel.evaluate.env_kind'))
    for k, v in (extra_env.items() if kind in ('probe', 'explore') else ()):   # a planned ablation's own switches stay as the lead wrote them
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', k) or k.upper().startswith('CHATROOM_') or k in SECRET_ENV or len(str(v)) > 200:
            raise ValueError(say('kernel.evaluate.env_name', name=k))


def _mark(cls, level):
    """K10: the class and the level of a run or of a shelved idea, short words the worker states (never read out of a
    description): (cls, level), each None when not given"""
    out = []
    for what, v in (('class', cls), ('level', level)):
        v = str(v).strip() if v is not None else ''
        if v and not re.fullmatch(r'[A-Za-z0-9_.-]{1,24}', v):
            raise ValueError(say('kernel.mark.bad', what=what, value=v[:30]))
        out.append(v or None)
    return tuple(out)


def evaluate(room, name, desc, idea=None, kind='attempt', of=None, seed=None, extra_env=None, cls=None, level=None):
    """one run: seal and scope checks, commit, build, measure, keep or reset; the result goes to results.tsv and to the
    chat. kind=attempt (phase 2) competes for the best; ablation, baseline, control, repeat (phase 3) only measure;
    smoke (phase 1) checks the evaluator runs"""
    c, st = _state(room)
    if st.get('drain'):                                   # M8: drained for an update: no run starts, the queued ones wait
        raise ValueError(say('kernel.drain.refused'))
    if kind not in ('attempt', 'fix', 'smoke', 'explore', 'probe', *AUX_KINDS):
        raise ValueError(say('kernel.evaluate.kind_attempt_fix_smoke', AUX_KINDS=", ".join(AUX_KINDS)))
    extra_env = env_pairs(extra_env) or None
    cls, level = _mark(cls, level)
    _check_env(kind, extra_env)
    _need(room, c, name, 'WORKER')
    if st.get('wait_go') and kind in ('attempt', 'fix'):
        raise ValueError(say('kernel._seal.waits_for_go'))
    _release_fallen(room)
    held = _gpu_hold(room)
    if held and held['by'] != name:
        raise ValueError(say('kernel.evaluate.the_gpu_is_held', res=_res(room), by=held['by'], reason=held['reason'], strftime=time.strftime('%H:%M', time.localtime(held['until'])), v4=say('kernel.word.or_build_ends') if held.get('pid') else ''))
    return _locked(room, c, name, lambda: _evaluate(room, name, desc, idea, kind, of, seed, extra_env, cls, level))


def dry_eval(room, name, worker=None, evaluate_cmd=None):
    """K18: the contract's evaluator (or a candidate command) run once in a worker's worktree, as a run would, and nothing
    else: no commit, no number, no state, no results row. The build is not run. Returns the text to print"""
    c, st = _state(room)
    _need(room, c, name, 'WORKER')
    held = _gpu_hold(room)
    if held and held['by'] != name:
        raise ValueError(say('kernel.evaluate.the_gpu_is_held', res=_res(room), by=held['by'], reason=held['reason'], strftime=time.strftime('%H:%M', time.localtime(held['until'])), v4=say('kernel.word.or_build_ends') if held.get('pid') else ''))
    key, wk = _worker(st, worker or name)
    work = _check_work(c, wk)
    if not (c.get('evaluate') or evaluate_cmd):
        raise ValueError(say('kernel._evaluate.the_contract_has_no'))
    if not (work / c['program']).is_file():
        raise ValueError(say('kernel._evaluate.is_missing_from_restore', program=c['program'], work=work, head=wk['head']))

    def run():
        d = _dir(room)
        c2 = dict(c, repeats=1, evaluate=evaluate_cmd or c['evaluate'])
        for k in ('build', 'artifacts'):
            c2.pop(k, None)
        env = _env(**_build_env(room, c), CHATROOM_RUN='dry', CHATROOM_KIND='dry', CHATROOM_PROGRAM_SHA=_sha(work / c['program']))
        log = d / 'runs' / 'dry.log'
        value, why, secs, spread, protocol, text = _measure(c2, work, d, 'dry', env, log)
        if value is None:
            return say('kernel.dry.failed', why=why, secs=f'{secs:.0f}', log=log)
        extra = ''.join([f"; {k} {format(v, '.6g')}" for k, v in c2.pop('_guards', {}).items()] + [f"; {k} {format(v, '.6g')}" for k, v in c2.pop('_info', {}).items()])
        return say('kernel.dry.done', metric=c['metric'], value=format(value, '.6g'), secs=f'{secs:.0f}', protocol=' | '.join(protocol) or '-', extra=extra, log=log)
    return _locked(room, c, name, run)


def _locked(room, c, name, fn):
    """fn under eval.lock: one run at a time on the evaluator (the GPU); a lock whose owner died is broken, its
    evaluator stopped"""
    lock = _dir(room) / 'eval.lock'
    mine = f'{os.getpid()} {time.time():.0f} {name} {secrets.token_hex(4)}'
    budget = max_run_seconds(c)
    for _ in range(3):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, mine.encode())
            os.close(fd)
            break
        except FileExistsError:
            from chat import pid_alive
            try:
                seen = lock.read_text(errors='replace')   # one reading: the decision and the comparison below use it
            except OSError:
                continue
            pid, ts, who = (seen.split() + ['0', '0', '?'])[:3]
            try:
                age, alive = time.time() - float(ts), pid_alive(int(pid))
            except ValueError:
                age, alive = 0, True
            if alive and age < budget + 300:
                raise ValueError(say('kernel._locked.another_evaluation_is_running', who=who, v2=format(age, '.0f'), lock=lock))
            tomb = lock.with_name(f'eval.lock.dead.{secrets.token_hex(4)}')
            try:
                os.rename(lock, tomb)                 # its owner is dead, or it ran far over any run's limit: one taker only
                same = tomb.read_text(errors='replace') == seen
            except OSError:
                continue
            if not same:                              # another caller broke it first and took a fresh lock: give it back
                try:
                    os.rename(tomb, lock)
                except OSError:
                    pass
                continue
            try:
                tomb.unlink()
            except OSError:
                pass
            _stop_child(room)                         # the owner is gone: its evaluator must not keep the GPU
    else:
        raise ValueError(say('kernel._locked.could_not_take_the', lock=lock))
    try:
        return fn()
    finally:
        try:
            if lock.read_text(errors='replace') == mine:
                lock.unlink()
        except OSError:
            pass


def _stop_child(room):
    """a run whose caller was killed leaves its build or evaluator running: stop it before anything else uses the GPU"""
    try:
        st = _load(room, 'state.json')
    except ValueError:
        return
    from chat import pid_alive
    try:
        limit = max_run_seconds(_load(room, 'contract.json')) + 300
    except (ValueError, KeyError):
        return
    pend = st.get('pending') or {}
    # shortcut: a pid is trusted only within one run's limit of its start (no process start time check), enough
    # against a pid reused hours later; a pid reused within minutes would still be hit
    fc = st.get('final_child')
    fc = fc if isinstance(fc, (list, tuple)) and len(fc) == 2 else (None, None)
    for pid, ts in ((pend.get('child'), pend.get('child_ts')), fc):
        if pid and ts and time.time() - float(ts) < limit and pid_alive(int(pid)):
            _kill_tree(int(pid))


def _reconcile(room, c, st):
    """a run cut off half way (pending in the state). Committed: a crash, and the worker's program back to its best. Not
    committed: nothing ran, nothing is counted, the worker's edit stays"""
    p = st['pending']
    _stop_child(room)
    key, wk = _worker(st, p.get('worker') or '_main')
    try:
        work = _check_work(c, wk)
    except ValueError as exc:                             # its worktree is gone or moved: record the crash, touch nothing
        def lost(c2, s2):
            if p.get('kind', 'attempt') == 'attempt':
                s2['evals'] = max(s2['evals'], p['n'])
            else:
                s2['aux'] += 1
            s2['attempts'].append({'n': p['n'], 'worker': key, 'commit': p.get('commit') or '', 'metric': None, 'status': 'crash',
                                   'kind': p.get('kind', 'attempt'), 'idea': p.get('idea'), 'cls': p.get('cls'), 'level': p.get('level'), 'state': 'committed', 'parent_n': None,
                                   'desc': say('kernel.lost.interrupted_worktree_lost') + p.get('desc', ''), 'ts': time.time()})
            s2['pending'] = None
        _edit(room, lost)
        _row(room, p['n'], p.get('commit') or '', None, 'crash', 0, '', p.get('by', '?'), say('kernel._reconcile.interrupted_worktree_lost') + p.get('desc', ''),
             p.get('kind', 'attempt'), p.get('idea') or '')
        line = say('kernel._reconcile.att_by_was_interrupted', n=p['n'], get=p.get('by', '?'), exc=exc, key=key)
        room.append(p.get('by', 'LEAD'), line, 'board')
        return line
    head = _git(work, 'rev-parse', 'HEAD', check=False)
    committed = bool(p.get('commit')) or (head and head != wk['head']
                                          and _git(work, 'log', '-1', '--format=%s', check=False).startswith(f"att-{p['n']}:"))
    if not committed:
        _edit(room, lambda c2, s2: s2.update(pending=None))
        return None
    commit = p.get('commit') or _git(work, 'rev-parse', '--short=7', 'HEAD')
    tag = f"{c['branch']}/att-{p['n']}"
    if not _git(work, 'tag', '--list', tag):
        _git(work, 'tag', tag, commit, ident=p.get('by', 'LEAD'), check=False)
    _git(work, 'reset', '-q', '--hard', wk['head'])
    _clean(work, c)

    def apply(c2, s2):
        if p.get('kind', 'attempt') == 'attempt':
            s2['evals'] = max(s2['evals'], p['n'])
        else:
            s2['aux'] += 1                                # smoke and evidence runs: the next number moves on
        s2['attempts'].append({'n': p['n'], 'worker': key, 'commit': commit, 'metric': None, 'status': 'crash', 'kind': p.get('kind', 'attempt'),
                               'idea': p.get('idea'), 'cls': p.get('cls'), 'level': p.get('level'), 'state': 'committed', 'parent_n': (s2['workers'][key].get('best') or {}).get('n'),
                               'desc': 'INTERRUPTED: ' + p.get('desc', ''), 'ts': time.time()})
        s2['pending'] = None
    _edit(room, apply)
    _row(room, p['n'], commit, None, 'crash', 0, p.get('lines', ''), p.get('by', '?'), 'INTERRUPTED: ' + p.get('desc', ''),
         p.get('kind', 'attempt'), p.get('idea') or '')
    has_tag = bool(_git(work, 'tag', '--list', tag))
    what = say('kernel._reconcile.the_drafted_files') if p.get('kind') == 'smoke' else c['program']
    line = (say('kernel._reconcile.att_by_was_interrupted2', n=p['n'], get=p.get('by', '?'), what=what) + (say('kernel._reconcile.its_code_stays_in', tag=tag) if has_tag else say('kernel._reconcile.its_code_is_in', commit=commit))
            + (say('kernel._reconcile.git_checkout_brings_the', tag=tag) if p.get('kind') == 'smoke' else ''))
    room.append(p.get('by', 'LEAD'), line, 'board')
    return line


class PrecheckRefused(ValueError):
    """the contract's precheck refused a run before it started: nothing ran, nothing was counted"""


def _precheck(room, c, work, d, name):
    """the contract's precheck: None when it passes (or there is none), else (exit code, the end of its output)"""
    if not c.get('precheck'):
        return None
    code, _ = _run(c['precheck'], work, d / 'runs' / 'precheck.log', 120, _env(CHATROOM_KIND='precheck', CHATROOM_BY=name, CHATROOM_ROOM=str(room.dir)))
    if code == 0:
        return None
    tail = (d / 'runs' / 'precheck.log').read_text(encoding='utf-8', errors='replace').strip().splitlines()[-5:]
    return code, ' | '.join(tail)[:300]


def _evaluate(room, name, desc, idea, kind, of, seed, extra_env=None, cls=None, level=None):
    d = _dir(room)
    c, st = _state(room)
    fix = kind == 'fix'                                   # an attempt kept at equal metric: a correction, not a gain
    kind = 'attempt' if fix else kind
    if st.get('pending'):
        mine = st['pending'].get('worker') in (name, '_main') or (st['pending'].get('worker') not in st['workers'])
        line = _reconcile(room, c, st)
        if line and mine:
            raise ValueError(line + say('kernel._evaluate.edit_the_program_again'))
        c, st = _state(room)                             # another worker's cut-off run: recorded, and this run goes on
    phase = st['phase']
    if kind == 'attempt' and phase != 2:
        raise ValueError(say('kernel._evaluate.attempts_run_in_the', phase=phase, PHASES=phase_name(phase))
                         + (say('kernel.word.in_phase1_smoke') if phase == 1 else say('kernel.word.in_phase3_kinds') if phase == 3 else ''))
    if kind in AUX_KINDS and phase != 3:
        raise ValueError(say('kernel._evaluate.runs_belong_to_the', kind=kind, phase=phase, PHASES=phase_name(phase)))
    if kind == 'smoke' and phase != 1:
        raise ValueError(say('kernel._evaluate.smoke_runs_belong_to'))
    explore = kind == 'explore'                           # outside the seal (another build, a sealed file changed): measured, never official
    if explore and phase != 2:
        raise ValueError(say('kernel.evaluate.explore_phase'))
    if kind == 'probe' and phase != 2:                    # a service measure of the sealed state: never counted, never the best
        raise ValueError(say('kernel.evaluate.probe_phase'))
    if not c.get('evaluate'):
        raise ValueError(say('kernel._evaluate.the_contract_has_no'))
    key, wk = _worker(st, name)
    work = _check_work(c, wk)
    if not (work / c['program']).is_file():
        raise ValueError(say('kernel._evaluate.is_missing_from_restore', program=c['program'], work=work, head=wk['head']))
    if kind == 'attempt' and seed is not None:
        raise ValueError(say('kernel._evaluate.attempts_use_the_evaluator'))
    if kind == 'attempt':
        if st['evals'] >= c['max_evals']:
            raise ValueError(say('kernel._evaluate.the_budget_of_runs', max_evals=c['max_evals']))
        if wk.get('paused'):
            raise ValueError(say('kernel._evaluate.is_paused_after_crashes', name=name, CRASH_MAX=CRASH_MAX))
        if fix and not wk.get('fix_ok'):
            raise ValueError(say('kernel._evaluate.a_fix_run_needs', name=name))
        if fix and not wk.get('best'):
            raise ValueError(say('kernel._evaluate.a_fix_corrects_a'))
        if _pol(c, 's_max') and wk.get('since_evidence', 0) >= _pol(c, 's_max') and c.get('roles'):
            raise ValueError(say('kernel._evaluate.attempts_without_any_evidence', S_MAX=S_MAX))
    if phase >= 2 and not explore:
        for rel, sha in c['sealed'].items():
            if not _seal_holds(work, rel, sha):
                raise ValueError(say('kernel._evaluate.the_sealed_file_changed', rel=rel, head=wk["head"]))
    tracked = [x for x in _git(work, 'diff', '--name-only', wk['head']).splitlines() if x.strip()]
    if phase >= 2 and not explore:
        others = [f for f in tracked if f != c['program'] and f not in c['sealed']]   # sealed files passed _seal_holds above (a CRLF copy shows in git diff)
        if others:
            raise ValueError(say('kernel._evaluate.only_may_change_also', program=c['program'], others=', '.join(others[:10]), head=wk['head']))
    kept = tuple(c.get('keep', []))
    untracked = [x[3:].strip('"') for x in _git(work, 'status', '--porcelain', '--untracked-files=all').splitlines() if x.startswith('??')]
    untracked = [f for f in untracked if '__pycache__/' not in f and not f.endswith(('.pyc', '.pyo')) and not f.startswith(kept)]
    if untracked and phase >= 2 and not explore:
        raise ValueError(say('kernel._evaluate.only_may_change_new', program=c['program'], untracked=', '.join(untracked[:10])))
    first = st.get('baseline') is None and kind == 'attempt'
    if kind == 'attempt':
        if first and c['program'] in tracked:
            raise ValueError(say('kernel._evaluate.the_first_run_is', program=c['program'], head=wk['head']))
        if not first and c['program'] not in tracked and wk.get('best'):
            raise ValueError(say('kernel._evaluate.is_the_same_as', program=c['program'], n=wk['best']['n']))
        program_sha = _sha(work / c['program'])
        earlier = {x['n'] for x in st['attempts'] if 'era' in x}      # runs before a reseal: another instrument, run it again
        seen = next((p for p in wk.get('programs', []) if p['sha'] == program_sha and p['n'] not in earlier), None)
        if seen and not first:
            raise ValueError(say('kernel._evaluate.this_exact_program_already', n=seen['n']))
        if not first and phase == 2:                       # attempts go by rounds: a few, then results, search and a decision
            r = _round(st)
            if not r and not st.get('rounds'):
                round_open(room, c.get('by') or 'LEAD')
                c, st = _state(room)
                r = _round(st)
            if not r:
                raise ValueError(say('kernel.round.no_open'))
            if st['evals'] - r['start'] >= r['max']:
                raise ValueError(say('kernel.round.full', k=r['k'], max=r['max']))
    if kind in AUX_KINDS:
        if not of or not any(f"att-{a['n']}" == of and a['state'] != 'revoked' for a in st['attempts']):
            raise ValueError(say('kernel._evaluate.a_run_says_what', kind=kind))
    if kind not in (*AUX_KINDS, 'probe'):                 # an ablation or a control isolates its own idea, not the worker's latest
        idea = idea or wk.get('idea')
    if idea and not any(i['id'] == idea for i in st['ideas']):
        raise ValueError(say('kernel._evaluate.no_idea', idea=idea))
    desc = ' '.join((desc or ('baseline' if first else '')).split())[:200]
    if not desc:
        raise ValueError(say('kernel._evaluate.say_what_this_run'))
    if kind == 'probe' and extra_env:                     # registered: the line, the table and the commit say what was switched
        desc += ' [env ' + ','.join(f'{k}={v}' for k, v in extra_env.items()) + ']'
    n = (st['evals'] + 1) if kind == 'attempt' else (AUX_BASE + st['aux'] + 1) if kind in (*AUX_KINDS, 'explore', 'probe') else (SMOKE_BASE + st['aux'] + 1)
    tag = f"{c['branch']}/att-{n}"
    if _git(work, 'tag', '--list', tag):
        raise ValueError(say('kernel._evaluate.tag_already_exists_while', tag=tag))
    refused = _precheck(room, c, work, d, name)           # the machine as the contract wants it (idle VRAM, no stray server, the device lock...)
    if refused:
        raise PrecheckRefused(say('kernel.precheck.failed', code=refused[0], tail=refused[1]))
    pending = {'n': n, 'by': name, 'worker': key, 'desc': desc, 'ts': time.time(), 'kind': kind, 'idea': idea, 'cls': cls, 'level': level}
    _edit(room, lambda c2, s2: s2.update(pending=pending))  # from here a cut-off run is a crash at the next call
    try:
        if phase == 1 or explore:                         # the drafted files, never the kept data or build folders
            _git(work, 'add', '-A', '--', '.', *_excludes(work, c))
        else:
            _git(work, 'add', '--', c['program'])
        _git(work, 'commit', '--allow-empty', '--no-verify', '-q', '-m', f'att-{n}: [{kind}] {desc}', ident=name)
    except ValueError:
        _edit(room, lambda c2, s2: s2.update(pending=None))
        raise
    commit = _git(work, 'rev-parse', '--short=7', 'HEAD')
    head_full = _git(work, 'rev-parse', 'HEAD')
    pending['commit'] = commit
    _edit(room, lambda c2, s2: s2.update(pending=dict(pending)))
    _git(work, 'tag', tag, ident=name)
    lines = _lines(_git(work, 'diff', '--shortstat', wk['head'], 'HEAD', '--', c['program']))
    added, removed, tuning = _diff_kinds(work, wk['head'], 'HEAD', c['program'])
    pending['lines'] = lines
    _edit(room, lambda c2, s2: s2.update(pending=dict(pending)))
    held = _clean(work, c)
    log = d / 'runs' / f'{n}.log'
    env = _env(**_build_env(room, c), CHATROOM_RUN=n, CHATROOM_KIND=kind, CHATROOM_PROGRAM_SHA=_sha(work / c['program']),
               **({'CHATROOM_SEED': seed} if seed is not None else {}),
               **({'CHATROOM_BASELINE': 1} if first else {}), **(extra_env or {}))   # extra_env: a planned ablation's switches

    def started(pid):                                     # recorded: a caller killed now leaves a process the kernel can stop
        pending['child'], pending['child_ts'] = pid, time.time()
        _edit(room, lambda c2, s2: s2.update(pending=dict(pending)))
    room.append(name, say('kernel._evaluate.att_running_s_budget', n=n, kind=kind, budget_s=c['budget_s']) + (f" x{c['repeats']}" if c.get('repeats', 1) > 1 else '')
                + f"): {desc[:100]}", 'board')
    line_best = wk.get('best') or st.get('baseline')
    loses = (lambda v: not _better(c, v, line_best['metric'])) if kind == 'attempt' and not first and not fix and line_best else None
    _cache_restore(room, c)
    value, why, secs, spread, protocol, text = _measure(c, work, d, n, env, log, started, loses)
    sick = _precheck(room, c, work, d, name) if value is None and kind == 'attempt' else None   # K4: the run died, and the machine is no longer as the contract wants it
    guards = c.pop('_guards', {}) if value is not None else {}
    info = c.pop('_info', {}) if value is not None else {}
    env_lines, built_ok, values = c.pop('_env', [])[:12], c.pop('_built', False), c.pop('_values', [])
    slow = c.pop('_slow', 0)
    base_g = (st.get('baseline') or {}).get('guards') or {}
    if value is not None and kind == 'attempt' and not first:
        broken = []                                       # all the guards, not the first one that breaks
        for g in c.get('guards', []):
            if _guard_broken(g, guards[g['name']], base_g.get(g['name'])):
                if g['tol'].startswith('abs='):
                    broken.append(say('kernel._evaluate.guard_beyond_limit', name=g['name'], v2=format(guards[g['name']], '.6g'), limit=g['tol'][4:]))
                else:
                    broken.append(say('kernel._evaluate.guard_median_worse_than', name=g['name'], v2=format(guards[g['name']], '.6g'), v3=format(base_g[g['name']], '.6g'), tol=g['tol']))
        if broken:
            why, value = '; '.join(broken), None
    proto = ' | '.join(protocol)
    if value is not None and kind == 'attempt' and st.get('protocol') is not None and proto != st['protocol']:
        value, why = None, say('kernel._evaluate.the_evaluation_protocol_changed', proto=proto[:120], protocol=st['protocol'][:120])
    if sick:
        status, why = 'invalid', say('kernel._evaluate.invalid', code=sick[0], tail=sick[1], why=why)
    elif value is None:
        status = 'crash'
    elif kind == 'smoke':
        status, why = 'smoke', say('kernel._evaluate.the_evaluator_runs_and')
    elif kind in AUX_KINDS:
        status, why = kind, say('kernel._evaluate.measured_against', of=of)
    elif kind == 'probe':
        status, why = 'probe', say('kernel._evaluate.probe', max_evals=c['max_evals'])
    elif explore:
        status, why = 'explore', say('kernel._evaluate.explore')
    else:
        best = wk.get('best') or st.get('baseline')     # a line without a keep yet competes with the baseline
        if fix and best:
            if _not_worse(c, value, best['metric']):
                status, why = 'keep', say('kernel._evaluate.fix_not_worse_than', n=best['n'], v2=format(best['metric'], '.6g')) + \
                    (say('kernel.word.within', min_gain=c['min_gain']) if c.get('min_gain') else '')
            else:
                status, why = 'discard', say('kernel._evaluate.fix_worse_than_att', n=best['n'], v2=format(best['metric'], '.6g')) + \
                    (say('kernel._evaluate.by_more_than', min_gain=c['min_gain']) if c.get('min_gain') else '')
        elif first or _better(c, value, best['metric'] if best else None):
            status = 'keep'
            why = 'baseline' if first else (say('kernel._evaluate.better_than_att', n=best['n'], v2=format(best['metric'], '.6g')) if best else say('kernel._evaluate.first_of_this_line'))
        else:
            status, why = 'discard', say('kernel._evaluate.not_better_than_att', n=best['n'], v2=format(best['metric'], '.6g')) + \
                (say('kernel._evaluate.by_more_than', min_gain=c['min_gain']) if c.get('min_gain') else '')
    if status == 'keep' and kind == 'attempt' and not first and not fix and line_best and line_best.get('metric') \
            and abs(value - line_best['metric']) < REPLICA_GAIN * abs(line_best['metric']):
        room.append(name, say('kernel._evaluate.replica_running', n=n, value=f'{value:.6g}', best=f"{line_best['metric']:.6g}", gain=f'{100 * REPLICA_GAIN:.0f}'), 'board')   # K13: not in silence
        v2, _, s_2, _, _, _ = _measure(c, work, d, n, env, log.with_name(f'{n}-replica.log'), started, None)
        for k in ('_guards', '_env', '_built', '_values'):
            c.pop(k, None)
        slow = max(slow, c.pop('_slow', 0))
        secs += s_2
        both = None if v2 is None else (value + v2) / 2
        if both is None or not _better(c, both, line_best['metric']):
            status, why = 'discard', say('kernel._evaluate.replica_lost', v1=f'{value:.6g}', v2='—' if v2 is None else f'{v2:.6g}')
        else:
            why += say('kernel._evaluate.replica_held', v2=f'{v2:.6g}')
            value = both
    drift = _drift(c, st, info, line_best) if kind == 'attempt' and not first else None
    paired = None
    if drift is not None and abs(drift) >= DRIFT_SAY and not fix and status in ('keep', 'discard') and line_best.get('commit') and line_best.get('metric') \
            and abs(value - line_best['metric']) < REPLICA_GAIN * abs(line_best['metric']):
        # K2c: near the best while the reference arm moved since the best was measured: the best's program is measured again
        # here, in this run, and the verdict is between the two numbers of the same hour
        room.append(name, say('kernel._evaluate.paired_running', n=n, best=line_best['n'], pct=f'{100 * drift:+.1f}', name=c['reference']), 'board')
        prog, mine = work / c['program'], _git(work, 'rev-parse', 'HEAD')
        try:
            _git(work, 'checkout', '-q', line_best['commit'], '--', c['program'])
            bv, _, s_3, _, _, _ = _measure(c, work, d, n, dict(env, CHATROOM_PROGRAM_SHA=_sha(prog)), log.with_name(f'{n}-paired.log'), started, None)
        finally:
            _git(work, 'checkout', '-q', mine, '--', c['program'])   # the run's own program back, staged as committed
        for k in ('_guards', '_env', '_built', '_values', '_info'):
            c.pop(k, None)
        slow = max(slow, c.pop('_slow', 0))
        secs += s_3
        if bv is None:
            why += say('kernel._evaluate.paired_failed', best=line_best['n'])
        else:
            wins = _better(c, value, bv) and len(values) == c.get('repeats', 1)   # a run cut short by the early stop does not turn into a keep
            status = 'keep' if wins else 'discard'
            why = (say('kernel._evaluate.paired_won', best=line_best['n'], v1=f'{value:.6g}', v2=f'{bv:.6g}') if wins
                   else say('kernel._evaluate.paired_lost', best=line_best['n'], v1=f'{value:.6g}', v2=f'{bv:.6g}'))
            paired = {'of': line_best['n'], 'metric': bv}
    if status == 'invalid':                            # K4: not a run at all: no number of the budget or the round; the code stays staged for the same run again
        old, n = n, AUX_BASE + _state(room)[1]['aux'] + 1
        _git(work, 'tag', f"{c['branch']}/att-{n}", tag, ident=name)
        _git(work, 'tag', '-d', tag)
        _git(work, 'reset', '-q', '--soft', 'HEAD~1')
        for src, dst in ((d / 'runs' / f'{old}.log', d / 'runs' / f'{n}.log'), (d / 'runs' / str(old), d / 'runs' / str(n))):
            if src.exists() and not dst.exists():
                src.rename(dst)
        log = d / 'runs' / f'{n}.log'
    elif status != 'keep' or kind != 'attempt':
        if kind != 'smoke':
            _git(work, 'reset', '-q', '--hard', wk['head'])   # back to the best: the attempt keeps its tag
    held = _clean(work, c) or held
    readded = 0

    def apply(c2, s2):
        nonlocal readded
        w = s2['workers'][key]
        deleted = set(w.get('deleted', []))
        readded = sum(1 for l in added if l.strip() and l in deleted)
        if status != 'invalid':                            # the run that did not happen forgets nothing: its replica is the run
            w['deleted'] = list((deleted | {l for l in removed if l.strip()}))[-2000:]
        rec = {'n': n, 'worker': key, 'commit': commit, 'metric': value, 'status': status, 'kind': 'invalid' if status == 'invalid' else kind, 'idea': idea, 'cls': cls, 'level': level,
               'state': 'committed', 'parent_n': (w.get('best') or {}).get('n'), 'desc': desc, 'lines': lines,
               'added': len(added), 'readded': readded, 'tuning': tuning, 'spread': spread, 'of': of, 'seed': seed,
               'guards': guards, 'info': info, **({'paired': paired} if paired else {}), 'fix': fix, 'env': env_lines, **({'env_set': extra_env} if kind == 'probe' and extra_env else {}), 'program_sha': env['CHATROOM_PROGRAM_SHA'], 'built': built_ok, 'values': values[:20], 'ts': time.time()}
        s2['attempts'].append(rec)
        if status == 'invalid':
            s2['aux'] += 1                                 # numbered like evidence: the budget and the round do not move
        elif kind == 'attempt':
            s2['evals'] = n
            w['programs'] = (w.get('programs', []) + [{'n': n, 'sha': program_sha}])[-500:]
            w['since_evidence'] = w.get('since_evidence', 0) + 1
            w['crashes'] = w.get('crashes', 0) + 1 if status == 'crash' else 0
            if _pol(c, 'crash_max') and w['crashes'] >= _pol(c, 'crash_max'):
                w['paused'] = True
            if fix:
                w['fix_ok'] = None                         # one allowed fix, one run
            was_global = bool(s2['best'] and w.get('best') and s2['best']['n'] == w['best']['n'])
            if status == 'keep':
                w['best'] = {'n': n, 'commit': commit, 'metric': value}
                w['head'] = head_full
                if fix and was_global:                     # the corrected code replaces the best it corrects
                    s2['best'] = {'n': n, 'worker': key, 'commit': commit, 'metric': value}
                if first:
                    s2['baseline'] = {'n': n, 'commit': commit, 'metric': value, 'guards': guards}
                    s2['protocol'] = proto
                if _better(c2, value, (s2['best'] or {}).get('metric')) or s2['best'] is None \
                        or (paired and s2['best']['n'] == paired['of']):   # K2c: it beat the best measured again beside it, in numbers of today's machine
                    s2['best'] = {'n': n, 'worker': key, 'commit': commit, 'metric': value}
        elif kind == 'smoke':
            s2['aux'] += 1
            w['head'] = head_full                          # drafting moves forward: the next smoke starts from here
            if value is not None:
                s2['smoke_ok'] = n
                s2['protocol'] = proto
        else:
            s2['aux'] += 1
        s2['pending'] = None
    _edit(room, apply)
    _row(room, n, commit, value, status, secs, lines, name, desc + (f' (seed {seed})' if seed is not None else ''), 'invalid' if status == 'invalid' else kind, idea or '', spread, info)
    _log(room, name, 'run-invalid' if status == 'invalid' else 'run', {'n': n, 'kind': kind, 'status': status, 'metric': value, 'why': why, 'commit': commit, 'idea': idea,
                             'of': of, 'seed': seed, 'spread': spread})
    with open(d / f'findings-{key}.md', 'a', encoding='utf-8') as f:     # the line's own log: facts only, no advice
        f.write(f"- att-{n} [{kind}] {desc} | {c['metric']} = {'—' if value is None else f'{value:.6g}'} | {status}"
                + (f' ({why})' if status in ('crash', 'discard', 'invalid') else '') + '\n')
    c3, s3 = _state(room)
    flags = (say('kernel._evaluate.only_numbers_changed_tuning') if tuning and kind == 'attempt' else '') + \
            (say('kernel._evaluate.line_s_put_back', readded=readded) if readded else '')
    if (first or kind == 'smoke') and value is not None:
        if first:
            _cache_save(room, c3)                          # the cache every later build starts from
        if len(values) >= 2 and statistics.median(values):
            noise = 100 * (max(values) - min(values)) / abs(statistics.median(values))
            gain = float(str(c3.get('min_gain') or '0').rstrip('%') or 0) if str(c3.get('min_gain') or '').endswith('%') else None
            flags += say('kernel._evaluate.noise_hint', noise=f'{noise:.1f}', want=f'{2 * noise:.1f}') + (
                say('kernel._evaluate.noise_low', gain=c3['min_gain']) if gain is not None and gain < 2 * noise else '')
        elif c3.get('repeats', 1) < 2 and not (c3.get('reference') or c3.get('info')):   # K12: a contract that prints a reference arm measures its noise itself
            flags += say('kernel._evaluate.noise_unknown')
        if secs > 600:                                     # 12 repeats once (3 in the contract x 4 in the evaluator): over 30 minutes a run
            flags += say('kernel._evaluate.run_long', minutes=f'{secs / 60:.0f}', repeats=c3.get('repeats', 1))
    if slow > c3['budget_s']:                              # K11: the soft budget; the hard one kills at twice
        flags += say('kernel._evaluate.over_budget', secs=f'{slow:.0f}', budget_s=c3['budget_s'], kill=2 * c3['budget_s'])
    if kind == 'attempt' and status == 'keep' and s3['best']:     # a keep beats the line's best; the global best wants min_gain more
        flags += (say('kernel._evaluate.new_global_best') if s3['best']['n'] == n else
                  say('kernel._evaluate.line_keep', best=s3['best']['n'], metric=f"{s3['best']['metric']:.6g}", gain=c.get('min_gain') or '0'))
    if info:                                          # the absolute values, and a reference that moved since the run it competes with
        flags += say('kernel._evaluate.info', items=_info_text(info))
    if drift is not None and abs(drift) >= DRIFT_SAY:
        flags += say('kernel._evaluate.reference_drift', name=c['reference'], pct=f'{100 * drift:+.1f}', n=line_best['n'])
    line = (say('kernel._evaluate.att_by', n=n, kind=kind, name=name, desc=desc[:100], metric=c['metric'], v6='—' if value is None else f'{value:.6g}')
            + (f' ({spread})' if spread else '') + (say('kernel._evaluate.mark', cls=cls or '-', level=level or '-') if cls or level else '')
            + say('kernel._evaluate.lines', upper=status.upper(), why=why, lines=lines) + flags
            + (say('kernel._evaluate.runs', n=n, max_evals=c['max_evals']) if kind == 'attempt' and status != 'invalid' else ''))
    audit = [a for a in c.get('roles', {}).get('AUDITOR') or [] if a != name] if kind == 'attempt' and status == 'keep' and not first else []
    room.append(name, line + (say('kernel._evaluate.for_auditor', who=' '.join(f'@{a}' for a in audit)) if audit else ''), 'board')   # K17: a keep is the auditor's to check
    tail = '\n'.join(text.strip().splitlines()[-30:])[-3000:] if status in ('crash', 'invalid') else ''   # the end of the log, bounded: everyone who reads the line pays it
    warn = say('kernel._evaluate.warning_some_files_could', held=held[:300]) if held else ''
    nudge = ''
    if kind == 'attempt' and s3['workers'][key].get('paused'):
        nudge = say('kernel._evaluate.is_now_paused_after', name=name, CRASH_MAX=CRASH_MAX)
    left = strays(room)
    return line + (say('kernel._evaluate.log_last_lines', log=log, tail=tail) if tail else say('kernel.word.log', log=log)) + warn + nudge + (
        say('kernel.word.strays', items=', '.join(left[:6])) if left else '')


def resume(room, by, worker):
    if by not in room.user_names():
        raise ValueError(say('kernel.resume.only_the_lead_or'))
    key = _edit(room, lambda c, st: (_worker(st, worker)[1].update(paused=False, crashes=0, since_evidence=0), _worker(st, worker)[0])[1])
    _log(room, by, 'resume', worker)
    return say('kernel.resume.resumed_by', worker=worker, by=by)


def reanchor(room, by, data):
    """a worker at the end of a segment chooses where its line goes on: from its current state or from an earlier attempt
    (anchor), extending that route or redirecting from it, with the bottleneck, the evidence and the next focus. The
    kernel checks it and restores the worktree to the anchor"""
    c, st = _state(room)
    _need(room, c, by, 'WORKER')
    if st['phase'] != 2:
        raise ValueError(say('kernel.reanchor.re_anchoring_belongs_to'))
    keys = ('anchor', 'direction', 'bottleneck', 'supporting_evidence', 'decision_reason', 'next_search_focus')
    if not isinstance(data, dict) or any(k not in data for k in keys):
        raise ValueError(say('kernel.reanchor.a_re_anchoring_is') + ', '.join(keys))
    if data['direction'] not in ('extend', 'redirect'):
        raise ValueError(say('kernel.reanchor.direction_extend_or_redirect'))
    if not isinstance(data['supporting_evidence'], list):
        raise ValueError(say('kernel.reanchor.supporting_evidence_is_a'))
    known = {f"att-{a['n']}" for a in st['attempts'] if a['state'] != 'revoked'} | {e['id'] for e in st['evidence'] if e['state'] in ('tentative', 'committed')}
    bad = [x for x in data['supporting_evidence'] if x not in known]
    if bad:
        raise ValueError(say('kernel.reanchor.unknown_or_revoked_evidence', bad=', '.join(bad)))
    key, wk = _worker(st, by)
    if st.get('pending') and st['pending'].get('worker') == key:
        raise ValueError(say('kernel.reanchor.a_run_of_yours'))
    anchor = data['anchor']
    if anchor == 'current':
        commit, best = wk['head'], wk.get('best')
    else:
        a = next((x for x in st['attempts'] if f"att-{x['n']}" == anchor), None)
        if not a or a['state'] == 'revoked' or a['status'] != 'keep' or a['kind'] != 'attempt':
            raise ValueError(say('kernel.reanchor.is_not_a_state', anchor=anchor))
        commit = _commit_of(c, anchor)
        best = {'n': a['n'], 'commit': a['commit'], 'metric': a['metric']} if a['status'] == 'keep' else wk.get('best')
    work = _check_work(c, wk)
    _git(work, 'reset', '-q', '--hard', commit)
    _clean(work, c)

    def apply(c2, s2):
        w = s2['workers'][key]
        w['head'], w['best'] = commit, best
        w['since_evidence'] = 0
        s2['history'].append({'ts': time.time(), 'by': by, 'reanchor': {k: data[k] for k in keys}})
    _edit(room, apply)
    _log(room, by, 'reanchor', data)
    return (say('kernel.reanchor.re_anchors_at_and', by=by, anchor=anchor, direction=data['direction'], str_bottleneck=str(data['bottleneck'])[:120], str_next_search_focus=str(data['next_search_focus'])[:120]))


# ---------------------------------------------------------------------------------------------------------- ideas
def _trigrams(text):
    words = re.findall(r'\w+', (text or '').lower())
    return {tuple(words[i:i + 3]) for i in range(max(0, len(words) - 2))} or {tuple(words)}


def _similarity(a, b):
    ta, tb = _trigrams(a), _trigrams(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def _idea_text(i):
    return ' '.join(str(i.get(k, '')) for k in ('title', 'hypothesis', 'plan'))


def next_mode(room, by, mode, reason):
    """the lead sets the mode the next idea must have (gap or analogy) instead of the turn, with a reason on record"""
    if by not in room.user_names():
        raise ValueError(say('kernel.next_mode.only_the_lead'))
    if mode not in ('gap', 'analogy') or not (reason or '').strip():
        raise ValueError(say('kernel.next_mode.usage'))
    _edit(room, lambda c, st: st.update(next_mode=mode))
    _log(room, by, 'next-mode', {'mode': mode, 'reason': reason})
    return say('kernel.next_mode.set', mode=mode, by=by, reason=reason[:200])


def propose_idea(room, by, data):
    """an idea bundle from the PROPOSER: title, hypothesis, plan, rubrics (metric and implementation), what it changes
    (question, method or both), prior work, and the mode the kernel asks for (gap or analogy, in turn). Refused when it
    is too close to an idea already there, or when it would be the fourth in a row that only changes the method"""
    c, st = _state(room)
    _need(room, c, by, 'PROPOSER')
    if st['phase'] not in (1, 2):
        raise ValueError(say('kernel.propose_idea.ideas_are_proposed_in'))
    if not isinstance(data, dict):
        raise ValueError(say('kernel.propose_idea.an_idea_is_a'))
    missing = [k for k in ('title', 'hypothesis', 'plan', 'changes', 'prior_work', 'mode') if not str(data.get(k, '')).strip()]
    rub = data.get('rubrics') if isinstance(data.get('rubrics'), dict) else {}
    if not rub.get('metric') or not rub.get('implementation'):
        missing.append(say('kernel.propose_idea.rubrics_metric_and_rubrics'))
    if missing:
        raise ValueError(say('kernel.propose_idea.the_idea_lacks') + ', '.join(missing) + say('kernel.propose_idea.prior_work_may_be'))
    if data['changes'] not in ('question', 'method', 'both'):
        raise ValueError(say('kernel.propose_idea.changes_question_method_or'))
    if _pol(c, 'idea_rules') and data['mode'] != st['next_mode']:
        raise ValueError(say('kernel.propose_idea.the_next_idea_is', next_mode=st['next_mode']) + (
            say('kernel.propose_idea.what_is_missing_or') if st['next_mode'] == 'gap'
            else say('kernel.propose_idea.a_solution_taken_from')))
    text = _idea_text(data)
    near = max(((_similarity(text, _idea_text(i)), i['id']) for i in st['ideas']), default=(0.0, None))
    if _pol(c, 'similar') and near[0] > _pol(c, 'similar'):   # R6: policy similar=0 lets planned sweeps in (alfa 0.25 / 0.5 / 1)
        raise ValueError(say('kernel.propose_idea.too_close_to_similarity', near=near[1], v2=format(near[0], '.2f')))
    recent = [i['changes'] for i in st['ideas'] if i['status'] != 'rejected'][-3:]
    if _pol(c, 'idea_rules') and len(recent) == 3 and all(x == 'method' for x in recent) and data['changes'] == 'method':
        raise ValueError(say('kernel.propose_idea.three_ideas_in_a'))

    def apply(c2, s2):
        s2['seq']['I'] += 1
        iid = f"I{s2['seq']['I']}"
        s2['ideas'].append({'id': iid, 'title': str(data['title'])[:200], 'hypothesis': str(data['hypothesis'])[:1000],
                            'plan': str(data['plan'])[:2000], 'rubrics': {k: str(v)[:500] for k, v in rub.items()},
                            'changes': data['changes'], 'prior_work': str(data['prior_work'])[:500], 'mode': data['mode'],
                            'by': by, 'status': 'draft' if s2['phase'] == 1 else 'accepted', 'ts': time.time()})   # K15: in the recon the lead decides first (gate)
        s2['next_mode'] = 'analogy' if s2['next_mode'] == 'gap' else 'gap'
        return iid
    iid = _edit(room, apply)
    _log(room, by, 'idea', {**data, 'id': iid})
    return say('kernel.propose_idea.idea_changes_the', iid=iid, mode=data['mode'], changes=data['changes'], str_title=str(data['title'])[:140]) + (
        say('kernel.propose_idea.draft') if st['phase'] == 1 else '')


def gate(room, by, accept=(), reject=()):
    """K15: the lead decides the ideas the recon (phase 1) left as drafts: accepted ones are ideas as any other, rejected ones
    are closed. The seal waits for every draft to be decided"""
    if by not in room.user_names():
        raise ValueError(say('kernel.gate.only_the_lead'))
    accept, reject = (list(dict.fromkeys(x)) for x in (accept, reject))
    if not accept and not reject:
        raise ValueError(say('kernel.gate.say_which'))
    both = set(accept) & set(reject)
    if both:
        raise ValueError(say('kernel.curate.one_decision_per_piece', sorted=', '.join(sorted(both))))

    def apply(c2, s2):
        ideas = {i['id']: i for i in s2['ideas']}
        for iid in [*accept, *reject]:
            if iid not in ideas or ideas[iid]['status'] != 'draft':
                raise ValueError(say('kernel.gate.not_a_draft', iid=iid))
        for iid in accept:
            ideas[iid]['status'] = 'accepted'
        for iid in reject:
            ideas[iid]['status'] = 'rejected'
        return [i['id'] for i in s2['ideas'] if i['status'] == 'draft']
    left = _edit(room, apply)
    _log(room, by, 'gate', {'accept': accept, 'reject': reject, 'left': left})
    return say('kernel.gate.done', by=by, accepted=', '.join(accept) or '-', rejected=', '.join(reject) or '-', left=', '.join(left) or '-')


# ---------------------------------------------------------------------------------------------------------- evidence
def propose_evidence(room, by, text, source):
    """what was learned, with where it comes from: att-N, an evidence id, or a link. Tentative until the registrar curates it"""
    c, st = _state(room)
    _need(room, c, by, 'WORKER', 'SEARCHER', 'REGISTRAR', 'PROPOSER')
    text = ' '.join((text or '').split())
    if not text:
        raise ValueError(say('kernel.propose_evidence.evidence_needs_a_text'))
    if not source:
        raise ValueError(say('kernel.propose_evidence.evidence_needs_its_source'))
    srcs = [s.strip() for s in source.split(',') if s.strip()]
    for s in srcs:
        if re.fullmatch(r'att-\d+', s):
            a = next((x for x in st['attempts'] if f"att-{x['n']}" == s), None)
            if not a:
                raise ValueError(say('kernel.propose_evidence.no_attempt', s=s))
            if a['state'] == 'revoked':
                raise ValueError(say('kernel.propose_evidence.was_revoked_it_cannot', s=s))
        elif re.fullmatch(r'E\d+', s):
            if not any(e['id'] == s and e['state'] in ('tentative', 'committed') for e in st['evidence']):
                raise ValueError(say('kernel.propose_evidence.no_live_evidence', s=s))
        elif not re.fullmatch(r'https?://\S{4,}', s):
            raise ValueError(say('kernel.propose_evidence.source_att_n_e', s=s))

    measured = all(re.fullmatch(r'att-\d+', s) and next(x for x in st['attempts'] if f"att-{x['n']}" == s)['status'] not in ('crash', 'invalid')
                   for s in srcs)
    # no REGISTRAR in the room: the kernel commits what rests only on runs it measured itself (the bookkeeping that made the
    # registrar the costliest role of a night); links and other evidence wait for the lead or a registrar spawned for it
    auto = measured and not (c.get('roles') or {}).get('REGISTRAR')

    def apply(c2, s2):
        s2['seq']['E'] += 1
        eid = f"E{s2['seq']['E']}"
        live = sum(1 for e in s2['evidence'] if e['state'] == 'committed')
        s2['evidence'].append({'id': eid, 'text': text[:600], 'source': srcs, 'by': by, 'ts': time.time(),
                               'state': 'committed' if auto and live < CURATED_MAX else 'tentative'})
        if by in s2['workers']:
            s2['workers'][by]['since_evidence'] = 0
        elif list(s2['workers']) == ['_main'] and _role_of(c2, by) in (None, 'WORKER'):
            s2['workers']['_main']['since_evidence'] = 0
        return eid
    eid = _edit(room, apply)
    _log(room, by, 'evidence', {'id': eid, 'source': srcs})
    if auto:
        return say('kernel.propose_evidence.committed_by_kernel', eid=eid, srcs=", ".join(srcs), text=text[:160])
    return say('kernel.propose_evidence.evidence_tentative_from', eid=eid, srcs=", ".join(srcs), text=text[:160])


def curate(room, by, accept=(), reject=(), drop=()):
    """the registrar decides: tentative evidence accepted (committed) or rejected, committed evidence dropped to make room.
    At most CURATED_MAX committed at once"""
    c, st = _state(room)
    _need(room, c, by, 'REGISTRAR')
    accept, reject, drop = (list(dict.fromkeys(x)) for x in (accept, reject, drop))
    both = (set(accept) & set(reject)) | (set(accept) & set(drop)) | (set(reject) & set(drop))
    if both:
        raise ValueError(say('kernel.curate.one_decision_per_piece', sorted=', '.join(sorted(both))))

    def apply(c2, s2):
        ev = {e['id']: e for e in s2['evidence']}
        for eid in [*accept, *reject]:
            if eid not in ev or ev[eid]['state'] != 'tentative':
                raise ValueError(say('kernel.apply.is_not_tentative_evidence', eid=eid))
        for eid in drop:
            if eid not in ev or ev[eid]['state'] != 'committed':
                raise ValueError(say('kernel.apply.is_not_committed_evidence', eid=eid))
        live = sum(1 for e in s2['evidence'] if e['state'] == 'committed') - len(drop) + len(accept)
        if live > CURATED_MAX:
            raise ValueError(say('kernel.apply.committed_pieces_of_evidence', live=live, CURATED_MAX=CURATED_MAX))
        for eid in accept:
            ev[eid]['state'] = 'committed'
        for eid in reject:
            ev[eid]['state'] = 'rejected'
        for eid in drop:
            ev[eid]['state'] = 'superseded'
        return live
    live = _edit(room, apply)
    _log(room, by, 'curate', {'accept': list(accept), 'reject': list(reject), 'drop': list(drop)})
    return say('kernel.curate.curated_by_accepted_rejected', by=by, v2=', '.join(accept) or '-', v3=', '.join(reject) or '-', v4=', '.join(drop) or '-', live=live)


def direction(room, by, data):
    """the registrar's map of the search: the direction now, those still open, those that gave nothing, those finished"""
    c, st = _state(room)
    _need(room, c, by, 'REGISTRAR')
    keys = ('active', 'searchable', 'no_positive', 'completed', 'change_summary')
    if not isinstance(data, dict) or set(data) - set(keys) or not data.get('active') or not data.get('change_summary'):
        raise ValueError(say('kernel.direction.a_direction_is_json'))
    for k in ('searchable', 'no_positive', 'completed'):
        if k in data and not isinstance(data[k], list):
            raise ValueError(say('kernel.word.is_a_list', k=k))

    new = {k: data.get(k, [] if k in ('searchable', 'no_positive', 'completed') else '') for k in keys}
    if new == st.get('direction'):
        raise ValueError(say('kernel.direction.the_direction_is_the'))

    def apply(c2, s2):
        s2['direction'] = new
        s2['history'].append({'ts': time.time(), 'by': by, **s2['direction']})
    _edit(room, apply)
    _log(room, by, 'direction', data)
    return say('kernel.direction.direction_by_change', by=by, _words=_words(data['active'], 200), _words_=_words(data['change_summary'], 200))


def _words(value, limit):
    """a text cut at a word, with … when cut"""
    text = ' '.join(str(value).split())
    return text if len(text) <= limit else text[:limit].rsplit(' ', 1)[0].rstrip(',;:(') + ' …'


def conclude(room, by, worker, gate, trigger, text):
    """the registrar's distilled conclusion for a worker's line: at most 300 words, and whether it changed what we believe"""
    c, st = _state(room)
    _need(room, c, by, 'REGISTRAR')
    if gate not in ('updated', 'kept', 'skipped'):
        raise ValueError(say('kernel.conclude.gate_updated_kept_or'))
    if trigger not in ('a', 'b', 'c', 'd', 'none'):
        raise ValueError(say('kernel.conclude.trigger_a_new_best'))
    if len((text or '').split()) > 300 or not (text or '').strip():
        raise ValueError(say('kernel.conclude.a_conclusion_is_to'))
    refs = re.findall(r'\b(att-\d+|E\d+)\b', text)
    _edit(room, lambda c2, s2: s2['conclusions'].update({worker: {'gate': gate, 'trigger': trigger, 'text': text.strip(),
                                                                    'refs': refs, 'state': 'committed', 'by': by, 'ts': time.time()}}))
    _log(room, by, 'conclude', {'worker': worker, 'gate': gate})
    return say('kernel.conclude.conclusion_for_by_gate', worker=worker, by=by, gate=gate, trigger=trigger)


def revoke(room, by, target, reason):
    c, st = _state(room)
    _need(room, c, by, 'AUDITOR')
    if str(target).startswith('att-'):                  # worktrees move: not while a run uses them
        return _locked(room, c, by, lambda: _revoke(room, by, target, reason))
    return _revoke(room, by, target, reason)


def _revoke(room, by, target, reason):
    """the auditor (or the lead) withdraws an attempt or a piece of evidence; it cascades: evidence that rests on it is
    revoked, conclusions that cite it are quarantined, and a revoked best gives way to the best that remains"""
    c, st = _state(room)
    _need(room, c, by, 'AUDITOR')
    if not reason:
        raise ValueError(say('kernel._revoke.a_revocation_says_why'))
    if not re.fullmatch(r'att-\d+|E\d+', target or ''):
        raise ValueError(say('kernel._revoke.revoke_att_n_or'))
    if target.startswith('att-'):
        if st.get('baseline') and target == f"att-{st['baseline']['n']}":
            raise ValueError(say('kernel._revoke.the_baseline_cannot_be'))
        c, st = _settle(room, c, st, locked=True)        # the worktrees about to move must not be in a run

    def apply(c2, s2):
        gone = {target}
        if target.startswith('att-'):
            a = next((x for x in s2['attempts'] if f"att-{x['n']}" == target), None)
            if not a:
                raise ValueError(f'no {target}')
            changed = True
            while changed:                                 # attempts built on it go with it
                changed = False
                for x in s2['attempts']:
                    if x['state'] != 'revoked' and (f"att-{x['n']}" == target or f"att-{x.get('parent_n')}" in gone):
                        x['state'], x['revoked_why'] = 'revoked', (reason if f"att-{x['n']}" == target else say('kernel.apply.built_on', target=target, reason=reason))
                        gone.add(f"att-{x['n']}")
                        changed = True
        elif not any(e['id'] == target for e in s2['evidence']):
            raise ValueError(f'no {target}')
        changed = True
        while changed:
            changed = False
            for e in s2['evidence']:
                if e['state'] in ('tentative', 'committed') and (e['id'] in gone or any(s in gone for s in e['source'])):
                    e['state'], e['revoked_why'] = 'revoked', say('kernel.apply.rests_on', target=target, reason=reason)
                    gone.add(e['id'])
                    changed = True
        for w, cc in s2['conclusions'].items():
            if any(r in gone for r in cc.get('refs', [])):
                cc['state'] = 'quarantined'
        moved = []
        for key, w in s2['workers'].items():
            if w.get('best') and f"att-{w['best']['n']}" in gone:
                alive = [x for x in s2['attempts'] if x['worker'] == key and x['status'] == 'keep' and x['state'] != 'revoked'
                         and x['kind'] == 'attempt']
                nb = alive[-1] if alive else None
                w['best'] = {'n': nb['n'], 'commit': nb['commit'], 'metric': nb['metric']} if nb else None
                moved.append((key, nb['commit'] if nb else (s2.get('baseline') or {}).get('commit') or c2['base_commit']))
        if s2['best'] and f"att-{s2['best']['n']}" in gone:
            alive = [x for x in s2['attempts'] if x['status'] == 'keep' and x['state'] != 'revoked' and x['kind'] == 'attempt']
            pick = None
            for x in alive:
                if pick is None or _better(dict(c2, min_gain=''), x['metric'], pick['metric']):
                    pick = x
            s2['best'] = ({'n': pick['n'], 'worker': pick['worker'], 'commit': pick['commit'], 'metric': pick['metric']} if pick
                          else s2.get('baseline'))
        return sorted(gone), moved
    import copy
    for key, commit in apply(copy.deepcopy(c), copy.deepcopy(st))[1]:   # every worktree that will move is usable, before any write
        _check_work(c, st['workers'][key])
    gone, moved = _edit(room, apply)
    for key, commit in moved:                              # the worktree follows its new best (or the baseline)
        c, st = _state(room)
        w = st['workers'][key]
        work = _check_work(c, w)
        full = _git(work, 'rev-parse', commit)
        _git(work, 'reset', '-q', '--hard', full)
        _clean(work, c)
        _edit(room, lambda c2, s2, k=key, f=full: s2['workers'][k].update(head=f))
    _log(room, by, 'revoke', {'target': target, 'reason': reason, 'cascade': gone})
    return say('kernel._revoke.revoked_by_also_withdrawn', target=target, by=by, reason=reason[:120], v4=', '.join(x for x in gone if x != target) or say('kernel.word.nothing'))


def verdict(room, by, phase, outcome, scores=None, coverage=None, missing=None, next_intent=None, notes=''):
    """the auditor at a gate: pass or fail (drafting, report), answer_ready or search_more (investigation), with scores
    0, 1.5 or 3 on the items it chose, the coverage of each requirement and, when it asks for more, one next intent"""
    c, st = _state(room)
    _need(room, c, by, 'AUDITOR')
    allowed = {1: ('pass', 'fail'), 2: ('answer_ready', 'search_more'), 3: ('pass', 'fail'), 5: ('pass', 'fail')}
    if int(phase) not in allowed or outcome not in allowed[int(phase)]:
        raise ValueError(say('kernel.verdict.verdicts_phase_pass_fail'))
    if int(phase) != st['phase']:
        raise ValueError(say('kernel.verdict.the_research_is_in', phase=st['phase'], PHASES=phase_name(st['phase'])))
    scores = scores or {}
    if not isinstance(scores, dict) or any(v not in (0, 1.5, 3, '0', '1.5', '3') for v in scores.values()):
        raise ValueError(say('kernel.verdict.scores_item_missing_or'))
    if outcome == 'search_more' and not next_intent:
        raise ValueError(say('kernel.verdict.search_more_needs_one'))
    rec = {'phase': int(phase), 'outcome': outcome, 'scores': {k: float(v) for k, v in scores.items()}, 'coverage': coverage or {},
           'missing': missing or [], 'next_intent': next_intent or '', 'notes': notes, 'by': by, 'ts': time.time(),
           'snap': _snap(room, st)}

    def apply(c2, s2):
        s2['verdicts'].append(rec)
        if next_intent:
            s2['gaps'].append({'text': next_intent, 'by': by, 'ts': time.time()})
    _edit(room, apply)
    _log(room, by, 'verdict', rec)
    score = say('kernel.word.score', got=f"{sum(rec['scores'].values()):.1f}", of=3 * len(rec['scores'])) if rec['scores'] else ''
    return say('kernel.verdict.verdict_at_phase_by', phase=phase, by=by, upper=outcome.upper(), score=score) + (say('kernel.word.next', next=next_intent[:160]) if next_intent else '')


def allow_fix(room, by, worker, reason):
    """the auditor (or the lead) lets a worker's next run be a fix: kept if not worse than its best by more than the
    minimal gain, because it corrects something (safety, a race, a wrong result) rather than gaining speed"""
    c, st = _state(room)
    _need(room, c, by, 'AUDITOR')
    if not reason:
        raise ValueError(say('kernel.allow_fix.say_what_it_corrects'))
    key, wk = _worker(st, worker)
    _edit(room, lambda c2, s2: s2['workers'][key].update(fix_ok={'by': by, 'reason': reason, 'ts': time.time()}))
    _log(room, by, 'allow-fix', {'worker': key, 'reason': reason})
    return say('kernel.allow_fix.allows_one_fix_run', by=by, worker=worker, reason=reason[:160])


# ---------------------------------------------------------------------------------------------------------- the GPU
def _gpu_hold(room):
    """the GPU hold in force: by, reason, until (and the pid of a prebuild, which ends it when it exits), or None"""
    try:
        h = json.loads((_dir(room) / 'gpu.hold').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if time.time() > float(h.get('until', 0)):
        return None
    if h.get('pid'):
        from chat import pid_alive
        if not pid_alive(int(h['pid'])):
            return None
    return h


def hold(room, by, minutes, reason, for_room=None):
    """anyone takes the GPU for work outside the runs (a profile, a microbenchmark, the auditor's check, a build): no
    evaluate starts while it holds, except the holder's own. It ends at release or after the minutes"""
    c, st = _state(room)
    if not by:
        raise ValueError(say('kernel.hold.as_name_who_holds', res=_res(room)))
    if not reason:
        raise ValueError(say('kernel.hold.say_what_for_reason'))
    minutes = float(minutes or 0)
    top = 720 if by in room.user_names() else _pol(_load(room, 'contract.json'), 'hold_max_min')   # R17
    if not (0 < minutes <= top):
        raise ValueError(say('kernel.hold.minutes_how_long_more', top=top))
    _release_fallen(room)
    other = _gpu_hold(room)
    if for_room and for_room in room.config().get('participants', []):   # --for NAME: the next turn on the GPU is NAME's
        return _hold_reserve(room, by, for_room, other, reason, minutes)
    if other and other['by'] != by:                       # held by someone else: a place in the line, not a refusal to retry
        return _hold_enqueue(room, by, minutes, reason, other)
    if _run_alive(room):
        raise ValueError(say('kernel.hold.a_run_is_in', res=_res(room)))
    if for_room:                                          # a window for another room on the same GPU: this room's runs wait
        reason = say('kernel.hold.window_for', room=for_room) + reason
    _holdq_edit(room, lambda q: q.__setitem__(slice(None), [x for x in q if x['by'] != by]))   # it holds now: no second place in the line
    from inbox import processes
    h = {'by': by, 'reason': reason, 'until': time.time() + minutes * 60, 'pid': None, 'for': for_room,
         'before': sorted(processes())}               # what ran before it: at release, what it left behind is told apart
    from chat import write_atomic
    write_atomic(_dir(room) / 'gpu.hold', json.dumps(h))
    _log(room, by, 'hold', h)
    return say('kernel.hold.gpu_held_by_for', res=_res(room), by=by, v2=format(minutes, 'g'), reason=_clip(reason, 160))


HOLD_RESERVE_MIN = 15                                      # how long a reserved turn waits for its agent before the line moves on


def _holdq(room):
    try:
        return json.loads((_dir(room) / 'holdq.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []


def _holdq_edit(room, fn):
    """read, change and write the line for the GPU under the room's lock (the same one as the runs' queue)"""
    from chat import write_atomic

    def run():
        q = _holdq(room)
        out = fn(q)
        write_atomic(_dir(room) / 'holdq.json', json.dumps(q, ensure_ascii=False))
        return out
    return room.locked(run)


def _hold_enqueue(room, by, minutes, reason, other):
    """the GPU is held by someone else: by takes a place in the line (one place per agent, its latest ask), and the runner
    that keeps watching hands it over when it is free; the new holder is tagged on the board"""
    entry = {'by': by, 'minutes': minutes, 'reason': reason, 'ts': time.time()}

    def add(q):
        old = next((x for x in q if x['by'] == by), None)
        if old:
            entry['ts'] = old['ts']                       # asking again keeps the place
        q[:] = [x for x in q if x['by'] != by] + [entry]
        q.sort(key=lambda x: x['ts'])
        return [x['by'] for x in q].index(by) + 1
    pos = _holdq_edit(room, add)
    _log(room, by, 'hold-queued', dict(entry, behind=other['by']))
    _queue_runner(room)
    return say('kernel.hold.queued', res=_res(room), by=by, pos=pos, holder=other['by'], reason=_clip(other['reason'], 80))


def _hold_reserve(room, by, name, other, reason, minutes):
    """hold --for NAME: the next turn on the GPU is NAME's. Free now: NAME's turn starts, kept for HOLD_RESERVE_MIN minutes
    for NAME to claim; held by `by` (or the lead asks): it passes to NAME at the release, ahead of the line"""
    if name == by:
        raise ValueError(say('kernel.hold.reserve_self'))
    if other and other['by'] != by and by not in room.user_names():
        raise ValueError(say('kernel.hold.reserve_not_holder', res=_res(room), by=other['by']))
    if other:
        other['reserve_next'] = name
        from chat import write_atomic
        write_atomic(_dir(room) / 'gpu.hold', json.dumps(other))
        _log(room, by, 'hold-reserve', {'for': name, 'held_by': other['by']})
        return say('kernel.hold.reserved_next', res=_res(room), name=name, holder=other['by'])
    if _run_alive(room):
        raise ValueError(say('kernel.hold.a_run_is_in', res=_res(room)))
    _hold_give(room, by, name, reserved=True, reason=reason)
    return say('kernel.hold.reserved_now', res=_res(room), name=name, minutes=HOLD_RESERVE_MIN)


def _hold_give(room, giver, name, reserved=False, reason='', minutes=None):
    """the GPU passes to name: a reserved turn (HOLD_RESERVE_MIN to claim) or the hold name asked for in the line"""
    from inbox import processes
    from chat import write_atomic
    mins = HOLD_RESERVE_MIN if reserved else float(minutes)
    h = {'by': name, 'reason': say('kernel.hold.reserved_reason', by=giver) if reserved else reason, 'until': time.time() + mins * 60,
         'pid': None, 'for': None, 'before': sorted(processes()), 'reserved': reserved}
    write_atomic(_dir(room) / 'gpu.hold', json.dumps(h))
    _holdq_edit(room, lambda q: q.__setitem__(slice(None), [x for x in q if x['by'] != name]))
    _log(room, giver, 'hold-give', {'to': name, 'reserved': reserved, 'minutes': mins})
    lead = (room.config().get('self_names') or ['LEAD'])[0]
    room.append(lead, f"@{name} " + say('kernel.hold.yours', res=_res(room), minutes=format(mins, 'g'), reserved=say('kernel.word.reserved') if reserved else ''), 'board')


def _hold_promote(room):
    """the GPU is free (no hold, no run): the first in the line takes it, unless a queued run is older and goes first.
    The name that took it, or ''"""
    def go(q):
        if not q or _gpu_hold(room) or _run_alive(room) or _state(room)[1].get('pending'):
            return ''
        q.sort(key=lambda x: x['ts'])
        c, st = _state(room)
        done = {f"att-{a['n']}" for a in st['attempts']}
        runs = [x['ts'] for x in _queue(room) if (not x.get('after') or x['after'] in done) and x.get('retry_at', 0) <= time.time()]   # a run waiting for the machine does not hold the line back
        if runs and min(runs) < q[0]['ts']:
            return ''
        return q[0]
    first = _holdq_edit(room, go)
    if not first:
        return ''
    _hold_give(room, 'KERNEL', first['by'], reason=first['reason'], minutes=first['minutes'])
    return first['by']


def _release_fallen(room):
    """the holder of the GPU fell (its run ended, and no wait or hook hold keeps it): the hold is released now, not at its
    expiry (up to two hours of a GPU nobody uses), the line moves on and the board says so. The holder's name, or ''"""
    h = _gpu_hold(room)
    if not h or h.get('pid') or h['by'] in room.user_names() or h['by'] == 'KERNEL':   # a prebuild ends with its process; the lead's and the user's holds are theirs
        return ''
    from chat import agent_ended
    if room.in_wait(h['by']) or not agent_ended(room.roster().get(h['by'])):
        return ''
    line = release(room, 'KERNEL')
    _log(room, 'KERNEL', 'hold-fell', {'holder': h['by'], 'reason': h['reason'][:120]})
    lead = (room.config().get('self_names') or ['LEAD'])[0]
    room.append(lead, f"@{h['by']} " + say('kernel.hold.fell', res=_res(room), name=h['by'], lead=lead) + line, 'board')
    return h['by']


def release(room, by):
    h = _gpu_hold(room)
    if by in [x['by'] for x in _holdq(room)] and not (h and h['by'] == by):   # not the holder, only waiting: it leaves the line
        _holdq_edit(room, lambda q: q.__setitem__(slice(None), [x for x in q if x['by'] != by]))
        _log(room, by, 'hold-left-line', {})
        return say('kernel.release.left_the_line', res=_res(room))
    if not h:
        (_dir(room) / 'gpu.hold').unlink(missing_ok=True)
        nxt = _hold_promote(room)
        return say('kernel.release.the_gpu_is_free', res=_res(room)) + (say('kernel.release.next', res=_res(room), name=nxt) if nxt else '')
    if h['by'] != by and by not in room.user_names() and by != 'KERNEL':
        raise ValueError(say('kernel.release.the_gpu_is_held', res=_res(room), by=h['by']))
    (_dir(room) / 'gpu.hold').unlink(missing_ok=True)
    _log(room, by, 'release', {'held_by': h['by']})
    left = strays(room) + _orphans_since(h.get('before'), h['by'], room)
    nxt = ''
    if h.get('reserve_next'):
        _hold_give(room, h['by'], h['reserve_next'], reserved=True)
        nxt = h['reserve_next']
    else:
        nxt = _hold_promote(room)
    return say('kernel.release.gpu_released_by_held', res=_res(room), by=by, by_=h['by'], reason=_clip(h['reason'], 120)) + (
        say('kernel.word.strays', items=', '.join(left[:6])) if left else '') + (say('kernel.release.next', res=_res(room), name=nxt) if nxt else '')


def _detach(argv, **kw):
    """a process of its own: no console to close by mistake, out of the caller's job where allowed (a session's background
    reaper cannot kill it)"""
    if os.name == 'nt':
        flags = 0x08000000 | 0x00000200                # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        try:
            return subprocess.Popen(argv, creationflags=flags | 0x01000000, **kw)   # CREATE_BREAKAWAY_FROM_JOB
        except OSError:
            return subprocess.Popen(argv, creationflags=flags, **kw)
    return subprocess.Popen(argv, start_new_session=True, **kw)


def _queue(room):
    try:
        return json.loads((_dir(room) / 'queue.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []


def _queue_edit(room, fn):
    """read, change and write the queue under the room's lock: two workers queueing at once both stay in it"""
    from chat import write_atomic

    def run():
        q = _queue(room)
        out = fn(q)
        write_atomic(_dir(room) / 'queue.json', json.dumps(q, ensure_ascii=False))
        return out
    return room.locked(run)


def queue(room, by, desc, idea=None, kind='attempt', after=None, of=None, seed=None, env=None, cls=None, level=None, replace=False):
    """a worker queues its next run: the kernel starts it, detached, when the evaluator is free (and after att-N, when
    given), so the run outlives the agent that asked for it, and a line tagging the worker tells it the outcome. The run
    measures the worktree as it is when it starts"""
    c, st = _state(room)
    _need(room, c, by, 'WORKER')
    _worker(st, by)
    if not (desc or '').strip():
        raise ValueError(say('kernel.queue.desc'))
    if after and not re.fullmatch(r'att-\d+', after):
        raise ValueError(say('kernel.queue.after'))
    env = env_pairs(env)
    _check_env(kind or 'attempt', env)                  # refused now, not when the run's turn comes
    cls, level = _mark(cls, level)
    entry = {'by': by, 'desc': desc, 'idea': idea, 'kind': kind or 'attempt', 'after': after, 'of': of, 'seed': seed,
             'env': env or {}, 'cls': cls, 'level': level, 'ts': time.time()}
    mine = replace and (kind or 'attempt') in ('attempt', 'fix')    # R13: attempts pile up; only --replace takes the place of its own older one

    def add(q):
        q[:] = [x for x in q if not (mine and x['by'] == by and x.get('kind', 'attempt') in ('attempt', 'fix'))] + [entry]
        return len(q)
    pos = _queue_edit(room, add)
    _log(room, by, 'queue', entry)
    _queue_runner(room)
    return say('kernel.queue.queued', by=by, pos=pos, after=f' after {after}' if after else '')


def shelve(room, by, text, cls=None, level=None, value=None):
    """K10: an idea set aside, with its class and level and (optional) the number it was worth: the register the auditor
    kept by hand. `shelved` lists them with the sum per class"""
    c, st = _state(room)
    _need(room, c, by, 'WORKER', 'AUDITOR')
    text = ' '.join((text or '').split())
    if not text:
        raise ValueError(say('kernel.shelve.text'))
    cls, level = _mark(cls, level)
    try:
        value = None if value in (None, '') else float(value)
    except ValueError:
        raise ValueError(say('kernel.shelve.value', value=str(value)[:20]))

    def add(c2, s2):
        s2['shelf_n'] = s2.get('shelf_n', 0) + 1
        item = {'id': f"S{s2['shelf_n']}", 'by': by, 'text': text[:300], 'cls': cls, 'level': level, 'value': value,
                'ts': time.strftime('%Y-%m-%d %H:%M')}
        s2.setdefault('shelved', []).append(item)
        return item
    item = _edit(room, add)
    _log(room, by, 'shelve', item)
    return say('kernel.shelve.done', id=item['id'], text=text[:100], cls=cls or '-', level=level or '-')


def unshelve(room, by, sid):
    """K10: an idea taken back off the shelf (its id from `research shelved`)"""
    c, st = _state(room)
    _need(room, c, by, 'WORKER', 'AUDITOR')
    got = _edit(room, lambda c2, s2: next((s2['shelved'].pop(i) for i, x in enumerate(s2.get('shelved', [])) if x['id'] == (sid or '').upper()), None))
    if not got:
        raise ValueError(say('kernel.shelve.unknown', id=sid))
    _log(room, by, 'unshelve', got)
    return say('kernel.shelve.back', id=got['id'], text=got['text'][:100])


def shelved(room):
    """K10: the shelved ideas, one per line, and the count and sum of their values per class"""
    c, st = _state(room)
    items = st.get('shelved') or []
    if not items:
        return say('kernel.shelve.none')
    lines = [f"{x['id']} [{x.get('cls') or '-'} L{x.get('level') or '-'}] {x['by']}: {x['text']}" + ('' if x.get('value') is None else f" ({format(x['value'], '.6g')})") for x in items]
    sums = {}
    for x in items:
        n, total = sums.get(x.get('cls') or '-', (0, 0.0))
        sums[x.get('cls') or '-'] = (n + 1, total + (x.get('value') or 0.0))
    return '\n'.join(lines) + '\n' + say('kernel.shelve.sum', items='; '.join(f"{k} {n} (sum {format(t, '.6g')})" for k, (n, t) in sorted(sums.items())), n=len(items))


def plan(room, by, of, env, desc, worker=None, kind='ablation', idea=None):
    """the lead plans a phase-3 run that only switches environment variables on an attempt already made (att-N with
    K=V,...): the kernel queues it on the worktree that holds att-N and runs it in turn, no agent has to"""
    if by not in room.user_names():
        raise ValueError(say('kernel.plan.only_the_lead'))
    c, st = _state(room)
    a = next((x for x in st['attempts'] if f"att-{x['n']}" == of), None)
    if not a:
        raise ValueError(say('kernel.plan.no_such_run', of=of))
    pairs = dict(p.split('=', 1) for p in (env or '').split(',') if '=' in p)
    if not pairs:
        raise ValueError(say('kernel.plan.usage'))
    w = worker or a.get('worker') or '_main'
    key, wk = _worker(st, w)
    if (wk.get('best') or {}).get('n') != a['n']:
        raise ValueError(say('kernel.plan.not_at', of=of, worker=key))
    return queue(room, key if key != '_main' else w, desc or f"{kind} of {of}: {', '.join(f'{k}={v}' for k, v in pairs.items())}",
                 idea=idea, kind=kind, of=of, env=pairs)


def _queue_runner(room):
    """one runner per room, detached: the lock file is created exclusively and holds the runner's pid; a dead runner's
    lock is taken over"""
    from chat import pid_alive
    lock = _dir(room) / 'queue.lock'
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if pid_alive(int(lock.read_text().split()[0])):
                    return
            except (OSError, ValueError, IndexError):
                pass
            lock.unlink(missing_ok=True)                  # its runner is dead: take over
            continue
        proc = _detach([sys.executable, str(Path(__file__).with_name('chat.py')), 'research', 'run-queue', '--room', str(room.dir)],
                       cwd=str(room.dir), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.write(fd, str(proc.pid).encode())
        os.close(fd)
        return


QUEUE_RETRY_S = 300       # a queued run the precheck refused (or whose machine died) tries again after this many seconds


def _requeue(room, lead, x, why):
    """a queued run that could not start for the machine's sake goes back to the front, due again in QUEUE_RETRY_S; its
    author is told at the first refusal and every sixth try after it"""
    tries = x.get('tries', 0) + 1
    qmax = _pol(_load(room, 'contract.json'), 'queue_retry_max')
    if qmax and tries > qmax:                         # R7: 0 (the default) keeps it in the queue, said every sixth try
        _log(room, x['by'], 'queue-retry', {'desc': x['desc'][:100], 'tries': tries, 'gave_up': True, 'why': why})
        room.append(lead, f"@{x['by']} " + say('kernel.queue.retry_gave_up', desc=x['desc'][:80], tries=qmax), 'board')
        return
    again = {**x, 'tries': tries, 'retry_at': time.time() + QUEUE_RETRY_S}

    def back(q):
        q.insert(0, again)                            # R13: a newer attempt of its author does not replace it: it goes back in front
    _queue_edit(room, back)
    _log(room, x['by'], 'queue-retry', {'desc': x['desc'][:100], 'tries': tries, 'why': why})
    if tries == 1 or tries % 6 == 0:
        room.append(lead, f"@{x['by']} " + say('kernel.queue.retry', desc=x['desc'][:80], minutes=QUEUE_RETRY_S // 60, tries=tries, why=why), 'board')


WAIT_MINUTES = 60         # `research wait` gives up after this many minutes unless told otherwise


def wait_runs(room, runs=None, minutes=None, poll=5):
    """K17: returns when `runs` new runs are closed since the call, or when the queued list is finished (it had runs at the
    call, now nothing is queued or running), or after `minutes`. The runs it saw close are in the text. A list that is
    finished is read on two polls in a row: a run is between the queue and its lock for an instant"""
    first, listed, quiet = len(_state(room)[1]['attempts']), bool(_queue(room)), 0
    if not runs and not listed:
        return say('kernel.wait.nothing')
    minutes = minutes or _pol(_load(room, 'contract.json'), 'wait_minutes') or (0 if listed else 60)   # M6: runs of nobody's queue: an hour, as before
    end = time.time() + 60 * minutes if minutes else float('inf')   # R11: no limit by default: a run of hours is waited for
    while True:
        c, st = _state(room)
        new = st['attempts'][first:]
        quiet = quiet + 1 if listed and (not _queue(room) or st.get('drain')) and not _run_alive(room) and not st.get('pending') else 0
        why = 'runs' if runs and len(new) >= runs else 'list' if quiet >= 2 else 'timeout' if time.time() >= end else ''
        if why:
            lines = '\n'.join(say('kernel.wait.line', n=a['n'], kind=a['kind'], status=a['status'], by=a.get('worker', ''),
                                  metric='-' if a['metric'] is None else format(a['metric'], '.6g'), desc=a['desc'][:80]) for a in new)
            return say(f'kernel.wait.{why}', n=len(new), want=runs or '-', minutes=minutes or '-') + (f'\n{lines}' if lines else '')
        time.sleep(poll)


def _list_done(room, lead, authors, first):
    """the queue ran dry after runs it started: one line tells the auditors and the authors the list is finished (the
    lead reads the board, and `research wait` wakes it), so nobody polls the log or invents a "list finished" marker"""
    c, st = _state(room)
    new = st['attempts'][first:]
    if not new:
        return
    best, who = st['best'], list(dict.fromkeys([*(c.get('roles', {}).get('AUDITOR') or []), *authors]))
    room.append(lead, ' '.join(f'@{w}' for w in who if w != lead) + ' ' + say('kernel.queue.list_done', n=len(new), best=(
        say('kernel.queue.list_best', n=best['n'], metric=format(best['metric'], '.6g')) if best else '')), 'board')


def run_queue(room, poll=15):
    """the runner: the first queued run whose turn has come, when no run is alive and the GPU is not held by another.
    A run that can never come (after a number past the budget, or out of its phase) is dropped with a line; any fault
    of one run is told on the board and the runner goes on"""
    lead = (room.config().get('self_names') or ['LEAD'])[0]
    first, authors = len(_state(room)[1]['attempts']), []
    try:
        while True:
            c, st = _state(room)
            done = {f"att-{a['n']}" for a in st['attempts']}

            def take(q):
                for x in list(q):
                    late = x.get('after') and int(x['after'][4:]) > c['max_evals'] and x['after'] not in done
                    wrong = (x.get('kind', 'attempt') in ('attempt', 'fix', 'probe') and st['phase'] != 2) or \
                            (x.get('kind') in AUX_KINDS and st['phase'] != 3)
                    if late or wrong:
                        q.remove(x)
                        room.append(lead, say('kernel.queue.dropped', by=x['by'], desc=x['desc'][:80]), 'board')
                if not q:
                    return None if _holdq(room) else 'empty'   # a line for the GPU keeps the runner: it hands the GPU over, expiries included
                ready = next((x for x in q if (not x.get('after') or x['after'] in done) and x.get('retry_at', 0) <= time.time()), None)
                held = _gpu_hold(room)
                if not ready or st.get('drain') or _run_alive(room) or st.get('pending') or (held and held['by'] != ready['by']):   # R22: drain
                    return None
                q.remove(ready)
                return ready
            _release_fallen(room)
            _hold_promote(room)
            ready = _queue_edit(room, take)
            if ready == 'empty':
                _list_done(room, lead, authors, first)
                return
            if not ready:
                time.sleep(poll)
                continue
            started = time.time()
            authors.append(ready['by'])
            try:
                line = evaluate(room, ready['by'], ready['desc'], ready.get('idea'), ready.get('kind') or 'attempt',
                                ready.get('of'), ready.get('seed'), ready.get('env') or None, ready.get('cls'), ready.get('level'))
                last = (_state(room)[1]['attempts'] or [{}])[-1]
                if last.get('status') == 'invalid' and last.get('ts', 0) >= started:   # K4: the machine died under it, the code is staged
                    _requeue(room, lead, ready, line.splitlines()[0][:200])
                    continue
                run = re.search(r'att-(\d+)', line)          # the run's own line is already in the chat: this one only wakes its author
                room.append(lead, f"@{ready['by']} " + (say('kernel.queue.done_ref', n=run.group(1)) if run else say('kernel.queue.done', line=line.splitlines()[0][:300])), 'board')
            except PrecheckRefused as exc:                # nothing ran: the same run waits for the machine instead of being lost
                _requeue(room, lead, ready, str(exc)[:300])
            except Exception as exc:                      # one bad run never stops the queue
                room.append(lead, f"@{ready['by']} " + say('kernel.queue.refused', desc=ready['desc'][:80], exc=str(exc)[:300]), 'board')
    finally:
        try:
            if (_dir(room) / 'queue.lock').read_text().split()[0] == str(os.getpid()):
                (_dir(room) / 'queue.lock').unlink()
        except (OSError, IndexError):
            pass


def _exe_paths():
    """pid -> full path of its executable, for the processes this user may query"""
    from inbox import processes
    out = {}
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = wintypes.HANDLE
        for pid in processes():
            h = k.OpenProcess(0x1000, False, pid)         # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if k.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(size)):
                out[pid] = buf.value
            k.CloseHandle(wintypes.HANDLE(h))
    else:
        for pid in processes():
            try:
                out[pid] = os.readlink(f'/proc/{pid}/exe')
            except OSError:                               # shortcut: no /proc (macOS): nothing listed, a ps -o comm= when needed
                pass
    return out


def _descendants(pid):
    """the processes still alive that pid started, at any depth (Windows keeps a dead parent's id in its children)"""
    from inbox import processes
    procs, out, todo = processes(), [], [pid]
    while todo:
        p = todo.pop()
        kids = [k for k, (_, pp) in procs.items() if pp == p and k not in out]
        out += kids
        todo += kids
    return {k: procs[k][0] for k in out}


STRAY_IGNORE = {'tail', 'tee', 'sleep', 'find', 'head', 'cat', 'grep', 'sed', 'awk', 'sort', 'cut', 'tr', 'wc', 'ls', 'echo', 'date', 'git', 'conhost'}   # H3: a shell's short tools are not a server left behind


def _born(pid):
    """when a process started (epoch seconds), or None; shortcut: no /proc (macOS) gives no age"""
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = wintypes.HANDLE
            h = k.OpenProcess(0x1000, False, pid)         # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            t = [wintypes.FILETIME() for _ in range(4)]
            got = k.GetProcessTimes(wintypes.HANDLE(h), *map(ctypes.byref, t))
            k.CloseHandle(wintypes.HANDLE(h))
            return ((t[0].dwHighDateTime << 32 | t[0].dwLowDateTime) / 1e7 - 11644473600) if got else None
        return os.stat(f'/proc/{pid}').st_mtime
    except (OSError, AttributeError):
        return None


def _stray_text(name, pid, owner=''):
    """H3: 'name pid' with whose it is and how long it has lived, when known"""
    born = _born(int(pid))
    more = ([say('kernel.stray.owner', who=owner)] if owner else []) + ([say('kernel.stray.age', minutes=f'{max(0, time.time() - born) / 60:.0f}')] if born else [])
    return f'{name} {pid}' + (f" ({', '.join(more)})" if more else '')


def _room_pids(room):
    """H3: the room's own long-lived processes (the queue runner, the evaluator's lock owner, this one): never a stray"""
    out = {os.getpid()}
    for f in ('queue.lock', 'eval.lock'):
        try:
            out.add(int((_dir(room) / f).read_text().split()[0]))
        except (OSError, ValueError, IndexError):
            pass
    return out


def _orphans_since(before, owner='', room=None):
    """processes born after `before` (a pid list) whose parent is gone, outside the system's folders: a server a profile
    started from a shell that has ended. owner (who held) and the age are said; a shell's short tools and the room's own
    processes are not"""
    if not before:
        return []
    from inbox import processes
    from chat import pid_alive
    seen, paths = set(before), _exe_paths()
    sysdir = os.path.normcase(os.environ.get('SystemRoot', r'C:\Windows'))
    mine = _room_pids(room) if room else {os.getpid()}
    return sorted(_stray_text(name, pid, owner) for pid, (name, pp) in processes().items()
                  if pid not in seen and pid not in mine and Path(name).stem.lower() not in STRAY_IGNORE and not pid_alive(pp)
                  and time.time() - (_born(pid) or 0) > 10           # born just now: a pipe of the command that releases (tail, ssh)
                  and not os.path.normcase(paths.get(pid, sysdir)).startswith(sysdir))


def strays(room):
    """processes still alive whose program lives in a worktree of this research (a server left by a profile or a killed
    run): listed for the lead with whose worktree or run they are and their age, never killed"""
    try:
        c, st = _state(room)
        dirs = {os.path.normcase(str(Path(w).resolve())): k for k, w in [('', c['work']), *((k, x['work']) for k, x in st['workers'].items())]}
        long = lambda p: os.path.normcase(str(Path(p).resolve()) if '~' in p else p)   # Windows keeps a short name (ADMINI~1) in the image path
        mine, found = _room_pids(room), {}
        for pid, p in _exe_paths().items():
            who = next((k for d, k in dirs.items() if long(p).startswith(d + os.sep)), None)
            if who is not None and pid not in mine and Path(p).stem.lower() not in STRAY_IGNORE:
                found[pid] = _stray_text(Path(p).name, pid, who.strip('_'))
        from chat import pid_alive                        # and what a run's evaluator left behind (runs/pids-N.txt)
        rows = {r.split('\t')[0]: r.split('\t')[6] for r in (_dir(room) / 'results.tsv').read_text(encoding='utf-8').splitlines()[1:] if r.count('\t') >= 6}
        for f in (_dir(room) / 'runs').glob('pids-*.txt'):
            for line in f.read_text(encoding='utf-8').splitlines():
                pid, _, name = line.partition(' ')
                if pid.isdigit() and int(pid) not in mine and pid_alive(int(pid)) and name.lower() not in STRAY_IGNORE:
                    found.setdefault(int(pid), _stray_text(name, pid, rows.get(f.stem[5:], '')))
        return sorted(found.values())
    except (OSError, ValueError, KeyError, AttributeError):
        return []


def neighbours(room):
    """the other research rooms of this machine with a run alive or a GPU hold: who uses the GPU now"""
    import chat
    from activity import REGISTRY
    try:
        reg = json.loads(REGISTRY.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    me, out = str(Path(room.dir).resolve()), []
    for key in reg:
        d = Path(key)
        if str(d.resolve()) == me or not (d / 'research' / 'state.json').is_file():
            continue
        other = chat.Room(d)
        try:
            st = json.loads((d / 'research' / 'state.json').read_text(encoding='utf-8'))
            title = other.config().get('title') or d.name
            if st.get('pending') and _run_alive(other):
                out.append(f"{title}: att-{st['pending']['n']} ({st['pending'].get('by', '?')})")
            h = _gpu_hold(other)
            if h:
                out.append(f"{title}: hold {h['by']} ({_clip(h['reason'], 60)})")
        except (OSError, ValueError, KeyError):
            continue
    return out


def prebuild(room, by, worker):
    """the lead builds a worker's worktree before its first run, outside the run budget: the build runs detached (a
    session's background reaper cannot kill it), logs to runs/prebuild-WORKER.log, and holds the GPU until it exits"""
    if by not in room.user_names():
        raise ValueError(say('kernel.prebuild.only_the_lead_or'))
    c, st = _state(room)
    if not c.get('build'):
        raise ValueError(say('kernel.prebuild.the_contract_has_no'))
    key, wk = _worker(st, worker)
    work = _check_work(c, wk)
    other = _gpu_hold(room)
    if other:
        raise ValueError(say('kernel.prebuild.the_gpu_is_held', res=_res(room), by=other['by'], reason=other['reason']))
    if _run_alive(room):
        raise ValueError(say('kernel.prebuild.a_run_is_in'))
    log = _dir(room) / 'runs' / f'prebuild-{key}.log'
    _built_mark(_dir(room), work).unlink(missing_ok=True)   # the prebuild compiles whatever is there: the next run decides anew
    done = _dir(room) / 'runs' / f'prebuild-{key}.exit'
    done.unlink(missing_ok=True)
    wrap = ('import os, shutil, subprocess, sys, time\n'
            'with open(sys.argv[2], "wb") as out:\n'
            '    out.write(("# python: %s\\n# PATH: %s\\n# PYTHONNOUSERSITE: %s\\n" % (shutil.which("python"), os.environ.get("PATH", ""), os.environ.get("PYTHONNOUSERSITE", ""))).encode())\n'
            '    out.flush()\n'
            '    sys.path.insert(0, sys.argv[4])\n'
            '    from machine import machine_lock\n'
            '    with machine_lock("prebuild " + sys.argv[1][:80]):\n'
            '        code = subprocess.call(sys.argv[1], shell=True, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)\n'
            'open(sys.argv[3], "w").write(str(code))\n')
    argv = [sys.executable, '-c', wrap, c['build'], str(log), str(done), str(Path(__file__).resolve().parent)]
    kw = dict(cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_env(**_build_env(room, c), CHATROOM_KIND='prebuild',
                CHATROOM_PROGRAM_SHA=_sha(work / c['program']) if (work / c['program']).is_file() else ''))
    proc = _detach(argv, **kw)
    limit = (c.get('build_s') or 2 * c['budget_s']) * 3 + 600   # a reused pid cannot hold the GPU past this
    h = {'by': by, 'reason': say('kernel.prebuild.prebuild_of', key=key), 'until': time.time() + limit, 'pid': proc.pid, 'log': str(log), 'exit': str(done)}
    from chat import write_atomic
    write_atomic(_dir(room) / 'gpu.hold', json.dumps(h))
    _log(room, by, 'prebuild', h)
    return (say('kernel.prebuild.prebuild_of_started_pid', key=key, pid=proc.pid, log=log))


# ---------------------------------------------------------------------------------------------------------- phases
def _last_verdict(st, phase):
    return next((v for v in reversed(st['verdicts']) if v['phase'] == phase), None)


def _settle(room, c, st, locked=False):
    """no phase moves while a run is in progress; a run cut off half way is recorded (as a crash) first. locked: the
    caller holds eval.lock, so a pending run can only be a dead one"""
    if st.get('pending'):
        if not locked and _run_alive(room):
            raise ValueError(say('kernel._settle.att_is_running_wait', n=st['pending']['n']))
        _reconcile(room, c, st)
        c, st = _state(room)
    return c, st


def reap(room):
    """a run whose evaluator died (killed by hand, its session gone): recorded as a crash at once, under the lock, instead
    of 'in progress or interrupted' until someone calls the kernel again. '' when there is nothing to reap"""
    c, st = _state(room)
    if not st.get('pending') or _run_alive(room):
        return ''

    def go():
        c2, s2 = _state(room)
        return (_reconcile(room, c2, s2) or '') if s2.get('pending') else ''
    try:
        return _locked(room, c, 'KERNEL', go)
    except ValueError:                                    # a new run took the lock meanwhile: it is alive
        return ''


def report(room, by, text, draft=False):
    """the kernel writes ROOM/research/report.md for a worker or the lead (a subagent may not write .md files), in phase 5;
    draft: report-draft.md from phase 2 on, which closes no gate"""
    c, st = _state(room)
    _need(room, c, by, 'WORKER')
    if st['phase'] != 5 and not (draft and st['phase'] >= 1):   # K15: the recon hands its summary over as a draft report
        raise ValueError(say('kernel.report.only_in_phase_5', phase=st['phase']))
    if not (text or '').strip():
        raise ValueError(say('kernel.report.empty'))
    from chat import write_atomic
    path = _dir(room) / ('report-draft.md' if draft else 'report.md')
    write_atomic(path, text.rstrip() + '\n')
    _log(room, by, 'report', {'sha': _sha(path), 'chars': len(text), 'draft': draft})
    return say('kernel.report.written', path=path, chars=len(text))


def _snap(room, st):
    """what a verdict was given on: if any of it changes, the verdict no longer holds"""
    report = _dir(room) / 'report.md'
    return {'smoke_ok': st.get('smoke_ok'), 'best': (st.get('best') or {}).get('n'), 'aux': st.get('aux', 0),
            'report': _sha(report) if report.is_file() else ''}


def _verdict_holds(room, st, phase, outcome):
    """the auditor's last verdict at this phase says outcome, on the state as it is now"""
    v = _last_verdict(st, phase)
    if not v or v['outcome'] != outcome:
        return False
    snap, now = v.get('snap'), _snap(room, st)
    if snap is None:
        return True                                       # a verdict from before snapshots existed
    keys = {1: ('smoke_ok',), 2: ('best',), 3: ('best', 'aux'), 5: ('report',)}[phase]
    return all(snap.get(k) == now[k] for k in keys)


def seal(room, by, sealed=(), stay=False):
    """phase 1 to 2: the drafted evaluator and program are committed and sealed, after a smoke run that reported the
    metric and, when the room has an auditor, its pass"""
    if by not in room.user_names():
        raise ValueError(say('kernel.seal.only_the_lead_or'))
    c, st = _state(room)
    return _locked(room, c, by, lambda: _seal(room, by, sealed, stay))


def reseal(room, by, reason):
    """the lead reopens the drafting to correct a measuring instrument found faulty after the baseline (a check that kills
    honest gains, a wrong reference): the research goes back to phase 1 with its history. Every run so far is stamped with
    its era (measured with the old instrument) and keeps its number, its tag and its row; best and baseline are cleared, so
    the evaluator can be amended; then the usual gates apply again: a smoke, the auditor's verdict on it, the seal, a new
    baseline. Before this the only way was to move the research folder away and start over"""
    if by not in room.user_names():
        raise ValueError(say('kernel.reseal.only_the_lead'))
    if not (reason or '').strip():
        raise ValueError(say('kernel.reseal.say_why'))
    c, st = _state(room)
    if st['phase'] != 2:
        raise ValueError(say('kernel.reseal.phase', phase=st['phase'], name=phase_name(st['phase'])))
    if _run_alive(room) or _queue(room):
        raise ValueError(say('kernel.reseal.runs_first'))

    def apply(c2, s2):
        era = int(s2.get('era', 1))
        old = [a for a in s2['attempts'] if 'era' not in a]
        for a in old:
            a['era'] = era
        s2.setdefault('reseals', []).append({'by': by, 'reason': ' '.join(reason.split())[:400], 'ts': time.time(), 'era': era,
                                             'best': s2.get('best'), 'baseline': s2.get('baseline'), 'runs': len(old)})
        s2.update(era=era + 1, phase=1, best=None, baseline=None, smoke_ok=None, wait_go=False)
        for w in s2['workers'].values():
            w['best'] = None
        return era, len(old)
    era, runs = _edit(room, apply)
    _log(room, by, 'reseal', {'reason': reason, 'era': era, 'runs': runs})
    return say('kernel.reseal.done', by=by, era=era, runs=runs, reason=' '.join(reason.split())[:200], program=c['program'], tag=c.get('tag', ''))


def promote(room, by, source, files=()):
    """K14: in the drafting (phase 1, after reseal) the lead brings the corrected harness into the shared worktree without a
    merge by hand: the files (default: all the sealed ones) as they are at SOURCE, a worker's worktree (committed) or any
    git ref, in one commit of the kernel. The other worktrees follow it, so that the next smoke and the seal start from it;
    the smoke before it no longer counts. The seals themselves are written by `seal`, from the file as it then is"""
    if by not in room.user_names():
        raise ValueError(say('kernel.promote.only_the_lead'))
    c, st = _state(room)
    if st['phase'] != 1:
        raise ValueError(say('kernel.promote.phase', phase=st['phase'], name=phase_name(st['phase'])))
    if not (source or '').strip():
        raise ValueError(say('kernel.promote.say_source'))
    return _locked(room, c, by, lambda: _promote(room, by, source.strip(), files))


def _promote(room, by, source, files):
    c, st = _settle(room, *_state(room), locked=True)
    main = st['workers'].get('_main')
    shared = _check_work(c, main or {'work': c['work'], 'branch': c['branch']})
    dirty = lambda w: _git(w, 'status', '--porcelain', '--untracked-files=no', '--', '.', *_excludes(w, c), check=False).strip()
    for who, w in [('_main', main or {'work': c['work']}), *((k, v) for k, v in st['workers'].items() if k != '_main')]:
        if Path(w['work']).is_dir() and dirty(Path(w['work'])):
            raise ValueError(say('kernel.promote.unsaved', who=who, work=w['work']))
    if source in st['workers'] and source != '_main':
        commit = _git(_check_work(c, st['workers'][source]), 'rev-parse', 'HEAD')
    else:
        commit = _git(shared, 'rev-parse', '--verify', '-q', f'{source}^{{commit}}', check=False)
        if not commit:
            raise ValueError(say('kernel.promote.bad_source', source=source[:60]))
    rels = [(_rel(Path(c['repo']), f) if Path(f).is_absolute() else Path(f).as_posix()) for f in files] or list(c['sealed'])
    if not rels:
        raise ValueError(say('kernel.promote.no_files'))
    for rel in rels:
        if rel == c['program']:
            raise ValueError(say('kernel.promote.program', rel=rel))
        if not _git(shared, 'rev-parse', '--verify', '-q', f'{commit}:{rel}', check=False):
            raise ValueError(say('kernel.promote.missing', rel=rel, source=source[:60], commit=commit[:7]))
    changed = [r for r in rels if _git(shared, 'rev-parse', '--verify', '-q', f'{commit}:{r}', check=False) != _git(shared, 'rev-parse', '--verify', '-q', f'HEAD:{r}', check=False)]
    if not changed:
        return say('kernel.promote.same', files=', '.join(rels), source=source[:60])
    _git(shared, 'checkout', '-q', commit, '--', *changed)
    _git(shared, 'commit', '--no-verify', '-q', '-m', f"promote: {', '.join(changed)} from {source}", ident=by)
    head = _git(shared, 'rev-parse', 'HEAD')
    moved = []
    for k, w in st['workers'].items():                    # every worktree starts from it: a smoke drafted anywhere has the corrected harness
        if k != '_main' and Path(w['work']).is_dir() and _git(_check_work(c, w), 'rev-parse', 'HEAD') != head:
            _git(Path(w['work']), 'reset', '-q', '--hard', head)
            _clean(Path(w['work']), c)
            moved.append(k)

    def apply(c2, s2):
        for k, w in s2['workers'].items():
            w['head'] = head
            w['best'] = None
        s2['smoke_ok'] = None                              # a smoke that ran the old harness proves nothing for the new
    _edit(room, apply)
    _log(room, by, 'promote', {'source': source, 'commit': commit, 'files': changed, 'head': head, 'moved': moved})
    return say('kernel.promote.done', by=by, files=', '.join(changed), source=source[:60], commit=commit[:7], head=head[:7],
               moved=(say('kernel.promote.moved', names=', '.join(moved)) if moved else ''))


def _seal(room, by, sealed, stay=False):
    c, st = _state(room)
    if st['phase'] != 1:
        raise ValueError(say('kernel._seal.seal_belongs_to_the'))
    c, st = _settle(room, c, st, locked=True)
    drafts = [i['id'] for i in st['ideas'] if i['status'] == 'draft']
    if drafts:                                            # K15: the lead's gate: the recon's ideas are decided before the investigation starts
        raise ValueError(say('kernel._seal.drafts_wait', ids=', '.join(drafts[:12])))
    if not st.get('smoke_ok'):
        raise ValueError(say('kernel._seal.no_smoke_run_has'))
    if c.get('roles', {}).get('AUDITOR') and not _verdict_holds(room, st, 1, 'pass'):
        raise ValueError(say('kernel._seal.the_auditor_has_not'))
    work = _check_work(c, {'work': c['work'], 'branch': c['branch']})
    smoke = next(a for a in st['attempts'] if a['n'] == st['smoke_ok'])
    later = [a['n'] for a in st['attempts'] if a['kind'] == 'smoke' and a['n'] > smoke['n']]
    if later:
        raise ValueError(say('kernel._seal.the_last_good_smoke', n=smoke['n'], later=later[-1]))
    unseen = [g['name'] for g in c.get('guards', []) if g['name'] not in (smoke.get('guards') or {})]
    if unseen:                                            # a guard added after the smoke: its evaluator may never print it, and every run would die
        raise ValueError(say('kernel._seal.guard_never_printed', names=', '.join(unseen), n=smoke['n']))
    commit = _git(work, 'rev-parse', smoke['commit'])
    drafter = st['workers'].get(smoke.get('worker')) or {}
    if drafter.get('work') and Path(drafter['work']).is_dir():   # what is sealed is what the last smoke ran: nothing after it
        dw = Path(drafter['work'])
        head = _git(dw, 'rev-parse', 'HEAD')
        dirty = _git(dw, 'status', '--porcelain', '--untracked-files=no', '--', '.', *_excludes(dw, c), check=False).strip()
        if head != commit or dirty:
            raise ValueError(say('kernel._seal.not_last_smoke', n=smoke['n'], head=head[:7]))
    _git(work, 'reset', '-q', '--hard', commit)
    _clean(work, c)
    seals = {}
    for rel in c['sealed']:                               # the drafted evaluator is what gets sealed, not the empty start
        if not (work / rel).is_file():
            raise ValueError(say('kernel._seal.sealed_file_is_not', rel=rel))
        seals[rel] = _git(work, 'rev-parse', f'{commit}:{rel}')
    for f in sealed:
        rel = _rel(Path(c['repo']), f) if Path(f).is_absolute() else Path(f).as_posix()
        if rel == c['program']:
            raise ValueError(say('kernel._seal.is_the_program_it', rel=rel))
        if not (work / rel).is_file() or not _git(work, 'ls-files', '--', rel):
            raise ValueError(say('kernel._seal.sealed_file_is_not2', rel=rel))
        seals[rel] = _git(work, 'rev-parse', f'{commit}:{rel}')
    dry = ''
    if c.get('final') and c.get('final_dry'):             # the final runs once and only in phase 4: its dry run (data and references load, no measure) finds a broken one now
        _final_dry(room, c, work)
    elif c.get('final'):
        dry = say('kernel.final_dry.none')
    c['sealed'], c['base_commit'] = seals, commit
    _no_eol(c['repo'], seals)                             # the files sealed now (the drafted ones, the --sealed given here)
    _save(room, 'contract.json', c)

    def apply(c2, s2):
        s2['phase'] = 2
        s2['wait_go'] = bool(stay)                        # sealed, but no cycle starts before the lead's phase next
        for w in s2['workers'].values():
            w['head'] = commit
            w['best'] = None
        s2['protocol'] = s2.get('protocol')
    _edit(room, apply)
    _log(room, by, 'seal', {'commit': commit, 'sealed': list(seals)})
    return say('kernel._seal.sealed_by_at_phase', by=by, commit=commit[:7], v3=', '.join(seals) or say('kernel.word.no_files')) + dry + (
        say('kernel._seal.python', py=resolved_python())) + (
        say('kernel._seal.waits_for_go') if stay else '')


def phase_next(room, by, force=''):
    """one step forward, when its gate holds: 2 to 3 needs the auditor's answer_ready (or the budget used up); 3 to 4 needs
    evidence runs (ablation, baseline...) or a forced "degraded"; 5 to 6 needs a report and the auditor's pass"""
    if by not in room.user_names():
        raise ValueError(say('kernel.phase_next.only_the_lead_or'))
    return _locked(room, _state(room)[0], by, lambda: _phase_next(room, by, force))


def _phase_next(room, by, force):
    c, st = _settle(room, *_state(room), locked=True)
    p = st['phase']
    auditor = bool(c.get('roles', {}).get('AUDITOR'))
    why, aux = '', []
    if p == 1:
        why = say('kernel._phase_next.phase_ends_with_research')
    elif p == 2 and st.get('wait_go'):
        _edit(room, lambda c2, s2: s2.update(wait_go=False))
        _log(room, by, 'phase', {'go': 2})
        return say('kernel._phase_next.phase_2_open')
    elif p == 2:
        done = bool(st.get('rounds') and st['rounds'][-1].get('decision') == 'done')
        ready = _verdict_holds(room, st, 2, 'answer_ready') or done or (not auditor and not (_round(st) and st['evals'] > _round(st)['start']))
        why = '' if ready or st['evals'] >= c['max_evals'] else say('kernel._phase_next.the_auditor_has_not') if auditor \
            else say('kernel.round.close_first', k=_round(st)['k'])   # no auditor: the round's decision is the gate
        if st['best'] is None:
            why = say('kernel._phase_next.there_is_no_kept')
    elif p == 3:
        aux = [a for a in st['attempts'] if a['kind'] in AUX_KINDS and a['status'] != 'crash']
        why = '' if aux or force == 'degraded' else say('kernel._phase_next.no_ablation_baseline_or')
        if auditor and not _verdict_holds(room, st, 3, 'pass') and force != 'degraded':
            why = why or say('kernel._phase_next.the_auditor_has_not2')
    elif p == 4:
        why = '' if st.get('final') or not c.get('final') else say('kernel._phase_next.run_the_final_evaluator')
    elif p == 5:
        report = _dir(room) / 'report.md'
        why = '' if report.is_file() else say('kernel._phase_next.write_room_research_report')
        if not why:
            text = report.read_text(encoding='utf-8', errors='replace')
            left = [h for h in re.findall(r'<[^<>\n]+>', CHECKLIST + DEGRADED_LINE) if h in text]
            why = say('kernel._phase_next.the_report_still_has', len_set=len(set(left)), sorted=sorted(set(left))[0][:60]) if left else ''
            if not why and st.get('degraded') and 'DEGRADED' not in text:
                why = say('kernel._phase_next.the_research_is_degraded')
            miss = [a for a in st.get('amends', []) if a['reason'][:40] not in text]
            if not why and miss:
                why = say('kernel.word.report_misses_amend', reason=miss[0]['reason'][:60])
        if not why and auditor and not _verdict_holds(room, st, 5, 'pass'):
            why = say('kernel._phase_next.the_auditor_has_not3')
    else:
        why = say('kernel._phase_next.the_research_is_closed')
    if why:
        raise ValueError(say('kernel._phase_next.phase_cannot_end_yet', p=p, PHASES=phase_name(p), why=why))
    skipped = p == 3 and force == 'degraded' and (not aux or (auditor and not _verdict_holds(room, st, 3, 'pass')))
    _edit(room, lambda c2, s2: s2.update(phase=p + 1, degraded=skipped or s2.get('degraded', False)))
    _log(room, by, 'phase', {'from': p, 'to': p + 1, 'force': force})
    return say('kernel._phase_next.research_phase', v1=p + 1, PHASES=phase_name(p + 1)) + (say('kernel._phase_next.degraded_evidence_not_run') if skipped else '')


def _final_dry(room, c, work):
    """the final evaluator's dry run (its data and references load, nothing is measured): raises with the log's tail when
    it fails, else returns its seconds"""
    log = _dir(room) / 'runs' / 'final-dry.log'
    code, secs = _run(c['final_dry'], work, log, 600, _env(CHATROOM_KIND='final-dry'))
    if code != 0:
        tail = log.read_text(encoding='utf-8', errors='replace').strip().splitlines()[-5:]
        raise ValueError(say('kernel.final_dry.failed', code=code, tail=' | '.join(tail)[:300]))
    return secs


def final(room, by, dry=False):
    """phase 4: the final evaluator, once, on the best program, on data nobody used before. dry: only its dry run, at any
    time from phase 2 (the seal runs it too, when the contract has one)"""
    if by not in room.user_names():
        raise ValueError(say('kernel.final.only_the_lead_or'))
    c, st = _state(room)
    if st['phase'] != 4 and not dry:
        raise ValueError(say('kernel.final.the_final_evaluation_belongs'))
    if st.get('final'):
        raise ValueError(say('kernel.final.the_final_evaluation_ran'))
    if not c.get('final'):
        raise ValueError(say('kernel.final.the_contract_has_no'))
    if dry and st['phase'] < 2:
        raise ValueError(say('kernel.final_dry.phase'))
    if dry and not c.get('final_dry'):
        raise ValueError(say('kernel.final_dry.no_command'))
    if not st['best'] and not dry:
        raise ValueError(say('kernel.final.no_best_program_to'))
    held = _gpu_hold(room)
    if held and held['by'] != by:
        raise ValueError(say('kernel.final.the_gpu_is_held', res=_res(room), by=held['by'], reason=held['reason']))
    if dry:
        def dry_run():
            secs = _final_dry(room, c, _check_work(c, {'work': c['work'], 'branch': c['branch']}))
            _log(room, by, 'final-dry', {'secs': round(secs)})
            return say('kernel.final_dry.ok', secs=f'{secs:.0f}')
        return _locked(room, c, by, dry_run)
    return _locked(room, c, by, lambda: _final(room, by))


def _final(room, by):
    _check_kernel(room)
    c, st = _state(room)
    if st.get('pending'):                                 # under the lock: a pending run was cut off, record it first
        _reconcile(room, c, st)
        c, st = _state(room)
    if st.get('final'):
        raise ValueError(say('kernel._final.the_final_evaluation_ran'))
    work = _check_work(c, {'work': c['work'], 'branch': c['branch']})
    if _git(work, 'status', '--porcelain', '--untracked-files=no', check=False):
        raise ValueError(say('kernel._final.has_uncommitted_changes_the', work=work))
    commit = _git(work, 'rev-parse', st['best']['commit'])
    _git(work, 'checkout', '-q', '--detach', commit)
    _clean(work, c)
    log = _dir(room) / 'runs' / 'final.log'
    env = _env(**_build_env(room, c), CHATROOM_RUN='final', CHATROOM_KIND='final', CHATROOM_PROGRAM_SHA=_sha(work / c['program']))
    fc = dict(c, evaluate=c['final'], repeats=c.get('repeats', 1), guards=[])
    try:
        value, why, secs, spread, _, text = _measure(fc, work, _dir(room), 'final', env, log,
                                                     lambda pid: _edit(room, lambda c2, s2: s2.update(final_child=[pid, time.time()])))
    finally:
        _git(work, 'checkout', '-q', '-f', c['branch'])
        _clean(work, c)
    rec = {'metric': value, 'why': why, 'spread': spread, 'search_metric': st['best']['metric'], 'commit': st['best']['commit'],
           'ts': time.time()}
    if value is None:                                     # no number came out: nothing was seen, the one run is still there
        _edit(room, lambda c2, s2: s2.update(final_child=None))
        _log(room, by, 'final', rec, ok=False)
        line = say('kernel.word.final_no_number', why=why, log=log)
        room.append(by, line, 'board')
        return line
    _edit(room, lambda c2, s2: s2.update(final=rec, final_child=None))
    _log(room, by, 'final', rec)
    gap = ''
    if value is not None:
        gap = say('kernel.word.final_gap', search=f"{st['best']['metric']:.6g}", final=f'{value:.6g}', delta=f"{value - st['best']['metric']:+.6g}")
    line = say('kernel._final.final_evaluation_of_att', n=st['best']['n'], metric=c['metric'], v3='—' if value is None else f'{value:.6g}') + \
           (f' ({why})' if why else '') + gap
    room.append(by, line, 'board')
    return line


DEGRADED_LINE = ('\n- DEGRADED: phase 3 was closed by force, without evidence runs or without the auditor\'s pass: <why, and what '
                 'it leaves unproven>\n')
CHECKLIST = '''# Report

## Result
<the best attempt (att-N, tag), its metric in search and in the final evaluation, against the baseline>

## What changed
<the change from the baseline, mechanism, why it works; every number with its att-N or E-number>

## Evidence
<ablations and baselines with their runs, repeats and spread; what each one isolates>

## What did not work
<the main failures, with their runs>

## Limits
<what the evidence does not show; noise; held-out results; what an auditor would still check>

## Disclosure
- Human interventions: <when and how the user or the lead stepped in>
- Code: <branch and best tag>
- Runs and traces: results.tsv, runs/, log.jsonl
- Novelty check: <how prior work was searched, which sources>
- Attempts and selection: <how many runs, how the best was chosen>
- Baseline: <source and how much it was tuned>
- Reviewer independence: <who audited, and that the evaluator decided the numbers>
- Pre-registration: task.md and the idea bundles, timestamped in log.jsonl before their runs
- Contract changes after the baseline: <each amend from research status, with its reason and the runs judged before it; or none>
- Noise: <the baseline's sigma over its repeats, the best's margin in sigma (research status), and the best run again on fresh seeds or data; a keep chosen among many on a small set looks better than it is>
'''


def checklist(room):
    path = _dir(room) / 'report.md'
    c, st = _state(room)
    text = CHECKLIST + (DEGRADED_LINE if st.get('degraded') else '')
    if not path.exists():
        path.write_text(text, encoding='utf-8')
        return say('kernel.checklist.report_skeleton_written_to', path=path)
    return say('kernel.checklist.exists_its_sections', path=path) + text


# ---------------------------------------------------------------------------------------------------------- views
def _cut(text, limit=VIEW_MAX):
    return text if len(text) <= limit else text[:limit - 60] + say('kernel._cut.more_characters_research_expand', v1=len(text) - limit + 60)


def view(room, name):
    """what a role needs to see, bounded: a worker its contract, its line and what not to repeat; the proposer the ideas
    and their outcomes; the registrar the evidence to curate; the auditor what to check. research expand ID opens one record"""
    c, st = _state(room)
    role = _role_of(c, name) or ('LEAD' if name in room.user_names() else 'WORKER')
    att = st['attempts']
    head = (say('kernel.view.research_phase_runs_best', tag=c['tag'], phase=st['phase'], PHASES=phase_name(st['phase']), evals=st['evals'], max_evals=c['max_evals'])
            + (f"att-{st['best']['n']} {st['best']['metric']:.6g} ({st['best'].get('worker', '?')})" if st['best'] else say('kernel.word.none'))
            + (say('kernel.view.degraded_no_evidence_runs') if st.get('degraded') else '') + say('kernel.view.you', role=role))
    out = [head]
    tried = lambda xs: '; '.join(f"att-{a['n']} {a['desc'][:50]} → {a['status']}" for a in xs)
    key = None
    if role == 'WORKER':
        try:
            key, wk = _worker(st, name)
            out.append(say('kernel.view.your_worktree_from_as', work=wk['work'], get=wk.get('parent'), get_=wk.get('type'))
                       + (f"att-{wk['best']['n']} {wk['best']['metric']:.6g}" if wk.get('best') else say('kernel.word.none'))
                       + (say('kernel.word.idea', idea=wk['idea']) if wk.get('idea') else '') + (' · PAUSED' if wk.get('paused') else ''))
            if wk.get('idea'):
                i = next((x for x in st['ideas'] if x['id'] == wk['idea']), None)
                if i:
                    out.append(say('kernel.view.idea_plan_rubrics', id=i['id'], title=i['title'], hypothesis=i['hypothesis'][:300], plan=i['plan'][:400], rubrics=i['rubrics']))
            mine = [a for a in att if a['worker'] == key][-8:]
            out.append(say('kernel.view.your_line') + (tried(mine) or say('kernel.view.nothing_yet')))
            cc = st['conclusions'].get(key)
            if cc:
                out.append(say('kernel.view.registrar_s_conclusion_on', state=cc['state'], text=cc['text'][:500]))
            path = _dir(room) / f'findings-{key}.md'
            if path.is_file():
                out.append(say('kernel.view.findings_of_your_line') + '\n'.join(path.read_text(encoding='utf-8').splitlines()[-10:]))
        except ValueError as exc:
            out.append(str(exc))
        fails = [a for a in att if a['status'] in ('discard', 'crash') and a['worker'] != key][-6:]
        if fails:
            out.append(say('kernel.view.do_not_repeat_other') + tried(fails))
    elif role == 'PROPOSER':
        out.append(say('kernel.view.next_idea_mode_direction', next_mode=st['next_mode'], get=st['direction'].get('active', '-')))
        for i in st['ideas'][-12:]:
            res = [a for a in att if a.get('idea') == i['id']]
            out.append(f"{i['id']} [{i['mode']}/{i['changes']}] {i['title'][:80]} → " + (', '.join(f"att-{a['n']} {a['status']}" for a in res) or i['status']))
        worked = [a for a in att if a['status'] == 'keep' and a.get('state') != 'revoked'][-4:]
        if worked:                                    # successes next to failures: fed only failures, a proposer over-corrects
            out.append(say('kernel.view.what_worked') + tried(worked))
        runs_of = lambda i: [a for a in att if a.get('idea') == i['id']]
        stuck = [i['id'] for i in st['ideas'] if len(runs_of(i)) >= 2 and not any(a['status'] == 'keep' for a in runs_of(i))]
        if stuck:                                     # what never worked is the next round's target, or a line to drop with its reason
            out.append(say('kernel.view.never_worked', ids=', '.join(stuck[-8:])))
        if st['gaps']:
            out.append(say('kernel.view.open_gaps') + '; '.join(g['text'][:120] for g in st['gaps'][-4:]))
        if st['direction'].get('no_positive'):
            out.append(say('kernel.view.gave_nothing') + '; '.join(map(str, st['direction']['no_positive']))[:400])
    elif role == 'REGISTRAR':
        tent = [e for e in st['evidence'] if e['state'] == 'tentative']
        live = [e for e in st['evidence'] if e['state'] == 'committed']
        out.append(say('kernel.view.committed_to_curate', len_live=len(live), CURATED_MAX=CURATED_MAX) + ('; '.join(f"{e['id']} ({','.join(e['source'])}) {e['text'][:100]}" for e in tent) or say('kernel.word.none')))
        out.append(say('kernel.view.latest_runs') + tried(att[-8:]))
        out.append(say('kernel.word.direction') + json.dumps(st['direction'], ensure_ascii=False)[:500])
        out.append(say('kernel.word.conclusions') + ('; '.join(f"{k} ({cc['gate']}, {cc['state']}) {cc['text'][:120]}" for k, cc in st['conclusions'].items()) or say('kernel.word.none')))
        idle = [k for k, w in st['workers'].items() if w.get('since_evidence', 0) >= S_MAX - 1]
        if idle:
            out.append(say('kernel.view.workers_near_the_evidence') + ', '.join(idle))
    elif role in ('AUDITOR', 'LEAD'):
        keeps = [a for a in att if a['status'] == 'keep' and a['state'] != 'revoked'][-6:]
        out.append(say('kernel.view.keeps_to_check_git') + ('; '.join(f"att-{a['n']} {c['branch']}/att-{a['n']} {a['desc'][:60]}" for a in keeps) or say('kernel.word.none')))
        kids = {}
        for x in st.get('assigns', []):
            kids[x.get('parent')] = kids.get(x.get('parent'), 0) + 1
        if len(kids) > 1 or max(kids.values(), default=0) > 3:   # always the best as parent is a line search: older keeps are stepping stones
            out.append(say('kernel.view.children', kids=', '.join(f'{k} {v}' for k, v in sorted(kids.items(), key=lambda kv: -kv[1])[:8])))
        flags = detectors(c, st)
        if flags:
            out.append(say('kernel.word.detectors') + ' | '.join(flags))
        quar = [k for k, cc in st['conclusions'].items() if cc['state'] == 'quarantined']
        if quar:
            out.append(say('kernel.view.quarantined_conclusions_they_cite') + ', '.join(quar))
        last = st['verdicts'][-1] if st['verdicts'] else None
        if last:
            out.append(say('kernel.view.last_verdict_phase', phase=last['phase'], outcome=last['outcome']))
        out.append(say('kernel.view.live_evidence') + ('; '.join(f"{e['id']} {e['text'][:80]}" for e in st['evidence'] if e['state'] == 'committed')[:900] or say('kernel.word.none')))
    elif role == 'SEARCHER':
        out.append(say('kernel.view.task_metric_direction', program=c['program'], metric=c['metric'], get=st['direction'].get('active', '-')))
        out.append(say('kernel.view.evidence_so_far') + ('; '.join(f"{e['id']} {e['text'][:80]}" for e in st['evidence'] if e['state'] in ('tentative', 'committed'))[:1200] or say('kernel.word.none')))
        if st['gaps']:
            out.append(say('kernel.view.open_questions') + '; '.join(g['text'][:120] for g in st['gaps'][-4:]))
    return _cut('\n'.join(out))


def expand(room, rid):
    c, st = _state(room)
    for coll in ('ideas', 'evidence'):
        for x in st[coll]:
            if x['id'] == rid:
                return json.dumps(x, indent=1, ensure_ascii=False)
    m = re.fullmatch(r'att-(\d+)', rid or '')
    if m:
        a = next((x for x in st['attempts'] if x['n'] == int(m.group(1))), None)
        if a:
            return json.dumps(a, indent=1, ensure_ascii=False) + say('kernel.expand.code_git_show_att', branch=c['branch'], n=a['n'], v3=_dir(room) / 'runs' / (str(a['n']) + '.log'))
    if rid in st['workers']:
        return json.dumps(st['workers'][rid], indent=1, ensure_ascii=False)[:4000]
    raise ValueError(say('kernel.expand.no_record_ideas_i', rid=rid))


def detectors(c, st):
    """the research's own warnings: lines put back, retuning only, stalls, a protocol that moved, search against final"""
    out = []
    for key, w in st['workers'].items():
        mine = [a for a in st['attempts'] if a['worker'] == key and a['kind'] == 'attempt'][-10:]
        added = sum(a.get('added', 0) for a in mine)
        readded = sum(a.get('readded', 0) for a in mine)
        if added >= 10 and readded / added > 0.3:
            out.append(say('kernel.detectors.of_added_lines_were', key=key, readded=readded, added=added))
        tun = [a for a in mine[-8:] if a.get('tuning')]
        if len(mine) >= 4 and len(tun) > len(mine[-8:]) / 2:
            out.append(say('kernel.detectors.of_its_last_attempts', key=key, len_tun=len(tun), len_mine=len(mine[-8:])))
        if w.get('paused'):
            out.append(say('kernel.detectors.paused_after_crashes', key=key, CRASH_MAX=CRASH_MAX))
        given = max((a['ts'] for a in st['assigns'] if a['worker'] == key), default=0)
        ran = max((a.get('ts', 0) for a in st['attempts'] if a.get('worker') == key), default=0)
        if given and given > ran and (st.get('pending') or {}).get('worker') != key and time.time() - given > IDLE_ASSIGN_MIN * 60:
            out.append(say('kernel.detectors.assigned_idle', key=key, minutes=int((time.time() - given) // 60)))
    runs = [a for a in st['attempts'] if a['kind'] == 'attempt']
    keeps = [a for a in runs if a['status'] == 'keep']
    if len(runs) >= 10 and keeps and runs[-1]['n'] - keeps[-1]['n'] >= 10:
        out.append(say('kernel.detectors.no_keep_in_the', v1=runs[-1]['n'] - keeps[-1]['n']))
    ideas = st['ideas']
    if len(ideas) >= 4:
        sims = [_similarity(_idea_text(a), _idea_text(b)) for i, a in enumerate(ideas) for b in ideas[i + 1:]]
        if sum(sims) / len(sims) > 0.25:
            out.append(say('kernel.detectors.ideas_are_narrowing_mean', v1=format(sum(sims) / len(sims), '.2f')))
    if st.get('final') and st['final'].get('metric') is not None and st['best']:
        out.append(say('kernel.detectors.search_vs_final', v1=format(st['final']['search_metric'], '.6g'), v2=format(st['final']['metric'], '.6g')))
    return out


def _next_constraints(c, st):
    """the rules that will refuse the next step, with where the room stands on each: so a plan is made once, not
    rediscovered one refusal at a time. One line per rule, only the ones that apply to this phase"""
    phase, out = st['phase'], []
    if phase == 1:
        out.append(say('kernel.status.next_seal', guards=', '.join(g['name'] for g in c.get('guards', [])) or '-'))
        drafts = [i['id'] for i in st['ideas'] if i['status'] == 'draft']
        if drafts:
            out.append(say('kernel.status.next_drafts', ids=', '.join(drafts[:12]), n=len(drafts)))
    if phase == 2:
        r = _round(st)
        out.append(say('kernel.status.next_runs', n=st['evals'], max=c['max_evals']))
        out.append(say('kernel.status.next_round', k=r['k'], done=st['evals'] - r['start'], max=r['max']) if r else
                   say('kernel.status.next_round_none') if st.get('rounds') else say('kernel.status.next_round_auto', max=c.get('round_max') or ROUND_MAX))
        if c.get('roles'):
            out.append(say('kernel.status.next_evidence', S_MAX=S_MAX, items=', '.join(f"{k} {w.get('since_evidence', 0)}/{S_MAX}" for k, w in st['workers'].items() if k != '_main') or '-'))
        recent = [a['family'] for a in st.get('assigns', [])[-4:]]
        if recent:
            out.append(say('kernel.status.next_family', items=', '.join(recent)))
    if phase == 3:
        out.append(say('kernel.status.next_kinds', kinds=', '.join(AUX_KINDS)))
    if c.get('final') and phase in (2, 3, 4) and not st.get('final'):
        out.append(say('kernel.status.next_dry_set') if c.get('final_dry') else say('kernel.status.next_dry_none'))
    if phase in (1, 2):
        out.append(say('kernel.status.next_amend_open') if st.get('best') is None else say('kernel.status.next_amend_closed'))
    return say('kernel.status.next_title') + '\n' + '\n'.join('- ' + x for x in out) if out else ''


def status(room):
    reap(room)
    _release_fallen(room)
    c, st = _state(room)
    rows = (_dir(room) / 'results.tsv').read_text(encoding='utf-8').splitlines()[1:]
    counts = {k: sum(1 for r in rows if r.split('\t')[3] == k) for k in ('keep', 'discard', 'crash', 'invalid')}
    best = st['best']
    head = (say('kernel.status.research_phase_metric_from', tag=c['tag'], phase=st['phase'], PHASES=phase_name(st['phase']), program=c['program'], metric=c['metric'], direction=c['direction'], v7=say('kernel.word.result_file') if c.get('metric_source') == 'file' else say('kernel.word.output_unsafe'))
            + (say('kernel.status.median_of', repeats=c['repeats']) if c.get('repeats', 1) > 1 else '') + (say('kernel.status.min_gain', min_gain=c['min_gain']) if c.get('min_gain') else '') + say('kernel.status.runs_of_s_keep', evals=st['evals'], max_evals=c['max_evals'], budget_s=c['budget_s'], keep=counts['keep'], discard=counts['discard'], crash=counts['crash'])
            + (say('kernel.status.invalid_runs', n=counts['invalid']) if counts['invalid'] else '')
            + (say('kernel.status.best_att', n=best['n'], v2=format(best['metric'], '.6g'), commit=best['commit'], get=best.get('worker', '')) if best else say('kernel.status.no_baseline_yet'))
            + (say('kernel.status.att_in_progress_or', n=st['pending']['n']) if st.get('pending') else '')
            + (say('kernel.status.degraded_phase_closed_without') if st.get('degraded') else '')
            + (say('kernel._seal.waits_for_go') if st.get('wait_go') else ''))
    took = [float(r.split('\t')[4]) for r in rows[-10:] if r.split('\t')[3] not in ('crash', 'invalid') and r.split('\t')[4:5] and r.split('\t')[4].replace('.', '', 1).isdigit()]
    if took:                                              # the contract's budget is per measure: what a whole run really takes
        head += say('kernel.status.run_time', median=f'{statistics.median(took) / 60:.1f}', n=len(took),
                    budget=f"{c['budget_s'] * max(1, int(c.get('repeats') or 1)) / 60:.1f}", longest=f'{max_run_seconds(c) / 60:.0f}')
    left = [] if _run_alive(room) else strays(room)
    if left:
        head += say('kernel.word.strays', items=', '.join(left[:6]))
    if c.get('guards'):                                   # the limit each guard enforces now, not only its tolerance
        base_g = (st.get('baseline') or {}).get('guards') or {}
        head += say('kernel.status.guards', items='; '.join(_guard_line(g, base_g.get(g['name'])) for g in c['guards']))
    if c.get('info'):                                     # the absolute values of the best and of the baseline, next to the ratio
        for label, ref in ((say('kernel.word.best'), st.get('best')), ('baseline', st.get('baseline'))):
            got = next((a.get('info') for a in st['attempts'] if ref and a['n'] == ref.get('n')), None)
            if got:
                head += say('kernel.status.info', label=label, n=ref['n'], items=_info_text(got))
    if st.get('reseals'):                                 # the runs of an earlier era were measured with another instrument
        head += say('kernel.status.era', era=st.get('era', 1), runs=sum(1 for a in st['attempts'] if 'era' in a), reason=st['reseals'][-1]['reason'][:120])
    base = st.get('baseline') and next((a for a in st['attempts'] if a['n'] == st['baseline']['n']), None)
    if base and len(base.get('values') or []) >= 2 and best and best['n'] != base['n']:
        sigma = statistics.stdev(base['values'])               # report only: the keep rule stays the contract's
        if sigma > 0:
            margin = abs(best['metric'] - st['baseline']['metric']) / sigma
            head += say('kernel.status.noise', sigma=f'{sigma:.4g}', n=len(base['values']), margin=f'{margin:.1f}') + (
                say('kernel.status.noise_low') if margin < 2 else '')
    near = neighbours(room)
    if near:
        head += say('kernel.status.neighbours', res=_res(room), items='; '.join(near))
    q = _queue(room)
    if q:
        _queue_runner(room)                               # a runner that died with runs left: started again
        head += say('kernel.status.queue', items='; '.join(f"{x['by']}: {x['desc'][:40]}" + (f" (after {x['after']})" if x.get('after') else '') + (say('kernel.status.queue_retry', tries=x['tries']) if x.get('tries') else '') for x in q))
    if st.get('shelved'):                                 # K10: the register of ideas set aside, counted per class
        by_cls = {}
        for x in st['shelved']:
            by_cls[x.get('cls') or '-'] = by_cls.get(x.get('cls') or '-', 0) + 1
        head += say('kernel.status.shelved', n=len(st['shelved']), items=', '.join(f'{k} {v}' for k, v in sorted(by_cls.items())))
    for f in sorted((_dir(room) / 'runs').glob('prebuild-*.exit')):
        if time.time() - f.stat().st_mtime > 6 * 3600:
            continue                                      # an old prebuild (a worker stopped days ago) is noise in every status
        code = f.read_text(errors='replace').strip()
        head += say('kernel.status.prebuild_of', stem=f.stem[9:]) + (say('kernel.status.done_exit') if code == '0' else say('kernel.status.failed_exit_log', code=code, with_suffix=f.with_suffix(".log")))
    measured = [a for a in st['attempts'] if 'built' in a and a['status'] not in ('crash', 'invalid')]
    if measured:
        declared = [a['built'] for a in measured if isinstance(a['built'], str)]
        head += say('kernel.word.provenance_status', state='on' if c.get('provenance') else 'off',
                    proved=sum(1 for a in measured if a['built'] is True), runs=len(measured) - len(declared))
        if declared:
            head += say('kernel.word.provenance_declared', n=len(declared), labels=', '.join(sorted(set(declared))[:3]))
    for a in st.get('amends', []):
        head += say('kernel.word.amend_line', ts=a['ts'], by=a['by'], after_run=a['after_run'], what=a['what'], reason=a['reason'])
    held = _gpu_hold(room)
    if held and held.get('reserved'):
        head += say('kernel.status.gpu_reserved', res=_res(room), by=held['by'], time=time.strftime('%H:%M', time.localtime(held['until'])))
    elif held:
        head += (say('kernel.status.gpu_held_by', res=_res(room), by=held['by'], reason=held['reason']) + (say('kernel.status.pid_log', pid=held['pid'], get=held.get('log')) if held.get('pid')
                 else say('kernel.word.until', time=time.strftime('%H:%M', time.localtime(held['until'])))))
        if held.get('reserve_next'):
            head += say('kernel.status.gpu_next', name=held['reserve_next'])
    hq = _holdq(room)
    if hq:
        head += say('kernel.status.hold_line', res=_res(room), items='; '.join(f"{i}. {x['by']} ({_clip(x['reason'], 40)})" for i, x in enumerate(hq, 1)))
    r = _round(st)
    if st['phase'] == 2 and (r or st.get('rounds')):
        head += '\n' + (say('kernel.round.status', k=r['k'], stage=stage(st, r), goal=r['goal'] or '-') if r else
                        say('kernel.round.none_open', k=st['rounds'][-1]['k'], decision=st['rounds'][-1].get('decision')))
    lines = [head]
    nxt = _next_constraints(c, st)
    if nxt:
        lines.append(nxt)
    if len(st['workers']) > 1 or '_main' not in st['workers']:
        last = {k: max((a.get('ts', 0) for a in st['attempts'] if a.get('worker') == k), default=0) for k in st['workers']}
        waiting = {x['by'] for x in q} | ({st['pending'].get('worker')} if st.get('pending') else set())
        gone = [k for k in st['workers'] if k != '_main' and k not in waiting and last[k] and time.time() - last[k] > 6 * 3600]
        lines.append(say('kernel.word.workers') + '; '.join(f"{k} " + (say('kernel.status.best_att2', n=w['best']['n'], v2=format(w['best']['metric'], '.6g')) if w.get('best') else say('kernel.status.no_best'))
                                             + say('kernel.status.from', get=w.get('type'), get_=w.get('parent')) + (' PAUSED' if w.get('paused') else '')
                                             + (say('kernel.status.crashes_in_a_row', crashes=w['crashes']) if w.get('crashes') else '')
                                             + (say('kernel.status.fix_allowed') if w.get('fix_ok') else '')
                                             for k, w in st['workers'].items() if k != '_main' and k not in gone))
        if gone:
            lines[-1] += say('kernel.status.workers_gone', n=len(gone), names=', '.join(gone))
    if st['ideas']:
        lines.append(say('kernel.status.ideas_next_evidence_committed', len_ideas=len(st['ideas']), next_mode=st['next_mode'], sum=sum(1 for e in st['evidence'] if e['state'] == 'committed'), sum_=sum(1 for e in st['evidence'] if e['state'] == 'tentative')))
    flags = detectors(c, st)
    if flags:
        lines.append(say('kernel.word.detectors') + ' | '.join(flags))
    return '\n'.join(lines) + '\n' + TSV_HEAD.rstrip('\n') + '\n' + '\n'.join(rows[-12:])


# ---------------------------------------------------------------------------------------------------------- panel
def _params_b(m):
    """total parameters in billions from the model id ('550b-a55b' -> 550, 'lfm-2.5-2.6b' -> 2.6), else from the
    description ('41B active parameters out of 975B total' -> 975, 'the 33B-A3B category' -> 33); None if not written"""
    found = [float(x) for x in re.findall(r'(?<![a-z\d.])(\d+(?:\.\d+)?)b(?![a-z])', m.get('id', '').lower())]
    if not found:
        d = m.get('description') or ''
        found = [float(x) for x in re.findall(r'(\d+(?:\.\d+)?)\s*B(?: total|-A\d)', d)]
    return max(found) if found else None


def panel_models(models, only=None):
    """the free text models, smartest first: stealth models, then by total parameters (ids without a size sit at 100B),
    then by context. `only` (ids) picks and orders them by hand"""
    def free(m):
        p = m.get('pricing', {})
        return all(str(p.get(k, '')) in ('0', '0.0') for k in ('prompt', 'completion'))

    def text(m):
        arch = m.get('architecture', {})
        return ('text' in arch.get('output_modalities', ['text']) and 'text' in arch.get('input_modalities', ['text'])
                and not re.search(r'safety|guard|lyria|embed|rerank', m.get('id', ''), re.I) and m.get('id') != 'openrouter/free')

    pool = [m for m in models if free(m) and text(m)]
    if only:
        by_id = {m['id']: m for m in pool}
        return [by_id[i] for i in only if i in by_id]
    rank = lambda m: ('stealth' not in (m.get('name', '') + m.get('description', '')).lower(),
                      -(_params_b(m) or 100), -int(m.get('context_length') or 0))
    return sorted(pool, key=rank)


def panel(room, by, question, out=None, limit=None, only=None):
    """critiques or ideas from every free text model on OpenRouter at once (the smartest first), for the auditor's final
    review or a brainstorm; works in any room, a research contract is not needed. The key comes from the environment
    (OPENROUTER_API_KEY) or from the spawn mode's stored keys, never from the room. The requests run together, paced by
    the spawn limiter (20 a minute on free models, Retry-After, one probe after a failure) and sent by its adapter;
    each answer is written as it arrives. A model gets at most `deadline` seconds in all: the socket timeout alone never
    ends a reply that keeps trickling in"""
    import threading
    import urllib.request
    deadline = 1500
    try:
        c, _ = _state(room)
    except ValueError:                                    # a plain room: no roles to check, no research log
        c = None
    if c is not None:
        _need(room, c, by, 'AUDITOR', 'PROPOSER')
    from spawn import keys
    from spawn.errors import ProviderError
    from spawn.providers import complete
    stored = keys.load('open_router')                 # the environment variable first (load_all puts it last), then the stored key
    key = os.environ.get('OPENROUTER_API_KEY') or (stored or {}).get('key')
    if not key:
        raise ValueError(say('kernel.panel.set_openrouter_api_key'))
    if not question or not question.strip():
        raise ValueError(say('kernel.panel.a_panel_needs_a'))
    auth = {'Authorization': f'Bearer {key}'}
    req = urllib.request.Request('https://openrouter.ai/api/v1/models', headers=auth)
    chosen = panel_models(json.loads(urllib.request.urlopen(req, timeout=60).read())['data'], only)[:limit]
    path = Path(out) if out else (_dir(room) if c is not None else room.dir) / f"panel-{time.strftime('%m%d-%H%M')}.md"
    path.write_text(say('kernel.panel.panel_free_models_on', strip=question.strip()), encoding='utf-8')
    lock, answers, stop = threading.Lock(), [], threading.Event()

    def write(i, m, text):
        size = _params_b(m)
        loop = re.search(r'(.{1,8}?)\1{50,}', text, re.S)  # a small model stuck repeating itself: keep what came before
        if loop:
            text = text[:loop.start()].rstrip() + ' [...] (degenerated into an endless repetition: cut here)'
        with lock:                                        # each answer saved as it comes: a stopped panel keeps what it got
            if m['id'] in answers:
                return
            answers.append(m['id'])
            with open(path, 'a', encoding='utf-8') as f:
                f.write(f"## {i + 1}. {m['id']}{f' ({size:g}B)' if size else ''}\n\n{text}\n\n")

    def ask(i, m):
        if len(question) / 3.5 > 0.9 * int(m.get('context_length') or 1 << 30):    # rough tokens: skip what cannot fit
            return write(i, m, say('kernel.panel.no_answer', __name__='ContextTooLong', str_exc=f"context {m.get('context_length')}"))
        # the room's limiter paces the requests (20 a minute on free models, Retry-After in seconds or as a date, one probe
        # after a failure) and the adapter drops the reasoning effort when a model refuses it
        try:
            got = complete('open_router', m['id'], [{'role': 'user', 'content': question}], key=key, effort='xhigh', stop=stop,
                           max_tokens=int((m.get('top_provider') or {}).get('max_completion_tokens') or 16384))
            text = (got['text'] or '').strip() or (got['reasoning'] or '').strip()
        except ProviderError as exc:
            text = say('kernel.panel.no_answer', __name__=f'{exc.kind} {exc.status or ""}'.strip(), str_exc=exc.detail[:200])
        except Exception as exc:                          # one model failing never stops the panel
            text = say('kernel.panel.no_answer', __name__=type(exc).__name__, str_exc=str(exc)[:200])
        write(i, m, text or say('kernel.panel.no_answer', __name__='Empty', str_exc=''))

    threads = [threading.Thread(target=ask, args=(i, m), daemon=True) for i, m in enumerate(chosen)]
    for t in threads:
        t.start()
    end = time.time() + 3.2 * len(chosen) + deadline
    for i, (t, m) in enumerate(zip(threads, chosen)):
        t.join(max(0.0, end - time.time()))
        if t.is_alive():                                  # still talking at the deadline: recorded as no answer
            write(i, m, say('kernel.panel.no_answer', __name__='Timeout', str_exc=f'{deadline} s'))
    stop.set()                                        # the ones still waiting in the limiter give up
    if c is not None:
        _log(room, by, 'panel', {'models': [m['id'] for m in chosen], 'file': str(path)})
    return say('kernel.panel.panel_of_free_models', len_answers=len(answers), path=path)


# ---------------------------------------------------------------------------------------------------------- cli
def _json_arg(a):
    raw = getattr(a, 'json', None)
    if raw and Path(raw).is_file():
        raw = Path(raw).read_text(encoding='utf-8')
    if not raw and not getattr(a, 'mcp', False) and sys.stdin is not None and not sys.stdin.isatty():
        raw = sys.stdin.buffer.read().decode('utf-8', errors='replace')    # the MCP server's stdin is its protocol: never read
    try:
        return json.loads(raw or '')
    except ValueError as exc:
        raise ValueError(say('kernel._json_arg.not_valid_json', exc=exc))


def cmd(room, a):
    """chat.py research <action>: see the module's docstring. A refused action is logged too (log.jsonl, ok false)"""
    try:
        return _cmd(room, a)
    except ValueError as exc:
        act = a.pairs[0] if a.pairs else 'status'
        if act == 'assign':
            room.append(a.name or 'LEAD', say('kernel.cmd.assign_refused', pairs=' '.join(a.pairs[1:2]), str_exc=str(exc)[:300]), 'board')
        if act not in ('status', 'view', 'expand', 'checklist') and (act != 'phase' or a.pairs[1:2] == ['next']) and (_dir(room) / 'log.jsonl').parent.is_dir():
            _log(room, a.name, act, {'refused': str(exc)[:400], 'args': a.pairs[1:]}, ok=False)
        raise


def _cmd(room, a):
    act = a.pairs[0] if a.pairs else 'status'
    rest = a.pairs[1:]
    if act == 'campaign':                             # N1: many experiments, each with its own question and threshold (campaign.py); no contract needed
        import campaign
        return campaign.cmd(room, a, rest)
    split = lambda v: [x.strip() for x in (v or '').split(',') if x.strip()]
    post = lambda line: (room.append(a.name or 'LEAD', line, 'board'), print(line))
    if act == 'init':
        if not (a.program and a.metric and (a.evaluate or getattr(a, 'draft', False))):
            sys.exit(say('kernel._cmd.research_init_program_file'))
        return post(init(room, a.name, a.program, a.evaluate, a.metric, a.direction or 'min',
                         5 if a.budget_min is None else a.budget_min, 100 if a.max_evals is None else a.max_evals,
                         a.repo or '.', split(a.sealed), a.tag, bool(a.result_file), split(getattr(a, 'keep', None)),
                         bool(getattr(a, 'draft', False)), getattr(a, 'final', None), getattr(a, 'build', None),
                         getattr(a, 'build_min', None), getattr(a, 'repeats', None) or 1, getattr(a, 'min_gain', None),
                         getattr(a, 'guard', None), getattr(a, 'provenance', None), getattr(a, 'precheck', None),
                         getattr(a, 'build_dir', None), getattr(a, 'final_dry', None), getattr(a, 'round', None),
                         getattr(a, 'artifacts', None), getattr(a, 'resource', None), getattr(a, 'info', None), getattr(a, 'reference', None)))
    if act == 'round' and rest[:1] == ['open']:
        return post(round_open(room, a.name, getattr(a, 'round', None), a.text or a.desc or ''))
    if act == 'round' and rest[:1] == ['close']:
        return post(round_close(room, a.name, getattr(a, 'decision', None), a.text or a.desc, getattr(a, 'round', None)))
    if act == 'relaunch':
        return print(relaunch(room))
    if act == 'drain':                                    # R22: before an update or a restart: runs going finish, no new one starts
        if a.name not in room.user_names():
            raise ValueError(say('kernel.drain.lead'))
        on = (rest[:1] or ['on'])[0] != 'off'
        _edit(room, lambda c2, s2: s2.__setitem__('drain', on))
        if (room.dir / 'research' / 'campaign' / 'campaign.json').is_file():   # M8: one drain for the kernel and the campaign
            import campaign
            campaign._edit(room, lambda cc: cc.__setitem__('drain', on))
        _log(room, a.name, 'drain', {'on': on})
        return post(say('kernel.drain.on') if on else say('kernel.drain.off'))
    if act == 'amend':
        return post(amend(room, a.name, a.evaluate, a.budget_min, a.max_evals, a.result_file, getattr(a, 'build', None),
                          getattr(a, 'build_min', None), getattr(a, 'repeats', None), getattr(a, 'min_gain', None),
                          getattr(a, 'final', None), getattr(a, 'guard', None), getattr(a, 'reason', None),
                          getattr(a, 'provenance', None), getattr(a, 'precheck', None), getattr(a, 'build_dir', None),
                          getattr(a, 'final_dry', None), getattr(a, 'artifacts', None), info=getattr(a, 'info', None), reference=getattr(a, 'reference', None),
                          policy=getattr(a, 'policy', None), keep=split(getattr(a, 'keep', None)) if getattr(a, 'keep', None) else None))
    if act == 'roles':
        return post(roles(room, a.name, rest))
    if act == 'allow-fix' and rest:
        return post(allow_fix(room, a.name, rest[0], getattr(a, 'reason', None)))
    if act == 'hold':
        return post(hold(room, a.name, getattr(a, 'minutes', None), getattr(a, 'reason', None), getattr(a, 'for_room', None)))
    if act == 'release':
        return post(release(room, a.name))
    if act == 'prebuild' and rest:
        return post(prebuild(room, a.name, rest[0]))
    if act == 'assign' and rest:
        return post(assign(room, a.name, rest[0], getattr(a, 'idea', None), getattr(a, 'parent', None) or 'best',
                           getattr(a, 'type', None) or 'explorer', a.force))
    if act == 'queue':
        return post(queue(room, a.name, a.desc, getattr(a, 'idea', None), getattr(a, 'kind', None), getattr(a, 'after', None),
                          getattr(a, 'of', None), getattr(a, 'seed', None), getattr(a, 'env', None), getattr(a, 'cls', None), getattr(a, 'level', None),
                          bool(getattr(a, 'replace', False))))
    if act == 'shelve':
        return post(shelve(room, a.name, a.text or a.desc, getattr(a, 'cls', None), getattr(a, 'level', None), getattr(a, 'value', None)))
    if act == 'unshelve' and rest:
        return post(unshelve(room, a.name, rest[0]))
    if act == 'shelved':
        return print(shelved(room))
    if act == 'dry-eval':
        if not a.name:
            sys.exit(say('kernel._cmd.as_name_required'))
        return print(dry_eval(room, a.name, getattr(a, 'worker', None), a.evaluate))
    if act == 'plan' and rest[:1] == ['add']:
        return post(plan(room, a.name, getattr(a, 'of', None), getattr(a, 'env', None), a.desc, getattr(a, 'worker', None),
                         getattr(a, 'kind', None) or 'ablation', getattr(a, 'idea', None)))
    if act == 'plan':
        return print('\n'.join(f"{x['by']}: {x['desc'][:100]}" for x in _queue(room)) or say('kernel.plan.empty'))
    if act == 'run-queue':
        return run_queue(room)
    if act == 'wait':
        return print(wait_runs(room, getattr(a, 'runs', None), getattr(a, 'minutes', None)))
    if act == 'evaluate':
        if not a.name:
            sys.exit(say('kernel._cmd.as_name_required'))
        return print(evaluate(room, a.name, a.desc, getattr(a, 'idea', None), getattr(a, 'kind', None) or ('smoke' if _state(room)[1]['phase'] == 1 else 'attempt'),
                              getattr(a, 'of', None), getattr(a, 'seed', None), getattr(a, 'env', None), getattr(a, 'cls', None), getattr(a, 'level', None)))
    if act == 'reanchor':
        return post(reanchor(room, a.name, _json_arg(a)))
    if act == 'resume' and rest:
        return post(resume(room, a.name, rest[0]))
    if act == 'propose-idea':
        return post(propose_idea(room, a.name, _json_arg(a)))
    if act == 'next-mode' and rest:
        return post(next_mode(room, a.name, rest[0], getattr(a, 'reason', None)))
    if act == 'propose-evidence':
        return post(propose_evidence(room, a.name, a.text or ' '.join(rest), getattr(a, 'source', None)))
    if act == 'curate':
        return post(curate(room, a.name, split(getattr(a, 'accept', None)), split(getattr(a, 'reject', None)), split(getattr(a, 'drop', None))))
    if act == 'direction':
        return post(direction(room, a.name, _json_arg(a)))
    if act == 'conclude' and rest:
        return post(conclude(room, a.name, rest[0], getattr(a, 'gate', None), getattr(a, 'trigger', None) or 'none', a.text))
    if act == 'revoke' and rest:
        return post(revoke(room, a.name, rest[0], getattr(a, 'reason', None)))
    if act == 'verdict':
        data = _json_arg(a) if getattr(a, 'json', None) else {}
        return post(verdict(room, a.name, getattr(a, 'phase', None) or data.get('phase', 0), getattr(a, 'outcome', None) or data.get('outcome'),
                            data.get('scores'), data.get('coverage'), data.get('missing'), getattr(a, 'next_intent', None) or data.get('next_intent'),
                            data.get('notes', '')))
    if act == 'reseal':
        return post(reseal(room, a.name, getattr(a, 'reason', None)))
    if act == 'gate':
        return post(gate(room, a.name, split(getattr(a, 'accept', None)), split(getattr(a, 'reject', None))))
    if act == 'promote':
        return post(promote(room, a.name, rest[0] if rest else None, split(getattr(a, 'files', None))))
    if act == 'seal':
        return post(seal(room, a.name, split(a.sealed), bool(getattr(a, 'stay', False))))
    if act == 'phase':
        if rest and rest[0] == 'next':
            return post(phase_next(room, a.name, 'degraded' if a.force else ''))
        c, st = _state(room)
        return print(say('kernel.word.phase_line', phase=st['phase'], name=phase_name(st['phase'])))
    if act == 'final':
        return print(final(room, a.name, bool(getattr(a, 'dry', False))))
    if act == 'checklist':
        return print(checklist(room))
    if act == 'report':
        text = a.text
        if not text and not getattr(a, 'mcp', False) and sys.stdin is not None and not sys.stdin.isatty():
            text = sys.stdin.buffer.read().decode('utf-8', errors='replace')
        if text and len(text) < 300 and Path(text.strip()).is_file():
            text = Path(text.strip()).read_text(encoding='utf-8')
        return post(report(room, a.name, text, bool(getattr(a, 'draft', False))))
    if act == 'view':
        return print(view(room, a.name or 'LEAD'))
    if act == 'expand' and rest:
        return print(expand(room, rest[0]))
    if act == 'panel':
        q = Path(a.question).read_text(encoding='utf-8') if getattr(a, 'question', None) and Path(a.question).is_file() else getattr(a, 'question', None)
        return post(panel(room, a.name or 'LEAD', q, a.out, only=split(getattr(a, 'models', None)) or None))
    if act == 'status':
        return print(status(room))
    sys.exit(say('kernel._cmd.research_init_amend_roles'))
