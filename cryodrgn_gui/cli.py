"""Command-line entry point: the GUI, the queue runner and the helper jobs."""

import argparse
import os
import shutil
import sys

import tkinter as tk

from . import site_config, version, locations, command_forms, gpu_monitor, slurm_jobs, project_locks, gpu_board, dashboards, scheduler, form_autofill, importing, disk_order, memory, widgets, app_window


def main():
    if sys.argv[1:2] == ["--disk-order"]:  # run by downsample / backproject_voxel jobs
        sys.exit(disk_order.disk_order_run(sys.argv[3:] if sys.argv[2:3] == ["--"] else sys.argv[2:]))
    if sys.argv[1:2] == ["--dashboard"]:  # run by dashboard jobs
        sys.exit(dashboards.dashboard_run(sys.argv[3:] if sys.argv[2:3] == ["--"] else sys.argv[2:]))
    if sys.argv[1:2] == ["--describe-commands"] and len(sys.argv) == 3:  # run by the GUI
        sys.exit(command_forms.describe_commands(sys.argv[2]))
    if sys.argv[1:] == ["--warm-caches"]:  # run by the GUI
        sys.exit(command_forms.warm_caches())
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--run-queue", action="store_true",
                    help="start queued jobs without a window, until the queue is empty")
    ap.add_argument("--display", metavar=":N",
                    help="X display to open the window on (default: $DISPLAY)")
    ap.add_argument("--where", action="store_true",
                    help="print where settings and the project list are stored")
    ap.add_argument("--make-csg", nargs=2, metavar=("INPUT.cs", "FILTERED.cs"),
                    help="write a cryoSPARC .csg next to FILTERED.cs (run by filter_cs jobs)")
    ap.add_argument("--import-run", metavar="SPEC.json",
                    help="copy command-line results into a workspace (run by import jobs)")
    ap.add_argument("--clear-cache", action="store_true",
                    help="delete the library caches no open GUI or running job uses, and "
                         "unused dashboard browser profiles (all rebuilt when needed; "
                         "projects and settings are kept)")
    ap.add_argument("--scale", type=float, metavar="FACTOR",
                    help="size of text and windows, e.g. 1.5 or 2 on a high-resolution "
                         "screen (default: what the screen reports; also $CRYODRGN_GUI_SCALE)")
    args = ap.parse_args()
    if args.scale:
        os.environ["CRYODRGN_GUI_SCALE"] = str(args.scale)
    if not (args.import_run or args.make_csg):
        for w in locations.SETUP_WARNINGS:
            print(f"Note: {w}", file=sys.stderr)
    if args.clear_cache:
        freed = locations.sweep_cache() + dashboards.sweep_browser_profiles(days=0)
        print(f"freed {widgets._fmt_size(freed)}; caches still in use (open GUIs, running jobs): "
              f"{widgets._fmt_size(locations.dir_size(locations.CACHE_DIR))} in {locations.CACHE_DIR}")
        return
    if args.import_run:
        importing.import_run(args.import_run)
        return
    if args.make_csg:
        print("\n--- writing the cryoSPARC .csg ---", flush=True)
        form_autofill.make_csg(*args.make_csg, log=lambda m: print(m, flush=True))
        return
    if args.where:
        sc = slurm_jobs.load_slurm()
        print(f"SLURM: {'ticked by default' if sc['default_on'] else 'off by default'}"
              f"  partition={sc['partition'] or '-'}"
              f"  account={sc['account'] or '-'}  gpus={sc['gpu_request']}  time={sc['time']}"
              f"  | sbatch: {slurm_jobs.slurm_tool('sbatch') or 'not found'}")
        print(f"SLURM settings: {slurm_jobs.SLURM_USER_FILE}")
        print(f"GUI version:             {version.GUI_VERSION}  ({version.PROGRAM})\n"
              f"your folder:             {locations.USER_DIR}  (private to you)\n"
              f"settings / project list: {locations.CONFIG_DIR}\n"
              f"python / cryoDRGN env:   {sys.prefix}\n"
              f"cryodrgn command:        {' '.join(gpu_monitor.resolve_exec('cryodrgn'))}\n"
              f"settings size:           "
              f"{widgets._fmt_size(locations.dir_size(locations.CONFIG_DIR))}\n"
              f"library caches:          {locations.CACHE_DIR}"
              f"{'  (this node only)' if locations.CACHE_NODE_LOCAL else ''}\n"
              f"                         {widgets._fmt_size(locations.dir_size(locations.CACHE_DIR))} in total; "
              f"{sum(bool(locations.SESSION_RE.match(n)) for n in os.listdir(locations.CACHE_DIR))} session "
              f"folder(s), cap {locations.cache_cap_mb()} MB; a session's folder goes once it has "
              "ended and its jobs are done (or now: --clear-cache)\n"
              + f"job forms' description:  {command_forms.forms_cache_path(command_forms.discover_commands())}  (made "
              "again after a cryoDRGN update)\n"
              "kept caches:             none: each GUI fills its own session folder "
              "(numba, matplotlib) when it starts, removed when it closes\n"
              f"dashboard browser:       {dashboards.find_browser()[0] or 'none found on PATH'}; "
              f"profiles in {os.path.join(locations.CACHE_DIR, 'browser')}  "
              f"{widgets._fmt_size(locations.dir_size(os.path.join(locations.CACHE_DIR, 'browser')))}\n"
              f"                         this session's: {dashboards.browser_profile_dir()} (removed "
              f"after {dashboards.BROWSER_PROFILE_DAYS} days unused)\n"
              + f"site setup (site_config.py): your folder {site_config.SITE_USER_DIR or '-'}, use env {locations.USE_ENV}, shared folder {site_config.SITE_SHARED_DIR or '-'}, cap "
              f"{site_config.SITE_CACHE_MAX_MB or '-'} MB, clean-up every {site_config.SITE_CACHE_SWEEP_MIN or '-'} min, "
              f"temporary {site_config.SITE_TMP_DIR or '-'}\n"
              f"shared folder (GPU queue): {locations.SHARED_ROOT or (locations.ENV_BASE + ' (default)' if locations.USE_ENV else '(none: SITE_USE_ENV is off)')}\n"
              f"temporary folders:       {locations.TMP_ROOT}\n"
              f"cache clean-up:          every {locations.cache_sweep_minutes()} min; cap "
              f"{locations.cache_cap_mb()} MB per person\n"
              + "".join(f"note:                    {w}\n" for w in locations.SETUP_WARNINGS) +
              f"$DISPLAY in this shell:  {os.environ.get('DISPLAY') or '(not set)'}\n"
              + f"nvidia-smi:              {shutil.which('nvidia-smi') or 'not found: no GPUs are listed'}\n"
              + f"GPU reservation board:   {gpu_board.GPU_CLAIMS or 'NOT AVAILABLE (no shared folder): GPUs are only coordinated via nvidia-smi'}\n"
              + "GPUs reserved right now: " + (", ".join(
                  f"GPU {g}: {', '.join(gpu_board.gpu_holders(g))}" for g in sorted(
                      {os.path.basename(f)[len(project_locks.HOST) + 4:].split('.')[0] for f in gpu_board._claim_paths()})
                  if gpu_board.gpu_holders(g)) or "none"))
        return
    if args.run_queue:
        scheduler.run_queue_headless()
        return
    locations.start_cache_session()  # the window's own caches (removed after it closes)
    memory.limit_memory_pools()
    if args.display:
        os.environ["DISPLAY"] = args.display
    try:
        app = app_window.App()
    except tk.TclError as e:
        if "display" not in str(e).lower():
            raise
        if os.environ.get("DISPLAY"):
            sys.exit(
                f"Could not connect to the display {os.environ['DISPLAY']} ({e}).\n\n"
                "Check that a plain X program works in this same terminal (e.g. xclock or "
                "xeyes). If it does but the GUI doesn't, the cryoDRGN env may be changing "
                "$DISPLAY or $XAUTHORITY: compare  echo $DISPLAY $XAUTHORITY  before and after "
                "conda activate / module load. Over SSH, reconnect with  ssh -X  (or -Y).")
        sys.exit(
            "Can't open a window: this terminal has no graphical display ($DISPLAY is "
            f"{os.environ.get('DISPLAY') or 'not set'}).\n\n"
            "If you are connected over SSH, reconnect with X forwarding:\n"
            "    ssh -X user@machine      (or ssh -Y if -X gives errors)\n"
            "  macOS needs XQuartz installed and running; Windows needs MobaXterm or "
            "another X server.\n"
            "  Check it works with:  echo $DISPLAY   (should print something like "
            "localhost:10.0)\n\n"
            "Alternatively run it from the machine's own desktop, or a remote desktop / "
            "VNC session.")
    app.mainloop()
