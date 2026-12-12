"""H7: the index of what the plugin does, one line per function and where to read about it: `chat.py help features`, printed
by `init` and `spawn`, named in the MCP server's instructions and the skills' descriptions. This list is the only place the
index is written; the line itself is the locale key features.<id>. A test (smoke_137_h.py) fails when a command of chat.py or a
word after `spawn` is in no line, when a line has no text in a language, or when the place to read does not exist."""
from pathlib import Path

from i18n import say

ROOT = Path(__file__).resolve().parent.parent

# (id, what it covers: chat.py commands, "spawn WORD" for a word after spawn; where to read: a file of the plugin, or "help TOPIC")
FEATURES = (
    ('talk', ('post', 'read', 'wait', 'ack', 'expand', 'command'), 'templates/agent_prompt.md'),
    ('board', ('task', 'board', 'notebook', 'status', 'decide'), 'templates/agent_prompt.md'),
    ('check', ('check', 'claims'), 'guides/lead-normal.md'),
    ('lock', ('lock', 'append'), 'help lock'),
    ('room', ('init', 'config', 'roster', 'add', 'remove', 'rooms'), 'guides/lead-normal.md'),
    ('lead', ('helpers', 'retire', 'rotate', 'reopen', 'pause', 'resume', 'deadline', 'group', 'close-steps', 'recap', 'transcript', 'cost', 'heavy', 'procs'),
     'guides/lead-normal.md'),
    ('prompts', ('brief', 'prompt', 'guide', 'help'), 'guides/lead-normal.md'),
    ('research', ('research',), 'guides/lead-research.md'),
    ('lessons', ('lessons', 'sources'), 'guides/lead-normal.md'),
    ('chapter', ('chapter',), 'guides/lead-normal.md'),
    ('preview', ('preview', 'vision'), 'help preview'),
    ('spawn', ('spawn',), 'skills/spawn/SKILL.md'),
    ('consult', ('spawn consult',), 'skills/spawn/SKILL.md'),
    ('council', ('spawn council',), 'skills/spawn/SKILL.md'),
    ('catalog', ('spawn refresh', 'spawn ping', 'spawn blocks', 'spawn caps', 'spawn status', 'spawn context', 'spawn priority'), 'skills/spawn/SKILL.md'),
    ('install', ('doctor', 'manifest', 'recover', 'merge'), 'skills/update/SKILL.md'),
    ('relays', ('serve', 'mcp', 'alerts', 'delivered', 'look', 'go'), 'README.md'),
    ('watchdog', ('watchdog', 'detach'), 'guides/lead-normal.md'),
    ('endpoint', ('endpoint',), 'help endpoint'),
)


def covered():
    """every command and `spawn WORD` the index names"""
    return {c for _, cmds, _ in FEATURES for c in cmds}


def index():
    """the index as text, in the language in use; files are named from the plugin folder, said in the first line"""
    out = [say('features.head', root=ROOT.as_posix())]
    for fid, cmds, where in FEATURES:
        read = f'chat.py {where}' if where.startswith('help ') else where
        out.append(f"- {', '.join(cmds)}: {say('features.' + fid)} [{read}]")
    return '\n'.join(out)
