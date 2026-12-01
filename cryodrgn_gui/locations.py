"""Where each person's settings and caches live, and the per-session library caches."""

import json
import os
import re
import shutil
import socket
import stat
import sys
import tempfile
import time

from . import site_config


def _user():
    try:
        import getpass
        return getpass.getuser()
    except Exception:
        return str(os.getuid())


USER = _user()


def _writable_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
        return os.access(path, os.W_OK)
    except OSError:
        return False


def _private_dir(path):
    """`path` as a folder only this user can get into (created if needed), or None if it
    can't be made safe: it belongs to someone else, isn't a folder, or can't be written.
    Inside a folder anyone can write to (/tmp, the shared folder in the env) a symlink is
    refused, since anyone could have planted it; elsewhere (e.g. your home folder) a link
    of your own to a bigger disk is fine."""
    path = os.path.abspath(path)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        shared = bool(os.stat(os.path.dirname(path)).st_mode & stat.S_IWOTH)
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            if shared:
                return None
            st = os.stat(path)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            return None
        if stat.S_IMODE(st.st_mode) & 0o077:
            os.chmod(path, 0o700)
        return path if os.access(path, os.W_OK | os.X_OK) else None
    except OSError:
        return None


def _fresh_tmp_dir(prefix):
    """A new private folder in /tmp, for when the usual name is taken by someone else."""
    return tempfile.mkdtemp(prefix=prefix + "-")


SETUP_WARNINGS = []  # shown when the GUI starts and by --where


def _tmp_root():
    """Where this GUI makes its temporary and fallback folders (settings / cache when
    nothing else can be used, sorted .star copies): $CRYODRGN_GUI_TMP, else SITE_TMP_DIR,
    else the system's temporary folder (usually /tmp). Jobs keep their own TMPDIR."""
    chosen = os.environ.get("CRYODRGN_GUI_TMP") or site_config.SITE_TMP_DIR
    if not chosen:
        return tempfile.gettempdir()
    path = os.path.abspath(os.path.expanduser(chosen))
    if not os.path.isdir(path):  # made open to all, like /tmp
        try:
            os.makedirs(path)
            os.chmod(path, 0o1777)
        except OSError:
            pass
    if os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK):
        tempfile.tempdir = path  # every tempfile.* call in this program uses it
        return path
    SETUP_WARNINGS.append(f"The temporary folder {path} can't be used (can't be made, or "
                          f"not writable for you); using {tempfile.gettempdir()} instead.")
    return tempfile.gettempdir()


TMP_ROOT = _tmp_root()


def _shared_dir(path):
    """Make a shared folder named in the site setup block if it is missing: open to all
    with the sticky bit (like /tmp). One that already exists is used as it is."""
    if not os.path.isdir(path):
        try:
            os.makedirs(path)
            os.chmod(path, 0o1777)
        except OSError:
            pass
    return os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)


ENV_BASE = os.path.join(sys.prefix, "var", "cryodrgn_gui")  # the default shared folder


def _use_env():
    """May this GUI write inside the cryoDRGN env? Not if SITE_USE_ENV (or
    $CRYODRGN_GUI_USE_ENV) says no, nor if root owns the env (a system / module install)."""
    v = os.environ.get("CRYODRGN_GUI_USE_ENV")
    if v not in (None, ""):
        if v.strip().lower() in ("0", "no", "false", "off"):
            return False
    elif not site_config.SITE_USE_ENV:
        return False
    try:
        return os.stat(sys.prefix).st_uid != 0
    except OSError:
        return False


USE_ENV = _use_env()
NO_ENV_WHY = (f"the cryoDRGN environment ({sys.prefix}) can't be written" if USE_ENV else
              "writing inside the cryoDRGN environment is turned off (SITE_USE_ENV = False, "
              "or the env belongs to root)")


def _shared_root():
    """SITE_SHARED_DIR (or $CRYODRGN_GUI_SHARED_DIR), made if missing; None if not set or
    not usable (with a note saying why)."""
    chosen = os.environ.get("CRYODRGN_GUI_SHARED_DIR") or site_config.SITE_SHARED_DIR
    if not chosen:
        return None
    path = os.path.abspath(os.path.expanduser(chosen))
    if _shared_dir(path):
        return path
    SETUP_WARNINGS.append(
        f"The shared folder {path} (SITE_SHARED_DIR in cryodrgn_gui/site_config.py, or "
        "$CRYODRGN_GUI_SHARED_DIR) can't be used: it is missing and can't be made, or is not "
        "open to you (are you in its group?). Using the default instead.")
    return None


