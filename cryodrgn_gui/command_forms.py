"""cryoDRGN command discovery, and the job forms' description (built by a helper process)."""

import argparse
import inspect
import json
import os
import queue
import re
import subprocess
import sys
import threading
from importlib import import_module

import cryodrgn

from . import version, locations


# --------------------------------------------------------------------------- #
# cryoDRGN command discovery
# --------------------------------------------------------------------------- #
def discover_commands():
    """[(program, package, [command, ...]), ...] taken from cryodrgn.command_line."""
    cl = import_module("cryodrgn.command_line")
    found = []
    for prog, func, pkg in (("cryodrgn", "main_commands", "commands"),
                            ("cryodrgn_utils", "util_commands", "commands_utils")):
        cmds = []
        try:
            m = re.search(r"cmds=\[(.*?)\]", inspect.getsource(getattr(cl, func)), re.S)
            cmds = re.findall(r'"(\w+)"', m.group(1)) if m else []
        except Exception:
            pass
        if not cmds:
            d = os.path.join(os.path.dirname(cl.__file__), pkg)
            cmds = sorted(f[:-3] for f in os.listdir(d)
                          if f.endswith(".py") and not f.startswith("_"))
        found.append((prog, pkg, cmds))
    return found


_PARSERS = {}         # (prog, cmd) -> argparse parser, built once and reused
_PARSER_ERRORS = {}   # (prog, cmd) -> error text if a command could not be loaded
_LOAD_QUEUE = queue.PriorityQueue()
_LOAD_SEQ = [0]


# ---- the job forms ---------------------------------------------------------------------- #
# Each form is built from the command's own argparse definitions. Loading cryoDRGN's commands
# to read them loads PyTorch, scipy, pandas, ... (about 1 GB that would stay in this
# window's memory), so a helper process loads them once per cryoDRGN version and writes a
# description of every command's options to your folder (user/forms-<key>.json); the window
# rebuilds the parsers from that. The key covers the cryoDRGN version and its command files,
# so an update is noticed and the description made again. (Loading every command also fills
# the session's numba and matplotlib caches; when the description is already there, a
# lighter helper does just that.) If that fails, the commands are loaded here in the
# background, as before.
FORMS_FORMAT = 1
_FORMS = {"state": "idle", "commands": {}}  # idle / building / ready / failed


def get_parser(prog, pkg, cmd):
    """The command's parser: from the forms description when it is ready, else by loading
    the command here (PyTorch etc.: seconds the first time, instant after that)."""
    key = (prog, cmd)
    if key not in _PARSERS:
        desc = _FORMS["commands"].get(f"{prog} {cmd}") if _FORMS["state"] == "ready" else None
        parser = None
        if desc is not None:
            try:
                parser = parser_from_description(desc)
                gpu_monitor._GPU_CACHE[(pkg, cmd)] = bool(desc.get("gpu"))
            except Exception as e:  # (a description this code can't rebuild: load it instead)
                print(f"form for {prog} {cmd} rebuilt from the command itself: {e}",
                      file=sys.stderr)
        if parser is None:
            parser = build_parser(prog, pkg, cmd)
            gpu_monitor.gpu_capable(pkg, cmd)
        _PARSERS[key] = parser
    return _PARSERS[key]


def parser_ready(prog, pkg, cmd):
    """Can the command's form be shown right away (without loading the command)?"""
    key = (prog, cmd)
    if key in _PARSERS or key in _PARSER_ERRORS:
        return True
    if _FORMS["state"] == "ready" and f"{prog} {cmd}" in _FORMS["commands"]:
        try:
            get_parser(prog, pkg, cmd)
        except Exception as e:
            _PARSER_ERRORS[key] = f"{type(e).__name__}: {e}"
        return True
    return False


def request_load(prog, pkg, cmd, urgent=False):
    """Ask the background loader for a command; urgent ones jump the queue. (Only used when
    the forms description couldn't be made: otherwise forms come from it.)"""
    if _FORMS["state"] != "failed":
        return
    _LOAD_SEQ[0] += 1
    _LOAD_QUEUE.put((0 if urgent else 1, _LOAD_SEQ[0], prog, pkg, cmd))


