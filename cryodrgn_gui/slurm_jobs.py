"""SLURM: sbatch scripts, submission, and squeue / sacct in the background."""

import os
import re
import shlex
import shutil
import subprocess
import threading
import time

from . import version, locations, shared_defs, gpu_monitor


# --------------------------------------------------------------------------- #
# SLURM: jobs can be submitted with sbatch instead of run on this machine
# --------------------------------------------------------------------------- #
# Each person decides for themselves: SLURM is off unless they tick "Submit to SLURM" in a
# job's window (or choose to have it ticked by default). Their cluster details are saved in
# their own settings folder (SLURM settings… button). Every command can go to SLURM except
# dashboards and filter windows, which always run on this machine (they wait for you).
SLURM_DEFAULTS = {
    "default_on": False,       # tick "Submit to SLURM" by default for new GPU jobs
    "default_on_cpu": False,   # ... and for CPU commands (e.g. when the GUI is on a login node)
    "cpu_partition": "",       # partition for CPU jobs (empty: the same as for GPU jobs)
    # each option is left out of the script when empty (like a ##SBATCH line)
    "nodes": "1",              # -N / --nodes
    "ntasks": "1",             # -n / --ntasks (cryoDRGN is one process: 1)
    "cpus": "8",               # -c / --cpus-per-task (threads for loading data)
    "ntasks_per_node": "",     # --ntasks-per-node
    "ntasks_per_socket": "",   # --ntasks-per-socket
    "mem": "",                 # --mem (e.g. 50GB)
    "partition": "",           # -p / --partition
    "account": "",             # -A / --account
    "qos": "",                 # -q / --qos
    "gpu_request": "--gres=gpu:{n}",  # how this cluster asks for n GPUs
    "gpus": 1,                 # GPUs per job
    "time": "24:00:00",        # -t / --time (e.g. 2-00:00:00)
    "mail_type": "",           # --mail-type (e.g. ALL, END, FAIL)
    "mail_user": "",           # --mail-user
    "extra": "",               # more #SBATCH options, one per line
    "setup": "",               # shell lines run first (module load ..., source activate ...)
    "max_submitted": 20,       # most of your GUI jobs waiting/running in SLURM at once
}
# (setting, flag) in the order they are written; the GUI itself sets the job name
# (J<n>_<command>), the log (the job's job.log) and the folder the job runs in
SBATCH_FLAGS = (("nodes", "--nodes"), ("ntasks", "--ntasks"), ("cpus", "--cpus-per-task"),
                ("ntasks_per_node", "--ntasks-per-node"),
                ("ntasks_per_socket", "--ntasks-per-socket"), ("mem", "--mem"),
                ("partition", "--partition"), ("account", "--account"), ("qos", "--qos"),
                ("time", "--time"), ("mail_type", "--mail-type"), ("mail_user", "--mail-user"))
SBATCH_ALIASES = {"-N": "nodes", "--nodes": "nodes", "-n": "ntasks", "--ntasks": "ntasks",
                  "-c": "cpus", "--cpus-per-task": "cpus",
                  "--ntasks-per-node": "ntasks_per_node",
                  "--ntasks-per-socket": "ntasks_per_socket", "--mem": "mem",
                  "-p": "partition", "--partition": "partition", "-A": "account",
                  "--account": "account", "-q": "qos", "--qos": "qos", "-t": "time",
                  "--time": "time", "--mail-type": "mail_type", "--mail-user": "mail_user"}
SBATCH_GUI_SET = {"-J", "--job-name", "-o", "--output", "-e", "--error", "-D", "--chdir",
                  "--open-mode", "--parsable"}
SETUP_WORDS = ("module", "ml", "source", ".", "conda", "export", "eval", "spack", "unset",
               "set", "ulimit", "umask")
SLURM_USER_FILE = os.path.join(locations.CONFIG_DIR, "slurm.json")
SLURM_ACTIVE = {"PENDING", "RUNNING", "CONFIGURING", "COMPLETING", "SUSPENDED", "REQUEUED",
                "RESIZING", "STAGE_OUT", "SIGNALING", "REQUEUE_HOLD", "REQUEUE_FED",
                "RESV_DEL_HOLD", "STOPPED", "PREEMPTED"}


def load_slurm():
    cfg = dict(SLURM_DEFAULTS)
    d = project_files.read_json(SLURM_USER_FILE, {})
    if isinstance(d, dict):
        cfg.update({k: v for k, v in d.items() if k in SLURM_DEFAULTS})
    return cfg


