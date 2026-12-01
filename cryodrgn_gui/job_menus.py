"""What each input takes, so its Job… menu lists only fitting files."""

import os
import re

from . import shared_defs, job_staging, form_autofill


# ---- what each input takes, so its Job… menu lists only fitting files -------------- #
FIELD_KINDS = {"poses": "pose", "load_poses": "pose", "trans": "pose",
               "ctf": "ctf", "ctf_params": "ctf",
               "weights": "weights", "load": "weights", "config": "config",
               "zfile": "z", "load_z": "z", "labels": "labels",
               "volumes": "volume", "ref_volume": "volume", "mask": "volume"}
CMD_FIELD_KINDS = {("gen_mask", "input"): "volume", ("flip_hand", "input"): "volume",
                   ("invert_contrast", "input"): "volume", ("add_psize", "input"): "volume",
                   ("view_header", "input"): "volume+particles",
                   ("view_mrcs", "mrcs"): "particles+volume",
                   ("plot_fsc", "input"): "fsc", ("filter_pkl", "input"): "per-particle",
                   ("eval_vol", "zfile"): "ztxt",  # np.loadtxt: text z values only
                   # initial conformations: z values (.pkl) of a training run
                   ("abinit", "initial_conf"): "z",
                   ("abinit_het_old", "tilt"): "particles",
                   ("abinit_homo_old", "tilt"): "particles",
                   # anchor indices, or .txt files of them (e.g. kmeans20/centers_ind.txt)
                   ("graph_traversal", "anchors"): "anchors",
                   ("direct_traversal", "anchors"): "anchors"}
POSE_OUT_KEYS = {"--poses"}   # parse_star's outputs
CTF_OUT_KEYS = {"--ctf"}
MAX_FILES_PER_JOB = 120


def field_kind(cmd, f):
    """'pose', 'ctf', 'weights', 'config', 'z', 'labels', 'volume', 'fsc', 'particles', ...
    or None (then the menu lists every fitting output)."""
    a = f.a
    kind = CMD_FIELD_KINDS.get((cmd, a.dest)) or FIELD_KINDS.get(a.dest)
    if kind:
        return kind
    if a.dest in ("particles", "mrcs") or (a.dest == "input" and "particle" in
                                            (a.help or "").lower()):
        return "particles"
    if cmd in form_autofill.PARSE_SOURCE and f.positional:
        return "particles"
    if (cmd == "view_cs_header" and a.dest == "input") or \
            (a.dest == "input" and ".star" in (a.help or "") and cmd != "plot_fsc"):
        return "particles"
    return None


PATH_DESTS = {"workdir", "traindir", "outdir", "outglobs", "landscape_dir", "analysis_dir",
              "load", "config", "zfile", "labels", "datadir", "tomograms", "input", "particles",
              "mrcs", "weights", "volumes", "trans", "ctf_params"}
PATH_WORDS = re.compile(r"\b(file|files|folder|director|path to|pkl|mrc|mrcs|star|yaml|"
                        r"weights|checkpoint|pickle)\b", re.I)


NOT_PATHS = {"prefix", "kmeans"}  # names (eval_vol --prefix, dashboard --kmeans kmeans20)


def takes_path(cmd, f):
    """Does this option take a file or folder (so a Job… menu makes sense)?"""
    a = f.a
    if a.dest in NOT_PATHS:
        return False
    if field_kind(cmd, f) or a.dest in PATH_DESTS or a.dest in job_staging.INDEX_FIELDS:
        return True
    return bool(widgets.exts_from_help(a.help) or PATH_WORDS.search(a.help or "")
                or f.is_dir_field())


def _walk_files(top, keep, limit=MAX_FILES_PER_JOB):
    """Files under `top` (not following links) for which keep(relpath) is true."""
    found = []
    if not top or not os.path.isdir(top):
        return found
    for root, dirs, files in os.walk(top):
        dirs.sort()
        for n in sorted(files):
            rel = os.path.relpath(os.path.join(root, n), top)
            if keep(rel):
                found.append(os.path.join(root, n))
                if len(found) >= limit:
                    return found
    return found


