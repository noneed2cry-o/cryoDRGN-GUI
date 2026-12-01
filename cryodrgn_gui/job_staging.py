"""Running jobs: staged analysis folders and dashboard view folders."""

import os
import shutil

from . import shared_defs


# --------------------------------------------------------------------------- #
# Running jobs (no GUI code here; also used by the background queue runner)
# --------------------------------------------------------------------------- #
def pid_matches(pid, needle):
    """Is `pid` alive and its command line contains `needle`?"""
    if not pid:
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            if needle.encode() not in fh.read():
                return False
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# analyze jobs get their own copy of the training folder's files for one epoch, so later
# jobs (analyze_landscape, ...) can use that folder just like a training folder:
#   J30_analyze/J553_train_vae/{config.yaml, run.log, weights.30.pkl, z.30.pkl, analyze.30/}
# --------------------------------------------------------------------------- #
STAGED_CMDS = {"analyze"}


def staged_files(src, epoch):
    """[(name, required)] of the training-folder files an analysis of `epoch` needs."""
    e = str(epoch).strip()
    if e == "-1":
        names = [("weights.pkl", True), ("z.pkl", True)]
    else:
        names = [(f"weights.{e}.pkl", True), (f"z.{e}.pkl", True)]
        try:  # anything else saved for this epoch (e.g. pose.N.pkl from abinit)
            names += [(n, False) for n in sorted(os.listdir(src))
                      if n.endswith(f".{e}.pkl") and n not in (f"weights.{e}.pkl", f"z.{e}.pkl")]
        except OSError:
            pass
    cfg = "config.yaml" if os.path.exists(os.path.join(src, "config.yaml")) or \
        not os.path.exists(os.path.join(src, "config.pkl")) else "config.pkl"
    return names + [(cfg, True), ("run.log", False)]


def stage_inputs(stage, log):
    """Fill the job's results folder from the training folder (hard links when possible:
    no extra disk space, and they survive the training job being deleted)."""
    src, dst, epoch = stage["src"], stage["dst"], stage["epoch"]
    if os.path.abspath(src) == os.path.abspath(dst):
        return
    os.makedirs(dst, exist_ok=True)
    missing = []
    for name, required in staged_files(src, epoch):
        a, b = os.path.join(src, name), os.path.join(dst, name)
        if not os.path.exists(a):
            if required:
                missing.append(name)
            continue
        if os.path.lexists(b):
            os.remove(b)
        try:
            os.link(a, b)
            how = "linked"
        except OSError:
            shutil.copy2(a, b)
            how = "copied"
        log.write(f"  {how} {name}\n")
    if missing:
        raise FileNotFoundError(f"not found in {src}: {', '.join(missing)} "
                                f"(has epoch {epoch} been trained?)")


# --------------------------------------------------------------------------- #
# The dashboard expects one folder with z.N.pkl, analyze.N/, landscape.N/ and
# landscape.N/landscape_full/ side by side. The GUI keeps those results in separate job
# folders, so a dashboard job gets a "view" folder that links them all together.
# --------------------------------------------------------------------------- #
DASHBOARD_CMDS = {"dashboard"}
INDEX_FIELDS = {"ind", "plot_inds", "parent_ind", "vol_ind"}  # take a particle-index .pkl
INDEX_MAKERS = {"filter", "select_clusters", "select_random", "concat_pkls"}
# wait for you (a browser page / a plot window); they don't take a queue slot or a GPU
INTERACTIVE_CMDS = DASHBOARD_CMDS | {"filter"}


def _link(src, dst):
    if os.path.lexists(dst):
        return False
    if os.path.isdir(src):
        os.symlink(src, dst)
    else:
        try:
            os.link(src, dst)
        except OSError:
            os.symlink(src, dst)
    return True


def analysis_stage(j):
    """The staged folder of an analyze-type job ({src, dst, epoch}); None for other jobs,
    including dashboards (whose view folder only links to other jobs' results)."""
    st = j.get("stage")
    return st if st and st.get("kind") != "view" else None


def view_parts(project, ws_name, base, prefer=()):
    """[(name in the view folder, source path, job id)] of the analysis results that
    belong to training folder `base` (analyze / analyze_landscape / ..._full jobs)."""
    base = base.rstrip(os.sep)
    mine = {base} | {j["stage"]["dst"].rstrip(os.sep) for j in project.jobs(ws_name)
                     if analysis_stage(j) and j["stage"]["src"].rstrip(os.sep) == base}
    parts = []
    for j in sorted(project.jobs(ws_name), key=form_autofill.job_num):
        if j["status"] in shared_defs.DEAD or j["cmd"] in DASHBOARD_CMDS:
            continue
        e = form_autofill._job_value(j, "epoch")
        if analysis_stage(j) and j["stage"]["src"].rstrip(os.sep) == base:
            e = str(j["stage"]["epoch"])
            parts.append((f"analyze.{e}", os.path.join(j["stage"]["dst"], f"analyze.{e}"),
                          j["id"]))
        elif j["cmd"] == "analyze_landscape" and form_autofill._job_value(j, "workdir").rstrip(os.sep) in mine:
            if form_links._job_outdir(j):
                parts.append((f"landscape.{e}", form_links._job_outdir(j), j["id"]))
        elif j["cmd"] == "analyze_landscape_full" and \
                form_autofill._job_value(j, "workdir").rstrip(os.sep) in mine and form_links._job_outdir(j):
            parts.append((f"landscape.{e}/landscape_full", form_links._job_outdir(j), j["id"]))
    # the job picked for the dashboard comes first, so it is the one shown for its epoch
    parts.sort(key=lambda x: x[2] not in prefer)
    return parts


def assemble_view(stage, project, log):
    """Build the dashboard's folder: the training folder's files, plus links to the
    analysis results kept in other job folders."""
    base, dst = stage["src"], stage["dst"]
    os.makedirs(dst, exist_ok=True)
    for name in sorted(os.listdir(base)):
        _link(os.path.join(base, name), os.path.join(dst, name))
    for name, src, jid in view_parts(project, stage["ws"], base, stage.get("prefer", ())):
        if not os.path.exists(src):
            log.write(f"  skipped {name} from {jid} (not there yet)\n")
            continue
        target = os.path.join(dst, name)
        if name.endswith("/landscape_full"):
            parent = os.path.dirname(target)
            if os.path.islink(parent):  # make landscape.N a real folder so _full fits in
                real = os.path.realpath(parent)
                os.remove(parent)
                os.makedirs(parent)
                for n in os.listdir(real):
                    _link(os.path.join(real, n), os.path.join(parent, n))
            os.makedirs(parent, exist_ok=True)
            if _link(src, target):
                log.write(f"  {name}  <- {jid}\n")
        elif name.startswith("landscape."):
            if not os.path.lexists(target):
                os.makedirs(target)
            for n in os.listdir(src):
                _link(os.path.join(src, n), os.path.join(target, n))
            log.write(f"  {name}  <- {jid}\n")
        elif _link(src, target):
            log.write(f"  {name}  <- {jid}\n")


# (used only inside functions: imported last, so that the package loads in order)
from . import form_autofill, form_links  # noqa: E402
