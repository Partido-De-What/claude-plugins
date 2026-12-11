"""B1 of 1.5.1: when the lead's session falls, Claude Code's job takes every agent, relay and server it started, and nothing
said so (75 minutes, found by the user). Two answers, both outside any session:

- the watchdog, a Windows scheduled task (cron elsewhere, by hand) every few minutes: an open room whose relay is off and
  whose chat has stood still for `quiet` minutes is said once per stop, with a toast and a line in ROOM/WATCHDOG.log;
- `detach -- CMD`: a process started outside the session's job (WMI on Windows, a new session elsewhere), so a server
  outlives the session that started it. A heavy job is not the place for a server: what it leaves running dies with the
  session all the same.

    chat.py watchdog install [every=5] [quiet=15] | remove | status | check [quiet=15]
    chat.py detach [--out LOG] [--cwd DIR] -- CMD

Standard library only: the scheduled task runs it with a plain Python, through a launcher in <claude dir>/chatroom/bin that
finds the installed version (an update moves the plugin's folder)."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import ctxhook
import layers

TASK = 'chatroom-watchdog'
EVERY_MIN = 5
QUIET_MIN = 15
DAY = 86400
NO_WINDOW = 0x08000000
LAUNCHER = '''import json, os, sys
from pathlib import Path
c = Path(os.environ.get('CLAUDE_CONFIG_DIR') or {cfg!r})
p = Path(json.loads((c / 'plugins' / 'installed_plugins.json').read_text(encoding='utf-8'))['plugins']['chatroom@artyomita-plugins'][0]['installPath'])
sys.path.insert(0, str(p / 'scripts'))
import watchdog
sys.exit(watchdog.check_all(quiet={quiet}))
'''


def stopped(room, quiet=QUIET_MIN, now=None):
    """minutes an open room has stood still with its relay off, or None (closed, paused, never relayed, or alive)"""
    now = now or time.time()
    try:
        last = (room / 'chat.jsonl').stat().st_mtime
    except OSError:
        return None
    if now - last > DAY or not ctxhook.open_room(room) or not ctxhook.relay_off(room, grace=quiet * 60):
        return None
    mins = (now - last) / 60
    return mins if mins >= quiet else None


def toast(title, body):
    """a Windows notification (Windows PowerShell's WinRT); elsewhere nothing: the log line stays"""
    if os.name != 'nt':
        return False
    ps = ("$m=[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
          "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          "$t=$x.GetElementsByTagName('text');$t.Item(0).AppendChild($x.CreateTextNode($env:CR_T))>$null;$t.Item(1).AppendChild($x.CreateTextNode($env:CR_B))>$null;"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
          ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        return subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', ps], env={**os.environ, 'CR_T': title, 'CR_B': body},
                              capture_output=True, timeout=30, creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def check_all(quiet=QUIET_MIN, now=None, notify=toast):
    """every open room that stopped, said once per stop; returns 0 (a scheduled task needs no exit code)"""
    now = now or time.time()
    for room in ctxhook.rooms():
        mins = stopped(room, quiet, now)
        if mins is None:
            continue
        try:
            last = (room / 'chat.jsonl').stat().st_mtime
            told = ctxhook.jread(room / 'watchdog_told.json', {})
            if told.get('chat') == last:
                continue                              # this stop was said already: the next one after a new message
            title = (ctxhook.jread(room / 'config.json', {}).get('title') or room.name)[:60]
            lead = ctxhook.lead_of(room)
            body = f'{int(mins)} min still, relay off. {lead} session may have fallen: open it and run chat.py doctor --room "{room}"'
            (room / 'watchdog_told.json').write_text(json.dumps({'chat': last, 'at': now}), encoding='utf-8')
            with open(room / 'WATCHDOG.log', 'a', encoding='utf-8') as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(now))} {body}\n")
            ctxhook.note(room, {'kind': 'watchdog', 'what': 'stopped', 'minutes': int(mins)})
            print(f'{room}: {body}')
            notify(f'chatroom: {title}', body)
        except OSError:
            continue
    return 0


def launcher_path():
    return layers.chatroom_dir() / 'bin' / 'watchdog_launch.py'


