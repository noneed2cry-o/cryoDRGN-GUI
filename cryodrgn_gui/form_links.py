"""Links between a job form's fields (analysis folders, epochs, index files, batch size)."""

import os
import re
import threading

import tkinter as tk
from tkinter import ttk

from . import locations, shared_defs, storage_checks, project_files, job_staging, form_autofill, disk_order, memory


def job_workdirs(j):
    """Every folder a job's analysis can be said to belong to: the training folder it was
    given and, for analyze jobs, its own prepared copy of it."""
    out = {form_autofill._job_value(j, "workdir").rstrip(os.sep)}
    if job_staging.analysis_stage(j):
        out |= {j["stage"]["src"].rstrip(os.sep), j["stage"]["dst"].rstrip(os.sep)}
    return {x for x in out if x}


def staged_dir(jobdir, workdir):
    """Where an analyze job keeps its copy of a training folder."""
    return os.path.join(jobdir, os.path.basename(workdir.rstrip(os.sep)) or "workdir")


def _job_outdir(j):
    outs = j.get("outputs") or {}
    return next((v for k, v in outs.items() if k in ("--outdir", "-o", "--outpkl")), None) or \
        next(iter(outs.values()), None)


def _link_analysis(form, project, ws_name, jobdir):
    """Analysis commands (analyze, analyze_landscape, ...):
    - training folder: defaults to the newest training job in the workspace
    - outputs: go into this job's own folder, named like cryoDRGN's default
      (landscape.<epoch>, analyze.<epoch>, ...), following the chosen epoch
    - landscape/analysis folders needed as inputs: taken from the matching earlier job
      (same training folder and epoch), which this job then waits for"""
    ep = next((f for f in form.fields if f.is_epoch), None)
    wd = next((f for f in form.fields if f.a.dest in ("workdir", "traindir")
               or (f.positional and f.a.dest == "outdir")), None)
    if ep is None or wd is None:
        return
    jobs = sorted(project.jobs(ws_name), key=form_autofill.job_num, reverse=True)
    if not wd.value.get().strip():
        train = next((j for j in jobs if j["cmd"] in form_autofill.TRAIN_CMDS and j["status"] not in shared_defs.DEAD
                      and _job_outdir(j)), None)
        if train:
            wd.set_auto(_job_outdir(train), True)

    templated = []
    for f in form.output_fields:
        m = form_autofill.WORKDIR_DEFAULT.search(f.a.help or "")
        if m and f.a.dest not in form_autofill.ANALYSIS_INPUTS:
            templated.append((f, m.group(1)))
            f.epoch_named = True  # cryoDRGN's own name (analyze.N, ...): never renamed
    sources = [f for f in form.fields if f.a.dest in form_autofill.ANALYSIS_INPUTS]
    state = {f: f.value.get() for f, _ in templated}

    def stage_of(folder):
        """The analyze job whose own folder this is (if any)."""
        return next((j for j in jobs if job_staging.analysis_stage(j)
                     and j["stage"]["dst"].rstrip(os.sep) == folder), None)

    def epochs_in(folder):
        """Epochs available in a folder (z.N.pkl / weights.N.pkl). An analyze job's folder
        holds exactly the one epoch it was set up for, even before that job has run."""
        try:
            names = os.listdir(folder) if os.path.isdir(folder) else []
        except OSError:
            names = []
        nums = {int(m.group(1)) for n in names
                if (m := re.fullmatch(r"(?:z|weights)\.(\d+)\.pkl", n))}
        j = stage_of(folder)
        if j is not None and str(j["stage"]["epoch"]).lstrip("-").isdigit():
            nums = {int(j["stage"]["epoch"])}
        return sorted(nums)

    busy = [False]

    def guarded(fn):
        def run(*_):
            if busy[0]:
                return
            busy[0] = True
            try:
                fn()
            finally:
                busy[0] = False
        return run

    def on_folder():
        """A folder was chosen: offer its epochs. A folder with just one epoch (an analyze
        job's folder) fills that epoch in and locks it."""
        here = wd.value.get().strip().rstrip(os.sep)
        nums = epochs_in(here)
        values = [str(n) for n in nums]
        locked = len(nums) == 1 and stage_of(here) is not None
        ep.locked = locked
        if ep.widget is not None:
            ep.widget.configure(values=values)
            ep._sync()  # pickable only while ticked (and not locked to an analyze job's epoch)
        if nums and (not ep.enabled.get() or ep.value.get().strip() not in values):
            ep.value.set(values[-1])  # unticked: the latest; ticked: yours, if this folder has it
        follow()

    def on_epoch():
        """The epoch was changed: when this command needs <folder>/analyze.<epoch> and the
        training folder doesn't have it, use the analyze job for that epoch instead."""
        here = wd.value.get().strip().rstrip(os.sep)
        e = ep.value.get().strip()
        if form.cmd not in job_staging.STAGED_CMDS | job_staging.DASHBOARD_CMDS | form_autofill.ALL_EPOCH_CMDS and e and \
                not getattr(ep, "locked", False):
            want = None
            if not os.path.isdir(os.path.join(here, f"analyze.{e}")):
                for j in jobs:
                    if j["cmd"] in job_staging.STAGED_CMDS and j.get("stage") and j["status"] not in shared_defs.DEAD \
                            and here in job_workdirs(j) and form_autofill._job_value(j, "epoch") == e:
                        want = j["stage"]["dst"]
                        break
            if want and want.rstrip(os.sep) != here:
                wd.set_auto(want, True)
                on_folder()
                return
        follow()

    def follow():
        """Outputs and linked inputs follow the current folder and epoch."""
        e = ep.value.get().strip() or "N"
        here = wd.value.get().strip().rstrip(os.sep)
        for f, tmpl in templated:  # unless the user typed their own path
            if f.value.get() == state.get(f) or not f.value.get().strip():
                parent = staged_dir(jobdir, here) if form.cmd in job_staging.STAGED_CMDS and here else jobdir
                new = os.path.join(parent, tmpl.replace("[epoch]", e))
                state[f] = new
                f.set_auto(new, True)
        for f in sources:
            src = next((_job_outdir(j) for j in jobs if j["cmd"] == form_autofill.ANALYSIS_INPUTS[f.a.dest]
                        and j["status"] not in shared_defs.DEAD
                        and here in job_workdirs(j)
                        and form_autofill._job_value(j, "epoch") == ep.value.get().strip()
                        and _job_outdir(j)), None)
            if src:
                f.set_auto(src, True)
            elif getattr(f, "_linked", False):
                f.set_auto("", False)  # back to cryoDRGN's own default
            f._linked = bool(src)

    def back_to_latest():
        """You unticked the epoch: show the latest epoch of the chosen training folder (what
        the form picks when the folder is chosen), not cryoDRGN's -1."""
        nums = epochs_in(wd.value.get().strip().rstrip(os.sep))
        if nums:
            ep.value.set(str(nums[-1]))

    ep.untick_hooks.append(back_to_latest)
    form.epochs_linked = True
    wd.value.trace_add("write", guarded(on_folder))
    ep.value.trace_add("write", guarded(on_epoch))
    guarded(on_folder)()