SHARED_ROOT = _shared_root()


def _user_dir():
    """Each person's own folder: $CRYODRGN_GUI_HOME, else SITE_USER_DIR, else
    ~/.cryodrgn_gui. It holds user/ (settings) and cache/."""
    chosen = os.environ.get("CRYODRGN_GUI_HOME") or site_config.SITE_USER_DIR or "~/.cryodrgn_gui"
    return os.path.abspath(os.path.expanduser(chosen.replace("{user}", USER)))


USER_DIR = _user_dir()


def _config_dir():
    """Where this user's project list and settings go: a few KB, kept between sessions.

    1. $CRYODRGN_GUI_CONFIG, if set (exactly that folder)
    2. <your folder>/user (~/.cryodrgn_gui/user by default; see SITE_USER_DIR)
    3. a private folder in /tmp as the last resort - lost when the node clears /tmp
    """
    if os.environ.get("CRYODRGN_GUI_CONFIG"):
        path = os.path.abspath(os.path.expanduser(os.environ["CRYODRGN_GUI_CONFIG"]))
        os.makedirs(path, exist_ok=True)
        return path
    mine = _private_dir(USER_DIR) and _private_dir(os.path.join(USER_DIR, "user"))
    if mine:
        return mine
    name = f"cryodrgn_gui-{USER}"
    mine = _private_dir(os.path.join(tempfile.gettempdir(), name)) or _fresh_tmp_dir(name)
    SETUP_WARNINGS.append(
        f"Settings and the project list are in {mine}, which is cleared when this node "
        "clears /tmp (your projects themselves are safe: reopen them with Open project…). "
        f"{USER_DIR} could not be made or written. To keep them, give a folder of your "
        "own:  export CRYODRGN_GUI_HOME=/path/to/a/folder")
    return mine



SCRATCH_VARS = ("SCRATCH", "SCRATCHDIR", "MYSCRATCH", "GSCRATCH", "PSCRATCH")


def _cache_dir():
    """Where library caches go (numba, matplotlib, torch / triton GPU kernels; rebuilt
    whenever missing). Returns (folder, True if only this node can see it).

    1. $CRYODRGN_GUI_CACHE, if set (exactly that folder)
    2. <your folder>/cache (~/.cryodrgn_gui/cache by default; see SITE_USER_DIR)
    3. otherwise you are asked to give a location; meanwhile a private folder in this
       node's /tmp is used, so jobs still work
    Each session gets its own folder inside (see start_cache_session / sweep_cache).
    """
    if os.environ.get("CRYODRGN_GUI_CACHE"):
        path = os.path.abspath(os.path.expanduser(os.environ["CRYODRGN_GUI_CACHE"]))
        os.makedirs(path, exist_ok=True)
        return path, False
    path = _private_dir(USER_DIR) and _private_dir(os.path.join(USER_DIR, "cache"))
    if path:
        return path, False
    name = f"cryodrgn_gui_cache-{USER}"
    path = _private_dir(os.path.join(tempfile.gettempdir(), name)) or _fresh_tmp_dir(name)
    SETUP_WARNINGS.append(
        f"Library caches need a location: {USER_DIR} could not be made or written, so "
        f"for now they are in {path}, on this node only. Give a folder with room for them "
        "(e.g. on scratch): SITE_USER_DIR in cryodrgn_gui/site_config.py for everyone, or "
        "for yourself\n"
        "    export CRYODRGN_GUI_HOME=/path/to/scratch/cryodrgn_gui\n"
        "Cache clean-up: each GUI or queue-runner session gets its own cache folder, deleted "
        "once the session has closed and every job it started has ended; this is checked "
        f"every {cache_sweep_minutes()} minutes (set SITE_CACHE_SWEEP_MIN in cryodrgn_gui/site_config.py"
        " to change how often), and each person's caches are kept under "
        f"{cache_cap_mb()} MB (SITE_CACHE_MAX_MB).")
    return path, True


def ensure_cache_dir():
    """Make the cache folder again if something (e.g. a scratch clean-up) removed it."""
    if os.path.isdir(CACHE_DIR):
        return True
    if CACHE_DIR == os.path.join(USER_DIR, "cache"):
        _private_dir(USER_DIR)
    try:
        os.makedirs(CACHE_DIR, 0o700, exist_ok=True)
        return True
    except OSError:
        return False

CACHE_MAX_MB = 1024        # all sessions together; files beyond that go, oldest first


