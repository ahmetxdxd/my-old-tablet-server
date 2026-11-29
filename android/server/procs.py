"""Child processes this server starts itself, so they can be stopped without ever touching anything else."""

import subprocess
import threading

_lock = threading.Lock()
_children = {}   # Popen -> tag


def capture(argv, timeout, tag, env=None):
    """Runs argv, remembering it under `tag` while it runs. Returns (returncode, stdout_text).

    A timeout kills the child. Output goes to a pipe: these are short commands that print one line."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, start_new_session=True)
    except OSError as exc:
        return 127, str(exc)
    with _lock:
        _children[proc] = tag
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        return 124, out.decode("utf-8", "replace")
    finally:
        with _lock:
            _children.pop(proc, None)
    return proc.returncode, out.decode("utf-8", "replace")


def stop(tag):
    """Terminates every running child started under `tag`. Returns how many were signalled."""
    with _lock:
        victims = [proc for proc, name in _children.items() if name == tag]
    for proc in victims:
        try:
            proc.terminate()
        except OSError:
            pass
    return len(victims)
