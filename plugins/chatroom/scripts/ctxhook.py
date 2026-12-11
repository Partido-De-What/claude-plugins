"""Hooks of the chatroom around Claude Code's compaction (experimental, context; paper arXiv 2611.34147 and the benches in
claude-plugins-dev-tools/paper-contesto-nvidia). One script, four events:

- SubagentStart (a room agent starts or resumes): its --rule lines word for word, the rules a compaction lost (written by
  PostCompact), the room's decided conventions still in force, the frozen chapters, and how to come back after a compaction.
  Claude Code adds this context again at the next resume after an auto-compaction, so what a summary dropped comes back by
  itself. The text is stable (rules, not the state), so it does not change from one resume to the next.
- PreCompact (any compaction in a session that leads an open room, its agents' included): two lines for the summary: rules
  word for word, the room and LEAD.md paths. Bench 3: a generic "keep the facts" order did not help (16/16 without it, 13
  and 16/16 with it), so it asks only for what a summary paraphrases: rules.
- PostCompact: who compacted (the event's agent_id, else its transcript file agent-<id>.jsonl against the roster, else a
  session transcript = the lead; the name the summary mentions most only when the event says nothing), which of its rules
  the summary lost (fewer than 60% of a rule's words in the summary); the lost ones go to ROOM/notes/NAME.lost.md for the
  next SubagentStart, and an event ctx/compact goes to ROOM/events.jsonl (rules kept / total).
- SessionStart with source "compact" (the lead's own session): read ROOM/LEAD.md first, then the recap.
- PostToolUse and Stop of the lead's own session (B2 of 1.5.1: a room deaf for 61 minutes in a day, 31 at once, because the
  lead handled a wake and did not start its relay again): a tool call is told the relay is off, once in 10 minutes, with the
  command; the end of a turn is held, once, while the relay of an open room it leads is off. A paused room is left alone.
Rooms that look closed (a transcript written after the last message) are left out; sessions that lead no room are left
alone. Any fault lets everything through unchanged. Standard library only."""
import json
import re
import sys
import time
from pathlib import Path

import layers

TOOLS = 'select:mcp__chatroom__chat_read,mcp__chatroom__chat_post,mcp__chatroom__chat_wait,mcp__chatroom__chat_expand'
CAP = 3000            # characters of rules, conventions and chapters a start carries at most (they are read again at every turn)
KEPT = 0.6            # share of a rule's words the summary must hold for the rule to count as kept
DECISION = re.compile(r'^- D(\d+) \S+ \S+ [^:]*: (.*)$')


def read(p):
    try:
        return Path(p).read_text(encoding='utf-8')
    except OSError:
        return ''


def jread(p, default):
    try:
        return json.loads(read(p) or 'null') or default
    except ValueError:
        return default


def open_room(r):
    """a room still at work: the close steps write the transcript after the last message"""
    try:
        return not ((r / 'transcript.md').exists() and (r / 'transcript.md').stat().st_mtime >= (r / 'chat.jsonl').stat().st_mtime)
    except OSError:
        return True


def rooms():
    """the rooms of this machine, the most recently written first"""
    base = layers.chatroom_dir()
    out = []
    for f in ('rooms.json', 'known_rooms.json'):
        out += [Path(k) for k in jread(base / f, {})]

    def last(r):
        try:
            return (r / 'chat.jsonl').stat().st_mtime
        except OSError:
            return 0
    return sorted(dict.fromkeys(out), key=last, reverse=True)


def agent_room(aid):
    """(room, name) of a room agent by its id, else (None, None)"""
    for r in rooms():
        for name, a in jread(r / 'roster.json', {}).items():
            if a == aid:
                return r, name
    return None, None


def session_rooms(sid):
    """the open rooms this session leads (ROOM/sessions.json holds its id), the most recent first"""
    return [r for r in rooms() if sid and sid in read(r / 'sessions.json') and open_room(r)]


def lead_of(room):
    return (jread(room / 'config.json', {}).get('self_names') or ['LEAD'])[0]


RELAY_GRACE = 120     # seconds after the relay's own exit (that exit is the wake) before a tool call is told it is off
WARN_EVERY = 600      # seconds between two such lines for one room
STOP_WAIT = 8         # seconds the end of a turn waits for a relay that was just started to write its owner file


