"""Auto-filling job forms: output names, inputs, epochs, .csg files."""

import os
import re
from datetime import datetime

from . import shared_defs


# --------------------------------------------------------------------------- #
# Auto-filling job forms from project / workspace settings
# --------------------------------------------------------------------------- #
OUT_OPTS = {"-o", "--outdir", "--outfile", "--output", "--outpkl", "--outtxt", "--outmrc",
            "--outind", "--out-z", "--out-png", "--png-output", "--sel-dir", "--png"}
# options that are outputs even though their names look like inputs
FORCED_OUTPUTS = {("parse_star", "poses"), ("parse_star", "ctf"),
                  ("select_random", "s")}  # -s: where to save the inverted selection
EXT_RE = re.compile(r"\.(mrcs|mrc|pkl|star|txt|png|cs)\b")
EXT_OVERRIDE = {("downsample", "outfile"): ".mrcs", ("parse_relion", "output"): ".star",
                ("parse_warptools", "output"): ".star"}
# options switched on in a new form: filter --force saves the selection without asking
# for a file name (a queued job has no terminal to type it in)
STAR_HAS_POSES_CMDS = {"write_star"}
DEFAULT_ON = {("filter", "force"), ("clean", "dry_run"), ("write_star", "full_path")}
# output folders cryoDRGN refuses to create itself
MAKE_OUTPUT_DIRS = {("filter", "--sel-dir")}
DATADIR_SKIP = {"write_cs"}  # its --datadir means something else
POSE_CMDS = {"parse_pose_star", "parse_pose_csparc"}
CTF_CMDS = {"parse_ctf_star", "parse_ctf_csparc"}
# parse commands read the workspace's original .star / .cs file
PARSE_SOURCE = {"parse_pose_star": ".star", "parse_ctf_star": ".star",
                "parse_pose_csparc": ".cs", "parse_ctf_csparc": ".cs", "parse_star": ".star"}
# fixed output names; {ws} = workspace name, {D} = downsampled box size
NAME_TEMPLATES = {("parse_pose_star", "outpkl"): "{ws}_pose.pkl",
                  ("parse_pose_csparc", "o"): "{ws}_pose.pkl",
                  ("parse_ctf_star", "o"): "{ws}_ctf.pkl",
                  ("parse_ctf_csparc", "o"): "{ws}_ctf.pkl",
                  ("downsample", "outfile"): "{ws}_particles.{D}.mrcs",
                  ("parse_star", "poses"): "{ws}_pose.pkl",
                  ("gen_mask", "output"): "{job}_mask.mrc",
                  ("gen_mask", "png_output"): "{job}_mask.png",
                  ("parse_star", "ctf"): "{ws}_ctf.pkl"}


def job_label(jid, nickname=""):
    """The <job> part of a file name: the nickname (made file-name safe), else J<n>."""
    nick = re.sub(r"[^A-Za-z0-9._-]+", "_", nickname or "").strip("._-")
    return nick or jid


NICK_ONLY_CMDS = {"select_clusters"}  # with a nickname, the output is just <nickname>.pkl


def name_after_job(form, jid, nickname, old_nickname=""):
    """Outputs named after their job (gen_mask: J35_mask.mrc; filter_cs:
    W1_J35_filter_cs.cs) take the job's nickname when it has one, else its final number -
    unless the name was typed by hand. select_clusters with a nickname: <nickname>.pkl."""
    safe = (lambda n: re.sub(r"[^A-Za-z0-9._-]+", "_", n or "").strip("._-"))
    nick, old = safe(nickname), safe(old_nickname)
    prefix = job_label(jid, nickname)
    for f in form.output_fields:
        parts = getattr(f, "job_name", None)  # (text before <job>, text after it)
        v = f.value.get().strip()
        if not parts or not v:
            continue
        pre, suffix = parts
        stem, ext = os.path.splitext(suffix)
        who = "|".join([r"J\d+"] + [re.escape(n) for n in (nick, old) if n])
        base = os.path.basename(v)
        nick_only = form.cmd in NICK_ONLY_CMDS
        named = re.fullmatch(rf"{re.escape(pre)}(?:{who}){re.escape(stem)}(_\d+)?{re.escape(ext)}",
                             base) or (nick_only and re.fullmatch(
                                 rf"(?:{who})(_\d+)?{re.escape(ext)}", base))
        if named:  # (a name typed by hand is left alone)
            new = nick + ext if nick_only and nick else pre + prefix + suffix
            f.value.set(os.path.join(os.path.dirname(v), new))


