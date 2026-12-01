"""Importing command-line results, and jobs from other projects."""

import json
import os
import re
import shutil
import sys
import time

from . import version, shared_defs, project_files, project_sharing, job_staging, form_autofill


# ---- importing results made on the command line --------------------------------- #
# commands with nothing to import (no output, or only a live page)
IMPORT_SKIP = {"dashboard", "view_cs_header", "view_header", "clean", "parse_star"}
IMPORT_HINTS = {
    "train": "the training output folder (the one with config.yaml, weights.N.pkl, z.N.pkl)",
    "analyze": "an analyze.N folder (normally inside a training folder)",
    "analyze_landscape": "a landscape.N folder",
    "analyze_landscape_full": "a landscape_full folder (normally inside landscape.N)",
    "pose": "the pose .pkl file",
    "ctf": "the CTF .pkl file",
    "downsample": "the downsampled particles: a .mrcs stack, or a .star / .cs / .txt with "
                  "the stacks it names (those are brought along; e.g. cryoDRGN downsample "
                  "-o particles.128.star, a RELION or cryoSPARC downsampled set)",
}


def import_hint(cmd):
    key = "train" if cmd in form_autofill.TRAIN_CMDS else "pose" if cmd in form_autofill.POSE_CMDS else \
        "ctf" if cmd in form_autofill.CTF_CMDS else cmd
    return IMPORT_HINTS.get(key, "the file or folder the command wrote")


def epoch_from_name(path, prefix):
    """5 for .../analyze.5 (prefix 'analyze'), else ''."""
    m = re.fullmatch(rf"{prefix}\.(\d+)", os.path.basename(path.rstrip(os.sep)))
    return m.group(1) if m else ""


def _mrc_box(path):
    try:
        with open(path, "rb") as fh:
            nx = int.from_bytes(fh.read(4), "little")
        return str(nx) if 0 < nx < 100000 else ""
    except OSError:
        return ""


_STACKS_CACHE = {}


def particle_stacks(src, bases=()):
    """The image stacks a .star / .cs / .txt names: (folder relative names are found in,
    [(name as written, full path)]) - names in file order, each once. A .txt names them
    relative to its own folder (cryoDRGN's rule); for a .star / .cs that is tried first,
    then `bases` (e.g. the project's data folder), then the folders above it - RELION and
    cryoSPARC write paths relative to their project folder."""
    try:
        st = os.stat(src)
    except OSError:
        return os.path.dirname(src), []
    key = (src, st.st_mtime, st.st_size, tuple(bases))
    if key in _STACKS_CACHE:
        return _STACKS_CACHE[key]
    names = []
    low = src.lower()
    try:
        if low.endswith(".txt"):
            with open(src) as fh:
                names = [x.strip() for x in fh if x.strip()]
        elif low.endswith(".star"):
            with open(src) as fh:
                lines = fh.read().splitlines()
            rows = disk_order._star_particle_rows(lines)
            if rows:
                start, end, col = rows
                names = [disk_order._image_key(lines[k], col)[0] for k in range(start, end)]
        elif low.endswith(".cs"):
            import numpy as np
            data = np.load(src, allow_pickle=False)
            names = [x[1:] if x.startswith(">") else x
                     for x in data["blob/path"].astype(str).tolist()]
    except (OSError, ValueError, KeyError, IndexError):
        names = []
    names = list(dict.fromkeys(names))
    here = os.path.dirname(src)
    candidates = [here]
    if not low.endswith(".txt"):
        candidates += [b for b in bases if b]
        up = here
        for _ in range(6):
            up = os.path.dirname(up)
            candidates.append(up)
    rel = next((n for n in names if not os.path.isabs(n)), None)
    base = next((b for b in candidates if rel is None or os.path.exists(os.path.join(b, rel))),
                here)
    out = (base, [(n, n if os.path.isabs(n) else os.path.normpath(os.path.join(base, n)))
                  for n in names])
    if len(_STACKS_CACHE) > 20:
        _STACKS_CACHE.clear()
    _STACKS_CACHE[key] = out
    return out


def stack_copy_name(name):
    """Where a stack named `name` goes inside the imported folder (None: used where it is).
    Relative names keep their sub-folders, so the copied .star / .txt still finds them;
    names reaching outside (../) go in the folder itself, which cryoDRGN also searches."""
    if os.path.isabs(name):
        return None
    if ".." in name.replace("\\", "/").split("/"):
        return os.path.basename(name)
    return os.path.normpath(name)


def own_data_folder(routes, path):
    """A downsampled .star / .cs made or imported in the workspace keeps its stacks next to
    it, so its own folder is its --datadir (the project's data folder would point cryoDRGN
    at the original, full-size stacks)."""
    if not path or not path.lower().endswith((".star", ".cs")):
        return None
    for _, p_, cmd in (routes or {}).get("particles", []):
        if p_ == path and cmd == "downsample":
            return os.path.dirname(path)
    return None


