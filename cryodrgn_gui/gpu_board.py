"""The shared GPU reservation board."""

import fcntl
import os
import shutil
import time

from . import locations, project_files, project_locks


# --------------------------------------------------------------------------- #
# GPU reservations shared by everyone using this install
#
# Each person's GUI is separate, but they all use <env>/var/cryodrgn_gui/gpu_claims/ (or
# <SITE_SHARED_DIR>/gpu_claims, or $CRYODRGN_GUI_GPU_DIR).
# A job reserves its GPU(s) there - under a lock, so two GUIs can never grab the same
# GPU at the same moment - before it starts, and the reservation is removed when the
# job ends. Another person's job for that GPU stays queued until then. The folder itself
# stays: the files in it are removed by the jobs and GUIs that made them.
# --------------------------------------------------------------------------- #
def _gpu_claim_dir():
    """The shared GPU reservation queue: $CRYODRGN_GUI_GPU_DIR, else
    <SITE_SHARED_DIR>/gpu_claims, else <env>/var/cryodrgn_gui/gpu_claims - made (open to
    all, like /tmp) if missing. None if none can be used, and - on a machine with GPUs - a
    note asking for a shared folder."""
    chosen = os.environ.get("CRYODRGN_GUI_GPU_DIR")
    if chosen:
        d = os.path.abspath(os.path.expanduser(chosen))
        if locations._shared_dir(d):
            return d
        problem = (f"The GPU queue folder {d} ($CRYODRGN_GUI_GPU_DIR) is " +
                   ("missing and can't be made" if not os.path.isdir(d) else
                    "not open to you"))
    else:
        for top in (locations.SHARED_ROOT, locations.USE_ENV and locations.ENV_BASE):
            if top and locations._shared_dir(top) and locations._shared_dir(os.path.join(top, "gpu_claims")):
                return os.path.join(top, "gpu_claims")
        problem = f"The GPU queue needs a folder: {locations.NO_ENV_WHY}"
        if locations.SHARED_ROOT:
            problem = f"The GPU queue can't be made in {locations.SHARED_ROOT} or in the cryoDRGN environment"
    if shutil.which("nvidia-smi"):  # only matters where jobs run on this machine's GPUs
        locations.SETUP_WARNINGS.append(
            f"{problem}. Give the path of a shared folder that everyone using this GUI can "
            "write to, so several people's cryoDRGN jobs queue for the GPUs instead of "
            "landing on the same one: SITE_SHARED_DIR in cryodrgn_gui/site_config.py (the "
            "queue goes in its gpu_claims/), or export CRYODRGN_GUI_SHARED_DIR=... "
            "Until then, GPUs are only shared by checking what nvidia-smi shows.")
    return None


def ensure_gpu_claims():
    """Make the GPU queue folder again if something (e.g. a scratch clean-up) removed it."""
    if not GPU_CLAIMS or os.path.isdir(GPU_CLAIMS):
        return
    if os.path.dirname(GPU_CLAIMS) in (locations.SHARED_ROOT, locations.ENV_BASE):
        locations._shared_dir(os.path.dirname(GPU_CLAIMS))
    locations._shared_dir(GPU_CLAIMS)

GPU_CLAIMS = _gpu_claim_dir()