def job_num(j):
    return int(j["id"][1:])


def taken_names(project, ws_name, exclude=None):
    """Output names already used by jobs in this workspace (other than job `exclude`)."""
    return {os.path.basename(v.rstrip(os.sep))
            for j in project.jobs(ws_name) if j["id"] != exclude
            for v in j.get("outputs", {}).values()}


def editable(j):
    """A job can be edited until it starts."""
    return j["status"] in ("queued", "blocked") or (j["status"] == "killed"
                                                    and not j.get("started"))


def uniquify(path, taken):
    """path, or path with _1, _2, ... appended so no earlier output is overwritten."""
    if not path:
        return path
    d, base = os.path.split(path.rstrip(os.sep))
    if base not in taken and not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(base)
    if ext.lower() not in shared_defs.KNOWN_EXTS:
        stem, ext = base, ""
    n = 1
    while f"{stem}_{n}{ext}" in taken or os.path.exists(os.path.join(d, f"{stem}_{n}{ext}")):
        n += 1
    return os.path.join(d, f"{stem}_{n}{ext}")


def routed(project, ws_name, exclude=None):
    """Inputs produced inside a workspace that later jobs pick up automatically.

    poses / ctf: the newest parse_pose_* / parse_ctf_* output (else the workspace
    setting); particles: every particle stack available, newest downsample first.
    """
    ws = project.ws(ws_name)
    out = {"poses": (ws.get("poses") or "", "workspace setting"),
           "ctf": (ws.get("ctf") or "", "workspace setting")}
    stacks = []
    if ws.get("particles"):
        stacks.append((f"Original: {os.path.basename(ws['particles'])}", ws["particles"], None))
    for j in sorted(project.jobs(ws_name), key=job_num):
        if j["status"] in shared_defs.DEAD or j["id"] == exclude:
            continue
        tag = "" if j["status"] == "done" else f" [{j['status']}]"
        for key, path in j.get("outputs", {}).items():
            star = j["cmd"] == "parse_star"
            if path.endswith(".pkl") and (j["cmd"] in POSE_CMDS or (star and key == "--poses")):
                out["poses"] = (path, f"from {j['id']}{tag}")
            elif path.endswith(".pkl") and (j["cmd"] in CTF_CMDS or (star and key == "--ctf")):
                out["ctf"] = (path, f"from {j['id']}{tag}")
            elif (path.lower().endswith((".mrcs", ".star", ".cs")) or
                  (j["cmd"] == "downsample" and path.lower().endswith(".txt"))) and \
                    j["cmd"] not in ("parse_star",):
                box = (j.get("fields", {}).get("D", {}).get("value", "")
                       if j["cmd"] == "downsample" else "")
                label = (f"{j['id']} downsample D={box}" if box else f"{j['id']} {j['cmd']}")
                nick = (j.get("nickname") or "").strip()
                label += f' "{nick}"' if nick else ""
                stacks.append((f"{label}: {os.path.basename(path)}{tag}", path, j["cmd"]))
    downs = [s for s in stacks if s[2] == "downsample"]
    out["particles"] = stacks
    out["default_particles"] = (downs[-1] if downs else stacks[0] if stacks else None)
    return out


