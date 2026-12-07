"""PostToolUse hook of the chatroom: a room agent's shell command that printed more than LIMIT characters (a pytest run, a
build log, a render) gives back its head, the lines that look like errors and its tail; the whole output goes to
ROOM/outputs/, named in the answer, for a Read with offset and limit. Every output stays in the agent's context and is
read again at every turn, so a 200 KB log costs at every turn after it. The lead, the user's own sessions and short
outputs pass untouched; any fault lets the output through as it is. Standard library only."""
import json
import os
import re
import sys
import time
from pathlib import Path

import layers

LIMIT = 16_000                 # characters, about 4k tokens (T9: render logs of 12-30k were read again at every turn)
TAIL_C, HEAD_C, LINE_C = 8_000, 4_000, 2_000    # the budget goes to the tail first (the result), then the head, then errors (exp-context: 16k+6k overran LIMIT and left no room for errors)
ERROR = re.compile(r'error|fail|traceback|exception|assert|fatal|panic|denied|not found', re.IGNORECASE)


def _clip(line, cap):
    """a line longer than cap (minified JSON, HTML) keeps its start and its end"""
    return line if len(line) <= cap else f'{line[:cap // 2]} [... {len(line) - cap} characters ...] {line[-cap // 2:]}'


def _fit(lines, budget, reverse=False):
    out, size = [], 0
    for line in (reversed(lines) if reverse else lines):
        if size + len(line) + 1 > budget:
            break
        out.append(line)
        size += len(line) + 1
    return out[::-1] if reverse else out


