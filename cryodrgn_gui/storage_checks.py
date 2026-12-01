"""Storage checks: node-local disks, scratch purges, data folders."""

import os
import re
import stat

from tkinter import messagebox

from . import locations, shared_defs, slurm_jobs


# --------------------------------------------------------------------------- #
# Storage checks: SLURM jobs run on other nodes, so what they read and write has to be on
# storage every node sees; and a project shouldn't live on scratch that gets purged
# --------------------------------------------------------------------------- #
NODE_LOCAL_DIRS = ("/tmp", "/var/tmp", "/dev/shm", "/run")
NODE_LOCAL_FS = {"tmpfs", "ramfs", "devtmpfs", "overlay", "squashfs"}
DISK_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "jfs", "reiserfs"}


def _existing_real(path):
    """realpath of `path`, or of the nearest folder above it that exists."""
    path = os.path.abspath(os.path.expanduser(path))
    while not os.path.exists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    return os.path.realpath(path)


def _inside(path, folder):
    folder = folder.rstrip(os.sep)
    return path == (folder or os.sep) or path.startswith(folder + os.sep)


def mount_of(path):
    """(mount point, filesystem type) that `path` is on, from /proc/mounts."""
    real, best = _existing_real(path), (os.sep, "?")
    try:
        with open("/proc/mounts") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3:
                    mnt = parts[1].replace("\\040", " ")
                    if _inside(real, mnt) and len(mnt) >= len(best[0]):
                        best = (mnt, parts[2])
    except OSError:
        pass
    return best


def node_local(path):
    """(mount point, why) if other nodes probably can't see `path`, else None (also when
    it can't be told, e.g. a network filesystem)."""
    real = _existing_real(path)
    tmp = os.environ.get("TMPDIR")
    for d in NODE_LOCAL_DIRS + ((tmp,) if tmp else ()):
        if _inside(real, os.path.realpath(d)):
            return d, f"it is in {d}, and every node has its own {d}"
    mnt, fs = mount_of(real)
    if fs in NODE_LOCAL_FS:
        return mnt, f"it is on a {fs} filesystem ({mnt}) that only this node has"
    if fs in DISK_FS:
        return mnt, (f"it is on this machine's own disk ({fs} at {mnt}): fine if SLURM runs "
                     "jobs on this same machine, but other nodes can't see it")
    return None


def purge_risk(path):
    """Why `path` may be on storage the cluster clears now and then (scratch), or None."""
    real = _existing_real(path)
    for v in locations.SCRATCH_VARS:
        if os.environ.get(v) and _inside(real, os.path.realpath(os.environ[v])):
            return f"it is in your scratch space (${v})"
    for p in (real, os.path.abspath(os.path.expanduser(path))):  # also before it exists
        m = re.search(r"(?:^|/)([^/]*scratch[^/]*)(?:/|$)", p, re.I)
        if m:
            return f"its path goes through '{m.group(1)}'"
    return None


def storage_warnings(root, datadir=""):
    """[(key, text)] of problems with where a project keeps its work, for a person to
    confirm once (the keys are remembered in the project, see acknowledge)."""
    out = []
    why = purge_risk(root)
    if why:
        out.append((f"purge:{root}",
                    f"The output folder {root} may be cleared by the cluster: {why}. Scratch "
                    "is usually purged after some days or weeks, and this folder holds the "
                    "project's results and job records. Keep projects on storage that isn't "
                    "purged (project / group / work storage)."))
    if slurm_jobs.slurm_available():
        for label, path in (("output folder", root), ("data folder", datadir)):
            got = node_local(path) if path else None
            if got:
                out.append((f"local:{got[0]}",
                            f"Jobs submitted to SLURM may not see the {label} {path}: "
                            f"{got[1]}. Those jobs run on other nodes and would fail; use "
                            "storage that every node sees."))
    if datadir and not os.path.isdir(datadir):
        out.append((f"datadir:{datadir}", f"The data folder {datadir} doesn't exist (or you "
                                          "can't open it)."))
    elif datadir and import_dir_problem(datadir):
        out.append((f"importdir:{datadir}",
                    import_dir_problem(datadir) + "\nOther commands only read the data "
                    "folder and work as usual."))
    return out