def training_dataset(path, project=None):
    """The dataset_args (particles, ctf, ind, ...) of the training run that `path` (e.g.
    .../analyze.20/kmeans20/labels.pkl) belongs to, from its config.yaml; None if unknown.
    Results kept outside the training folder (an analyze job that hasn't run yet,
    analyze_landscape / analyze_landscape_full in their own job folders) are traced through
    the job that makes them to its training folder."""
    here = os.path.abspath(os.path.expanduser(path))
    d = here if os.path.isdir(here) else os.path.dirname(here)
    for _ in range(6):
        cfg = os.path.join(d, "config.yaml")
        if os.path.isfile(cfg):
            try:
                import yaml
                with open(cfg) as fh:
                    c = yaml.safe_load(fh) or {}
                return c.get("dataset_args") or {}
            except Exception:
                return None
        d = os.path.dirname(d)
    for j in (project.jobs() if project is not None else []):
        st = job_staging.analysis_stage(j)
        if st and storage_checks._inside(here, st["dst"].rstrip(os.sep)):
            return training_dataset(st["src"])
        work = form_autofill._job_value(j, "workdir")
        tops = [j["jobdir"]] + [v for v in (j.get("outputs") or {}).values() if v]
        if work and os.path.isdir(work) and not storage_checks._inside(here, work.rstrip(os.sep)) and \
                any(storage_checks._inside(here, t.rstrip(os.sep)) for t in tops):
            return training_dataset(work, project)
    return None