def _loader():
    # Python runs one thread at a time; by default the window may wait up to 5 ms for its
    # turn on every screen update while this thread imports. Hand over far more often
    # while loading, then go back to normal once everything is loaded.
    normal = sys.getswitchinterval()
    sys.setswitchinterval(0.0002)
    while True:
        if _LOAD_QUEUE.empty():
            sys.setswitchinterval(normal)
        _, _, prog, pkg, cmd = _LOAD_QUEUE.get()
        sys.setswitchinterval(0.0002)
        key = (prog, cmd)
        if key in _PARSERS or key in _PARSER_ERRORS:
            continue
        try:
            get_parser(prog, pkg, cmd)
        except Exception as e:  # shown when the command is opened
            _PARSER_ERRORS[key] = f"{type(e).__name__}: {e}"


def start_loader(catalog, first=("train_vae", "downsample", "parse_pose_star",
                                 "parse_ctf_star", "analyze")):
    """Get the job forms ready in the background: from the forms description (made by a
    helper process if it is missing or out of date), else by loading every command here."""
    threading.Thread(target=_prepare_forms, args=(catalog, first), daemon=True,
                     name="forms").start()


def forms_cache_path(catalog):
    """<your folder>/user/forms-<key>.json; the key changes with the cryoDRGN version, its
    command files, Python, the description's format and this GUI's corrections to the
    commands' options (not with GUI_VERSION: a new GUI version alone needs no rebuild)."""
    import hashlib
    import importlib.util
    h = hashlib.sha1(f"{FORMS_FORMAT}|{sys.version_info[:2]}|"
                     f"{cryodrgn.__version__}|{PARSER_FIXES!r}".encode())
    for prog, pkg, cmds in catalog:
        for c in cmds:
            try:
                st = os.stat(importlib.util.find_spec(f"cryodrgn.{pkg}.{c}").origin)
                h.update(f"{pkg}.{c}:{st.st_size}:{st.st_mtime_ns};".encode())
            except Exception:
                h.update(f"{pkg}.{c}:?;".encode())
    return os.path.join(locations.CONFIG_DIR, f"forms-{h.hexdigest()[:16]}.json")


def _forms_ok(data):
    return isinstance(data, dict) and data.get("format") == FORMS_FORMAT and \
        isinstance(data.get("commands"), dict)


def _prepare_forms(catalog, first):
    try:
        locations.ensure_cache_dir()
        path = forms_cache_path(catalog)
        data = project_files.read_json(path, None)
        if _forms_ok(data):
            threading.Thread(target=_warm_caches_helper, daemon=True, name="warm").start()
        else:
            _FORMS["state"] = "building"
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path[:-len(".json")] + ".log", "w") as log:
                proc = subprocess.Popen([sys.executable, version.PROGRAM,
                                         "--describe-commands", path],
                                        stdin=subprocess.DEVNULL, stdout=log,
                                        stderr=subprocess.STDOUT)
                _FORMS["helper"] = proc
                try:
                    proc.wait(timeout=900)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if _FORMS.get("closing"):
                return  # the GUI is closing: nothing more to do
            data = project_files.read_json(path, None)
        if _forms_ok(data):
            for name, err in (data.get("errors") or {}).items():
                prog, _, cmd = name.partition(" ")
                _PARSER_ERRORS[(prog, cmd)] = err
            _FORMS["commands"] = data["commands"]
            _FORMS["state"] = "ready"
            folder = os.path.dirname(path)
            for n in os.listdir(folder):  # descriptions for earlier cryoDRGN versions
                if n.startswith("forms-") and n.endswith((".json", ".log")) and \
                        not n.startswith(os.path.basename(path)[:-len(".json")]):
                    try:
                        os.remove(os.path.join(folder, n))
                    except OSError:
                        pass
            return
        print("could not describe the cryoDRGN commands (see "
              f"{path[:-len('.json')]}.log); loading them in the window instead",
              file=sys.stderr)
    except Exception as e:
        print(f"could not prepare the job forms ({e}); loading the commands in the window "
              "instead", file=sys.stderr)
    _FORMS["state"] = "failed"
    _start_inprocess_loader(catalog, first)


