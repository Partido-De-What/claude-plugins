"""Hooks of the chatroom around Claude Code's compaction (experimental, context; paper arXiv 2611.34147 and the benches in
claude-plugins-dev-tools/paper-contesto-nvidia). One script, four events:

- SubagentStart (a room agent starts or resumes): its --rule lines word for word, the rules a compaction lost (written by
  PostCompact), the room's decided conventions, and how to come back after a compaction. Claude Code adds this context again
  at the next resume after an auto-compaction, so what a summary dropped comes back by itself. The text is stable (rules,
  not the state), so it does not change from one resume to the next.
- PreCompact (any compaction in a session that leads a room, its agents' included): two lines for the summary: rules word
  for word, the room and LEAD.md paths. Bench 3: a generic "keep the facts" order did not help (16/16 without it, 13 and
  16/16 with it), so it asks only for what a summary paraphrases: rules.
- PostCompact: which participant compacted (the payload names no agent: the name the summary mentions most, else the lead),
  which of its rules the summary lost (fewer than 60% of a rule's words in the summary); the lost ones go to
  ROOM/notes/NAME.lost.md for the next SubagentStart, and an event ctx/compact goes to ROOM/events.jsonl (rules kept / total).
- SessionStart with source "compact" (the lead's own session): read ROOM/LEAD.md first, then the recap.
Sessions that lead no room are left alone. Any fault lets everything through unchanged. Standard library only."""
import json
import re
import sys
import time
from pathlib import Path

import layers

TOOLS = 'select:mcp__chatroom__chat_read,mcp__chatroom__chat_post,mcp__chatroom__chat_wait,mcp__chatroom__chat_expand'
CAP = 3000            # characters of rules and conventions a start carries at most (they are read again at every turn)
KEPT = 0.6            # share of a rule's words the summary must hold for the rule to count as kept


def rooms():
    base = layers.chatroom_dir()
    out = []
    for f in ('rooms.json', 'known_rooms.json'):
        try:
            out += [Path(k) for k in json.loads((base / f).read_text(encoding='utf-8'))]
        except (OSError, ValueError, TypeError):
            continue
    return list(dict.fromkeys(out))


def read(p):
    try:
        return Path(p).read_text(encoding='utf-8')
    except OSError:
        return ''


def agent_room(aid):
    """(room, name) of a room agent by its id, else (None, None)"""
    for r in rooms():
        try:
            roster = json.loads(read(r / 'roster.json') or '{}')
        except ValueError:
            continue
        for name, a in roster.items():
            if a == aid:
                return r, name
    return None, None


def session_rooms(sid):
    """the rooms this session leads (ROOM/sessions.json holds its id)"""
    return [r for r in rooms() if sid and sid in read(r / 'sessions.json')]


def lines(text):
    return [x.strip()[2:].strip() if x.strip().startswith('- ') else x.strip() for x in text.splitlines() if x.strip()]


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
    conv = lines(read(room / 'CONVENZIONI.md'))
    try:                                               # I2: the room so far, as its frozen chapters (stable until a new one)
        told = [f"{c['id']} #{c['from']}-#{c['to']}: {c['summary']}" + ''.join(f" [{f['by']}: {f['text']}]" for f in c.get('fixes', []))
                for c in json.loads(read(room / 'chapters.json') or '[]') if c.get('state') == 'frozen']
    except (ValueError, KeyError, TypeError):
        told = []
    parts = [f'[chatroom: you are {name} in the room {room}.']
    if rules:
        parts.append('Your rules, word for word: ' + ' | '.join(rules))
    if lost:
        parts.append(f'Your last compaction summary had lost {len(lost)} of them: ' + ' | '.join(lost))
    if conv:
        parts.append("The room's decided conventions: " + ' | '.join(conv))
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
    where = ', '.join(f'{r} (its LEAD.md: {r / "LEAD.md"})' for r in rs)
    return ('Keep word for word every rule line (notebook --rule lines, the room\'s D1, D2... conventions) and the task in hand. '
            f'This work belongs to the chatroom room {where}: keep these paths; if this is the lead, LEAD.md is read first after the compaction.')