_COUNTS = {}


def particle_count(dataset):
    """How many particles the training run's dataset has (its CTF file's rows, else the
    particle file's), or None if that can't be told."""
    import numpy as np
    key = (dataset.get("ctf"), dataset.get("particles"))
    if key in _COUNTS:
        return _COUNTS[key]
    n = None
    try:
        ctf = dataset.get("ctf")
        if ctf and os.path.isfile(ctf):
            import pickle
            with open(ctf, "rb") as fh:
                n = len(pickle.load(fh))
        else:
            part = dataset.get("particles") or ""
            low = part.lower()
            if low.endswith((".mrcs", ".mrc")):
                n = disk_order._mrc_layout(part)[1]
            elif low.endswith(".star"):
                n = memory._star_scan(part)[0]
            elif low.endswith(".cs"):  # (only the header is read)
                n = len(np.load(part, mmap_mode="r", allow_pickle=False))
            elif low.endswith(".txt"):
                with open(part) as fh:
                    n = sum(disk_order._mrc_layout(os.path.join(os.path.dirname(part), x.strip()))[1]
                            for x in fh if x.strip())
    except Exception:
        n = None
    _COUNTS[key] = n
    return n


def _link_parent_ind(form, project):
    """select_clusters: when the labels come from a run trained on a subset (--ind), fill in
    --parent-ind (that run's --ind) and --N-orig (particles in its dataset), so the output
    counts particles in the original .star / .cs - as filter_star / filter_cs and later
    training runs on the full stack expect. A run on everything leaves them off. Values
    typed in by hand are kept."""
    fields = {f.a.dest: f for f in form.fields}
    lab, par, num = fields.get("labels"), fields.get("parent_ind"), fields.get("N_orig")
    if lab is None or par is None or num is None:
        return
    auto = {"par": "", "num": ""}

    def follow(*_):
        path = lab.value.get().strip()
        ds = training_dataset(path, project) if path else None
        ind = (ds or {}).get("ind")
        want_p = want_n = ""
        if isinstance(ind, str) and ind.strip() and not ind.strip().isdigit() and \
                os.path.isfile(ind):  # (an int --ind keeps the first N: already original)
            want_p = ind
            n = particle_count(ds)
            if n is None:
                try:
                    import pickle
                    with open(ind, "rb") as fh:
                        n = int(max(pickle.load(fh))) + 1  # enough for the conversion
                except Exception:
                    n = None
            want_n = str(n) if n else ""
        if par.value.get().strip() in ("", auto["par"]):
            par.set_auto(want_p, bool(want_p))
            auto["par"] = want_p
        if num.value.get().strip() in ("", auto["num"]):
            num.set_auto(want_n, bool(want_n))
            auto["num"] = want_n
    lab.value.trace_add("write", follow)
    follow()