def classify(cmd, field):
    """What a project/workspace setting fills into this field: (role, ext)."""
    a, h = field.a, field.a.help or ""
    forced = (cmd, a.dest) in FORCED_OUTPUTS
    if forced:
        pass
    elif cmd in PARSE_SOURCE and field.positional and a.dest in ("input", "star", "cs"):
        return "source", PARSE_SOURCE[cmd]
    elif a.dest in ("particles", "mrcs") or (a.dest == "input" and "particle" in h.lower()):
        return "particles", None
    elif a.dest in ("poses", "ctf"):
        return a.dest, None
    elif a.dest == "datadir" and cmd not in DATADIR_SKIP:
        return "datadir", None
    is_out = forced or bool(set(a.option_strings) & OUT_OPTS) or \
        (field.positional and a.dest == "output")
    if not is_out or field.flag_only:
        return None, None
    ext = EXT_OVERRIDE.get((cmd, a.dest))
    if ext is None:
        meta = a.metavar.lower() if isinstance(a.metavar, str) else ""
        m = EXT_RE.search(h) or EXT_RE.search(meta) or EXT_RE.search("." + meta)
        ext = f".{m.group(1)}" if m else None
    hl = h.lower()
    if a.dest in ("outdir", "sel_dir") or (ext is None and ("director" in hl or "folder" in hl)):
        return "outdir", None
    return "outfile", ext or ""


def tick_optional_output(a):
    """Optional outputs are switched on unless cryoDRGN has its own default location."""
    h = (a.help or "").lower()
    return a.default is None and "default" not in h and not h.startswith(("if given", "optionally"))


def out_label(dest):
    return {"o": "out", "outdir": "dir", "outfile": "file", "s": "inverted"}.get(dest) or \
        re.sub(r"^(output_?|out_?)", "", dest) or "out"


