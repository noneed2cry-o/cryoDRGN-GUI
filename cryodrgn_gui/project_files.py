"""Projects: their files, the project list and settings."""

import json
import os
import re
import shutil
import sys
from datetime import datetime

from . import site_config, locations, shared_defs, storage_checks


# --------------------------------------------------------------------------- #
# Storage: each project has its own folder, <parent>/<name>/, holding its workspaces and
# its record <name>_cryodrgn_project.json (older projects: cryodrgn_project.json). Several
# projects can share a parent folder; a project never goes inside another one's folder.
# --------------------------------------------------------------------------- #
def now():
    return datetime.now().isoformat(timespec="seconds")


def read_json(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def read_text(path, default=""):
    try:
        with open(path) as fh:
            return fh.read()
    except OSError:
        return default


def write_json(path, data, mode=None, group=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump(data, fh, indent=2)
    if group is not None:  # (a group id)
        try:
            os.chown(tmp, -1, group)
        except OSError:
            pass
    if mode is not None:
        os.chmod(tmp, mode)
    try:
        os.replace(tmp, path)
    except OSError:  # e.g. someone else's file in a shared folder: leave no copy behind
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def is_project_file(name):
    return name == shared_defs.PROJECT_FILE or name.endswith("_" + shared_defs.PROJECT_FILE)


def project_file_in(folder):
    """The project record in `folder` (None if it isn't a project's folder)."""
    try:
        names = sorted(n for n in os.listdir(folder) if is_project_file(n)
                       and os.path.isfile(os.path.join(folder, n)))
    except OSError:
        return None
    if shared_defs.PROJECT_FILE in names:
        return os.path.join(folder, shared_defs.PROJECT_FILE)
    return os.path.join(folder, names[0]) if names else None


def project_folder_name(name):
    """A project's name as a folder / file name: P2 -> P2, 'my run #3' -> my_run_3."""
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._-]", "_", name.strip())).strip("._") or \
        "project"


def project_conflict(folder, known=()):
    """Why a new project can't go in `folder` (None if it can): a project's folder holds
    only that project, so not inside another project's folder, not around one."""
    folder = os.path.abspath(folder)
    up = folder
    while True:
        found = project_file_in(up)
        if found:
            what = "is already a project's folder" if up == folder else \
                f"is inside the project folder {up}"
            return f"{folder} {what} ({os.path.basename(found)}). Choose another folder."
        parent = os.path.dirname(up)
        if parent == up:
            break
        up = parent
    for path in known:  # projects in the list, wherever they are
        root = os.path.dirname(path) if path.endswith(".json") else path
        if storage_checks._inside(os.path.abspath(root), folder):
            return f"{folder} would contain the project folder {root}. Choose another folder."
    if os.path.isdir(folder):  # an existing folder: no project anywhere below it
        seen = 0
        for top, dirs, files in os.walk(folder):
            if any(is_project_file(n) for n in files):
                return (f"{folder} would contain the project folder {top}. Choose another "
                        "folder.")
            seen += len(dirs) + len(files)
            if top.count(os.sep) - folder.count(os.sep) >= 3 or seen > 20000:
                dirs[:] = []
    return None


class Project:
    def __init__(self, path, data):
        self.path, self.d = path, data

    @classmethod
    def create(cls, name, root, datadir, known=()):
        """A new project in its own folder `root` (see project_conflict), recorded in
        <root>/<name>_cryodrgn_project.json."""
        root = os.path.abspath(os.path.expanduser(root))
        problem = project_conflict(root, known)
        if problem:
            raise ValueError(problem)
        path = os.path.join(root, f"{project_folder_name(name)}_{shared_defs.PROJECT_FILE}")
        os.makedirs(root, exist_ok=True)
        p = cls(path, {"format": 1, "name": name, "datadir": datadir, "next_job": 1,
                       "created": now(), "workspaces": [], "jobs": []})
        p.save()
        return p

    @classmethod
    def load(cls, path):
        if os.path.isdir(path):
            path = project_file_in(path) or os.path.join(path, shared_defs.PROJECT_FILE)
        d = read_json(path, None)
        if not isinstance(d, dict):
            raise ValueError(f"Not a project file: {path}")
        for k, v in (("workspaces", []), ("jobs", []), ("next_job", 1), ("datadir", "")):
            d.setdefault(k, v)
        return cls(os.path.abspath(path), d)

    read_only = False  # someone else's project, only looked at: never written

    def save(self):
        if self.read_only:
            return
        # only the owner can read the job records - and, once the project is shared
        # read-only with a group (Share read-only with group…), that group
        group = self.d.get("shared_group")
        write_json(self.path, self.d, mode=0o640 if group else 0o600,
                   group=project_sharing._gid(group) if group else None)

    @property
    def owner(self):
        try:
            import pwd
            return pwd.getpwuid(os.stat(self.path).st_uid).pw_name
        except (OSError, KeyError, ImportError):
            return None

    name = property(lambda self: self.d["name"])
    root = property(lambda self: os.path.dirname(self.path))
    datadir = property(lambda self: self.d.get("datadir") or "")

    def ws(self, name):
        return next((w for w in self.d["workspaces"] if w["name"] == name), None)

    def ws_dir(self, name):
        return os.path.join(self.root, name)

    def jobs(self, ws=None):
        return [j for j in self.d["jobs"] if ws is None or j["workspace"] == ws]

    def job(self, jid):
        return next((j for j in self.d["jobs"] if j["id"] == jid), None)

    def _number_on_disk(self, n):
        """Is there still a folder from an earlier job J<n> in any workspace (or in the
        data folder's cryoDRGN_import_particles)?"""
        bases = [self.my_import_dir(), self.import_dir()] if self.import_dir() else []
        if self.datadir:
            bases += [os.path.join(self.datadir, n) for n in shared_defs.OLD_IMPORT_DIR_NAMES]
        for w in self.d["workspaces"]:
            bases += [self.ws_dir(w["name"]), os.path.join(self.ws_dir(w["name"]), "job_logs")]
        for base in bases:
            try:
                if any(name.startswith(f"J{n}_") for name in os.listdir(base)):
                    return True
            except OSError:
                pass
        return False

    def peek_id(self):
        """Next job number: one more than the highest job in the list, so deleting the
        newest job (e.g. J19) frees its number for the next job. Numbers in the middle
        are not reused, so jobs stay in the order they were made."""
        nums = [int(j["id"][1:]) for j in self.d["jobs"]]
        n = max(nums) + 1 if nums else 1
        while self._number_on_disk(n):  # never reuse a number whose folder is still there
            n += 1
        return f"J{n}"

    def take_id(self):
        jid = self.peek_id()
        self.d["next_job"] = int(jid[1:]) + 1
        return jid

    def import_dir(self):
        """<datadir>/cryoDRGN_import_particles: files for cryoSPARC / RELION to import must
        be inside their project. Shared by everyone using that data folder."""
        return os.path.join(self.datadir, shared_defs.IMPORT_DIR_NAME) if self.datadir else ""

    def my_import_dir(self):
        """This person's and this project's own folder in it:
        cryoDRGN_import_particles/<username>/<project folder>/ - so people (and one
        person's projects) sharing a cryoSPARC / RELION project never write into the same
        J<n>_<command> folder."""
        return os.path.join(self.import_dir(), locations.USER, os.path.basename(self.root)) \
            if self.datadir else ""

    def job_dir(self, ws, jid, cmd):
        """Where the job runs and keeps job.log / command.sh."""
        if cmd in shared_defs.SHARED_OUTPUT_CMDS:
            return os.path.join(self.ws_dir(ws), "job_logs", f"{jid}_{cmd}")
        return os.path.join(self.ws_dir(ws), f"{jid}_{cmd}")

    def out_dir(self, ws, jid, cmd):
        """Where the job's outputs go."""
        if cmd in shared_defs.IMPORT_CMDS and self.datadir:
            return os.path.join(self.my_import_dir(), f"{jid}_{cmd}")
        return self.ws_dir(ws) if cmd in shared_defs.SHARED_OUTPUT_CMDS else self.job_dir(ws, jid, cmd)


_UNREADABLE = set()  # registered projects that couldn't be read this time (kept in the list)


def load_projects():
    projects, seen = [], set()
    for path in read_json(shared_defs.REGISTRY, []):
        try:
            p = Project.load(path)
        except ValueError:
            if os.path.exists(path if path.endswith(".json") else
                              (project_file_in(path) or os.path.join(path, shared_defs.PROJECT_FILE))):
                _UNREADABLE.add(path)  # there but unreadable now (e.g. a storage hiccup)
            continue
        if p.path not in seen:
            seen.add(p.path)
            projects.append(p)
    return projects


def save_registry(projects):
    paths = [p.path for p in projects]
    write_json(shared_defs.REGISTRY, paths + sorted(_UNREADABLE - set(paths)))


def load_settings():
    """settings.json, with defaults filled in. Keys added by hand (ui_scale, cache_max_mb)
    are kept, so saving the settings never drops them. A file that isn't valid JSON is
    copied to settings.json.broken (once) and reported, then the defaults are used."""
    s = {}
    try:
        with open(locations.SETTINGS) as fh:
            s = json.load(fh)
    except OSError:
        pass
    except ValueError as e:
        broken = locations.SETTINGS + ".broken"
        if not os.path.exists(broken):
            try:
                shutil.copy2(locations.SETTINGS, broken)
            except OSError:
                pass
        print(f"Note: {locations.SETTINGS} is not valid JSON ({e}), so the default settings are "
              f"used and the file will be rewritten; your version is kept in {broken}. "
              'Each entry looks like  "ui_scale": 1  with a comma between entries, all '
              "inside one pair of { }.", file=sys.stderr)
    if not isinstance(s, dict):
        s = {}
    return {**s,
            "paused": bool(s.get("paused", False)),
            "max_parallel": int(s.get("max_parallel", 1)),
            "per_gpu": int(s.get("per_gpu", 1)),
            "respect_external": bool(s.get("respect_external", True)),
            "busy_mib": int(s.get("busy_mib", 1024)),
            "job_nice": bool(s.get("job_nice", True if site_config.SITE_JOB_NICE is None else site_config.SITE_JOB_NICE)),
            "memory_check": bool(s.get("memory_check", True if site_config.SITE_MEMORY_CHECK is None
                                       else site_config.SITE_MEMORY_CHECK)),
            "log_wrap": bool(s.get("log_wrap", True))}


# (used only inside functions: imported last, so that the package loads in order)
from . import project_sharing  # noqa: E402