def is_downsampled(routes, path):
    """Is `path` a downsample job's (or imported downsample's) particles?"""
    return any(p_ == path and cmd == "downsample"
               for _, p_, cmd in (routes or {}).get("particles", []))


def export_particles(routes, original, accepted, fallback):
    """The particles a RELION / cryoSPARC export (filter_star, write_star, ...) starts from:
    the workspace's original particles, else the newest that isn't a downsampled copy - the
    export points RELION / cryoSPARC at full-size images inside their own project."""
    fits = [p_ for _, p_, cmd in (routes or {}).get("particles", []) if cmd != "downsample"
            and (not accepted or p_.lower().endswith(accepted))]
    return original if original in fits else (fits[-1] if fits else fallback)


def import_plan(p, ws_name, jid, cmd, src, base="", epoch="", nickname=""):
    """Where an imported command-line result goes in the workspace, named the way this GUI
    names its own jobs' outputs, and what the job records so later jobs' Job… menus,
    routing and dashboards treat it like a job run here.
    Returns {jobdir, outdir, copies [(from, to)], outputs, fields, stage}."""
    src = os.path.abspath(os.path.expanduser(src)).rstrip(os.sep)
    ws, isdir = ws_name, os.path.isdir(src)
    jobdir, ws_dir = p.job_dir(ws_name, jid, cmd), p.ws_dir(ws_name)
    taken = form_autofill.taken_names(p, ws_name)
    copies, outputs, fields, stage = [], {}, {}, None
    val = (lambda v: {"value": str(v), "enabled": True})
    if cmd in form_autofill.TRAIN_CMDS:
        dst = os.path.join(jobdir, f"{ws}_{form_autofill.job_label(jid, nickname)}_{cmd}")
        copies.append((src, dst))
        outputs["--outdir"] = dst
    elif cmd == "analyze":
        epoch = epoch or epoch_from_name(src, "analyze")
        parent = os.path.dirname(src)
        top = os.path.join(jobdir, os.path.basename((base or parent).rstrip(os.sep)))
        copies.append((src, os.path.join(top, f"analyze.{epoch}")))
        for name, _ in job_staging.staged_files(parent, epoch):  # that epoch's weights / z / config
            if os.path.exists(os.path.join(parent, name)):
                copies.append((os.path.join(parent, name), os.path.join(top, name)))
        outputs["results folder"] = top
        stage = {"kind": "imported", "src": base or parent, "dst": top, "epoch": epoch}
        fields = {"workdir": val(base or parent), "epoch": val(epoch)}
    elif cmd in ("analyze_landscape", "analyze_landscape_full"):
        epoch = epoch or epoch_from_name(src, "landscape") or \
            epoch_from_name(os.path.dirname(src), "landscape")
        name = f"landscape.{epoch}" if cmd == "analyze_landscape" else "landscape_full"
        dst = os.path.join(jobdir, name)
        copies.append((src, dst))
        outputs["--outdir"] = dst
        fields = {"workdir": val(base or os.path.dirname(src)), "epoch": val(epoch)}
    elif cmd in form_autofill.POSE_CMDS or cmd in form_autofill.CTF_CMDS:
        dst = form_autofill.uniquify(os.path.join(ws_dir, f"{ws}_{'pose' if cmd in form_autofill.POSE_CMDS else 'ctf'}.pkl"),
                       taken)
        copies.append((src, dst))
        outputs["-o"] = dst
    elif cmd == "downsample" and not isdir:
        if src.lower().endswith((".txt", ".star", ".cs")):
            # the list / .star / .cs and every stack it names, in a folder of their own
            _, stacks = particle_stacks(src, (p.datadir,) if p.datadir else ())
            first = next((full for _, full in stacks if os.path.isfile(full)), "")
            box = _mrc_box(first) if first else ""
            folder = form_autofill.uniquify(os.path.join(ws_dir, f"{ws}_particles.{box or 'D'}"), taken)
            dst = os.path.join(folder, os.path.basename(src))
            copies.append((src, dst))
            for name, full in stacks:
                rel = stack_copy_name(name)
                if rel:  # (absolute names are used where they are)
                    copies.append((full, os.path.join(folder, rel)))
        else:
            box = _mrc_box(src)
            dst = form_autofill.uniquify(os.path.join(ws_dir, f"{ws}_particles.{box or 'D'}.mrcs"), taken)
            copies.append((src, dst))
        outputs["--outfile"] = dst
        fields = {"D": val(box)}
    else:  # anything else: the file or folder, named <ws>_<cmd>[.ext], in the job folder
        ext = "" if isdir else os.path.splitext(src)[1]
        if cmd in shared_defs.JOB_NAMED_CMDS:  # same names as when the job runs here
            dst = os.path.join(jobdir, f"{ws}_{form_autofill.job_label(jid, nickname)}_{cmd}{ext}")
        else:
            dst = os.path.join(jobdir, f"{ws}_{cmd}{ext}")
        copies.append((src, dst))
        outputs["--sel-dir" if cmd == "filter" and isdir else "-o"] = dst
        if cmd == "filter_cs" or cmd == "write_cs":  # bring its passthrough / .csg along
            stem = src[:-3] if src.endswith(".cs") else src
            for extra in (stem + "_passthrough.cs", stem + ".csg"):
                if os.path.exists(extra):
                    copies.append((extra, os.path.join(jobdir, os.path.basename(extra))))
    return {"jobdir": jobdir, "outdir": p.out_dir(ws_name, jid, cmd), "copies": copies,
            "outputs": outputs, "fields": fields, "stage": stage}