def autofill(form, project, ws, outdir, particles, routes, unique=lambda p: p):
    """Fill a fresh form from the project, workspace and earlier jobs."""
    form.output_fields, form.particle_fields = [], []
    for f in form.fields:  # File... / Folder... open at the workspace folder
        f.browse_start = project.ws_dir(ws["name"])
    outs = []
    original = ws.get("particles") or ""
    for f in form.fields:
        role, ext = classify(form.cmd, f)
        if role == "particles" or (role is None and job_menus.field_kind(form.cmd, f) == "particles"
                                   and f.positional):
            form.particle_fields.append(f)
            accepted = widgets.exts_from_help(f.a.help)
            pick = (importing.export_particles(routes, original, accepted, particles)
                    if form.cmd in shared_defs.IMPORT_CMDS else particles)
            if pick and (not accepted or pick.lower().endswith(accepted)):
                f.set_auto(pick, True)
            elif accepted:  # e.g. filter_cs takes the .cs, not the downsampled .mrcs
                fit = [path for _, path, _ in routes["particles"]
                       if path.lower().endswith(accepted)]
                if fit:
                    f.set_auto(fit[-1] if original not in fit else original, True)
        elif role == "source" and original.lower().endswith(ext):
            f.set_auto(original, True)
        elif role in ("poses", "ctf") and routes[role][0]:
            f.set_auto(routes[role][0], True)
        elif role == "datadir" and project.datadir:
            f.set_auto((None if form.cmd in shared_defs.IMPORT_CMDS else importing.own_data_folder(routes, particles))
                       or project.datadir,
                       (particles or "").lower().endswith((".star", ".cs", ".txt")))
            form.datadir_field = f
        elif role in ("outdir", "outfile"):
            outs.append((f, role, ext))
    for f in form.fields:
        if (form.cmd, f.a.dest) in DEFAULT_ON:
            f.enabled.set(True)
    # a command that runs outside its job folder would put default-named outputs there
    # (parse_relion: particles_2d.star in the RELION project), so name them all
    elsewhere = form.cmd in shared_defs.RUN_IN_DATADIR | shared_defs.RUN_IN_WORKSPACE | {"parse_warptools"}
    enabled = [f for f, _, _ in outs if f.always_on or elsewhere or tick_optional_output(f.a)]
    base = f"{ws['name']}_{form.cmd}"
    dfield = next((x for x in form.fields if x.a.dest == "D"), None)
    for f, role, ext in outs:
        on = f in enabled
        tmpl = NAME_TEMPLATES.get((form.cmd, f.a.dest))
        if not tmpl and form.cmd in shared_defs.JOB_NAMED_CMDS and role in ("outfile", "outdir"):
            # e.g. W1_J35_filter_cs.cs (its .csg / passthrough file follow this name) or
            # the training folder W1_J35_train_vae
            label = "" if (on and len(enabled) == 1) else "_" + out_label(f.a.dest)
            tmpl = "{ws}_{job}_" + form.cmd + label + (ext if role == "outfile" else "")
        if tmpl and "{job}" in tmpl:
            before, after = tmpl.split("{job}", 1)
            f.job_name = (before.format(ws=ws["name"]), after)
        if tmpl:
            job = os.path.basename(outdir.rstrip(os.sep)).split("_")[0]
            name = tmpl.format(ws=ws["name"], job=job if re.fullmatch(r"J\d+", job) else ws["name"],
                               D=(dfield.value.get().strip() if dfield else "") or "D")
        else:
            label = "" if (on and len(enabled) == 1) else "_" + out_label(f.a.dest)
            name = base + label + (ext if role == "outfile" else "")
        path = unique(os.path.join(outdir, name))
        if tmpl and "{D}" in tmpl and dfield is not None:
            form_links._follow_box_size(f, dfield, tmpl, ws["name"], os.path.basename(path), unique)
        f.set_auto(path, on)
        form.output_fields.append(f)
    if form.cmd in STAR_HAS_POSES_CMDS and form.particle_fields:
        # a .star already holds poses and CTF; write_star refuses --poses/--ctf with one
        extra = [f for f in form.fields if f.a.dest in ("poses", "ctf") and not f.always_on]

        def star_input(*_):
            star = any(f.value.get().strip().lower().endswith(".star")
                       for f in form.particle_fields)
            for f in extra:
                f.enabled.set(not star and bool(f.value.get().strip()))
        for f in form.particle_fields:
            f.value.trace_add("write", star_input)
        star_input()
    for f in form.fields:  # plain values (a camera string, anchor indices...) get no Job…
        if f not in form.output_fields and not job_menus.takes_path(form.cmd, f):
            for b in [b for b in f.buttons if b.cget("text") == "Job…"]:
                b.grid_remove()
                f.buttons.remove(b)
    dd = getattr(form, "datadir_field", None)
    if dd is not None and not dd.always_on and project.datadir and form.particle_fields:
        auto = {project.datadir, dd.value.get()}  # values the GUI filled in itself

        def datadir_follows(*_):  # .star/.cs/.txt name image files relative to the data folder
            raw = [f.value.get().strip() for f in form.particle_fields
                   if f.always_on or f.enabled.get()]
            dd.enabled.set(any(v.lower().endswith((".star", ".cs", ".txt")) for v in raw))
            if dd.value.get() in auto:  # (not one typed in by hand)
                own = next((importing.own_data_folder(routes, v) for v in raw
                            if importing.own_data_folder(routes, v)), None)
                dd.value.set(own or project.datadir)
                auto.add(dd.value.get())
        for f in form.particle_fields:
            f.value.trace_add("write", datadir_follows)
        datadir_follows()  # match what the particle fields hold now
    for f in form.output_fields + [getattr(form, "datadir_field", None)]:
        if f is not None:  # an output (or the data folder) is never another job's result
            for b in [b for b in f.buttons if b.cget("text") == "Job…"]:
                b.grid_remove()
                f.buttons.remove(b)
    if form.cmd == "eval_vol":
        form_links._follow_eval_vol_mode(form)
    if form.cmd == "downsample":
        form_links._follow_batch_size(form, project)
    if form.cmd == "select_clusters":
        form_links._link_parent_ind(form, project)
    form_links._link_analysis(form, project, ws["name"], outdir)


# training runs without a latent space (z), and the commands that need one
HOMO_TRAIN_CMDS = {"train_nn", "abinit_homo_old"}
Z_CMDS = {"analyze", "analyze_landscape", "analyze_landscape_full", "filter", "plot_classes",
          "make_movies", "analyze_convergence", "dashboard"}
# need every epoch of a training run, so never a single-epoch analyze folder
ALL_EPOCH_CMDS = {"analyze_convergence"}
TRAIN_CMDS = ("train_vae", "train_nn", "train_dec", "abinit", "abinit_het_old",
              "abinit_homo_old")
# analysis inputs that, by default, cryoDRGN looks for inside the training folder
ANALYSIS_INPUTS = {"landscape_dir": "analyze_landscape", "analysis_dir": "analyze"}
WORKDIR_DEFAULT = re.compile(r"default:\s*\[(?:workdir|traindir)\]/([^)\s]+)\)")