def make_import_dir(base):
    """Create cryoDRGN_import_particles (base) so that everyone using the data folder can
    add their own sub-folder: group-writable and keeping the group (setgid) when the data
    folder is shared through a group, else open to all; with the sticky bit, so no one can
    remove or rename another person's folders. An existing folder is left as it is."""
    if os.path.isdir(base):
        return
    os.makedirs(base, exist_ok=True)
    try:
        parent = os.stat(os.path.dirname(base))
        group_shared = bool(parent.st_mode & stat.S_IWGRP)
        os.chmod(base, 0o3775 if group_shared else 0o1777)
    except OSError:
        pass


def import_dir_problem(datadir):
    """Why this person can't write filter_cs / write_cs / filter_star / write_star results
    into <datadir>/cryoDRGN_import_particles (None if they can), with the fix."""
    base = os.path.join(datadir, shared_defs.IMPORT_DIR_NAME)
    mine = os.path.join(base, locations.USER)
    if os.path.isdir(mine):
        if os.access(mine, os.W_OK | os.X_OK):
            return None
        return f"You can't write to your folder {mine}."
    if os.path.isdir(base):
        if os.access(base, os.W_OK | os.X_OK):
            return None
        try:
            import pwd
            owner = pwd.getpwuid(os.stat(base).st_uid).pw_name
        except (OSError, KeyError, ImportError):
            owner = "its owner"
        return (f"{base} was made by {owner} without write access for others, so your "
                f"filter_cs / write_cs / filter_star / write_star results can't go in it. "
                f"{owner} (or an admin) can open it to everyone with:\n"
                f"    chmod 1777 {base}\n"
                f"or to a group with:  chgrp <group> {base} && chmod 3775 {base}")
    if os.access(datadir, os.W_OK | os.X_OK):
        return None
    return (f"You can't create {shared_defs.IMPORT_DIR_NAME} in the data folder {datadir}, so filter_cs, "
            f"write_cs, filter_star and write_star results can't go there. Someone who can "
            f"write to it can create it once for everyone:\n"
            f"    mkdir {base} && chmod 1777 {base}\n"
            f"(or for a group: mkdir {base} && chgrp <group> {base} && chmod 3775 {base})")


# RELION / cryoSPARC project folders, and the job folders inside them
def data_project_root(path):
    """(project folder, "RELION" / "cryoSPARC") if `path` is inside (not at) a RELION or
    cryoSPARC project - e.g. a job folder like Class3D/job020 or J12 - else None.
    RELION projects hold default_pipeline.star; cryoSPARC projects hold project.json
    (their job folders hold job.json)."""
    here = os.path.abspath(os.path.expanduser(path)).rstrip(os.sep)
    if not here or not os.path.isdir(here):
        return None
    up = here
    for _ in range(6):
        parent = os.path.dirname(up)
        if parent == up:
            break
        up = parent
        if os.path.isfile(os.path.join(up, "default_pipeline.star")):
            return up, "RELION"
        if os.path.isfile(os.path.join(up, "project.json")) and not \
                os.path.isfile(os.path.join(up, "job.json")):
            return up, "cryoSPARC"
    return None


def check_datadir(parent_win, datadir):
    """The data folder to use: if the one given is a job folder (or deeper) inside a RELION
    / cryoSPARC project, offer its project folder instead. Returns the folder to use, or
    None to go back and change it."""
    found = data_project_root(datadir) if datadir else None
    if not found:
        return datadir
    root, kind = found
    ans = messagebox.askyesno(
        "Data folder is inside a project", f"{datadir}\nis inside the {kind} project\n"
        f"{root}\n(a job folder, or a folder in one).\n\nThe data folder has to be the {kind} "
        f"project folder itself: the image paths in .star / .cs files are relative to it, "
        f"and filter_cs / filter_star results go in its {shared_defs.IMPORT_DIR_NAME} folder, where "
        f"{kind} can import them.\n\nUse {root} as the data folder?\n(No: go back and "
        "change it.)", icon="warning", parent=parent_win)
    return root if ans else None


def slurm_path_warnings(paths):
    """[(key, text)] for the paths a SLURM job uses that other nodes probably can't see
    (one per mount point)."""
    out, seen = [], set()
    for path in paths:
        got = node_local(path)
        if got and got[0] not in seen:
            seen.add(got[0])
            out.append((f"local:{got[0]}", f"{path}\n    {got[1]}"))
    return out


def unacknowledged(p, warnings):
    keys = p.d.get("acked_warnings", []) if p is not None else []
    return [w for w in warnings if w[0] not in keys]


def acknowledge(p, warnings):
    """Remember in the project that these warnings were seen, so they aren't shown again."""
    keys = p.d.setdefault("acked_warnings", [])
    keys += [k for k, _ in warnings if k not in keys]
    p.save()
