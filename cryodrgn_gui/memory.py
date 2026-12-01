"""Job memory estimates, CPU priority, and handing memory back to the system."""

import os
import shutil

from . import project_files, form_autofill, importing, disk_order


JOB_NICE = 10          # CPU priority of jobs with "Lower CPU priority for jobs" (0-19)
MEMORY_MARGIN = 2 * 1024 ** 3   # kept free for everything else on the node
MEMORY_SETTLE_S = 180  # a job started this recently may not have loaded its data yet
_MEM_EST = {}          # (job folder, command) -> estimated bytes


def low_priority_prefix():
    """`nice` (and `ionice`, if installed) in front of a job's command."""
    if not shutil.which("nice"):
        return []
    out = ["nice", "-n", str(JOB_NICE)]
    if shutil.which("ionice"):
        out += ["ionice", "-c", "2", "-n", "7"]
    return out


def memory_total():
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _fmt_gb(n):
    return f"{n / 1024 ** 3:.1f} GB"


def _star_scan(path):
    """(particles, first image stack name) of a .star, read line by line (a big .star is
    never held in memory): the data block whose loop has _rlnImageName."""
    count, first, col, header, counting = 0, None, None, False, False
    with open(path) as fh:
        for line in fh:
            s = line.strip()
            if s.startswith(("data_", "loop_")):
                if counting and col is not None:
                    break  # (that block is done)
                header, counting, col, names = s.startswith("loop_"), False, None, []
                continue
            if header and s.startswith("_"):
                names.append(s.split()[0])
                if names[-1] == "_rlnImageName":
                    col = len(names) - 1
                continue
            if not s or s.startswith("#"):
                continue
            if header:
                header, counting = False, True
            if counting and col is not None:
                count += 1
                if first is None:
                    first = disk_order._image_key(s, col)[0]
    return (count if col is not None else None), first


def _first_stack(path, datadir=""):
    """The first image stack a .txt / .star / .cs names (full path, '' if not found),
    reading as little of it as possible - unlike particle_stacks, which lists them all."""
    low, name = path.lower(), None
    if low.endswith(".txt"):
        with open(path) as fh:
            name = next((x.strip() for x in fh if x.strip()), None)
        return os.path.join(os.path.dirname(path), name) if name else ""
    if low.endswith(".star"):
        name = _star_scan(path)[1]
    elif low.endswith(".cs"):
        import numpy as np
        data = np.load(path, mmap_mode="r", allow_pickle=False)  # (one row is read)
        if len(data):
            name = data["blob/path"][0].decode() if isinstance(data["blob/path"][0], bytes) \
                else str(data["blob/path"][0])
            name = name[1:] if name.startswith(">") else name
    if not name:
        return ""
    if os.path.isabs(name):
        return name
    here = os.path.dirname(path)
    up, candidates = here, [here] + ([datadir] if datadir else [])
    for _ in range(6):
        up = os.path.dirname(up)
        candidates.append(up)
    return next((os.path.join(b, name) for b in candidates
                 if os.path.isfile(os.path.join(b, name))), "")


def _input_box(path, datadir=""):
    """Box size (pixels) of a particle file: a stack's header, or the first stack a .txt /
    .star / .cs names. 0 if it can't be told."""
    low = path.lower()
    try:
        if low.endswith((".mrcs", ".mrc")):
            return int(importing._mrc_box(path) or 0)
        if low.endswith((".txt", ".star", ".cs")):
            first = _first_stack(path, datadir)
            return int(importing._mrc_box(first) or 0) if first else 0
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        pass
    return 0


def _job_particles(j):
    """The particle file a job reads (its particles / input setting)."""
    for dest in ("particles", "input", "mrcs"):
        v = form_autofill._job_value(j, dest)
        if v:
            return v
    argv = [t for t in j.get("argv", [])[2:] if isinstance(t, str)]
    for k, t in enumerate(argv):  # the first particle file that isn't an output
        prev = argv[k - 1] if k else ""
        if t.lower().endswith((".mrcs", ".mrc", ".star", ".cs", ".txt")) and                 prev not in ("-o", "--outfile", "--output", "--outdir"):
            return t
    return ""


