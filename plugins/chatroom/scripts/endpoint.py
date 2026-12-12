"""A participant of a room that runs on ANY OpenAI-compatible endpoint (vLLM, llama.cpp, Ollama, LM Studio, your own server), driven
by OpenCode in a git worktree, posting its starts and ends in the room. Born as a draft for Qwen on a Blackwell (the room "Cantiere
Upstream", 11-12 Dec 2026); here it knows nothing of any one machine.

    chat.py endpoint add NAME url=http://host:port/v1 model=MODEL [context=170000] [output=50000] [image=1]
    chat.py endpoint list | remove NAME | check NAME | stop AGENT --room ROOM
    chat.py endpoint run AGENT endpoint=NAME dir=WORKTREE --room ROOM [stall=1200] [retry=1] [poll=30] [from=CAPO,...] [rules=FILE] "task"
                                                                    (the task as words, or on stdin)

`run` adds AGENT to the room as an external participant (no roster, no ping), then loops: post "parto", OpenCode on the task in the
worktree, post the commits and the last text of the model, then the next task. A task is the FIRST whole message after the previous
one, from the lead or the user (or `from=`), that tags AGENT: read from the room's file, never from the output of `read`, so a
status line, a TIMER or the agent's own words are never a task. An OpenCode that shows no sign of life for `stall` seconds (its
session in OpenCode's db, its output file) is ended with its children, said in the room and started again `retry` times.
Output of every round: ROOM/endpoint/AGENT/. No key is sent: for an endpoint that wants one, put the key in front with a proxy.
Standard library only."""
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import layers

NO_WINDOW = 0x08000000
NEW_GROUP = 0x00000200
KEYS = ('url', 'model', 'context', 'output', 'image')
OPTIONS = KEYS + ('endpoint', 'dir', 'stall', 'retry', 'poll', 'from', 'rules')
RULES = {
    'en': ("You work in the folder {dir} (a git worktree). Rules: one local commit per piece, a clear message; never git push, never touch "
           "files with credentials; do not reorder or reformat what the task does not ask for. A command that lasts more than a couple of "
           "minutes (a test suite, a build) is NOT run in the foreground, because OpenCode cuts it: run it in the background with nohup, "
           "write its output to a log file and read the tail of the log until it ends. When you finish, answer with: the commits (sha and "
           "title), the tests and their result, what is left."),
    'it': ("Lavori nella cartella {dir} (un worktree git). Regole: un commit locale per pezzo, con un messaggio chiaro; mai git push, mai "
           "toccare file con credenziali; non riordinare ne' riformattare cio' che il compito non chiede. I comandi che durano piu' di un paio "
           "di minuti (suite di test, build) NON si lanciano in primo piano, perche' OpenCode li taglia: lanciali in background con nohup, "
           "scrivi l'uscita in un file di log e leggine la coda finche' non finiscono. Alla fine rispondi con: i commit (sha e titolo), i "
           "test e il loro esito, cosa resta."),
}


# ------------------------------------------------------------------ the registry of endpoints
def registry_path():
    return layers.chatroom_dir() / 'endpoints.json'


def load():
    try:
        d = json.loads(registry_path().read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(d):
    p = registry_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, p)


def clean_name(name):
    if not re.fullmatch(r'[A-Za-z][\w-]{0,30}', name or ''):
        raise ValueError(f'endpoint name {name!r}: letters, digits, - and _, starting with a letter')
    return name.lower()


def add(name, kv):
    name = clean_name(name)
    unknown = sorted(set(kv) - set(KEYS))
    if unknown or not kv.get('url') or not kv.get('model'):
        raise ValueError('chat.py endpoint add NAME url=http://host:port/v1 model=MODEL [context=170000] [output=50000] [image=1]'
                         + (f' (unknown: {", ".join(unknown)})' if unknown else ''))
    if not re.match(r'https?://', kv['url']):
        raise ValueError(f'url {kv["url"]!r} must start with http:// or https://')
    ep = {'url': kv['url'].rstrip('/'), 'model': kv['model'], 'context': int(kv.get('context') or 170000), 'output': int(kv.get('output') or 50000),
          'image': int(kv.get('image') or 1)}   # images in: on, image=0 turns it off
    d = load()
    d[name] = ep
    save(d)
    return name, ep


def get(name):
    d = load()
    ep = d.get((name or '').lower())
    if not ep:
        raise ValueError(f'no endpoint {name!r}: chat.py endpoint add {name} url=... model=...' + (f' (known: {", ".join(d)})' if d else ''))
    return ep


