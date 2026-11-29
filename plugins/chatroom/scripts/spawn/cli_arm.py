"""H4/H8: the official-CLI arm of `spawn consult` and `spawn council`: the same question to the coding CLIs already installed and
logged in on this computer (`--cli copilot,pi`, or `--cli all`), beside the free models, as `claude_arm` does for `claude -p`.

One adapter, one table. The rules, each held by a test (smoke_137_h.py):
- only a CLI that is installed (shutil.which); the plugin installs nothing; one that is not logged in says so in its row;
- every run is in a new empty temp folder that is removed after, with no flag that approves tools by itself (-y, --auto,
  --force, --yolo, --trust...); a CLI with no read-only way to run is not in TABLE but in EXCLUDED, with the reason;
- Kiro and Cursor are `off`: they run only when named, never in `all`, and the first time say a warning from their own terms;
- no token or cookie is read, no client is imitated: the CLI is run as its vendor documents it, with the user's own login."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from i18n import say as t

MAX_ARG = 24000           # characters of a prompt passed as an argument: a Windows command line stops at 32767
TIMEOUT = 900             # seconds a CLI may take before it is given up
FORBIDDEN = frozenset({'-y', '--yes', '--auto', '--auto-approve', '--force', '--yolo', '--trust', '--trust-all-tools', '--allow-all',
                       '--allow-all-tools', '--allow-all-paths', '--dangerously-skip-permissions'})
LOGIN = re.compile(r'not (?:logged|signed) in|log ?in\b|sign ?in\b|authenticat|unauthori[sz]ed|\b401\b|credential|no api key', re.I)
ANSI = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]')
SHIM = re.compile(r'"%_prog%"\s+"%dp0%\\([^"]+)"', re.I)      # the npm shim of a Node CLI: the line that starts node on its script

# name -> exe (first one found), args(prompt) the documented non-interactive run with its tools off, off: only when named, warn
TABLE = {
    'copilot': dict(exe=('copilot',), args=lambda p: [
        '-p', p, '-s', '--no-color', '--no-ask-user', '--no-custom-instructions', '--disable-builtin-mcps', '--no-remote',
        '--no-auto-update', '--available-tools=', '--deny-tool=shell', '--deny-tool=write']),
    'pi': dict(exe=('pi',), args=lambda p: ['--print', p, '--no-tools']),
    'codebuddy': dict(exe=('codebuddy',), args=lambda p: ['-p', p, '--tools', '']),
    'qoder': dict(exe=('qodercli', 'qoder'), args=lambda p: [       # --tools "" turns off every built-in tool, --strict-mcp-config every MCP server (docs.qoder.com/cli/cli-reference)
        '-p', p, '--tools', '', '--strict-mcp-config', '--permission-mode', 'dont_ask']),
    'kiro': dict(exe=('kiro-cli',), args=lambda p: ['chat', '--no-interactive', p], off=True),
    'cursor': dict(exe=('cursor-agent', 'agent'), args=lambda p: ['-p', p, '--mode', 'ask', '--output-format', 'text'], off=True),
}
EXCLUDED = ('kilo', 'opencode', 'cline', 'hermes')   # no documented way to run with the tools off: the reason is the locale key spawn.cli.why.<name>
# a name any program can have must be the CLI: its resolved path or the text of its shim holds this word (an IDE's `qoder`, another `agent`, another `pi`)
GENERIC = {'qoder': 'qodercli', 'agent': 'cursor', 'pi': 'pi-coding-agent'}


def warned_path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'cli_warned.txt'


def pick(spec, which=shutil.which):
    """(names to ask, notes to print) from `--cli NAMES|all`; ValueError with the text to show when a name is unknown.
    `all` is every on-by-default CLI that is installed; a named one that is not installed is left out and said."""
    asked = [s.strip().lower() for s in (spec or 'all').split(',') if s.strip()] or ['all']
    notes, names = [], []
    for n in asked:
        if n == 'all':
            names += [k for k, c in TABLE.items() if not c.get('off') and k not in names]
        elif n in EXCLUDED:
            notes.append(t('spawn.cli.excluded', name=n, why=t('spawn.cli.why.' + n)))
        elif n in TABLE:
            names += [n] if n not in names else []
        else:
            raise ValueError(t('spawn.cli.unknown', name=n, known=', '.join(list(TABLE) + ['all'])))
    ready = [n for n in names if exe_of(n, which)]
    gone = [n for n in names if n not in ready]
    if gone:
        notes.append(t('spawn.cli.missing', names=', '.join(gone)))
    if not ready:
        notes.append(t('spawn.cli.none'))
    return ready, notes


def looks_like(exe, path):
    """a generic name (pi, agent, qoder) is the CLI only when its resolved path or its shim names it"""
    mark = GENERIC.get(exe)
    if not mark:
        return True
    p = Path(path)
    text = str(p.resolve()).lower()
    try:
        if p.suffix.lower() in ('.cmd', '.bat', '.ps1', '.sh', '') and p.stat().st_size < 65536:
            text += p.read_text(errors='replace').lower()
    except OSError:
        pass
    return mark in text


def exe_of(name, which=shutil.which):
    """the full path of the CLI, or None when it is not installed. Looked up only in the absolute folders of PATH, never in the
    working folder (on Windows a copilot.cmd put in a project would otherwise be run), and a generic name must pass looks_like"""
    here = Path.cwd().resolve()
    safe = os.pathsep.join(d for d in os.environ.get('PATH', '').split(os.pathsep) if d and Path(d).is_absolute() and Path(d).resolve() != here)
    for e in TABLE[name]['exe']:
        found = which(e, path=safe)
        if found and Path(found).resolve().parent != here and looks_like(e, found):
            return found
    return None


def argv_of(path, args):
    """the command to run. A Windows .cmd shim of a Node CLI is skipped: node is started on its script, so the prompt is one
    argument with no cmd.exe in between; a shim that cannot be read that way is run as it is, and None when an argument
    holds a character cmd.exe would read (a quote, %, ^, &, |, <, >, a newline)"""
    p = Path(path)
    if sys.platform == 'win32' and p.suffix.lower() in ('.cmd', '.bat'):
        try:
            m = SHIM.search(p.read_text(errors='replace'))
        except OSError:
            m = None
        node = shutil.which('node')
        if m and node:
            return [node, str(p.parent / m.group(1)), *args]
        if any(re.search(r'[\r\n"%^&|<>]', a) for a in args):
            return None
    return [str(p), *args]


def _run(argv, cwd, timeout):
    r = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                       env={**os.environ, 'NO_COLOR': '1'})
    return r.returncode, r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace')


def warn_first(name, say=print, path=None):
    """the first time Kiro or Cursor is asked, a warning from their terms (the text is the locale key spawn.cli.warn.<name>); True when shown"""
    if not TABLE[name].get('off'):
        return False
    path = Path(path or warned_path())
    try:
        seen = set(path.read_text(encoding='utf-8').split())
    except OSError:
        seen = set()
    if name in seen:
        return False
    say(t('spawn.cli.warn.' + name))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(sorted(seen | {name})), encoding='utf-8')
    except OSError:
        pass
    return True


def ask(name, prompt, out, runner=None, which=shutil.which, timeout=TIMEOUT, min_chars=400):
    """one CLI, one question, in a new empty temp folder; the answer goes to OUT/cli-NAME.md. Returns the row (the shape of
    claude_arm's): model, status ok|failed, route, file, chars, s, tries [{kind, detail}]"""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    spec, path = TABLE[name], exe_of(name, which)
    row = {'model': f'cli:{name}', 'status': 'failed', 'route': Path(path or name).stem, 'file': None, 'tries': []}

    def fail(kind, detail):
        row['tries'].append({'kind': kind, 'detail': detail})
        return row

    kept = out / f'cli-{name}.md'
    if kept.is_file() and kept.stat().st_size >= min_chars:      # a rerun of the same command keeps what was answered, as the claude arm does; shortcut: the kept file is not compared with the question, a new question wants a new OUT_DIR
        row.update(status='ok', file=kept.name, chars=kept.stat().st_size, s=0, kept=True)
        return row
    if not path:
        return fail('missing', t('spawn.cli.missing', names=name))
    if len(prompt) > MAX_ARG:
        return fail('too_long', t('spawn.cli.tooLong', n=len(prompt), max=MAX_ARG))
    args = spec['args']('Question:\n' + prompt if prompt.lstrip().startswith('-') else prompt)
    argv = argv_of(path, args)
    if argv is None:
        return fail('unsafe_arg', t('spawn.cli.unsafeArg', name=name))
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix=f'cli-arm-{name}-') as cwd:
        try:
            code, text, err = (runner or _run)(argv, cwd, timeout)
        except subprocess.TimeoutExpired:
            return fail('timeout', t('spawn.cli.timeout', s=timeout))
        except OSError as exc:
            return fail('start', str(exc))
    text = ANSI.sub('', text).strip()
    row['s'] = round(time.time() - t0)
    if code != 0 or len(text) < min_chars:
        tail = ANSI.sub('', err or text).strip()[-300:]
        if LOGIN.search(tail):
            return fail('login', t('spawn.cli.login', exe=row['route']))
        return fail('exit' if code else 'short', f'exit {code}, {len(text)} characters: {tail}')
    file = f'cli-{name}.md'
    (out / file).write_text(f"# cli:{name}\n\n{row['route']} · {row['s']} s\n\n{text}\n", encoding='utf-8')
    row.update(status='ok', file=file, chars=len(text))
    return row


def run(names, prompt, out, say=print, runner=None, which=shutil.which, warned=None, **kw):
    """each named CLI in turn (they are few and each is one request); one line for each, the rows returned"""
    rows = []
    for n in names:
        warn_first(n, say, warned)
        r = ask(n, prompt, out, runner=runner, which=which, **kw)
        rows.append(r)
        say(t('spawn.cli.rowKept', name=n, file=r['file']) if r.get('kept') else t('spawn.cli.rowOk', name=n, s=r['s'], chars=r['chars'], file=r['file']) if r['status'] == 'ok'
            else t('spawn.cli.rowFailed', name=n, kind=r['tries'][-1]['kind'], detail=r['tries'][-1]['detail']))
    return rows
