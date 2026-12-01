"""nvidia-smi in the background, and which GPUs are free."""

import os
import shutil
import socket
import subprocess
import sys
import threading
import time


_GPU_CACHE = {}


def _command_source(pkg, cmd):
    """A command's source text, read from its file (without loading the command)."""
    import importlib.util
    try:
        with open(importlib.util.find_spec(f"cryodrgn.{pkg}.{cmd}").origin) as fh:
            return fh.read()
    except Exception:
        return ""


def gpu_capable(pkg, cmd):
    """Does this command use CUDA (directly, or via a --device option)? Interactive
    commands (dashboard, filter) never get a GPU: they mostly wait for you."""
    if cmd in job_staging.INTERACTIVE_CMDS:
        return False
    key = (pkg, cmd)
    if key not in _GPU_CACHE:
        src = _command_source(pkg, cmd)
        _GPU_CACHE[key] = "cuda" in src or '"--device"' in src
    return _GPU_CACHE[key]


_SMI = {"t": 0.0, "gpus": None, "apps": []}  # latest nvidia-smi snapshot
_SMI_LOCK = threading.Lock()


def _run_together(cmds, timeout=15):
    """Run commands at the same time (each nvidia-smi call can take seconds when the GPUs
    are busy); their outputs, or None if one failed or took longer than `timeout`."""
    procs = []
    try:
        for c in cmds:
            procs.append(subprocess.Popen(c, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          stdin=subprocess.DEVNULL, text=True))
        outs = [p.communicate(timeout=timeout)[0] for p in procs]
        return outs if all(p.returncode == 0 for p in procs) else None
    except (OSError, subprocess.SubprocessError):
        for p in procs:
            try:
                p.kill()
                p.wait(5)
            except (OSError, subprocess.SubprocessError):
                pass
        return None


def smi_refresh():
    """Ask nvidia-smi once for every GPU and every GPU process; store the snapshot."""
    try:
        gpus, apps = _nvidia_snapshot(shutil.which("nvidia-smi"))
    except (subprocess.SubprocessError, OSError, ValueError):
        gpus, apps = [], []
    with _SMI_LOCK:
        _SMI.update(t=time.time(), gpus=gpus, apps=apps)


def _nvidia_snapshot(smi):
    """[GPU], [(gpu uuid, pid)] from nvidia-smi (raises if it fails)."""
    gpus, apps = [], []
    if not smi:
        return gpus, apps
    outs = _run_together(
        [[smi, "--query-gpu=index,uuid,name,memory.used,memory.total,utilization.gpu",
          "--format=csv,noheader,nounits"],
         [smi, "--query-compute-apps=gpu_uuid,pid", "--format=csv,noheader"]])
    if outs is None:
        raise subprocess.SubprocessError("nvidia-smi failed")
    out = outs[0]
    for line in out.strip().splitlines():
        idx, uuid, name, used, total, util = [x.strip() for x in line.split(",")]
        gpus.append({"idx": idx, "uuid": uuid, "name": name, "used": float(used),
                     "total": total, "util": util})
    out = outs[1]
    for line in out.strip().splitlines():
        if "," in line:
            uuid, pid = [x.strip() for x in line.split(",")]
            if pid.isdigit():
                apps.append((uuid, int(pid)))
    return gpus, apps


_SMI_THREAD = [False]  # True once the window's background thread refreshes the snapshot
SMI_STALE = 90         # s; an older snapshot isn't used to start GPU jobs (they wait)


def smi_snapshot(max_age=15, wait=False):
    """Latest snapshot. In the window it never waits for nvidia-smi (with the GPUs busy it
    can take seconds, and the window would freeze meanwhile): the background thread keeps
    it fresh, and `wait` only waits for the very first one. The queue runner (no window,
    no thread) asks nvidia-smi itself when the snapshot is older than `max_age`."""
    if _SMI_THREAD[0]:
        if _SMI["gpus"] is None and wait:
            smi_refresh()
    elif _SMI["gpus"] is None or time.time() - _SMI["t"] > max_age:
        smi_refresh()
    with _SMI_LOCK:
        return list(_SMI["gpus"] or []), list(_SMI["apps"])


def smi_age():
    """Seconds since the latest snapshot (None if there is none yet)."""
    return None if _SMI["gpus"] is None else time.time() - _SMI["t"]


def gpu_snapshot_usable():
    """Can GPU jobs be started from the snapshot? (Not before the first one, nor from one
    that is very old because nvidia-smi stopped answering: the jobs wait instead.)"""
    if not _SMI_THREAD[0]:
        return True  # the queue runner asks nvidia-smi itself when needed
    age = smi_age()
    return age is not None and age < SMI_STALE