def import_run(spec_path):
    """The import job itself: copy (or hard-link) the planned files into the workspace."""
    with open(spec_path) as fh:
        spec = json.load(fh)
    if spec.get("mode") == "inplace":  # another person's job, used where it is
        fr = spec.get("from") or {}
        print(f"Using {fr.get('user')}'s {fr.get('job')} ({spec['cmd']}) from their project "
              f"{fr.get('project')} in place: nothing is copied, and their files are only "
              "read.", flush=True)
        if fr.get("status") not in (None, "done"):
            print(f"Note: it was {fr['status']} in their project when you imported it, so its "
                  "files may not be complete yet. Re-queue this job later to check again.",
                  flush=True)
        found = 0
        for path in spec.get("check", []):
            ok = os.path.exists(path)
            found += ok
            print(f"  {'found  ' if ok else 'MISSING'}  {path}", flush=True)
        if spec.get("check") and not found:
            raise SystemExit("None of its files can be read from here: not made yet, or not "
                             "shared with you (they can right-click their project > Share "
                             "read-only with group…).")
        return
    link = spec.get("mode") == "link"

    def put(a, b):
        if link:
            try:
                os.link(a, b)
                return
            except OSError:
                pass  # another disk: copy instead
        shutil.copy2(a, b)
    n = 0
    for a, b in spec["copies"]:
        if not os.path.exists(a):
            print(f"missing, skipped: {a}", flush=True)
            continue
        os.makedirs(os.path.dirname(b), exist_ok=True)
        if os.path.isdir(a):
            print(f"{'linking' if link else 'copying'} folder {a}\n    -> {b}", flush=True)
            shutil.copytree(a, b, symlinks=True, dirs_exist_ok=True, copy_function=put)
        else:
            print(f"{'linking' if link else 'copying'} {a}\n    -> {b}", flush=True)
            if os.path.exists(b):
                os.remove(b)
            put(a, b)
        n += 1
    print(f"Imported {n} item(s) from {spec['src']} as {spec['cmd']} results.", flush=True)
    if n == 0:
        raise SystemExit("Nothing was imported.")


# ---- Import… > A job in another project ---------------------------------------------- #
FROM_PROJECT_SKIP = IMPORT_SKIP | job_staging.DASHBOARD_CMDS


def in_place(j):
    """An import that uses another project's files where they are (never written to)."""
    return (j.get("imported") or {}).get("mode") == "inplace"


def importable_jobs(src):
    return [x for x in sorted(src.jobs(), key=form_autofill.job_num)
            if x["cmd"] not in FROM_PROJECT_SKIP and x["status"] not in shared_defs.DEAD]


def built_from(src, jid):
    """The jobs of project `src` that its job `jid` was built from, all the way back
    (oldest first; not including jid itself)."""
    seen, todo = {}, list((src.job(jid) or {}).get("inputs") or [])
    while todo:
        x = src.job(todo.pop())
        if x is None or x["id"] in seen or x["id"] == jid:
            continue
        seen[x["id"]] = x
        todo += list(x.get("inputs") or [])
    return [x for x in sorted(seen.values(), key=form_autofill.job_num)
            if x["cmd"] not in FROM_PROJECT_SKIP and x["status"] not in shared_defs.DEAD]


def _source_path(x):
    """What of job x a copy takes (what Import… from files would be given)."""
    outs = x.get("outputs") or {}
    st = job_staging.analysis_stage(x)
    if x["cmd"] == "analyze" and st:
        e = str(st.get("epoch"))
        cand = os.path.join(st["dst"], f"analyze.{e}")
        return next((v for v in outs.values() if re.search(r"/analyze\.\d+/?$", v)), cand)
    if x["cmd"] in form_autofill.POSE_CMDS | form_autofill.CTF_CMDS:
        return next((v for v in outs.values() if v.endswith(".pkl")), "")
    if x["cmd"] == "downsample":
        return next((v for v in outs.values() if v.lower().endswith(
            (".mrcs", ".mrc", ".star", ".cs", ".txt"))), "")
    return form_links._job_outdir(x) or x.get("outdir") or ""


