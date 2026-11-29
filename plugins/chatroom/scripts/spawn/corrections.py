"""S1: what a host's refusals taught about one model, kept for the next call and the next run.

A host that refuses stream_options, the reasoning fields, the reasoning carried in the history, or an output cap above its own costs one request
more every time the corrected body is sent. The adapter corrects a refusal once; when the corrected body is answered it tells learn() what it
dropped or cut, and the next body for that model on that host is built that way at once. A lesson is for one (adapter, model id) and is
forgotten after TTL: a host changes. The file is <config>/chatroom/spawn/corrections.json, small, read at every call."""
import json
import threading
import time

TTL = 7 * 86400.0
_LOCK = threading.Lock()


def path():
    import layers
    return layers.chatroom_dir() / 'spawn' / 'corrections.json'


def _load():
    try:
        got = json.loads(path().read_text(encoding='utf-8'))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def get(provider, model, now=None):
    """{name: value} of the lessons for this model on this host that are still valid: usage, history, reasoning (True), cap (the number)"""
    now = now or time.time()
    row = _load().get(f'{provider}|{model}') or {}
    return {k: v['v'] for k, v in row.items() if isinstance(v, dict) and now - (v.get('at') or 0) < TTL}


def learn(provider, model, name, value=True):
    now = time.time()
    with _LOCK:
        data = _load()
        data.setdefault(f'{provider}|{model}', {})[name] = {'v': value, 'at': now}
        for key in list(data):                                  # what is past its time goes with the next write
            data[key] = {k: v for k, v in data[key].items() if isinstance(v, dict) and now - (v.get('at') or 0) < TTL}
            if not data[key]:
                del data[key]
        try:
            p = path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix('.tmp')
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
            tmp.replace(p)
        except OSError:
            pass                                                # a lesson not kept costs one request again, nothing more


def clear():
    with _LOCK:
        try:
            path().unlink()
        except OSError:
            pass


def _prova():
    """python -m spawn.corrections"""
    import os
    import tempfile
    os.environ['CLAUDE_CONFIG_DIR'] = tempfile.mkdtemp(prefix='lessons_')
    clear()
    assert get('groq', 'm') == {}
    learn('groq', 'm', 'usage')
    learn('groq', 'm', 'cap', 8192)
    assert get('groq', 'm') == {'usage': True, 'cap': 8192} and get('groq', 'x') == {} and get('cohere', 'm') == {}
    assert get('groq', 'm', now=time.time() + TTL + 5) == {}
    clear()
    assert get('groq', 'm') == {}
    print('lessons ok')


if __name__ == '__main__':
    _prova()