def _read_settings_value(key):
    try:
        with open(os.path.join(CONFIG_DIR, "settings.json")) as fh:
            d = json.load(fh)
        return d.get(key) if isinstance(d, dict) else None
    except (OSError, ValueError, NameError):
        return None


def cache_sweep_minutes():
    """Minutes between cache clean-ups: $CRYODRGN_GUI_CACHE_SWEEP_MIN, else cache_sweep_min
    in settings.json, else SITE_CACHE_SWEEP_MIN, else 5."""
    for v in (os.environ.get("CRYODRGN_GUI_CACHE_SWEEP_MIN"),
              _read_settings_value("cache_sweep_min"), site_config.SITE_CACHE_SWEEP_MIN):
        try:
            if v not in (None, "") and float(v) > 0:
                return float(v) if float(v) % 1 else int(float(v))
        except (TypeError, ValueError):
            pass
    return 5


def cache_cap_mb():
    """Cap on this person's caches: $CRYODRGN_GUI_CACHE_MAX_MB, else cache_max_mb in their
    settings.json, else SITE_CACHE_MAX_MB in cryodrgn_gui/site_config.py, else 1024."""
    try:
        return int(os.environ.get("CRYODRGN_GUI_CACHE_MAX_MB")
                   or _read_settings_value("cache_max_mb")
                   or site_config.SITE_CACHE_MAX_MB or CACHE_MAX_MB)
    except (TypeError, ValueError, AttributeError):
        return CACHE_MAX_MB



CONFIG_DIR = _config_dir()
SETTINGS = os.path.join(CONFIG_DIR, "settings.json")
CACHE_DIR, CACHE_NODE_LOCAL = _cache_dir()

# Libraries used by cryoDRGN keep caches on disk. By default they write next to the
# installed package (only possible for whoever owns the env) or in the home folder (hidden
# for some installs), e.g. numba's "cannot cache function ... no locator available".
# The GUI and the queue runner point them at a folder of their own (start_cache_session);
# jobs inherit that.
CACHE_VARS = (("NUMBA_CACHE_DIR", "numba"),          # umap / pynndescent (analyze)
              ("MPLCONFIGDIR", "matplotlib"),        # plots
              ("XDG_CACHE_HOME", "xdg"),             # generic ~/.cache users
              ("TRITON_CACHE_DIR", "triton"),        # torch GPU kernels
              ("TORCHINDUCTOR_CACHE_DIR", "torchinductor"),
              ("TORCH_HOME", "torch"))
# These caches aren't kept between sessions: each GUI fills its own folder in the background
# when it starts (a helper process compiles numba's code for umap / pynndescent and builds
# matplotlib's font list), so jobs started from it don't wait for that, and the folder is
# removed when the GUI closes.
SESSION_FILE = ".session"  # in each session's folder: which process it belongs to
SESSION_RE = re.compile(r"^[A-Za-z0-9_.-]+-\d+-[A-Za-z0-9_]{8}$")  # <host>-<pid>-<random>/
SESSION_CACHE = None       # this process's own folder, once start_cache_session has run


def start_cache_session():
    """Give this GUI / queue runner its own cache folder and point the libraries at it
    (jobs it starts inherit it). Folders handed down by the GUI that started this queue
    runner are replaced; cache settings of your own are kept."""
    global SESSION_CACHE
    ensure_cache_dir()
    path = tempfile.mkdtemp(prefix=f"{socket.gethostname().split('.')[0]}-{os.getpid()}-",
                            dir=CACHE_DIR)
    _write_session_file(path)
    handed_down = os.environ.get("CRYODRGN_GUI_SESSION_CACHE")
    for var, sub in CACHE_VARS:
        cur = os.environ.get(var)
        if not cur or (handed_down and storage_checks._inside(cur, handed_down)) or not _writable_dir(cur):
            os.environ[var] = os.path.join(path, sub)
            os.makedirs(os.environ[var], exist_ok=True)
    os.environ["CRYODRGN_GUI_SESSION_CACHE"] = path
    SESSION_CACHE = path


def _write_session_file(path):
    project_files.write_json(os.path.join(path, SESSION_FILE),
               {"host": socket.gethostname(), "pid": os.getpid(),
                "start": project_locks.proc_start(os.getpid()), "since": project_files.now()})