def save_slurm(cfg):
    project_files.write_json(SLURM_USER_FILE, {k: cfg[k] for k in SLURM_DEFAULTS if k in cfg}, mode=0o600)


def slurm_tool(name):
    """Path to sbatch / squeue / scancel / sacct, or None if SLURM isn't installed here."""
    return shutil.which(name)


def slurm_available():
    return all(slurm_tool(t) for t in ("sbatch", "squeue", "scancel"))


def slurm_offered(pkg, cmd):
    """Can a `cmd` job be submitted to SLURM? Every command except the interactive ones (the
    dashboard and filter windows), which have to run where you are."""
    return cmd not in job_staging.INTERACTIVE_CMDS


def sbatch_header(j, cfg, run_dir):
    """The #SBATCH lines for job j: the GUI's own (name, log, folder), then the settings,
    with the job's own choices (job window) over the saved ones. Empty settings are left out."""
    js = j.get("slurm") or {}

    def get(k):
        if js.get(k) not in (None, ""):
            return js.get(k)
        if k == "partition" and not j.get("uses_gpu") and cfg.get("cpu_partition"):
            return cfg.get("cpu_partition")
        return cfg.get(k)
    lines = [f"--job-name={j['id']}_{j['cmd']}",
             f"--output={os.path.join(j['jobdir'], 'job.log')}", "--open-mode=append",
             f"--chdir={run_dir}"]
    for key, flag in SBATCH_FLAGS:
        v = str(get(key) if get(key) is not None else "").strip()
        if v:
            lines.append(f"{flag}={v}")
    try:
        n = int(get("gpus") or 0) if j.get("uses_gpu") else 0
    except ValueError:
        n = 1
    if n > 0 and get("gpu_request"):
        lines.append(str(get("gpu_request")).strip().replace("{n}", str(n)))
    if j.get("slurm_dependency"):  # starts when the SLURM jobs it needs have succeeded
        lines += [f"--dependency={j['slurm_dependency']}", "--kill-on-invalid-dep=yes"]
    for extra in (cfg.get("extra") or "", js.get("extra") or ""):
        for ln in str(extra).replace(";", "\n").splitlines():
            ln = ln.strip()
            if ln.startswith("##"):
                continue  # switched off
            ln = ln[len("#SBATCH"):].strip() if ln.startswith("#SBATCH") else ln
            if ln:
                lines.append(ln)
    return lines


def _split_option(opt):
    """'--mem=50GB' / '-t 2-00:00:00' / '-N1' -> (flag, value)."""
    opt = opt.split(" #")[0].strip()
    if opt.startswith("--"):
        flag, sep, val = opt.partition("=")
        if not sep:
            flag, _, val = opt.partition(" ")
        return flag.strip(), val.strip()
    if len(opt) > 2 and opt[2] not in " =":
        return opt[:2], opt[2:].strip()
    return opt[:2], opt[2:].lstrip(" =").strip()


def gpu_request_from(flag, val):
    """('--gres', 'gpu:m2090:2') -> ('--gres=gpu:m2090:{n}', 2)."""
    if flag in ("--gpus", "-G", "--gpus-per-node", "--gpus-per-task"):
        m = re.fullmatch(r"(?:(.+):)?(\d+)\D*", val)
        if m:
            pre = f"{m.group(1)}:" if m.group(1) else ""
            return f"{'--gpus' if flag == '-G' else flag}={pre}{{n}}", int(m.group(2))
        return f"{flag}={val}", 1
    m = re.fullmatch(r"(.*gpu(?::[\w.-]*?)?):(\d+)\D*", val)
    if m:
        return f"--gres={m.group(1)}:{{n}}", int(m.group(2))
    return f"--gres={val}:{{n}}" if val.startswith("gpu") else f"--gres={val}", 1