def start_smi_thread(every=10):
    _SMI_THREAD[0] = True

    def loop():
        while True:
            try:
                smi_refresh()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop, daemon=True, name="nvidia-smi").start()


def detect_gpus():
    """[(index, description)] for the GPUs on this machine (from the latest snapshot)."""
    gpus, _ = smi_snapshot(wait=True)  # (waits only for the very first snapshot)
    return [(g["idx"], f"{g['name']}  ({g['used']:.0f}/{g['total']} MiB used, {g['util']}% busy)"
             if g["total"] != "?" else g["name"]) for g in gpus]


def on_slurm(job):
    """Is this job submitted to SLURM (rather than run on this machine)?"""
    return isinstance(job.get("slurm"), dict)


# A job run directly on a machine (not via SLURM) records that machine's name, and while it
# runs touches ALIVE_FILE in its job folder; a GUI on another machine that opens the
# project goes by that, and stops the job by writing the signal's name into STOP_FILE.
ALIVE_FILE = ".alive"
STOP_FILE = ".stop_request"
ALIVE_EVERY = 10   # seconds between heartbeats
ALIVE_STALE = 120  # no heartbeat for this long: the machine or the job is gone


def elsewhere(job):
    """The machine a job is running on, if it's not this one (and not SLURM); else None."""
    host = job.get("host")
    return host if host and host != socket.gethostname() and not on_slurm(job) else None


def request_stop(job, sig):
    """Ask a job running on another machine to stop (its heartbeat loop sends `sig`)."""
    try:
        with open(os.path.join(job["jobdir"], STOP_FILE), "w") as fh:
            fh.write(sig)
    except OSError:
        pass


def gpu_list(job):
    """GPU indices a job uses here (an 'auto' job: the one it was given when it started).
    SLURM jobs use none of this machine's GPUs; SLURM gives them their own."""
    if not job.get("uses_gpu") or on_slurm(job):
        return []
    g = job.get("gpu_assigned") or job.get("gpu") or "0"
    return [] if g == "auto" else [x.strip() for x in g.split(",") if x.strip()]


def gpu_label(job):
    if on_slurm(job):
        n = job["slurm"].get("gpus")
        n = slurm_jobs.load_slurm().get("gpus") if n in (None, "") else n
        return f"SLURM ×{n}" if job.get("uses_gpu") and str(n) != "0" else "SLURM (CPU)"
    if not job.get("uses_gpu"):
        return "-"
    if job.get("gpu") == "auto":
        return f"auto>{job['gpu_assigned']}" if job.get("gpu_assigned") else "auto"
    return ",".join(gpu_list(job))


def gpu_state(own_pgids=(), own_usage=None, busy_mib=1024, max_age=15):
    """{"all": [indices], "external": {indices in use by anything that is not our job}}.

    A GPU counts as taken by someone else if it runs a compute process outside our own jobs
    (e.g. another user's), or - when processes are hidden from us - if its memory use is
    above `busy_mib` without one of our jobs on it. Uses the latest nvidia-smi snapshot.
    """
    own_usage = own_usage or {}
    gpus, apps = smi_snapshot(max_age)
    by_uuid = {g["uuid"]: g["idx"] for g in gpus}
    seen = {g["idx"]: [] for g in gpus}
    for uuid, pid in apps:
        if uuid in by_uuid:
            seen[by_uuid[uuid]].append(pid)
    external = set()
    for g in gpus:
        idx = g["idx"]
        others = []
        for pid in seen[idx]:
            try:
                if os.getpgid(pid) in own_pgids:
                    continue
            except OSError:
                pass  # not visible to us: someone else's
            others.append(pid)
        if others:
            external.add(idx)
        elif not seen[idx] and g["used"] >= busy_mib and not own_usage.get(idx):
            external.add(idx)  # busy, but its processes are hidden from us
    return {"all": [g["idx"] for g in gpus], "external": external}


def resolve_exec(prog):
    """How to launch `prog` from the same environment this GUI runs in."""
    cand = os.path.join(os.path.dirname(sys.executable), prog)
    if os.access(cand, os.X_OK):
        return [cand]
    if shutil.which(prog):
        return [shutil.which(prog)]
    func = "main_commands" if prog == "cryodrgn" else "util_commands"
    return [sys.executable, "-c", f"import sys; sys.argv[0]={prog!r}; "
            f"from cryodrgn.command_line import {func}; {func}()"]


# (used only inside functions: imported last, so that the package loads in order)
from . import slurm_jobs, job_staging  # noqa: E402