def index_file_groups(project, ws_name, exclude=None):
    """The particle selections (.pkl indices) in a workspace, as [(job label, [(name,
    path)])]: every analyze_landscape state, the selections saved from dashboards, and the
    .pkl outputs of selection jobs (filter, select_clusters, concat_pkls, ...). Only looks
    where these are written - an analyze_landscape job's sketch_clustering_* folders, never
    its kmeans folders of volumes - since every folder listed costs time on cluster
    storage."""
    import glob
    groups = []  # one sub-menu per job: pick the job first, then its selection
    for j in sorted(project.jobs(ws_name), key=form_autofill.job_num, reverse=True):
        if j["id"] == exclude:
            continue
        files = []
        if j["cmd"] == "analyze_landscape" and _job_outdir(j):
            top = _job_outdir(j)
            try:
                subs = sorted(e.name for e in os.scandir(top)
                              if "clustering" in e.name and e.is_dir())
            except OSError:
                subs = []
            for sub in subs:
                try:
                    names = sorted(os.listdir(os.path.join(top, sub)))
                except OSError:
                    continue
                for n in names:
                    m = re.fullmatch(r"state_0*(\d+)_particle_ind\.pkl", n)
                    if m:  # e.g. "sketch_clustering_average_10 / state 3"
                        files.append((f"{sub} / state {m.group(1)}",
                                      os.path.join(top, sub, n)))
        elif j["cmd"] in job_staging.DASHBOARD_CMDS and j.get("stage"):
            # selections saved from the dashboard land in its folder (indices.pkl, ...);
            # skip the links to the training results (z.N.pkl etc.)
            here = j["stage"]["dst"]
            try:
                names = sorted(os.listdir(here))
            except OSError:
                names = []
            for n in names:
                f = os.path.join(here, n)
                if n.endswith(".pkl") and not os.path.islink(f) and os.path.isfile(f) \
                        and not re.fullmatch(r"(z|pose|weights)(\.\d+)?\.pkl|config\.pkl", n) \
                        and os.stat(f).st_nlink == 1:  # not a link to a training file
                    files.append((n, f))
            if not files and j["status"] in shared_defs.ACTIVE:
                groups.append((f"{form_autofill.job_tag(j)} [{j['status']}]  (nothing saved yet)", []))
        elif j["cmd"] in job_staging.INDEX_MAKERS:
            for path in j.get("outputs", {}).values():
                if path.endswith(".pkl"):
                    files.append((os.path.basename(path), path))
                elif os.path.isdir(path):  # e.g. filter's --sel-dir
                    for f in sorted(glob.glob(os.path.join(path, "*.pkl"))):
                        files.append((os.path.basename(f), f))
        if files:
            groups.append((f"{form_autofill.job_tag(j)} [{j['status']}]", files))
        elif j["cmd"] == "analyze_landscape" and j["status"] not in shared_defs.DEAD:
            groups.append((f"{form_autofill.job_tag(j)} [{j['status']}]", []))
    return groups


_SEL_COUNTS = {}  # path -> [mtime_ns, size, particles or None]; kept in selection_counts.json
_SEL_LOCK = threading.Lock()


def selection_counts(paths):
    """"  (N particles)" for each selection file. A file is read once and its count kept
    (in the settings folder, so also after the GUI is closed) until the file changes;
    files that do need reading are read side by side - on cluster storage, reading them one
    after another is what makes a menu with many selections slow to open."""
    store = os.path.join(locations.CONFIG_DIR, "selection_counts.json")
    with _SEL_LOCK:
        if not _SEL_COUNTS:
            saved = project_files.read_json(store, {})
            if isinstance(saved, dict):
                _SEL_COUNTS.update({k: v for k, v in saved.items()
                                    if isinstance(v, list) and len(v) == 3})
    out, todo = {}, []
    for path in dict.fromkeys(paths):
        try:
            st = os.stat(path)
        except OSError:
            continue
        hit = _SEL_COUNTS.get(path)
        if hit and hit[:2] == [st.st_mtime_ns, st.st_size]:
            if hit[2] is not None:
                out[path] = f"  ({hit[2]} particles)"
        elif st.st_size < 50_000_000:
            todo.append((path, st))

    def read(item):
        path, st = item
        try:
            import pickle
            with open(path, "rb") as fh:
                return path, st, len(pickle.load(fh))
        except Exception:
            return path, st, None
    if todo:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(min(16, len(todo))) as pool:
            found = list(pool.map(read, todo))
        with _SEL_LOCK:
            for path, st, n in found:
                _SEL_COUNTS[path] = [st.st_mtime_ns, st.st_size, n]
                if n is not None:
                    out[path] = f"  ({n} particles)"
            if len(_SEL_COUNTS) > 20000:  # keep the file small: drop the oldest entries
                for k in list(_SEL_COUNTS)[:len(_SEL_COUNTS) - 20000]:
                    del _SEL_COUNTS[k]
            try:
                project_files.write_json(store, _SEL_COUNTS)
            except OSError:
                pass
    return out