def check(ep, timeout=15):
    """(ok, text): GET {url}/models answers, and then one chat completion of a few tokens does; the model listed or not is said"""
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(ep['url'] + '/models'), timeout=timeout) as r:
            listed = [x.get('id') for x in json.loads(r.read().decode('utf-8', 'replace')).get('data', []) if isinstance(x, dict)]
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return False, f'{ep["url"]}/models does not answer: {exc}'
    note = '' if not listed or ep['model'] in listed else f' (the model {ep["model"]!r} is not in its list: {", ".join(map(str, listed[:6]))})'
    body = json.dumps({'model': ep['model'], 'messages': [{'role': 'user', 'content': 'Reply with one word.'}], 'max_tokens': 300}).encode()   # a model that reasons first needs room to answer
    try:
        req = urllib.request.Request(ep['url'] + '/chat/completions', data=body, headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=max(timeout, 60)) as r:
            json.loads(r.read().decode('utf-8', 'replace'))
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return False, f'{ep["url"]} lists models but a completion fails: {exc}{note}'
    return True, f'ok, {int((time.time() - t0) * 1000)} ms{note}'


# ------------------------------------------------------------------ OpenCode
def opencode_config(name, ep):
    """the extra config OpenCode merges on top of the user's own (OPENCODE_CONFIG): this endpoint as a provider, and the two things an
    unattended agent must never do"""
    return {'$schema': 'https://opencode.ai/config.json',
            'providers': {name: {'name': name, 'package': '@opencode/ai/providers/openai-compatible',
                                 'settings': {'baseURL': ep['url'], 'headerTimeout': 900000, 'chunkTimeout': False},
                                 'models': {ep['model']: {'name': ep['model'], 'modelID': ep['model'],
                                                          'capabilities': {'tools': True, 'input': ['text', 'image'] if ep.get('image', 1) else ['text'], 'output': ['text'], 'reasoning': {'supported': True}},
                                                          'compatibility': {'reasoningField': 'reasoning_content'},
                                                          'limit': {'context': ep['context'], 'output': ep['output']}}}}},
            'permissions': [{'action': 'shell', 'resource': 'git push*', 'effect': 'deny'}, {'action': 'shell', 'resource': 'gh *', 'effect': 'deny'}]}


def find_opencode():
    """the command that starts OpenCode, as a list: CHATROOM_OPENCODE, else the real executable behind npm's shim on Windows (a .cmd
    shim goes through cmd.exe, which breaks a multi-line prompt), else the one in the PATH; None when there is none"""
    given = os.environ.get('CHATROOM_OPENCODE')
    if given:
        return [x.strip('"') for x in shlex.split(given, posix=os.name != 'nt')]   # on Windows split() keeps the quotes of a path with spaces
    found = shutil.which('opencode')
    if not found:
        return None
    p = Path(found)
    if os.name == 'nt' and p.suffix.lower() in ('.cmd', '.bat', '.ps1'):
        exe = p.parent / 'node_modules' / '@opencode' / 'cli' / 'bin' / 'opencode.exe'
        return [str(exe)] if exe.is_file() else None
    return [found]


def spawn(cmd, cwd, env, out, err):
    kw = {'creationflags': NEW_GROUP | NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
    return subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL, **kw)


def kill_tree(p):
    """end a process with everything it started (OpenCode starts its own server): on Windows ending the parent ends nothing else"""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(p.pid), '/T', '/F'], capture_output=True, creationflags=NO_WINDOW)
    else:
        try:
            os.killpg(p.pid, 9)
        except OSError:
            pass
    try:
        p.kill()
    except OSError:
        pass


def db_path():
    return Path(os.environ.get('CHATROOM_OPENCODE_DB') or Path.home() / '.local' / 'share' / 'opencode' / 'opencode.db')


# ------------------------------------------------------------------ what the loop reads from the room and from OpenCode
def rows(room):
    try:
        lines = (Path(room) / 'chat.jsonl').read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get('n'), int):
            out.append(d)
    return out