def alive(pid):
    """True while process pid runs (chat.pid_alive, without importing chat.py: a hook must start fast)"""
    import os
    if os.name == 'nt':
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return k.GetLastError() == 5
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return not ok or code.value == 259
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def relay_off(room, grace=RELAY_GRACE):
    """a relay ran for this room and none runs now; within grace of its own exit the lead is taken to be starting it again"""
    owners = list(room.glob('relay_alerts*.owner'))
    if not owners or (room / 'paused.json').exists():
        return False
    for p in owners:
        try:
            if alive(int(read(p).split()[0])):
                return False
        except (ValueError, IndexError):
            pass
    now = time.time()
    try:
        return not any(now - p.stat().st_mtime < grace for p in room.glob('relay_alerts*.exit'))
    except OSError:
        return True


def relay_cmd(room):
    chat = Path(__file__).resolve().with_name('chat.py').as_posix()
    return f'python "{chat}" alerts --room "{room.resolve().as_posix()}" --as {lead_of(room)} --follow --messages --until-line'


def on_tool(ev):
    if ev.get('agent_id'):                            # an agent's own tool call: the relay is the lead's
        return None
    sid = str(ev.get('session_id') or '')
    for room in session_rooms(sid):
        if not relay_off(room):
            continue
        stamp = room / f"relay_warned_{re.sub(r'[^A-Za-z0-9-]', '', sid)[:40]}.txt"
        try:
            if time.time() - stamp.stat().st_mtime < WARN_EVERY:
                continue
        except OSError:
            pass
        try:
            stamp.write_text(str(int(time.time())), encoding='utf-8')
        except OSError:
            pass
        note(room, {'kind': 'relay', 'what': 'off_told', 'who': lead_of(room)})
        return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext':
                f'[chatroom: the relay of the room {room} is off: nothing brings you the user\'s messages or the tags to you. '
                f'Start it again now, as a background command: {relay_cmd(room)}]'}}
    return None


def on_stop(ev):
    if ev.get('stop_hook_active') or ev.get('agent_id'):
        return None                                   # held once already in this turn: never a loop
    off = [r for r in session_rooms(str(ev.get('session_id') or '')) if relay_off(r, grace=0)]
    for _ in range(STOP_WAIT):
        if not off:
            return None
        time.sleep(1)
        off = [r for r in off if relay_off(r, grace=0)]
    if not off:
        return None
    for r in off:
        note(r, {'kind': 'relay', 'what': 'stop_held', 'who': lead_of(r)})
    return {'decision': 'block', 'reason': ' '.join(
        f'[chatroom: you lead the room {r} and its relay is off: when your turn ends nothing wakes you for the user or the agents. '
        f'Start it as a background command before you stop: {relay_cmd(r)} . If the room must stay quiet, '
        f'python "{Path(__file__).resolve().with_name("chat.py").as_posix()}" pause --room "{r.resolve().as_posix()}" --as {lead_of(r)}; '
        'if it is over, close it.]' for r in off[:2])}


def lines(text):
    return [x.strip()[2:].strip() if x.strip().startswith('- ') else x.strip() for x in text.splitlines() if x.strip()]


def conventions(room):
    """the decisions still in force, the newest first: the last line of a D wins, a retired one is left out"""
    last = {}
    for line in read(room / 'CONVENZIONI.md').splitlines():
        m = DECISION.match(line.strip())
        if m:
            last[int(m.group(1))] = m.group(2)
    return [f'D{k} {t}' for k, t in sorted(last.items(), reverse=True) if not t.startswith('RETIRED')]


def chapters(room):
    return [f"{c['id']} #{c['from']}-#{c['to']}: {c['summary']}" + ''.join(f" [{f['by']}: {f['text']}]" for f in c.get('fixes', []))
            for c in jread(room / 'chapters.json', []) if isinstance(c, dict) and c.get('state') == 'frozen']


def kept(rule, summary):
    words = set(re.findall(r'\w{4,}', rule.lower()))
    return not words or len(words & set(re.findall(r'\w{4,}', summary.lower()))) / len(words) >= KEPT


def note(room, row):
    try:
        with open(room / 'events.jsonl', 'a', encoding='utf-8') as f:
            f.write(json.dumps({'ts': int(time.time()), **row}, ensure_ascii=False) + '\n')
    except OSError:
        pass