def warm_selection_counts(project, ws_name):
    """Count a workspace's selections in the background (e.g. when a job window opens),
    so its selection menus open at once."""
    def work():
        try:
            groups = index_file_groups(project, ws_name)
            selection_counts([path for _, files in groups for _, path in files])
        except Exception:
            pass
    threading.Thread(target=work, daemon=True, name="selection-counts").start()


def _follow_eval_vol_mode(form):
    """eval_vol writes one .mrc for a single -z, but a folder of volumes for --zfile or
    --z-start/--z-end: its output name follows (W1_J64_eval_vol.mrc <-> W1_J64_eval_vol)."""
    out = next((f for f in form.output_fields if f.a.dest == "o"), None)
    many = [f for f in form.fields if f.a.dest in ("zfile", "z_start")]
    if out is None or not many:
        return

    def update(*_):
        folder = any(f.enabled.get() for f in many)
        parts = getattr(out, "job_name", None)  # keeps the nickname renaming in step
        if parts:
            after = parts[1][:-4] if parts[1].lower().endswith(".mrc") else parts[1]
            out.job_name = (parts[0], after if folder else after + ".mrc")
        v = out.value.get().strip()
        if v:
            stem = v[:-4] if v.lower().endswith(".mrc") else v
            new = stem if folder else stem + ".mrc"
            if new != v:
                out.value.set(new)
    for f in many:
        f.enabled.trace_add("write", update)
    update()


def _follow_batch_size(form, project):
    """downsample: a tick box under -b, off by default. Ticked, it picks a batch size that
    keeps one batch under ~2 GB of memory for the chosen particles' box size (cryoDRGN's
    default, 5000, needs ~8 GB at 256 px); a value you typed yourself is kept."""
    bf = next((f for f in form.fields if f.a.dest == "batch_size"), None)
    src = next((f for f in form.fields if f.a.dest == "input"), None)
    if bf is None or src is None:
        return
    default = bf.value.get()  # cryoDRGN's default, as the form shows it
    auto = {"", default}       # values the GUI put there itself
    on = form.auto_batch = tk.BooleanVar(value=False)
    ttk.Checkbutton(bf.frame, variable=on, style="Help.TCheckbutton",
                    text="choose the batch size from the particles' box size, keeping memory "
                         "under ~2 GB (same speed)").grid(
        row=2, column=0, columnspan=5, sticky="w", padx=(ui_helpers.px(bf.frame, 24), 0), pady=(2, 0))

    def update(*_):
        if bf.value.get() not in auto:
            return  # typed by hand
        path = src.value.get().strip()
        b = memory.downsample_batch_for(memory._input_box(path, project.datadir)) if on.get() and path \
            else None
        if b and b < 5000:
            bf.set_auto(str(b), True)
            auto.add(str(b))
        else:
            bf.set_auto(default, False)  # cryoDRGN's own default
    src.value.trace_add("write", update)
    on.trace_add("write", update)
    bf.untick_hooks.append(lambda: on.set(False))  # -b unticked by hand: the box goes too


def _follow_box_size(field, dfield, tmpl, ws_name, first_name, unique):
    """Keep e.g. <ws>_particles.<D>.mrcs in step with -D, unless the user renamed it."""
    last = {"name": first_name}

    def update(*_):
        cur = field.value.get()
        if os.path.basename(cur) != last["name"]:
            return
        new = unique(os.path.join(os.path.dirname(cur),
                                  tmpl.format(ws=ws_name, D=dfield.value.get().strip() or "D")))
        last["name"] = os.path.basename(new)
        field.value.set(new)
    dfield.value.trace_add("write", update)


# (used only inside functions: imported last, so that the package loads in order)
from . import ui_helpers  # noqa: E402
