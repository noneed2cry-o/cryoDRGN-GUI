"""cryodrgn_gui - a project / workspace / job-queue front end for cryoDRGN (4.3.1).

Organisation
    Project    an output parent folder plus a data folder that fills --datadir
    Workspace  a named sub-folder of the project's output folder, with default
               particles (and optionally poses / CTF) that fill every job's inputs
    Job        one cryoDRGN command, queued in a workspace and run in its own
               <output folder>/<workspace>/J<n>_<command>/ folder, outputs named
               <workspace>_<command>.  filter_cs / write_cs / filter_star / write_star
               outputs are named <workspace>_<job>_<command>.cs / .star (and .csg),
               where <job> is the job's nickname, or its number (J35) without one;
               so are selections (select_clusters, concat_pkls ...), volume tools,
               eval_vol / backproject_voxel, plot_fsc and training output folders.
               parse_pose / parse_ctf / downsample write
               straight into the workspace folder instead:
               <workspace>_pose.pkl, <workspace>_ctf.pkl, <workspace>_particles.<D>.mrcs
               and later jobs in the workspace pick these up automatically
               (choose between downsampled stacks in the job window).
               A name that is already used gets _1, _2, ... appended.

The job forms are built from cryoDRGN's own argparse definitions, so every
`cryodrgn` and `cryodrgn_utils` command and every flag is available.

Jobs run detached from the window: closing the GUI never stops them, and they
are picked up again when it reopens. If jobs are still queued when you close it,
a small background queue runner can keep starting them until you return.

Usage (from the conda env where cryoDRGN is installed):
    python cryodrgn_gui.py               open the GUI
    python cryodrgn_gui.py --run-queue   run queued jobs without a window
    python cryodrgn_gui.py --where       show where settings are stored (and their size)
    python cryodrgn_gui.py --clear-cache delete the library caches (rebuilt when needed)

Where things are kept (the "site setup" block below the imports; None = the default)
    project records  each project's own output folder (never anywhere else)
    your folder      one per person, private: ~/.cryodrgn_gui (SITE_USER_DIR), with
                       user/    the project list, queue / SLURM settings and the job
                                forms' description (a few hundred KB, kept)
                       cache/   library caches (numba / matplotlib / torch kernels) and
                                the dashboard browser profiles
                     Each GUI / queue-runner session gets its own folder in cache/,
                     removed once the session has closed and its jobs have ended
                     (checked every few minutes); each person's caches are kept under
                     a cap.
    shared folder    SITE_SHARED_DIR (default <conda env>/var/cryodrgn_gui): only the GPU
                     queue (<shared>/gpu_claims/), used by everyone together. Made (and
                     made again after a scratch clean-up) as needed. When neither
                     SITE_SHARED_DIR nor the env can be written you are told so.
    GPU queue        reservations that keep people's jobs off each other's GPUs on a
                     machine with its own GPUs (SLURM jobs get theirs from SLURM).
    temporary        only used as a fallback (settings / cache when nothing else can be
                     written) and for sorted .star copies of jobs that run next to their
                     .star. Default: the system's temporary folder (usually /tmp).
    Each can also be set per person with environment variables (they win over the top of
    the file): $CRYODRGN_GUI_HOME (your folder), $CRYODRGN_GUI_USE_ENV,
    $CRYODRGN_GUI_SHARED_DIR, $CRYODRGN_GUI_TMP, $CRYODRGN_GUI_CACHE_MAX_MB,
    $CRYODRGN_GUI_CACHE_SWEEP_MIN, or one location exactly: $CRYODRGN_GUI_CONFIG,
    $CRYODRGN_GUI_CACHE, $CRYODRGN_GUI_GPU_DIR.

Run it with the repository's main.py (see README.md). The modules are loaded here in a fixed
order, so each one finds what it uses from the others.
"""
from . import (  # noqa: F401  (loaded in this order)
    site_config,
    version,
    locations,
    shared_defs,
    command_forms,
    gpu_monitor,
    slurm_jobs,
    storage_checks,
    project_files,
    project_locks,
    project_sharing,
    gpu_board,
    job_staging,
    dashboards,
    scheduler,
    form_autofill,
    job_menus,
    importing,
    disk_order,
    memory,
    form_links,
    widgets,
    command_form,
    ui_helpers,
    dialogs,
    import_dialogs,
    job_dialog,
    app_window,
    cli,
)

__version__ = version.GUI_VERSION