def touch_cache_session():
    """Heartbeat: tells sessions on other nodes this one is still open. If the folder was
    removed (e.g. by a scratch clean-up) it is made again at the same place, so the
    libraries and running jobs keep using it."""
    if not SESSION_CACHE:
        return
    try:
        os.utime(os.path.join(SESSION_CACHE, SESSION_FILE))
        return
    except OSError:
        pass
    try:
        if ensure_cache_dir() and not os.path.isdir(SESSION_CACHE):
            os.mkdir(SESSION_CACHE, 0o700)
            for var, sub in CACHE_VARS:
                if storage_checks._inside(os.environ.get(var, ""), SESSION_CACHE):
                    os.makedirs(os.environ[var], exist_ok=True)
        _write_session_file(SESSION_CACHE)
    except OSError:
        pass


def _cache_session_alive(path):
    info = project_files.read_json(os.path.join(path, SESSION_FILE), None)
    try:
        if not isinstance(info, dict):  # being set up right now (or an old layout)
            return time.time() - os.path.getmtime(path) < 600
        if info.get("ended"):
            return False
        if info.get("host") == socket.gethostname():
            start = project_locks.proc_start(info.get("pid"))
            return start is not None and start == info.get("start", start)
        return time.time() - os.path.getmtime(os.path.join(path, SESSION_FILE)) < 300
    except OSError:
        return False


def sweep_cache(projects=None):
    """Remove the cache folders of sessions that have ended once none of the jobs they
    started is running (or waiting in SLURM); then, if all caches together are over the
    cap, the oldest files (untouched for 10 minutes) until
    they are well under it; and dashboard browser profiles unused for BROWSER_PROFILE_DAYS.
    Only folders and files the GUI made are touched. Returns the bytes freed."""
    if not os.path.isdir(CACHE_DIR):
        return 0
    if projects is None:
        projects = project_files.load_projects()
    in_use = {os.path.realpath(j["cache_dir"]) for p in projects for j in p.jobs()
              if j.get("cache_dir") and j["status"] in shared_defs.ACTIVE}
    freed, kept = 0, []
    for name in os.listdir(CACHE_DIR):
        path = os.path.join(CACHE_DIR, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not SESSION_RE.match(name) or not stat.S_ISDIR(st.st_mode) or \
                st.st_uid != os.getuid():
            continue  # not one of ours: never touched
        if path == SESSION_CACHE or os.path.realpath(path) in in_use or \
                _cache_session_alive(path):
            kept.append(path)
            continue
        freed += dir_size(path)
        shutil.rmtree(path, ignore_errors=True)
    cap = cache_cap_mb() * 1024 ** 2
    if cap > 0:
        files = []
        for top in kept:
            for root, _, names in os.walk(top):
                for n in names:
                    f = os.path.join(root, n)
                    try:
                        st = os.lstat(f)
                    except OSError:
                        continue
                    if n != SESSION_FILE and st.st_uid == os.getuid():
                        files.append((st.st_mtime, st.st_blocks * 512, f))
        total = sum(b for _, b, _ in files)
        for mtime, size, f in sorted(files):
            if total <= cap * 0.8 or time.time() - mtime < 600:
                break
            try:
                os.remove(f)
                total -= size
                freed += size
            except OSError:
                pass
    return freed + dashboards.sweep_browser_profiles()


def end_cache_session(projects=None):
    """When a GUI / queue runner closes: remove its cache folder now, unless jobs it
    started are still running (a later sweep removes it once they have ended)."""
    global SESSION_CACHE
    command_forms.stop_forms_helper()
    mine, SESSION_CACHE = SESSION_CACHE, None
    if mine is None:
        return
    if projects is None:
        projects = project_files.load_projects()
    if any(j.get("cache_dir") == mine and j["status"] in shared_defs.ACTIVE
           for p in projects for j in p.jobs()):
        info = project_files.read_json(os.path.join(mine, SESSION_FILE), {})
        info["ended"] = project_files.now()
        try:
            project_files.write_json(os.path.join(mine, SESSION_FILE), info)
        except OSError:
            pass
    else:
        shutil.rmtree(mine, ignore_errors=True)
    sweep_cache(projects)


def dir_size(path, skip=()):
    """Disk space used by the files under `path` (not following links), in bytes."""
    total = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if os.path.join(root, d) not in skip]
        for n in files:
            try:
                total += os.lstat(os.path.join(root, n)).st_blocks * 512
            except OSError:
                pass
    return total


def trim_log(path, limit=1_000_000):
    """A log that is appended to forever: past `limit` bytes it becomes <log>.1 (replacing
    the one before), so it never takes more than about twice that."""
    try:
        if os.path.getsize(path) > limit:
            os.replace(path, path + ".1")
    except OSError:
        pass


# (used only inside functions: imported last, so that the package loads in order)
from . import shared_defs, command_forms, storage_checks, project_files, project_locks, dashboards  # noqa: E402