def on_start(ev):
    room, name = agent_room(str(ev.get('agent_id') or ''))
    if not room:
        return None
    rules = lines(read(room / 'notes' / f'{name}.rules.md'))
    lost = lines(read(room / 'notes' / f'{name}.lost.md'))
    conv, told = conventions(room), chapters(room)
    parts = [f'[chatroom: you are {name} in the room {room}.']
    if rules:
        parts.append('Your rules, word for word: ' + ' | '.join(rules))
    if lost:
        parts.append(f'Your last compaction summary had lost {len(lost)} of them: ' + ' | '.join(lost))
    if conv:
        parts.append("The room's decided conventions, newest first: " + ' | '.join(conv))
    if told:
        parts.append('The room so far, in chapters: ' + ' | '.join(told[-6:]))
    text = ' '.join(parts)[:CAP]
    text += (f' After a compaction: load the chat tools with ToolSearch ({TOOLS}), read your notebook (notebook --as {name}) '
             'and go on with your task: a compaction never ends it.]')
    return {'hookSpecificOutput': {'hookEventName': 'SubagentStart', 'additionalContext': text}}


def on_precompact(ev):
    rs = session_rooms(str(ev.get('session_id') or ''))
    if not rs:
        return None
    where = ', '.join(f'{r} (its LEAD.md: {r / "LEAD.md"})' for r in rs[:2])
    return ('Keep word for word every rule line (notebook --rule lines, the room\'s D1, D2... conventions) and the task in hand. '
            f'This work belongs to the chatroom room {where}: keep these paths; if this is the lead, LEAD.md is read first after the compaction.')


def who_compacted(ev, room, summary):
    """the name in the room of whoever compacted, from what the event says; the most mentioned name only as a last resort"""
    roster = jread(room / 'roster.json', {})
    aid = str(ev.get('agent_id') or '')
    if not aid:
        m = re.search(r'agent-([0-9a-z]{8,40})\.jsonl$', str(ev.get('transcript_path') or ''))
        aid = m.group(1) if m else ''
    if aid:
        return next((n for n, a in roster.items() if a == aid), None)
    if ev.get('transcript_path'):                      # a session's own transcript: the lead
        return lead_of(room)
    counts = {n: len(re.findall(rf'\b{re.escape(n)}\b', summary)) for n in roster}
    return max(counts, key=counts.get) if counts and max(counts.values()) > 0 else lead_of(room)


def on_postcompact(ev):
    summary = str(ev.get('compact_summary') or '')
    for room in session_rooms(str(ev.get('session_id') or '')):
        who = who_compacted(ev, room, summary)
        if not who:                                    # an agent of another room of the same session
            continue
        rules = lines(read(room / 'notes' / f'{who}.rules.md'))
        lost = [x for x in rules if not kept(x, summary)]
        lp = room / 'notes' / f'{who}.lost.md'
        try:
            if lost:
                lp.parent.mkdir(exist_ok=True)
                lp.write_text(''.join(f'- {x}\n' for x in lost), encoding='utf-8')
            else:
                lp.unlink(missing_ok=True)
        except OSError:
            pass
        note(room, {'kind': 'ctx', 'key': 'compact', 'name': who, 'detail': f'rules kept {len(rules) - len(lost)}/{len(rules)}',
                    'trigger': str(ev.get('trigger') or ''), 'summary_chars': len(summary)})
    return None