def _boot_time():
    try:
        with open("/proc/stat") as fh:
            for line in fh:
                if line.startswith("btime"):
                    return float(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0.0


BOOT_TIME = _boot_time()


def _claim_paths(gpu=None):
    if not GPU_CLAIMS:
        return []
    prefix = f"{project_locks.HOST}.gpu"
    try:
        names = os.listdir(GPU_CLAIMS)
    except OSError:
        return []
    out = []
    for n in names:
        if n.startswith(prefix) and n.endswith(".claim"):
            g = n[len(prefix):].split(".", 1)[0]
            if gpu is None or g == str(gpu):
                out.append(os.path.join(GPU_CLAIMS, n))
    return out


def _claim_alive(info):
    if info.get("t", 0) < BOOT_TIME:
        return False  # from before the node rebooted
    pid = info.get("job_pid")
    if not pid:
        return time.time() - info.get("t", 0) < 180  # job is being started
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # alive, owned by someone else
    if info.get("job_start"):
        start = project_locks.proc_start(pid)
        return start is None or start == info["job_start"]
    return True


# The queue checks the board every second while jobs wait for a GPU; on shared storage
# that is busy with jobs reading particles, each small read can stall. So the checks reuse
# one reading of the board for BOARD_CACHE_S, and waiting tickets are refreshed every
# TICKET_REFRESH s instead of every second. Taking a GPU (reserve_gpus) always reads the
# board afresh, under its lock, so two GUIs still can never take the same GPU.
BOARD_CACHE_S = 2.0
TICKET_REFRESH = 15  # s (a ticket counts as fresh for TICKET_FRESH)
_BOARD = {"t": 0.0, "claims": [], "waits": []}


def _board(fresh=False):
    """This machine's reservations and waiting tickets on the board:
    {"claims": [(gpu, path, info)], "waits": [(gpu, path, info, mtime)]}."""
    if not fresh and time.time() - _BOARD["t"] < BOARD_CACHE_S:
        return _BOARD
    claims, waits = [], []
    prefix = f"{project_locks.HOST}.gpu"
    try:
        names = os.listdir(GPU_CLAIMS) if GPU_CLAIMS else []
    except OSError:
        names = []
    for n in names:
        if not n.startswith(prefix) or not n.endswith((".claim", ".wait")):
            continue
        g = n[len(prefix):].split(".", 1)[0]
        path = os.path.join(GPU_CLAIMS, n)
        info = project_files.read_json(path, None)
        if not isinstance(info, dict):
            continue
        if n.endswith(".claim"):
            claims.append((g, path, info))
        else:
            try:
                waits.append((g, path, info, os.path.getmtime(path)))
            except OSError:
                pass
    _BOARD.update(t=time.time(), claims=claims, waits=waits)
    return _BOARD


def _board_changed():
    _BOARD["t"] = 0.0


def gpu_holders(gpu, fresh=False):
    """{username: [job tags]} of live reservations on this GPU (this machine)."""
    holders = {}
    for g, f, info in _board(fresh)["claims"]:
        if g != str(gpu):
            continue
        if _claim_alive(info):
            holders.setdefault(info.get("user", "?"), []).append(info.get("job", "?"))
        elif info.get("user") == locations.USER:
            try:
                os.remove(f)  # our own stale reservation
                _board_changed()
            except OSError:
                pass
    return holders


def busy_for_others(gpu, fresh=False):
    return any(u != locations.USER for u in gpu_holders(gpu, fresh))


TICKET_FRESH = 45  # seconds; a waiting GUI/runner refreshes its tickets every TICKET_REFRESH
_POSTED = {}       # (gpu, tag) -> when we last wrote / refreshed that ticket
_TICKETS_SWEPT = [False]


def _ticket_path(gpu, tag):
    return os.path.join(GPU_CLAIMS, f"{project_locks.HOST}.gpu{gpu}.{locations.USER}.{tag}.wait")


def post_ticket(gpu, tag, queued_at):
    """Say 'my job, queued at `queued_at`, is waiting for this GPU' (or refresh it)."""
    if not GPU_CLAIMS:
        return
    key = (str(gpu), tag)
    if time.time() - _POSTED.get(key, 0) < TICKET_REFRESH:
        return  # still fresh: no need to touch the shared folder again yet
    ensure_gpu_claims()
    path = _ticket_path(gpu, tag)
    try:
        if os.path.exists(path):
            os.utime(path)
        else:
            project_files.write_json(path, {"user": locations.USER, "job": tag, "queued": queued_at}, mode=0o644)
            _board_changed()
        _POSTED[key] = time.time()
    except OSError:
        pass


def others_ahead(gpu, queued_at, fresh=False):
    """Does someone else have a job waiting for this GPU that was queued before ours?"""
    if not GPU_CLAIMS:
        return False
    for g, _, info, mtime in _board(fresh)["waits"]:
        if g == str(gpu) and time.time() - mtime < TICKET_FRESH and \
                info.get("user") != locations.USER and info.get("queued", 1e18) < queued_at:
            return True
    return False


def drop_tickets(keep=()):
    """Remove our tickets except those in `keep` ({(gpu, tag)}): the ones this process
    posted (no need to list the shared folder), plus - once - stale ones of ours left by a
    GUI that crashed."""
    if not GPU_CLAIMS:
        return
    keep = {(str(g), t) for g, t in keep}
    for key in [k for k in _POSTED if k not in keep]:
        _POSTED.pop(key, None)
        try:
            os.remove(_ticket_path(*key))
            _board_changed()
        except OSError:
            pass
    if _TICKETS_SWEPT[0]:
        return
    _TICKETS_SWEPT[0] = True
    try:
        names = os.listdir(GPU_CLAIMS)
    except OSError:
        return
    for n in names:
        if n.endswith(".wait") and n.startswith(f"{project_locks.HOST}.gpu") and f".{locations.USER}." in n:
            g = n[len(project_locks.HOST) + 4:].split(".", 1)[0]
            tag = n[:-len(".wait")].split(f".{locations.USER}.", 1)[1]
            path = os.path.join(GPU_CLAIMS, n)
            try:
                if (g, tag) not in keep and time.time() - os.path.getmtime(path) > TICKET_FRESH:
                    os.remove(path)
            except OSError:
                pass


class _BoardLock:
    """Exclusive lock on the reservation board (no-op if it can't be opened)."""

    def __enter__(self):
        self.fd = None
        if GPU_CLAIMS:
            ensure_gpu_claims()
            path = os.path.join(GPU_CLAIMS, f"{project_locks.HOST}.lock")
            try:
                self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
                try:
                    if os.fstat(self.fd).st_uid == os.getuid():
                        os.fchmod(self.fd, 0o666)
                except OSError:
                    pass
                fcntl.lockf(self.fd, fcntl.LOCK_EX)
            except OSError:
                if self.fd is not None:
                    os.close(self.fd)
                self.fd = None
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            try:
                fcntl.lockf(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)


def reserve_gpus(gpus, tag, queued_at=0.0):
    """Reserve GPUs for one of our jobs. Returns the reservation files, or None if another
    person holds one of them or queued for it first (the job then stays queued)."""
    if not GPU_CLAIMS or not gpus:
        return []
    with _BoardLock():
        if any(busy_for_others(g, fresh=True) or others_ahead(g, queued_at, fresh=True)
               for g in gpus):
            return None
        _board_changed()
        files = []
        for g in gpus:
            f = os.path.join(GPU_CLAIMS, f"{project_locks.HOST}.gpu{g}.{locations.USER}.{tag}.claim")
            project_files.write_json(f, {"user": locations.USER, "host": project_locks.HOST, "gpu": g, "job": tag,
                           "t": time.time(), "job_pid": None}, mode=0o644)
            files.append(f)
        return files


def release_gpus(files):
    for f in files or []:
        try:
            os.remove(f)
        except OSError:
            pass