def job_memory_estimate(j, datadir=""):
    """Roughly how much memory a job will hold, in bytes (0: not estimated). Training
    without --lazy holds every particle image: count x box^2 x 4 bytes (+10%, + ~1.5 GB for
    PyTorch). downsample holds one batch (-b, 5000 by default) of images at the original
    size, about 6x their size while they are transformed (+ ~1 GB)."""
    key = (j["jobdir"], j["cmd"], tuple(t for t in j.get("argv", []) if isinstance(t, str)))
    if key in _MEM_EST:
        return _MEM_EST[key]
    est = 0
    try:
        argv = [t for t in j.get("argv", []) if isinstance(t, str)]
        part = _job_particles(j)
        if part and os.path.exists(part) and (
                (j["cmd"] in form_autofill.TRAIN_CMDS and "--lazy" not in argv) or j["cmd"] == "downsample"):
            box = _input_box(part, datadir or form_autofill._job_value(j, "datadir"))
            ind = form_autofill.job_ind_and_epochs(j)[0]
            if ind and os.path.isfile(ind):
                import pickle
                with open(ind, "rb") as fh:
                    n = len(pickle.load(fh))
            else:
                n = form_links.particle_count({"particles": part})
            if box and n:
                image = box * box * 4
                if j["cmd"] == "downsample":
                    b = 5000
                    for k, t in enumerate(argv):
                        if t in ("-b", "--batch-size") and k + 1 < len(argv) and argv[k + 1].isdigit():
                            b = int(argv[k + 1])
                    est = min(b, n) * image * 6 + 1024 ** 3
                else:
                    est = int(n * image * 1.1) + int(1.5 * 1024 ** 3)
    except Exception:
        est = 0
    _MEM_EST[key] = est
    return est


def downsample_batch_for(box):
    """A downsample batch size (-b) that keeps one batch under ~2 GB at this box size."""
    if not box:
        return None
    b = int(2 * 1024 ** 3 / (box * box * 4 * 6))
    return max(100, min(5000, b // 100 * 100))


RECLAIM_EVERY = 60  # s between memory clean-ups (reclaim_memory)
_LIBC = []


def _libc():
    if not _LIBC:
        try:
            import ctypes
            import ctypes.util
            lib = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
            lib.malloc_trim  # (glibc only)
            _LIBC.append(lib)
        except (OSError, AttributeError, ImportError):
            _LIBC.append(None)
    return _LIBC[0]


def limit_memory_pools(n=2):
    """glibc gives each thread that allocates its own memory pool, and every pool keeps
    freed memory of its own; the GUI's few background threads need no more than `n`."""
    lib = _libc()
    if lib is not None:
        try:
            lib.mallopt(-8, n)  # M_ARENA_MAX
        except (OSError, AttributeError):
            pass


def reclaim_memory(idle=True):
    """Give memory that is no longer used back to the system. Python frees objects, but
    the C library keeps the freed memory for later instead of returning it, so after
    reading a big file (e.g. listing the stacks of a large .star / .cs for Import…) the
    window would stay large. `idle`: no dialog is open, so the list of a particle file's
    image stacks (kept while a dialog may ask again) can go too."""
    import gc
    if idle:
        importing._STACKS_CACHE.clear()
    gc.collect()
    lib = _libc()
    if lib is not None:
        try:
            lib.malloc_trim(0)
        except (OSError, AttributeError):
            pass


def memory_budget():
    """Bytes this process can safely hold: what the machine has free, and no more than the
    job's own memory limit (a SLURM job's cgroup) leaves."""
    free = 0
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    free = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    for limit, used in (("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                        ("/sys/fs/cgroup/memory/memory.limit_in_bytes",
                         "/sys/fs/cgroup/memory/memory.usage_in_bytes")):
        try:
            cap = int(project_files.read_text(limit).strip())
            free = min(free, cap - int(project_files.read_text(used).strip())) if free else \
                cap - int(project_files.read_text(used).strip())
            break
        except ValueError:  # "max" (no limit) or not there
            continue
    return max(free, 0)


# (used only inside functions: imported last, so that the package loads in order)
from . import form_links  # noqa: E402