def on_session(ev):
    if ev.get('source') != 'compact':
        return None
    rs = session_rooms(str(ev.get('session_id') or ''))
    if not rs:
        return None
    chat = Path(__file__).resolve().with_name('chat.py')
    text = ' '.join(f'[chatroom: you lead the room {r}. Read {r / "LEAD.md"} first (what you must still know), then '
                    f'python "{chat}" recap --room "{r}" for where the room is.]' for r in rs[:2])
    return {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': text}}


def answer(ev):
    return {'SubagentStart': on_start, 'PreCompact': on_precompact, 'PostCompact': on_postcompact,
            'SessionStart': on_session, 'PostToolUse': on_tool, 'Stop': on_stop}.get(ev.get('hook_event_name'), lambda e: None)(ev)


def main():
    try:
        sys.stdin.reconfigure(encoding='utf-8')
        sys.stdout.reconfigure(encoding='utf-8')       # Windows gives cp1252 under -S -E: an accent or an arrow broke the answer
        out = answer(json.loads(sys.stdin.read() or '{}'))
    except Exception:                                    # a hook never blocks Claude Code
        out = None
    if isinstance(out, dict):
        print(json.dumps(out, ensure_ascii=False))
    elif out:
        print(out)


def _prova():
    import os
    import subprocess
    import tempfile
    base = Path(tempfile.mkdtemp())
    os.environ['CLAUDE_CONFIG_DIR'] = str(base)
    room = base / 'room'
    (room / 'notes').mkdir(parents=True)
    (room / 'chat.jsonl').write_text('{}\n', encoding='utf-8')
    (room / 'config.json').write_text(json.dumps({'self_names': ['GUIDA']}), encoding='utf-8')
    (room / 'roster.json').write_text(json.dumps({'ARCH': 'a1b2c3d4e5'}), encoding='utf-8')
    (room / 'sessions.json').write_text(json.dumps(['sess-1']), encoding='utf-8')
    (room / 'notes' / 'ARCH.rules.md').write_text('- never push without the lead\n- tests use a temporary config folder\n', encoding='utf-8')
    (room / 'CONVENZIONI.md').write_text('- D1 2026-12-07 05:00 LEAD: commits without Co-Authored-By\n- D2 2026-12-07 05:01 LEAD: old rule\n'
                                         '- D2 2026-12-07 05:02 LEAD: RETIRED, superseded\n', encoding='utf-8')
    (base / 'chatroom').mkdir()
    (base / 'chatroom' / 'known_rooms.json').write_text(json.dumps({str(room): {'ts': 1, 'ids': ['a1b2c3d4e5']}}), encoding='utf-8')
    got = answer({'hook_event_name': 'SubagentStart', 'agent_id': 'a1b2c3d4e5'})['hookSpecificOutput']['additionalContext']
    assert 'never push without the lead' in got and 'D1 commits' in got and 'old rule' not in got and 'ToolSearch' in got and 'lost' not in got, got
    assert answer({'hook_event_name': 'SubagentStart', 'agent_id': 'zzz'}) is None
    assert 'LEAD.md' in answer({'hook_event_name': 'PreCompact', 'session_id': 'sess-1'})
    assert answer({'hook_event_name': 'PreCompact', 'session_id': 'other'}) is None
    answer({'hook_event_name': 'PostCompact', 'session_id': 'sess-1', 'trigger': 'auto', 'transcript_path': '/x/subagents/agent-a1b2c3d4e5.jsonl',
            'compact_summary': 'works on the parser. must never push without the lead.'})
    assert (room / 'notes' / 'ARCH.lost.md').read_text(encoding='utf-8') == '- tests use a temporary config folder\n'
    ev = json.loads((room / 'events.jsonl').read_text(encoding='utf-8').splitlines()[-1])
    assert ev['name'] == 'ARCH' and ev['detail'] == 'rules kept 1/2', ev
    answer({'hook_event_name': 'PostCompact', 'session_id': 'sess-1', 'transcript_path': '/x/sess-1.jsonl',
            'compact_summary': 'ARCH ARCH ARCH did the parser'})          # the lead's own compaction names ARCH: still the lead's
    ev = json.loads((room / 'events.jsonl').read_text(encoding='utf-8').splitlines()[-1])
    assert ev['name'] == 'GUIDA', ev
    got = answer({'hook_event_name': 'SubagentStart', 'agent_id': 'a1b2c3d4e5'})['hookSpecificOutput']['additionalContext']
    assert 'had lost 1 of them: tests use a temporary config folder' in got, got
    s = answer({'hook_event_name': 'SessionStart', 'source': 'compact', 'session_id': 'sess-1'})['hookSpecificOutput']['additionalContext']
    assert 'LEAD.md' in s and 'recap' in s
    assert answer({'hook_event_name': 'SessionStart', 'source': 'startup', 'session_id': 'sess-1'}) is None
    (room / 'notes' / 'ARCH.rules.md').write_text('- mai push senza il sì del lead → chiedere prima\n', encoding='utf-8')
    p = subprocess.run([sys.executable, '-S', '-E', __file__], input=json.dumps({'hook_event_name': 'SubagentStart', 'agent_id': 'a1b2c3d4e5'}).encode('utf-8'),
                       capture_output=True, env={**os.environ, 'PYTHONIOENCODING': ''}, timeout=60)
    assert p.returncode == 0 and 'sì del lead → chiedere' in p.stdout.decode('utf-8'), (p.returncode, p.stderr[-300:])
    (room / 'transcript.md').write_text('closed', encoding='utf-8')     # the close steps ran: the room is left out
    assert answer({'hook_event_name': 'PreCompact', 'session_id': 'sess-1'}) is None
    print('ctxhook prova ok')


if __name__ == '__main__':
    if sys.argv[1:] == ['--prova']:
        _prova()
        sys.exit(0)
    main()