def parse_sbatch_script(text):
    """Settings from an existing sbatch script: (changes, notes). #SBATCH lines become
    settings; ##SBATCH lines (switched off) are left empty; module/conda/source lines at the
    top of the script become the setup commands."""
    changes, notes, extra, setup = {}, [], [], []
    off = {k: "" for k, _ in SBATCH_FLAGS}
    in_setup = True
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("#!"):
            continue
        if ln.startswith("##SBATCH") or ln.startswith("# SBATCH"):
            flag, val = _split_option(ln.split("SBATCH", 1)[1])
            notes.append(f"left off (commented out): {flag} {val}".rstrip())
            continue
        if ln.startswith("#SBATCH"):
            flag, val = _split_option(ln[len("#SBATCH"):])
            if flag in SBATCH_GUI_SET:
                notes.append(f"set by the GUI for each job, so not copied: {flag} {val}")
            elif flag in SBATCH_ALIASES:
                changes[SBATCH_ALIASES[flag]] = val
            elif flag in ("--gres", "--gpus", "-G", "--gpus-per-node", "--gpus-per-task"):
                tmpl, n = gpu_request_from(flag, val)
                changes["gpu_request"], changes["gpus"] = tmpl, n
                notes.append(f"GPUs: {flag} {val}  ->  '{tmpl}' with {n} GPU(s) by default")
            else:
                extra.append(f"{flag}={val}" if val else flag)
            continue
        if ln.startswith("#") or not in_setup:
            continue
        word = ln.split()[0]
        if word in SETUP_WORDS:
            if ln.startswith("conda init"):
                notes.append("not copied: 'conda init' (it edits ~/.bashrc; a batch job only "
                             "needs 'source activate <env>' or 'conda activate <env>')")
                continue
            setup.append(ln)
        else:
            in_setup = False  # the program's own commands: the GUI writes those per job
            notes.append(f"from here on the script runs its own program ('{ln[:50]}'): the "
                         "GUI writes those lines itself for each job, so they are not copied")
    for k in off:
        changes.setdefault(k, "")  # not in the script: leave it out
    changes["extra"] = "\n".join(extra)
    changes["setup"] = "\n".join(setup)
    if "gpu_request" not in changes:
        notes.append("no GPU request in the script: kept the current one ("
                     "GPU jobs need one - check 'How to ask for GPUs')")
    return changes, notes


def write_sbatch_script(j, cfg, run_dir, body):
    path = os.path.join(j["jobdir"], "slurm_job.sh")
    setup = str(cfg.get("setup") or "").strip()
    with open(path, "w") as fh:
        fh.write("#!/bin/bash\n")
        for ln in sbatch_header(j, cfg, run_dir):
            fh.write(f"#SBATCH {ln}\n")
        fh.write(f"\n# {j['id']} ({j['workspace']}) written by the cryoDRGN GUI {version.GUI_VERSION}\n"
                 'echo "=== SLURM job $SLURM_JOB_ID on $(hostname)  |  GPUs: '
                 '${CUDA_VISIBLE_DEVICES:-none} ==="\n')
        if setup:
            fh.write("\n# setup (SLURM settings)\n" + setup + "\n")
        # written into the script too, for clusters that don't pass the environment on
        # to jobs (--export=NONE)
        fh.write("\nexport PYTHONUNBUFFERED=1  # job.log fills in as the job runs\n")
        moved = [(v, s) for v, s in locations.CACHE_VARS
                 if os.environ.get(v, "").startswith(os.path.join(locations.CACHE_DIR, ""))]
        if moved and not locations.CACHE_NODE_LOCAL:
            fh.write("# library caches\n" + "".join(
                f"export {v}={shlex.quote(os.environ[v])}\n" for v, _ in moved))
        elif moved:
            # the GUI's caches are in its own node's /tmp, which the compute node can't see:
            # give the job a private one there, removed when it ends
            fh.write("\n# library caches: a private folder on the compute node\n"
                     'CRYODRGN_GUI_CACHE="$(mktemp -d "${TMPDIR:-/tmp}/cryodrgn_gui_cache-'
                     'XXXXXX")"\n'
                     "trap 'rm -rf \"$CRYODRGN_GUI_CACHE\"' EXIT\n"
                     + "".join(f'export {v}="$CRYODRGN_GUI_CACHE/{s}"\n' for v, s in moved))
        fh.write("\n" + body + "\n")
    os.chmod(path, 0o755)
    return path


