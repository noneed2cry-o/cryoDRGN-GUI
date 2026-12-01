"""Project locks: one GUI or queue runner drives a project's queue."""

import os
import socket
import time

from . import locations, project_files


# --------------------------------------------------------------------------- #
# Project locks: only one GUI / queue runner (of any user) drives a project's queue
# --------------------------------------------------------------------------- #
HOST = socket.gethostname()
LOCK_NAME = ".cryodrgn_gui.lock"


def proc_start(pid):
    """Start time of a process (to tell a live lock owner from a recycled pid)."""
    try:
        with open(f"/proc/{int(pid)}/stat") as fh:
            fields = fh.read().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (OSError, ValueError, TypeError, IndexError):
        return None


def lock_holder(p):
    """Who else is driving this project right now (None if nobody / only us)."""
    path = os.path.join(p.root, LOCK_NAME)
    info = project_files.read_json(path, None)
    if not isinstance(info, dict):
        return None
    if info.get("host") == HOST and info.get("pid") == os.getpid():
        return None
    if info.get("host") == HOST:
        start = proc_start(info.get("pid"))
        alive = start is not None and start == info.get("start", start)
    else:  # another node: trust its heartbeat
        try:
            alive = time.time() - os.path.getmtime(path) < 120
        except OSError:
            alive = False
    return info if alive else None


def claim_lock(p, role):
    try:
        project_files.write_json(os.path.join(p.root, LOCK_NAME),
                   {"user": locations.USER, "host": HOST, "pid": os.getpid(),
                    "start": proc_start(os.getpid()), "role": role, "since": project_files.now()})
    except OSError:
        pass


def touch_lock(p):
    try:
        os.utime(os.path.join(p.root, LOCK_NAME))
    except OSError:
        pass


def release_lock(p):
    path = os.path.join(p.root, LOCK_NAME)
    info = project_files.read_json(path, None)
    if isinstance(info, dict) and info.get("host") == HOST and info.get("pid") == os.getpid():
        try:
            os.remove(path)
        except OSError:
            pass