def _warm_caches_helper():
    """The forms description is already there: fill this session's numba and matplotlib
    caches in a helper process (what making the description does too), so jobs started
    from this GUI don't compile numba's code themselves."""
    try:
        proc = subprocess.Popen([sys.executable, version.PROGRAM, "--warm-caches"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except OSError:
        return
    _FORMS["warm"] = proc
    try:
        proc.wait(timeout=600)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def stop_forms_helper():
    """The GUI is closing: stop its helpers if they are still running (they would only
    write into the session folder that is being removed)."""
    _FORMS["closing"] = True
    for key in ("helper", "warm"):
        proc = _FORMS.get(key)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(5)
            except (OSError, subprocess.SubprocessError):
                pass


def _start_inprocess_loader(catalog, first):
    """Load every command in the background so clicking one in the job window is instant."""
    threading.Thread(target=_loader, daemon=True, name="loader").start()
    order = [(prog, pkg, c) for prog, pkg, cmds in catalog for c in cmds]
    order.sort(key=lambda x: x[2] not in first)
    for prog, pkg, cmd in order:
        request_load(prog, pkg, cmd)


PICK_DELAY_MS = 200  # job window: build a command's form once you stop on it this long
FORMS_KEPT = 6       # job window: forms kept for instant switching (forms you worked in: all)

# Optional settings people often change, shown in a "Common options" section right below
# the required ones (so no scrolling to find them); cryoDRGN's defaults until ticked
FORM_COMMON = {"train_vae": ["num_epochs"], "train_dec": ["num_epochs"],
               "abinit": ["num_epochs"], "train_nn": ["num_epochs"]}

# Corrections to cryoDRGN 4.3.1's own argument definitions, for the GUI's forms
PARSER_FIXES = {
    # both write a .cs file (and refuse anything else), but their help says ".star"
    "write_cs": {"output": {"help": "Output .cs file"},
                 "ind": {"required": True,
                         "help": "Indices of the particles to keep (.pkl), e.g. from "
                                 "cryodrgn filter or select_clusters"}},
    "filter_cs": {"output": {"help": "Output .cs file"}},
    "view_cs_header": {"input": {"help": "Input cryoSPARC particles (.cs)"}},
}
COMMAND_NOTES = {
    "downsample": "From a .star whose particles are spread over its image stacks (common in "
                  "RELION classification output), the job downsamples a copy sorted by "
                  "micrograph (particles_reordered.star in its log folder), which is much "
                  "faster on cluster storage, then puts the images back in the .star's own "
                  "order: poses and CTF parsed from the original .star, filter_star and "
                  "write_star all still match. The original .star is only read.",
    "backproject_voxel": "From a .star whose particles are spread over its image stacks, the "
                         "job backprojects a copy sorted by micrograph, with the poses and CTF "
                         "put in the same order (all kept in its own folder); every particle "
                         "stays in the same half-map. The original files are only read.",
    "filter_mrcs": "filter_mrcs has no --datadir option: for a .star/.cs whose image paths are "
                   "relative to a RELION/cryoSPARC project it can't find the images. Use it on "
                   ".mrcs stacks (e.g. a downsampled stack), or filter_star / filter_cs instead.",
    "clean": "Deletes files from training folders (keeping every n-th epoch and any epoch "
             "that has an analysis). --dry-run is on, so the first run only reports what would "
             "be removed; untick it and tick --force to delete. Runs in the workspace folder.",
    "parse_relion": "Runs in the project's data folder (your RELION project), because "
                    "tomograms.star names the tilt-series .star files relative to it.",
    "make_movies": "Needs ChimeraX installed as `chimerax` on the PATH inside the cryoDRGN "
                   "environment; without it the job ends right away and makes no movies.",
    "analyze_convergence": "cryoDRGN 4.3.1 looks for z.0.pkl ... z.(N-1).pkl, but its training "
                           "writes z.1.pkl ... z.N.pkl, so this command stops with \"Could not "
                           "find training latent embeddings file .../z.0.pkl\" on 4.3.1 runs.",
    "filter": "Opens an interactive plot window on your desktop: lasso the particles you "
              "want, then close the window. The selection is saved as indices.pkl in this "
              "job's folder (--force and --sel-dir are set for that), and it shows up under "
              "this job in later jobs' --ind Job… menu. Jobs that use it wait until you "
              "close the window.",
    "write_cs": "In cryoDRGN 4.3.1 write_cs is deprecated and simply runs filter_cs: it keeps "
                "the particles listed in --ind from a cryoSPARC .cs file and writes a new .cs "
                "file. --datadir, --ctf, --poses and --full-path are accepted but ignored.",
}


def build_parser(prog, pkg, cmd):
    module = import_module(f"cryodrgn.{pkg}.{cmd}")
    doc = (module.__doc__ or "").strip().split("\n")
    parser = argparse.ArgumentParser(prog=f"{prog} {cmd}", description=doc[0] if doc else "",
                                     epilog="\n".join(doc[1:]).strip(),
                                     formatter_class=argparse.RawTextHelpFormatter)
    module.add_args(parser)
    for a in parser._actions:
        for attr, value in PARSER_FIXES.get(cmd, {}).get(a.dest, {}).items():
            setattr(a, attr, value)
    return parser


# how each option is stored in the forms description, and rebuilt
_ACTION_KINDS = ((getattr(argparse, "BooleanOptionalAction", ()), "boolopt"),
                 (argparse._StoreTrueAction, "store_true"),
                 (argparse._StoreFalseAction, "store_false"),
                 (argparse._StoreConstAction, "store_const"),
                 (argparse._AppendConstAction, "append_const"),
                 (argparse._CountAction, "count"),
                 (getattr(argparse, "_ExtendAction", ()), "extend"),
                 (argparse._AppendAction, "append"),
                 (argparse._HelpAction, "help"),
                 (argparse._VersionAction, "version"),
                 (argparse._StoreAction, "store"))


def _nonneg_int(v):
    n = int(v)
    if n < 0:
        raise ValueError(v)
    return n


def _true_false(v):
    if str(v).strip().lower() not in ("true", "false", "1", "0", "yes", "no"):
        raise ValueError(v)
    return str(v).strip().lower() in ("true", "1", "yes")


_nonneg_int.__name__ = "whole number (0 or more)"
_true_false.__name__ = "true / false"
# a few of cryoDRGN's options check their values with functions of their own; each is
# stored as a rule the form can check the same way (the "type" of the description)
TYPE_RULES = {"int": int, "float": float, "str": str, "abspath": os.path.abspath,
              "nonneg_int": _nonneg_int, "bool": _true_false}
TYPE_NOTES = {"bool": " (Note: cryoDRGN reads any text here as true, even \"False\".)",
              "unchecked": " (Checked by cryoDRGN when the job starts.)"}


def _describe_type(t):
    if t is None:
        return None
    for name, f in (("int", int), ("float", float), ("str", str), ("abspath", os.path.abspath),
                    ("bool", bool)):
        if t is f:
            return name
    name = getattr(t, "__name__", "")
    if name == "_non_negative_int":
        return "nonneg_int"
    if name in ("float16", "float32", "float64"):  # numpy number types
        return "float"
    if name in ("int8", "int16", "int32", "int64"):
        return "int"
    return "unchecked"


def _plain(v):
    """A value as JSON can hold it (lists for tuples / ranges, else its text)."""
    if isinstance(v, (tuple, set, frozenset, range)):
        v = list(v)
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        return str(v)


def describe_parser(parser):
    """Everything the job form uses from a command's parser, as plain data."""
    actions = parser._actions
    groups = parser._action_groups
    megs = parser._mutually_exclusive_groups

    def group_of(a):
        return next((i for i, g in enumerate(groups) if a in g._group_actions), 1)

    out = {"prog": parser.prog, "description": parser.description, "epilog": parser.epilog,
           "add_help": parser.add_help,
           "groups": [{"title": g.title, "description": g.description} for g in groups],
           "megs": [{"required": m.required,
                     "container": next((i for i, g in enumerate(groups) if g is m._container),
                                       None)} for m in megs],
           "actions": []}
    for a in actions:
        kind = next((k for cls, k in _ACTION_KINDS if cls and isinstance(a, cls)), "store")
        out["actions"].append({
            "kind": kind, "option_strings": list(a.option_strings), "dest": a.dest,
            "nargs": _plain(a.nargs), "const": _plain(a.const), "default": _plain(a.default),
            "type": _describe_type(a.type), "choices": _plain(a.choices) if a.choices else None,
            "required": a.required, "help": a.help, "metavar": _plain(a.metavar),
            "version": getattr(a, "version", None), "group": group_of(a),
            "meg": next((i for i, m in enumerate(megs) if a in m._group_actions), None)})
    return out


def parser_from_description(desc):
    """An argparse parser rebuilt from describe_parser's data (same options, groups, help,
    defaults, choices and value checks)."""
    parser = argparse.ArgumentParser(prog=desc["prog"], description=desc["description"],
                                     epilog=desc["epilog"], add_help=desc.get("add_help", True),
                                     formatter_class=argparse.RawTextHelpFormatter)
    groups = list(parser._action_groups[:2])  # positionals, options (always the first two)
    for g in desc["groups"][2:]:
        groups.append(parser.add_argument_group(g["title"], g["description"]))
    megs = [(parser if m["container"] is None else groups[m["container"]])
            .add_mutually_exclusive_group(required=m["required"]) for m in desc["megs"]]
    for a in desc["actions"]:
        kind = a["kind"]
        if kind == "help" and desc.get("add_help", True):
            continue  # (made by the parser itself)
        target = megs[a["meg"]] if a["meg"] is not None else groups[a["group"]]
        positional = not a["option_strings"]
        names = [a["dest"]] if positional else a["option_strings"]
        help_text = a["help"]
        if isinstance(help_text, str) and a["type"] in TYPE_NOTES:
            help_text += TYPE_NOTES[a["type"]]
        kw = {"help": help_text, "default": a["default"]}
        if not positional:
            kw.update(dest=a["dest"], required=a["required"])
        metavar = tuple(a["metavar"]) if isinstance(a["metavar"], list) else a["metavar"]
        if kind in ("store", "append", "extend"):
            kw.update(action=kind, type=TYPE_RULES.get(a["type"]), metavar=metavar)
            if a["nargs"] is not None:
                kw["nargs"] = a["nargs"]
            if a["const"] is not None:
                kw["const"] = a["const"]
            if a["choices"] is not None:
                kw["choices"] = a["choices"]
        elif kind in ("store_const", "append_const"):
            kw.update(action=kind, const=a["const"])
        elif kind in ("store_true", "store_false", "count"):
            kw["action"] = kind
        elif kind == "boolopt":
            kw["action"] = argparse.BooleanOptionalAction
            names = [n for n in names if not n.startswith("--no-")]
        elif kind == "version":
            kw = {"action": "version", "version": a["version"], "help": help_text}
        elif kind == "help":
            kw = {"action": "help", "help": help_text}
        target.add_argument(*names, **kw).required = a["required"]
    return parser


def _helper_start():
    """In a helper process the GUI started: lower priority, and end with the GUI, even if
    that is killed (Linux prctl). False if the GUI is already gone."""
    try:
        os.nice(5)
    except OSError:
        pass
    try:
        import ctypes
        import signal
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
        return os.getppid() != 1
    except Exception:
        return True


def warm_caches():
    """--warm-caches: fill this session's numba cache (umap / pynndescent, which every job
    started through the cryodrgn command loads) and matplotlib's font list."""
    if not _helper_start():
        return 1
    try:
        import_module("matplotlib.font_manager")  # builds the font list
        import_module("umap")  # compiles numba's code for umap / pynndescent
    except Exception as e:
        print(f"could not fill the caches: {e}", file=sys.stderr)
        return 1
    return 0


def describe_commands(out):
    """--describe-commands OUT.json: describe every cryoDRGN command's options for the job
    forms (run by the GUI in a separate process, so the window never loads PyTorch)."""
    if not _helper_start():
        return 1
    cmds, errors = {}, {}
    for prog, pkg, names in discover_commands():
        for c in names:
            try:
                d = describe_parser(build_parser(prog, pkg, c))
                again = describe_parser(build_parser(prog, pkg, c))
                for a, b in zip(d["actions"], again["actions"]):
                    if a["default"] != b["default"]:  # e.g. --seed: a new random number each
                        a["default"] = None           # time (cryoDRGN picks one when unset)
                d["gpu"] = gpu_monitor.gpu_capable(pkg, c)
                cmds[f"{prog} {c}"] = d
            except Exception as e:
                errors[f"{prog} {c}"] = f"{type(e).__name__}: {e}"
    project_files.write_json(out, {"format": FORMS_FORMAT, "made": project_files.now(), "cryodrgn": cryodrgn.__version__,
                     "commands": cmds, "errors": errors})
    print(f"described {len(cmds)} commands ({len(errors)} could not be loaded)", flush=True)
    return 0


# (used only inside functions: imported last, so that the package loads in order)
from . import gpu_monitor, project_files  # noqa: E402