def plan_from_project(p, ws_name, src, picks, mode, nicknames=None):
    """Jobs importing `picks` (jobs of another project `src`, oldest first) into project p:
    into workspace `ws_name`, or (None) workspaces of the same names. mode "inplace": the
    new jobs point at their files, which are only ever read; "copy" / "link": the files
    are brought over like Import… from files. Each new job records where it came from
    ([user:project] in the Inputs column), their nickname, settings, epoch and --ind, and
    which of the other picks it used. Returns [(job, import.json contents)]."""
    owner = src.owner or "?"
    ids, n = {}, int(p.peek_id()[1:])
    for x in picks:  # numbers in a row, skipping any whose folder is still on disk
        while p.job(f"J{n}") or p._number_on_disk(n):
            n += 1
        ids[x["id"]], n = f"J{n}", n + 1
    out, moved, added = [], {}, []
    try:
        for k, x in enumerate(picks):
            nid, cmd, ws = ids[x["id"]], x["cmd"], ws_name or x["workspace"]
            nick = (nicknames or {}).get(x["id"], x.get("nickname") or "")
            fr = {"user": owner, "project": src.name, "path": src.path, "job": x["id"],
                  "workspace": x["workspace"], "nickname": x.get("nickname") or "",
                  "status": x["status"], "argv": list(x.get("argv") or [])}
            jobdir = p.job_dir(ws, nid, cmd)
            fields = json.loads(json.dumps(x.get("fields") or {}))
            if mode == "inplace":
                outputs = dict(x.get("outputs") or {})
                outdir = x.get("outdir") or x["jobdir"]
                stage = dict(x["stage"], kind="imported") if job_staging.analysis_stage(x) else None
                copies = []
                check = list(dict.fromkeys(list(outputs.values())
                                           + ([stage["dst"]] if stage else []))) or [outdir]
                what = _source_path(x) or outdir
            else:
                wd = (form_autofill._job_value(x, "workdir") or (x.get("stage") or {}).get("src") or "")
                wd = wd.rstrip(os.sep)
                epoch = str((x.get("stage") or {}).get("epoch") or form_autofill._job_value(x, "epoch") or "")
                what = _source_path(x)
                plan = import_plan(p, ws, nid, cmd, what, moved.get(wd, wd), epoch, nick)
                if cmd in form_autofill.TRAIN_CMDS and plan["outputs"].get("--outdir"):
                    moved[(form_links._job_outdir(x) or "").rstrip(os.sep)] = plan["outputs"]["--outdir"]
                outputs, outdir, stage = plan["outputs"], plan["outdir"], plan["stage"]
                copies, check = plan["copies"], []
                fields.update(plan["fields"])
            spec = {"src": what, "cmd": cmd, "mode": mode, "copies": copies, "check": check,
                    "from": fr}
            job = {"id": nid, "workspace": ws, "prog": x.get("prog"), "pkg": x.get("pkg"),
                   "cmd": cmd, "argv": [sys.executable, version.PROGRAM,
                                        "--import-run", os.path.join(jobdir, "import.json")],
                   "fields": fields, "outputs": outputs, "jobdir": jobdir, "outdir": outdir,
                   "deps": [], "inputs": [ids[i] for i in (x.get("inputs") or []) if i in ids],
                   "uses_gpu": False, "gpu": "", "stage": stage, "nickname": nick,
                   "imported": {"src": what, "mode": mode, "from": fr},
                   "status": "queued", "queued": project_files.now(), "order": time.time() + k * 1e-3,
                   "started": None, "ended": None, "pid": None, "exit_code": None}
            out.append((job, spec))
            p.d["jobs"].append(job)  # (for a while: so later picks' names stay unique)
            added.append(job)
    finally:
        for job in added:
            p.d["jobs"].remove(job)
    return out


def add_planned(p, planned):
    """Write the planned import jobs' import.json files and add the jobs to project p."""
    for job, spec in planned:
        os.makedirs(job["jobdir"], exist_ok=True)
        path = job["argv"][-1]
        project_files.write_json(path, spec, mode=0o644)
        project_sharing.share_open(p, os.path.dirname(job["jobdir"]), job["jobdir"], path)
        p.d["jobs"].append(job)
    if planned:
        p.d["next_job"] = max(int(j["id"][1:]) for j, _ in planned) + 1
    p.save()


# (used only inside functions: imported last, so that the package loads in order)
from . import disk_order, form_links  # noqa: E402