def slurm_submit(script, env):
    """Submit; returns the SLURM job id (raises RuntimeError with sbatch's message)."""
    r = subprocess.run([slurm_tool("sbatch"), "--parsable", script], env=env,
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError((r.stderr or r.stdout or "sbatch failed").strip())
    return r.stdout.strip().split(";")[0].strip()


def slurm_test(cfg):
    """Ask SLURM whether it would accept a job with these settings (sbatch --test-only)."""
    if not slurm_tool("sbatch"):
        return False, "sbatch was not found on this machine (is SLURM installed here?)"
    tmp = os.path.join(locations.CONFIG_DIR, "slurm_test.sh")
    fake = {"id": "J0", "cmd": "train_vae", "workspace": "test", "jobdir": locations.CONFIG_DIR,
            "uses_gpu": True, "slurm": {}}
    write_sbatch_script(fake, cfg, locations.CONFIG_DIR, "true")
    os.replace(os.path.join(locations.CONFIG_DIR, "slurm_job.sh"), tmp)
    r = subprocess.run([slurm_tool("sbatch"), "--test-only", tmp], capture_output=True,
                       text=True, timeout=60)
    return r.returncode == 0, (r.stderr or r.stdout).strip() or "(no output)"


_SQUEUE = {"t": 0.0, "states": None}


_SLURM_BG = [False]  # True in the window: squeue / sacct are asked in the background
SLURM_ASKING = ("?", None)  # slurm_final_state: still being asked (try again shortly)
_SACCT = {}  # SLURM job id -> (state, exit code) once sacct has answered (window only)


def slurm_states(max_age=15):
    """{job id: state} of this user's SLURM jobs (refreshed at most every max_age s, so the
    scheduler is never hammered), or None if squeue can't be asked right now. In the window
    squeue runs in the background (a busy SLURM controller can take seconds to answer): the
    latest answer is returned meanwhile."""
    if time.time() - _SQUEUE["t"] < max_age and _SQUEUE["states"] is not None:
        return _SQUEUE["states"]
    if _SLURM_BG[0]:
        if not _SQUEUE.get("asking") and time.time() - _SQUEUE.get("failed", 0) > max_age:
            _SQUEUE["asking"] = True

            def ask():
                try:
                    if _squeue_now() is None:
                        _SQUEUE["failed"] = time.time()
                finally:
                    _SQUEUE["asking"] = False
            threading.Thread(target=ask, daemon=True, name="squeue").start()
        return _SQUEUE["states"]
    return _squeue_now()


def _squeue_now():
    try:
        r = subprocess.run([slurm_tool("squeue"), "-h", "-u", locations.USER, "-o", "%i %T"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return None
        states = {}
        for ln in r.stdout.splitlines():
            parts = ln.split()
            if len(parts) >= 2:
                states[parts[0]] = parts[1]
        _SQUEUE.update(t=time.time(), states=states)
        return states
    except (OSError, subprocess.SubprocessError, TypeError):
        return None


def slurm_final_state(jobid):
    """How a finished SLURM job ended, from sacct: (STATE, exit code) or (None, None). In
    the window sacct runs in the background: SLURM_ASKING until it has answered."""
    if not _SLURM_BG[0]:
        return _sacct_now(jobid)
    key = str(jobid)
    if key in _SACCT:
        return _SACCT.pop(key)
    if key not in _SACCT_ASKING:
        _SACCT_ASKING.add(key)

        def ask():
            try:
                _SACCT[key] = _sacct_now(jobid)
            finally:
                _SACCT_ASKING.discard(key)
        threading.Thread(target=ask, daemon=True, name="sacct").start()
    return SLURM_ASKING


_SACCT_ASKING = set()


def _sacct_now(jobid):
    if not slurm_tool("sacct"):
        return None, None
    try:
        r = subprocess.run([slurm_tool("sacct"), "-n", "-X", "-P", "-j", str(jobid),
                            "-o", "State,ExitCode"], capture_output=True, text=True, timeout=30)
        ln = (r.stdout.strip().splitlines() or [""])[0]
        state, _, code = ln.partition("|")
        rc = int(code.split(":")[0]) if code.split(":")[0].isdigit() else None
        return (state.split()[0] if state else None), rc
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, None


def slurm_cancel(jobid):
    try:
        subprocess.run([slurm_tool("scancel"), str(jobid)], capture_output=True, timeout=30)
        _SQUEUE["t"] = 0.0  # look again soon
    except (OSError, subprocess.SubprocessError, TypeError):
        pass


def chainable(j, deps):
    """Can SLURM job j be submitted now, to start when the SLURM jobs `deps` have succeeded
    (so nothing has to stay open to hand it over)? Not when it is prepared from their
    results before it starts (analyze, dashboards) or needs paths relative to them (clean),
    or when one of them isn't in SLURM's queue."""
    if j.get("stage") or j["cmd"] in shared_defs.RELATIVE_ARGS_CMDS:
        return False
    return all(gpu_monitor.on_slurm(d) and d["status"] == "running" and d.get("slurm_id") for d in deps)


# (used only inside functions: imported last, so that the package loads in order)
from . import project_files, job_staging  # noqa: E402