def find_named(top, names, latent=False):
    """Files called `names` (exact names) in `top`, one folder below it, or in
    analyze.N/<folder>/ - where cryoDRGN writes pcK/z_values.txt, kmeansK/centers.txt,
    centers_ind.txt... Checked by name, so big folders (e.g. kmeans1000's volumes) are
    never listed. latent: also analyze_convergence's repr_particles/
    latent_representative.N.txt."""
    import glob
    t = glob.escape(top)
    found = []
    for n in names:
        for pattern in (n, f"*/{n}", f"analyze.*/*/{n}"):
            found += glob.glob(os.path.join(t, pattern))
    if latent:
        for pattern in ("repr_particles/latent_representative.*.txt",
                        "*/repr_particles/latent_representative.*.txt"):
            found += glob.glob(os.path.join(t, pattern))
    return sorted(set(f for f in found if os.path.isfile(f)))


VOLUME_BLOCK = 200  # a folder with more volumes than this shows them in blocks
# commands that never write volumes (left out of volume menus)
NO_VOLUME_CMDS = {"filter", "select_clusters", "select_random", "concat_pkls", "filter_pkl",
                  "filter_cs", "write_cs", "filter_star", "write_star", "parse_star",
                  "parse_pose_star", "parse_ctf_star", "parse_pose_csparc", "parse_ctf_csparc",
                  "pc_traversal", "graph_traversal", "direct_traversal", "eval_images",
                  "fsc", "plot_fsc", "plot_classes", "clean", "view_header",
                  "view_cs_header", "dashboard"}


def menu_skips(folder, name):
    """Folders left out of volume menus: analyze_landscape's kmeans folders of hundreds of
    maps (kmeans1000; its states' mean maps are what gets used) and the state_N/ folders
    of its sketch_clustering_*, which only link to those maps. (File... still reaches them.)"""
    m = re.fullmatch(r"kmeans(\d+)", name)
    if m and int(m.group(1)) > 100:
        return True
    return bool(re.fullmatch(r"state_\d+", name)) and \
        "clustering" in os.path.basename(folder.rstrip(os.sep))


def folder_menu(folder, keep):
    """Menu items for one folder: its files for which keep(name) is true, and its
    sub-folders as sub-menus listed only when opened (nothing is read up front)."""
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        return []
    dirs, files = [], []
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False):
                if not menu_skips(folder, e.name):
                    dirs.append((e.name + os.sep, lambda d=e.path: folder_menu(d, keep)))
            elif keep(e.name):
                files.append((e.name, e.path))
        except OSError:
            continue
    if len(files) > VOLUME_BLOCK:  # e.g. kmeans1000: vol_000 ... vol_199, ...
        files = [(f"{block[0][0]} ... {block[-1][0]}", block)
                 for block in (files[k:k + VOLUME_BLOCK]
                               for k in range(0, len(files), VOLUME_BLOCK))]
    return dirs + files


# where cryoDRGN writes per-particle cluster labels, relative to a job's result folder
LABELS_PLACES = ("analyze.*/kmeans*/labels.pkl",  # training runs and analyze jobs
                 "kmeans*/labels.pkl",            # analyze_landscape
                 "clustering*/*_labels.pkl")      # analyze_landscape_full


def job_result_dirs(j):
    """Folders holding a job's results (its output folders, or its job folder)."""
    if j["cmd"] in job_staging.DASHBOARD_CMDS:
        return []
    st = job_staging.analysis_stage(j)
    dirs = [st["dst"]] if st else []
    for v in (j.get("outputs") or {}).values():
        if os.path.isdir(v):
            dirs.append(v)
    if not dirs and j["cmd"] not in shared_defs.SHARED_OUTPUT_CMDS:  # those write into the workspace
        dirs.append(j.get("outdir") or j["jobdir"])
    out = []
    for d in dirs:  # drop folders inside another one in the list
        d = d.rstrip(os.sep)
        if not any(d != o and d.startswith(o + os.sep) for o in dirs):
            out.append(d)
    return list(dict.fromkeys(out))


def _keep_exts(items, accepted):
    """Menu items (and sub-menus) whose files end with one of `accepted`."""
    out = []
    for it in items:
        if callable(it[1]):  # filled when opened: filter then
            out.append((it[0], lambda f=it[1]: _keep_exts(f(), accepted)))
        elif isinstance(it[1], list):
            sub = _keep_exts(it[1], accepted)
            if sub:
                out.append((it[0], sub))
        elif it[1].lower().endswith(tuple(accepted)):
            out.append(it)
    return out


def _epoch_sort(path):
    m = re.search(r"\.(\d+)\.(pkl|mrc)$", path)
    return -(int(m.group(1)) if m else 10 ** 9)


# (used only inside functions: imported last, so that the package loads in order)
from . import widgets  # noqa: E402