def task_command(quiet=QUIET_MIN):
    """the scheduled task's command line: pythonw (no window every few minutes) on the launcher"""
    exe = Path(sys.executable)
    w = exe.with_name('pythonw.exe')
    return f'"{w if w.is_file() else exe}" "{launcher_path()}"'


def install(every=EVERY_MIN, quiet=QUIET_MIN):
    if os.name != 'nt':
        return print(f'add to crontab -e: */{every} * * * * {sys.executable} "{launcher_path()}"  (written now)') or write_launcher(quiet)
    write_launcher(quiet)
    r = subprocess.run(['schtasks', '/Create', '/TN', TASK, '/SC', 'MINUTE', '/MO', str(every), '/TR', task_command(quiet), '/F'],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    print((r.stdout or r.stderr).strip())
    return r.returncode


def write_launcher(quiet=QUIET_MIN):
    p = launcher_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(LAUNCHER.format(cfg=str(layers.chatroom_dir().parent), quiet=quiet), encoding='utf-8')   # Claude's folder as layers knows it
    return 0


def remove():
    if os.name != 'nt':
        return print('remove the line from crontab -e') or 0
    r = subprocess.run(['schtasks', '/Delete', '/TN', TASK, '/F'], capture_output=True, text=True, creationflags=NO_WINDOW)
    print((r.stdout or r.stderr).strip())
    return r.returncode


def status():
    if os.name == 'nt':
        r = subprocess.run(['schtasks', '/Query', '/TN', TASK, '/FO', 'LIST'], capture_output=True, text=True, creationflags=NO_WINDOW)
        print(r.stdout.strip() if r.returncode == 0 else f'{TASK}: not installed (chat.py watchdog install)')
    for room in ctxhook.rooms():
        told = ctxhook.jread(room / 'watchdog_told.json', {})
        if told:
            print(f"{room}: last said {time.strftime('%d/%m %H:%M', time.localtime(told.get('at', 0)))}")
    return 0


def detach(cmd, log=None, cwd=None):
    """start CMD outside this session's job; its output goes to log. Returns the new pid (0 when it did not start)"""
    cwd = str(Path(cwd or os.getcwd()).resolve())
    log = str(Path(log).resolve()) if log else os.devnull
    if os.name == 'nt':
        line = f'cmd.exe /c "{cmd} >> "{log}" 2>&1"'
        ps = ("$s=New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0};"
              "$r=Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$env:CR_CMD;CurrentDirectory=$env:CR_CWD;ProcessStartupInformation=$s};"
              "Write-Output \"$($r.ReturnValue) $($r.ProcessId)\"")
        r = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', ps], env={**os.environ, 'CR_CMD': line, 'CR_CWD': cwd},
                           capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
        m = re.search(r'^(\d+) (\d+)', r.stdout.strip())
        return int(m[2]) if m and m[1] == '0' else 0
    with open(log, 'ab') as out:
        return subprocess.Popen(['sh', '-c', cmd], cwd=cwd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True).pid


def command(a, argv):
    """chat.py watchdog ... | chat.py detach ...: the CLI"""
    if a.command == 'detach':
        words = argv[argv.index('--') + 1:] if '--' in argv else a.pairs
        cmd = ' '.join(words).strip()
        if not cmd:
            sys.exit('chat.py detach [--out LOG] [--cwd DIR] -- CMD')
        pid = detach(cmd, getattr(a, 'out', None), getattr(a, 'cwd', None))
        if not pid:
            sys.exit(f'detach: {cmd!r} did not start')
        print(f'detached: pid {pid}' + (f', output in {a.out}' if getattr(a, 'out', None) else ''))
        return 0
    act = (a.pairs[:1] or ['status'])[0]
    kv = dict(x.split('=', 1) for x in a.pairs[1:] if '=' in x)
    quiet = float(kv.get('quiet', QUIET_MIN))
    if act == 'install':
        return install(int(kv.get('every', EVERY_MIN)), quiet)
    if act == 'remove':
        return remove()
    if act == 'check':
        return check_all(quiet, notify=toast)
    if act == 'status':
        return status()
    sys.exit('chat.py watchdog install [every=5] [quiet=15] | remove | status | check [quiet=15]')