def on_postcompact(ev):
    summary = str(ev.get('compact_summary') or '')
    for room in session_rooms(str(ev.get('session_id') or '')):
        try:
            names = list(json.loads(read(room / 'roster.json') or '{}'))
        except ValueError:
            names = []
        counts = {n: len(re.findall(rf'\b{re.escape(n)}\b', summary)) for n in names}
        who = max(counts, key=counts.get) if counts and max(counts.values()) > 0 else 'LEAD'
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
                    f'python "{chat}" recap --room "{r}" for where the room is.]' for r in rs)
    return {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': text}}


def answer(ev):
    return {'SubagentStart': on_start, 'PreCompact': on_precompact, 'PostCompact': on_postcompact,
            'SessionStart': on_session}.get(ev.get('hook_event_name'), lambda e: None)(ev)


def _prova():
    import os
    import tempfile
    base = Path(tempfile.mkdtemp())
    os.environ['CLAUDE_CONFIG_DIR'] = str(base)
    room = base / 'room'
    (room / 'notes').mkdir(parents=True)
    (room / 'roster.json').write_text(json.dumps({'ARCH': 'a1b2c3d4e5'}), encoding='utf-8')
    (room / 'sessions.json').write_text(json.dumps(['sess-1']), encoding='utf-8')
    (room / 'notes' / 'ARCH.rules.md').write_text('- never push without the lead\n- tests use a temporary config folder\n', encoding='utf-8')
    (room / 'CONVENZIONI.md').write_text('D1 commits without Co-Authored-By\n', encoding='utf-8')
    (base / 'chatroom').mkdir()
    (base / 'chatroom' / 'known_rooms.json').write_text(json.dumps({str(room): {'ts': 1, 'ids': ['a1b2c3d4e5']}}), encoding='utf-8')
    got = answer({'hook_event_name': 'SubagentStart', 'agent_id': 'a1b2c3d4e5'})['hookSpecificOutput']['additionalContext']
    assert 'never push without the lead' in got and 'D1 commits' in got and 'ToolSearch' in got and 'lost' not in got, got
    assert answer({'hook_event_name': 'SubagentStart', 'agent_id': 'zzz'}) is None
    assert 'LEAD.md' in answer({'hook_event_name': 'PreCompact', 'session_id': 'sess-1'})
    assert answer({'hook_event_name': 'PreCompact', 'session_id': 'other'}) is None
    answer({'hook_event_name': 'PostCompact', 'session_id': 'sess-1', 'trigger': 'auto',
            'compact_summary': 'ARCH works on the parser. ARCH must never push without the lead.'})
    assert (room / 'notes' / 'ARCH.lost.md').read_text(encoding='utf-8') == '- tests use a temporary config folder\n'
    ev = json.loads((room / 'events.jsonl').read_text(encoding='utf-8').splitlines()[-1])
    assert ev['name'] == 'ARCH' and ev['detail'] == 'rules kept 1/2', ev
    got = answer({'hook_event_name': 'SubagentStart', 'agent_id': 'a1b2c3d4e5'})['hookSpecificOutput']['additionalContext']
    assert 'had lost 1 of them: tests use a temporary config folder' in got, got     # the next start names what the summary dropped
    s = answer({'hook_event_name': 'SessionStart', 'source': 'compact', 'session_id': 'sess-1'})['hookSpecificOutput']['additionalContext']
    assert 'LEAD.md' in s and 'recap' in s
    assert answer({'hook_event_name': 'SessionStart', 'source': 'startup', 'session_id': 'sess-1'}) is None
    print('ctxhook prova ok')


if __name__ == '__main__':
    if sys.argv[1:] == ['--prova']:
        _prova()
        sys.exit(0)
    try:
        sys.stdin.reconfigure(encoding='utf-8')
        out = answer(json.loads(sys.stdin.read() or '{}'))
    except Exception:                                    # a hook never blocks Claude Code
        out = None
    if isinstance(out, dict):
        print(json.dumps(out, ensure_ascii=False))
    elif out:
        print(out)