def short(text, saved, limit=LIMIT):
    """at most about limit characters: the tail whole, the head, then the lines that look like errors; never the end cut"""
    if len(text) <= limit:
        return text
    if limit < LIMIT:                                 # one of several long texts of an answer: head and tail in its share
        note = f'\n[... {len(text) - limit} characters cut; the whole answer: {saved} (Read it with offset and limit) ...]\n'
        return text[:limit // 3] + note + text[-(2 * limit) // 3:]
    raw = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')                            # \r: progress bars
    cap = max(LINE_C, (TAIL_C - 200) // len(raw))     # one huge line (a JSON answer) may fill the tail alone
    lines = [_clip(l, cap) for l in raw]
    tail = _fit(lines, TAIL_C, reverse=True)
    rest = lines[:len(lines) - len(tail)]
    head = _fit(rest, HEAD_C)
    middle = rest[len(head):]
    errors = _fit([l for l in middle if ERROR.search(l)], LIMIT - TAIL_C - HEAD_C - 600)
    note = (f'[... {len(middle)} lines cut, {len(errors)} of them shown below because they look like errors;'
            f' the whole output: {saved} (Read it with offset and limit) ...]')
    return '\n'.join(head + [note] + errors + ['[... tail ...]'] + tail)


def room_of(aid):
    """the room whose roster has this agent, among the served rooms and the ones chat.py met lately"""
    base = layers.chatroom_dir()
    for f in ('rooms.json', 'known_rooms.json'):
        try:
            for k in json.loads((base / f).read_text(encoding='utf-8')):
                if aid in (Path(k) / 'roster.json').read_text(encoding='utf-8'):
                    return k
        except (OSError, ValueError):
            continue
    return None


def picture_note(ev):
    """after a Read of a picture the room shrank: tell the agent it saw a copy, and how to get the original"""
    path = str((ev.get('tool_input') or {}).get('file_path') or '')
    if '/thumbs/' not in path.replace(os.sep, '/'):
        return None
    room = room_of(str(ev.get('agent_id') or ''))
    if not room:
        return None
    import thumbs
    n = thumbs.note_of(room, path)
    if not n:
        return None
    text = thumbs.note_text(n)
    try:                                              # many pictures in a row, and the room allows it: a verdict instead of pixels
        look_on = str(json.loads((Path(room) / 'config.json').read_text(encoding='utf-8')).get('vision', 0)) == '1'
    except (OSError, ValueError):
        look_on = False
    recent = sum(1 for v in thumbs._served(room).values() if time.time() - v['ts'] < 600)
    if look_on and recent >= 5:
        text += (f' You have read {recent} pictures in ten minutes: chat.py vision FILE --ask "..." has a free vision model '
                 f'answer in a few lines, and keeps the pixels out of your context.')
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': text}}


def shrink_other(ev, aid, out):
    """exp-context B4: a WebFetch answer or another server's MCP answer over LIMIT characters keeps its shape, each long text cut
    like a shell output (head, error lines, tail); the whole answer goes to ROOM/outputs/. The chatroom's own tools size their
    answers themselves, and pictures pass untouched. A shape Claude Code does not accept just leaves the original in place"""
    name = str(ev.get('tool_name') or '')
    if not aid or not (name == 'WebFetch' or (name.startswith('mcp__') and 'chatroom' not in name)):
        return None
    strings = []

    def walk(x):
        if isinstance(x, str):
            strings.append(x)
        elif isinstance(x, dict) and x.get('type') != 'image':
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(out)
    if sum(map(len, strings)) <= LIMIT:
        return None
    room = room_of(aid)
    if not room:
        return None
    d = Path(room) / 'outputs'
    d.mkdir(exist_ok=True)
    saved = d / f"{aid[:12]}-{time.strftime('%H%M%S')}-{os.getpid()}.txt"
    saved.write_text('\n\n'.join(strings), encoding='utf-8')

    longs = sum(1 for x in strings if len(x) > LINE_C) or 1
    each = max(LINE_C, LIMIT // longs)               # the budget shared among the long texts: several blocks of 10-15k are cut too

    def cut(x, key=''):
        if isinstance(x, str):
            return x if key in ('blob', 'data') or len(x) <= each else short(x, saved.as_posix(), each)
        if isinstance(x, dict):
            return x if x.get('type') == 'image' else {k: cut(v, k) for k, v in x.items()}
        if isinstance(x, list):
            return [cut(v) for v in x]
        return x
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': cut(out)}}


def answer(ev):
    """the hook's JSON answer, or None to leave the output as it is"""
    aid = str(ev.get('agent_id') or '')
    out = ev.get('tool_response')
    if ev.get('tool_name') == 'Read' and aid:
        return picture_note(ev)
    if ev.get('tool_name') != 'Bash':
        return shrink_other(ev, aid, out)
    if not aid or not isinstance(out, dict):
        return None
    texts = {k: out[k] for k in ('stdout', 'stderr') if isinstance(out.get(k), str)}
    if sum(map(len, texts.values())) <= LIMIT:
        return None
    room = room_of(aid)
    if not room:
        return None
    d = Path(room) / 'outputs'
    d.mkdir(exist_ok=True)
    saved = d / f"{aid[:12]}-{time.strftime('%H%M%S')}-{os.getpid()}.txt"
    saved.write_text('\n'.join(f'--- {k}\n{v}' for k, v in texts.items()), encoding='utf-8')
    new = dict(out, **{k: short(v, saved.as_posix()) for k, v in texts.items()})   # the tool's own shape, or Claude Code ignores it
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': new}}


def main():
    raw = sys.stdin.buffer.read()
    if len(raw) <= LIMIT and b'thumbs' not in raw:   # nearly every call: out before any parsing (a shrunk picture's path has /thumbs/)
        return 0
    try:
        got = answer(json.loads(raw.decode('utf-8', errors='replace')))
    except Exception:                                 # a fault here never hides an output
        return 0
    if got:
        sys.stdout.reconfigure(encoding='utf-8')
        print(json.dumps(got, ensure_ascii=False))
    return 0


def _prova():
    import tempfile
    base = Path(tempfile.mkdtemp(prefix='squeeze_'))
    os.environ['CLAUDE_CONFIG_DIR'] = str(base / 'c')
    (base / 'c' / 'chatroom').mkdir(parents=True)
    room = base / 'room'
    room.mkdir()
    (room / 'roster.json').write_text('{"A": "a1b2c3d4e5"}')
    (base / 'c' / 'chatroom' / 'rooms.json').write_text(json.dumps({str(room): {'ts': time.time(), 'ids': ['a1b2c3d4e5']}}))
    log = '\n'.join([f'line {i} ok' for i in range(3000)] + ['E   AssertionError: 2 != 3'] + [f'line {i} ok' for i in range(3000, 6000)])
    ev = {'tool_name': 'Bash', 'agent_id': 'a1b2c3d4e5', 'tool_response': {'stdout': log, 'stderr': '', 'interrupted': False, 'isImage': False}}
    got = answer(ev)['hookSpecificOutput']['updatedToolOutput']
    assert len(got['stdout']) < LIMIT and 'AssertionError' in got['stdout'] and 'line 5999 ok' in got['stdout'], got['stdout'][-300:]
    assert got['interrupted'] is False and got['isImage'] is False and set(got) == set(ev['tool_response'])
    assert (room / 'outputs').is_dir() and log in next((room / 'outputs').iterdir()).read_text(encoding='utf-8')
    assert answer({**ev, 'agent_id': 'other'}) is None                       # not a room agent
    page = 'intro\n' + '\n'.join(f'paragraph {i} of a long page' for i in range(2000))
    wf = {'tool_name': 'WebFetch', 'agent_id': 'a1b2c3d4e5', 'tool_response': {'result': page, 'code': 200, 'url': 'https://x'}}
    got = answer(wf)['hookSpecificOutput']['updatedToolOutput']
    assert set(got) == {'result', 'code', 'url'} and got['code'] == 200 and len(got['result']) < LIMIT and 'paragraph 1999' in got['result'], got
    mcp = {'tool_name': 'mcp__other__get', 'agent_id': 'a1b2c3d4e5', 'tool_response': [{'type': 'text', 'text': page}, {'type': 'image', 'data': 'x' * 40000}]}
    got = answer(mcp)['hookSpecificOutput']['updatedToolOutput']
    assert got[1] == mcp['tool_response'][1] and len(got[0]['text']) < LIMIT, got[0]['text'][:100]
    assert answer({**mcp, 'tool_name': 'mcp__chatroom__chat_read'}) is None   # the room's own tools size themselves
    assert answer({**ev, 'tool_response': {'stdout': 'short'}}) is None      # short
    print('squeeze prova ok')


if __name__ == '__main__':
    if '--prova' in sys.argv:
        _prova()
        sys.exit(0)
    sys.exit(main())
