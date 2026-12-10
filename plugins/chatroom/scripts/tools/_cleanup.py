"""the cleanup every smoke test registers: a temporary folder removed at exit, read-only files included (git objects on
Windows), never an error at exit"""
import os
import shutil
import stat


def rmtree(path):
    def again(fn, p, _):
        try:
            os.chmod(p, stat.S_IWRITE)
            fn(p)
        except OSError:
            pass
    try:
        shutil.rmtree(path, onerror=again)
    except OSError:
        pass