CSG_CMDS = {"filter_cs", "write_cs"}  # can also write a cryoSPARC .csg for Import Result Group


def csg_paths(out_cs):
    """The .csg (and filtered passthrough .cs) written next to a filtered .cs."""
    stem = out_cs[:-3] if out_cs.endswith(".cs") else out_cs
    return stem + ".csg", stem + "_passthrough.cs"


def _find_csg(in_cs, log):
    """The cryoSPARC .csg that lists `in_cs` (in its folder), parsed, and that folder."""
    import yaml
    name = os.path.basename(in_cs)
    for folder in dict.fromkeys([os.path.dirname(os.path.abspath(in_cs)),
                                 os.path.dirname(os.path.realpath(in_cs))]):
        try:
            cands = sorted(f for f in os.listdir(folder) if f.endswith(".csg"))
        except OSError:
            continue
        for f in cands:
            try:
                with open(os.path.join(folder, f)) as fh:
                    d = yaml.safe_load(fh)
                res = d.get("results") or {}
                if any(str(r.get("metafile", "")).lstrip(">") == name for r in res.values()):
                    log(f"Using {os.path.join(folder, f)} as the template.")
                    return d, folder
            except Exception:
                continue
    return None, None


def make_csg(in_cs, out_cs, log=print):
    """Write <out>.csg for cryoSPARC's Import Result Group, next to the filtered `out_cs`.
    The .csg of the job the input came from is the template: its fields that live in the
    input file now point at `out_cs`; fields kept in other files (the passthrough file of a
    refinement) are filtered to the same particles (by uid) into <out>_passthrough.cs."""
    import numpy as np
    import yaml
    from datetime import timezone
    out = np.load(out_cs, allow_pickle=False)
    uids = out["uid"]
    csg, pt_out = csg_paths(out_cs)
    tmpl, folder = _find_csg(in_cs, log)
    in_name = os.path.basename(in_cs)
    written = {in_name: os.path.basename(out_cs)}
    if tmpl is None:
        log(f"No .csg listing {in_name} was found next to it, so a basic one is written "
            "with every field taken from the filtered file.")
        prefixes = list(dict.fromkeys(n.split("/")[0] for n in out.dtype.names if "/" in n))
        tmpl = {"group": {"description": "Particles selected in cryoDRGN", "name": "particles",
                          "title": "Particles", "type": "particle"},
                "results": {k: {"metafile": ">" + in_name, "type": f"particle.{k}"}
                            for k in prefixes}}
    results = {}
    for key, r in (tmpl.get("results") or {}).items():
        src = str(r.get("metafile", "")).lstrip(">")
        if src not in written:  # e.g. J553_passthrough_particles.cs: filter it by uid
            data = np.load(os.path.join(folder, src), allow_pickle=False)
            row = {u: i for i, u in enumerate(data["uid"].tolist())}
            missing = [u for u in uids.tolist() if u not in row]
            if missing:
                raise SystemExit(f"{len(missing)} of the selected particles are not in {src}; "
                                 f"was {in_name} made from the same job?")
            dst = pt_out if len(written) == 1 else \
                f"{pt_out[:-3]}_{len(written)}.cs"
            with open(dst, "wb") as fh:
                np.save(fh, data[[row[u] for u in uids.tolist()]])
            log(f"Filtered {src} to the same {len(uids)} particles -> {os.path.basename(dst)}")
            written[src] = os.path.basename(dst)
        fname = written[src]
        have = np.load(os.path.join(os.path.dirname(out_cs), fname),
                       allow_pickle=False).dtype.names
        if not any(n.startswith(key + "/") for n in have):
            log(f"Left out {key}: {fname} has no {key}/ fields")
            continue
        results[key] = {"metafile": ">" + fname, "num_items": int(len(uids)),
                        "type": r.get("type", f"particle.{key}")}
    group = dict(tmpl.get("group") or {})
    doc = {"created": datetime.now(timezone.utc), "group": group, "results": results}
    if tmpl.get("version"):
        doc["version"] = tmpl["version"]
    with open(csg, "w") as fh:
        yaml.safe_dump(doc, fh, sort_keys=False, default_flow_style=False)
    log(f"Wrote {csg} ({len(uids)} particles). In cryoSPARC: Import Result Group -> this file.")