def senders(room, extra=()):
    try:
        c = json.loads((Path(room) / 'config.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        c = {}
    return {*c.get('self_names', ['LEAD']), c.get('user_name', 'USER'), *c.get('user_aliases', []), *extra}


def next_task(room, name, after, extra=()):
    """(n, whole text) of the first message after #after that gives `name` a task, or None"""
    tag = re.compile(rf'(?<![\w.])@{re.escape(name)}(?!\w)', re.I)
    ok = senders(room, extra)
    for m in rows(room):
        if m['n'] > after and m.get('from') in ok and not m.get('kind') and tag.search(m.get('text', '')):
            return m['n'], m['text'][:6000]
    return None


def progress(db, title, out, start):
    """epoch seconds of the last sign of life of one OpenCode run: its parts in OpenCode's db, its output file, the start"""
    last = float(start)
    try:
        last = max(last, os.stat(out).st_mtime)
    except OSError:
        pass
    try:
        c = sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=3)
        row = c.execute('select id, time_updated from session_v2 where title = ? order by time_created desc limit 1', (title,)).fetchone()
        if row:
            part = c.execute('select max(time_updated) from session_part where session_id = ?', (row[0],)).fetchone()[0] or 0
            last = max(last, row[1] / 1000, part / 1000)
        c.close()
    except (sqlite3.Error, OSError):
        pass                                          # a locked or missing db says nothing: the output file and the start still count
    return last


def final_text(path):
    texts = []

    def walk(o):
        if isinstance(o, dict):
            if o.get('type') == 'text' and isinstance(o.get('text'), str):
                texts.append(o['text'])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    try:
        for line in open(path, encoding='utf-8', errors='replace'):
            try:
                walk(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return (texts[-1] if texts else '(no text)')[:1500]


# ------------------------------------------------------------------ the loop
def run(room, agent, ep_name, workdir, task, stall=1200, poll=30, retry=1, extra_from=(), rules_file=None):
    room, workdir = Path(room), Path(workdir).resolve()
    chat_py = str(Path(__file__).resolve().with_name('chat.py'))
    env0 = {**os.environ, 'CHATROOM_RELAUNCHED': '1'}
    cfg = {}
    try:
        cfg = json.loads((room / 'config.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        pass
    lang = 'it' if str(cfg.get('lang', 'en')).startswith('it') else 'en'

    def t(it, en):
        return it if lang == 'it' else en

    def chat(*args, text=''):
        return subprocess.run([sys.executable, chat_py, *args, '--room', str(room)], input=text.encode('utf-8'), capture_output=True, env=env0, timeout=300)

    def post(text):                                   # a crossed message refuses the post: read, and again; else it stays in a file
        for attempt in range(2):
            if chat('post', '--as', agent, text=text).returncode == 0:
                return True
            chat('read', '--as', agent)
        with open(out_dir / 'post_failed.txt', 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M")}\n{text}\n\n')
        return False

    if not workdir.is_dir():
        raise ValueError(f'folder {workdir} does not exist')
    pidfile = room / 'endpoint' / agent / 'pid'
    if pidfile.is_file():                                # a second launcher for the same agent: 8 agents instead of 4 happened
        from chat import pid_alive
        try:
            old = int(pidfile.read_text().strip())
        except ValueError:
            old = 0
        if old and old != os.getpid() and pid_alive(old):
            raise ValueError(f'{agent} already runs (pid {old}); chat.py endpoint stop {agent} --room {room} ends it')
    ep = get(ep_name)
    cmd0 = find_opencode()
    if not cmd0:
        raise ValueError('OpenCode is not installed (https://opencode.ai): it is the program that runs the agent on the endpoint')
    out_dir = room / 'endpoint' / agent
    out_dir.mkdir(parents=True, exist_ok=True)
    pidfile.write_text(str(os.getpid()), encoding='utf-8')
    if agent not in cfg.get('participants', []) or agent not in str(cfg.get('external', '')).split(','):
        chat('add', '--participants', agent, '--external')
    cfg_path = out_dir / 'opencode.json'
    cfg_path.write_text(json.dumps(opencode_config(ep_name.lower(), ep), indent=1), encoding='utf-8')
    ok, said = check(ep)
    if not ok:
        post(t(f'{agent}: endpoint {ep_name} non raggiungibile ({said}), mi fermo.', f'{agent}: endpoint {ep_name} unreachable ({said}), stopping.'))
        return 3
    rules = RULES[lang].format(dir=workdir) + (('\n' + Path(rules_file).read_text(encoding='utf-8')) if rules_file else '')
    after = max((m['n'] for m in rows(room)), default=0)    # what is in the room already is no new task; it rises only by taking one
    task0, retries = task, 0
    env = {**os.environ, 'OPENCODE_CONFIG': str(cfg_path), 'OPENCODE_DISABLE_AUTOUPDATE': '1'}
    while True:
        stamp = time.strftime('%Y%m%d-%H%M%S')
        title = f'{agent} {stamp}'
        before = subprocess.run(['git', '-C', str(workdir), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        post(f'{agent} {t("parto", "start")} ({time.strftime("%H:%M")}): {task[:300]}')
        started = time.time()
        with open(out_dir / f'{stamp}.json', 'wb') as fo, open(out_dir / f'{stamp}.err', 'wb') as fe:
            p = spawn([*cmd0, 'run', '-m', f'{ep_name.lower()}/{ep["model"]}', '--auto', '--standalone', '--archived', '--format', 'json', '--title', title,
                       f'{task}\n\n{rules}'], str(workdir), env, fo, fe)
            stalled = 0
            while p.poll() is None:
                time.sleep(poll)
                if p.poll() is not None:
                    break
                last = progress(db_path(), title, out_dir / f'{stamp}.json', started)
                if time.time() - last > stall:
                    stalled = max(1, int((time.time() - last) / 60))
                    kill_tree(p)
                    break
            p.wait()
        commits = (subprocess.run(['git', '-C', str(workdir), 'log', '--oneline', f'{before}..HEAD'], capture_output=True, text=True).stdout.strip().splitlines()[:15]
                   if before else [])
        if stalled:
            post(t(f"{agent} appeso: nessun segno di vita di OpenCode da {stalled} min, l'ho fermato con i suoi processi ({time.strftime('%H:%M')}). Commit del giro: ",
                   f"{agent} stuck: no sign of life from OpenCode for {stalled} min, ended with its processes ({time.strftime('%H:%M')}). Commits of the round: ")
                 + ('\n'.join(commits) or t('nessuno', 'none')))
            if retries < retry:
                retries += 1
                task = task0 + t("\n\n(Il giro precedente si e' fermato senza finire. Riparti da dove eri: guarda git log e git status nella cartella e continua, non rifare cio' che e' gia' committato.)",
                                 "\n\n(The previous round stopped without finishing. Start again from where you were: read git log and git status in the folder and go on, do not redo what is committed.)")
                continue
            post(t(f'{agent}: appeso due volte sullo stesso compito, mi fermo. Serve il lead.', f'{agent}: stuck twice on the same task, stopping. The lead is needed.'))
            return 4
        retries = 0
        post(f'{agent} {t("fatto", "done")} ({t("codice", "code")} {p.returncode}, {time.strftime("%H:%M")}). {t("Commit", "Commits")}: '
             + ('\n'.join(commits) or t('nessuno', 'none')) + '\n' + final_text(out_dir / f'{stamp}.json'))
        got = next_task(room, agent, after, extra_from)
        if not got:
            post(t(f'{agent}: nessun compito nuovo per me, esco. Rilanciatemi con un @{agent}.', f'{agent}: no new task for me, leaving. Start me again with an @{agent}.'))
            return 0
        after, task = got[0], got[1]
        task0 = task


# ------------------------------------------------------------------ the CLI
def command(a, argv):
    """chat.py endpoint add|list|remove|check|run ..."""
    words = list(a.pairs)
    act = words.pop(0) if words else 'list'
    kv, rest = {}, []
    for w in words:
        k, sep, v = w.partition('=')
        if sep and k in OPTIONS:                      # a word of the task that looks like key=value stays in the task
            kv[k] = v
        else:
            rest.append(w)
    try:
        if act == 'add' and rest:
            name, ep = add(rest[0], kv)
            print(f'endpoint {name}: {ep["url"]} model {ep["model"]}, context {ep["context"]}')
            ok, said = check(ep)
            print(('ok: ' if ok else 'WARNING, it does not answer yet: ') + said)
            return 0
        if act == 'list':
            for n, ep in load().items():
                print(f'{n}: {ep["url"]} model {ep["model"]} context {ep["context"]}')
            return 0
        if act == 'remove' and rest:
            d = load()
            if rest[0].lower() not in d:
                raise ValueError(f'no endpoint {rest[0]!r}')
            del d[rest[0].lower()]
            save(d)
            print(f'endpoint {rest[0]} removed')
            return 0
        if act == 'stop' and rest and a.room:
            pidfile = Path(a.room) / 'endpoint' / rest[0] / 'pid'
            if not pidfile.is_file():
                raise ValueError(f'{rest[0]} has no pid file in {a.room}')
            pid = int(pidfile.read_text().strip())
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, creationflags=NO_WINDOW)   # the runner and OpenCode under it
            else:
                try:
                    os.killpg(os.getpgid(pid), 15)
                except OSError:
                    pass
            pidfile.unlink(missing_ok=True)
            print(f'{rest[0]} stopped (pid {pid} and what it started)')
            return 0
        if act == 'check' and rest:
            ok, said = check(get(rest[0]))
            print(said)
            return 0 if ok else 1
        if act == 'run' and rest and kv.get('endpoint') and kv.get('dir') and a.room:
            task = ' '.join(rest[1:]).strip() or (sys.stdin.read().strip() if not sys.stdin.isatty() else '')
            if task:
                return run(a.room, rest[0], kv['endpoint'], kv['dir'], task, stall=int(kv.get('stall', 1200)), poll=int(kv.get('poll', 30)),
                           retry=int(kv.get('retry', 1)), extra_from=[x for x in kv.get('from', '').split(',') if x], rules_file=kv.get('rules'))
    except ValueError as exc:
        sys.exit(f'error: {exc}')
    sys.exit('chat.py endpoint add NAME url=... model=... | list | remove NAME | check NAME | run AGENT endpoint=NAME dir=WORKTREE --room ROOM "task" | stop AGENT --room ROOM')
