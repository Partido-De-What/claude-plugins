"""PreToolUse hook of the chatroom: writes the roster by itself where the mod does not run (the Claude desktop app). A room
agent's first call to the chat (an MCP tool with `room` and `as`, or a chat.py command with --room and --as) says its
name and, in the hook's input, its agent id: that is the roster line (name = id), so the lead's first post pings it and
the SubagentStop hold finds it. Only a name the room lists as a participant, and only when the name and the id are both
still free; a call of the lead (no agent id) or of another room is left alone. Any fault passes silently."""
import json
import time
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
AGENT_ID = re.compile(r'a[0-9a-f]{8,40}\Z')                   # a Claude Code agent id (as activity.py)
CALL_AS = re.compile(r'--as[ =]+["\']?([A-Za-z][\w-]{0,39})')
CALL_ROOM = re.compile(r'--room[ =]+(?:"([^"]+)"|\'([^\']+)\'|(\S+))')


def call_of(ev):
    """(room folder, name) the tool call names, or (None, None)"""
    inp = ev.get('tool_input') or {}
    if ev.get('tool_name') == 'Bash':
        cmd = str(inp.get('command') or '')
        got, who = CALL_ROOM.search(cmd), CALL_AS.search(cmd)
        room, name = (next(g for g in got.groups() if g) if got else None), (who.group(1) if who else None)
    else:
        room, name = inp.get('room'), inp.get('as')
    if not room or not name:
        return None, None
    room = str(room)
    if os.name == 'nt' and re.match(r'/[a-zA-Z]/', room):      # Git Bash writes E:/x as /e/x
        room = room[1].upper() + ':' + room[2:]
    return room, str(name).partition('~')[0]


def main():
    ev = json.loads(sys.stdin.buffer.read().decode('utf-8', errors='replace'))   # F1: UTF-8, not the console's cp1252
    aid = str(ev.get('agent_id') or '')
    room, name = call_of(ev)
    if not (room and AGENT_ID.match(aid)):
        return
    d = Path(room)
    roster = d / 'roster.json'
    kind = str(ev.get('agent_type') or '')[:60]                 # B1: the desktop app sends no spawn event: the type comes with the call, when the hook has it
    if roster.is_file() and aid in roster.read_text(encoding='utf-8'):
        if kind:                                                # D2: written by the lead (`roster`) before its first call: its type still counts
            note_type(d, aid, kind)
        return                                                  # cheap first: most calls come from an agent already written
    if name not in json.loads((d / 'config.json').read_text(encoding='utf-8')).get('participants', []):
        return
    import chat
    room = chat.Room(d)
    retired = {str(x.get('agent')) for x in chat.read_json(d / 'roster.retired.json', []) if isinstance(x, dict)}
    if aid in retired:
        return                                                  # P2: a retired agent still calling as its old name does not take it back
    old = room.roster().get(name)
    if old and old != aid and old not in retired and not replaceable(room, name, old):
        return                                                  # a live agent keeps its name: the new one is someone else's
    room.update_roster(lambda ro: ro.__setitem__(name, aid))
    if old and old != aid:                                      # G1: kept apart, out of the pings (the relaunched agent took the name)
        path = d / 'roster.retired.json'
        chat.write_atomic(path, json.dumps(chat.read_json(path, []) + [{'name': name, 'agent': old, 'replaced_by': aid}], indent=2))
        (d / 'counters' / f'{name}.json').unlink(missing_ok=True)   # P5: the new agent's call budget starts at zero, as with `roster`
    if kind:
        note_type(d, aid, kind)


STALE_S = 1800                                                  # an old id whose transcript has not moved for this long is a stopped agent (P3: a tool call of 10 minutes is not)


def replaceable(room, name, old):
    """G1: the id the roster has for this name belongs to an agent that left (gone.json, letgo) or stopped (its transcript still for
    STALE_S): a relaunch under the same name pinged the dead one (OPUS, ANALISTA, stanza 36). An id with no transcript here
    (another machine, Codex, a test) is not taken: it may be alive"""
    import chat
    got = chat.read_json(room.dir / 'gone.json', {}).get(name)
    if isinstance(got, dict) and got.get('aid') in (None, old) and not chat.resumed_since_gone(room, name, got):   # P3: resumed since: alive
        return True
    path = chat.agent_file(old)
    try:
        return bool(path) and time.time() - path.stat().st_mtime > STALE_S
    except OSError:
        return False


def note_type(d, aid, kind):
    """agent_types.json: the type of the roster name of this agent id (its cache life and its waits come with it). Written
    only when it changes: chat is imported only then"""
    try:
        types = json.loads((d / 'agent_types.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        types = {}
    name = next((k for k, v in json.loads((d / 'roster.json').read_text(encoding='utf-8')).items() if v == aid), None)
    if not name or types.get(name) == kind:
        return
    import chat
    chat.write_atomic(d / 'agent_types.json', json.dumps({**types, name: kind}))


if __name__ == '__main__':
    try:
        main()
    except Exception:                                           # fail open: a fault here never blocks a tool call
        pass