def _job_value(j, dest):
    return ((j.get("fields") or {}).get(dest) or {}).get("value", "").strip()


EPOCH_FILE_RE = re.compile(r"(?:^|/)(?:weights|z|pose)\.(\d+)\.pkl$")  # weights.19.pkl
EPOCH_DIR_RE = re.compile(r"/(?:analyze|landscape)\.(\d+)(?:/|$)")      # .../analyze.19/


def job_ind_and_epochs(j):
    """What a job takes from its inputs, for the job table: (its --ind file or None,
    [(path the epoch was read from, epoch)]). The epoch comes from the job's epoch setting
    (analyze, analyze_landscape, dashboard, ...; empty means cryoDRGN's default, the last
    epoch), else from the files it uses (weights.N.pkl, z.N.pkl, analyze.N/...)."""
    theirs = ((j.get("imported") or {}).get("from") or {}).get("argv")
    argv = [t for t in (theirs or j.get("argv", []))[2:] if isinstance(t, str)]
    ind = None
    for k, t in enumerate(argv):
        if t == "--ind" and k + 1 < len(argv):
            ind = argv[k + 1]
        elif t.startswith("--ind="):
            ind = t.split("=", 1)[1]
    epochs = []
    st = j.get("stage") or {}
    field = (j.get("fields") or {}).get("epoch")
    if field is not None or st.get("epoch") not in (None, ""):
        e = str(st.get("epoch") or "").strip()
        if not e and field.get("enabled", True):
            e = str(field.get("value", "")).strip()
        src = _job_value(j, "workdir") or st.get("src") or ""
        epochs.append((src, "last" if e in ("", "-1") else e))
    else:
        for t in argv:
            m = EPOCH_FILE_RE.search(t) or EPOCH_DIR_RE.search(t)
            if m:
                epochs.append((t, m.group(1)))
    return ind, epochs


def job_produces(x, t):
    """Is path `t` one of job x's outputs (or inside its folder)? Both the path as written
    and where it really lives count, so a selection file in a dashboard folder depends on the
    dashboard (where it was picked) and a linked analysis file on the job that made it."""
    cands = {t, os.path.realpath(t)} if isinstance(t, str) and t.startswith(os.sep) else {t}
    for target in [x["jobdir"]] + list(x.get("outputs", {}).values()):
        target = target.rstrip(os.sep)
        for c in cands:
            if c == target or c.startswith(target + os.sep):
                return True
    return False


def stopped_but_usable(d, j):
    """Job d stopped or failed, but what job j needs from it is there and finished: only for
    a training run stopped early (e.g. an analysis of epoch 30 of a run stopped at epoch 40).
    Its epoch files are written whole once per epoch, so they count if they were last
    written well before the run stopped (not one being written as it was stopped). Other
    jobs' outputs can be partly written when they stop (a downsample's .mrcs), so their
    dependents wait for them to run again."""
    if d["status"] not in shared_defs.DEAD or d["cmd"] not in TRAIN_CMDS:
        return False
    needed = [t for t in j["argv"][2:] + ([j["stage"]["src"]] if j.get("stage") else [])
              if job_produces(d, t)]
    try:  # when it stopped (recorded when the GUI saw it end)
        stopped = datetime.fromisoformat(d["ended"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return False
    for t in needed:
        if not os.path.exists(t):
            return False
        if os.path.isfile(t) and os.path.getmtime(t) > stopped - STOPPED_SETTLE_S:
            return False
    return bool(needed)


STOPPED_SETTLE_S = 10  # a file written this close to a training run's stop may be incomplete


def job_tag(j):
    """'J24 train_vae "epoch-50 run"' - the job's number, command and nickname (if any)."""
    nick = (j.get("nickname") or "").strip()
    return f'{j["id"]} {j["cmd"]}' + (f' "{nick}"' if nick else "")


# (used only inside functions: imported last, so that the package loads in order)
from . import job_menus, importing, form_links, widgets  # noqa: E402
