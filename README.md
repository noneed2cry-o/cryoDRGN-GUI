# cryoDRGN GUI

A desktop front end for [cryoDRGN](https://github.com/ml-struct-bio/cryodrgn) 4.3.1: projects, workspaces and a job queue, with SLURM submission, a shared GPU reservation board for nodes several people use, and cryoDRGN's dashboards in a browser of their own.

- **Projects and workspaces.** A project holds a data folder and an output folder. A workspace has default particles, poses and CTF that fill every job's inputs.
- **Every cryoDRGN command.** The job forms are built from cryoDRGN's own options, so every `cryodrgn` and `cryodrgn_utils` command and flag is available, with inputs filled in from earlier jobs.
- **A job queue.** Jobs wait for the jobs they take inputs from, run detached from the window (closing the GUI never stops them) and can go to SLURM instead of the local GPUs.
- **Busy shared nodes.** GPUs are shared fairly through a reservation board, `nvidia-smi` and SLURM queries run in the background so the window never freezes, and the GUI itself uses about 40–60 MB.

## Quick start

From a terminal where cryoDRGN is already active:

```bash
module load cryodrgn            # or: conda activate cryodrgn
python main.py
```

Or install first. `install.sh` either creates a new Python environment, or copies these files into a directory you name:

```bash
bash install.sh
```

New to the GUI? The **[user guide](docs/manual/manual.pdf)** tours the window, then walks through a first project, dashboards, importing results and working with other people's projects.

Before others use it, set the site options in [`cryodrgn_gui/site_config.py`](cryodrgn_gui/site_config.py). See [docs/setup.md](docs/setup.md) for what each option does, recommended settings for 8 common setups (own env or module, GPU node or SLURM, one user or many), and how storage, caches and permissions work.

```bash
python main.py               # open the GUI
python main.py --run-queue   # run queued jobs without a window
python main.py --where       # where settings, caches and the GPU queue are kept
python main.py --clear-cache # delete library caches no open GUI or running job uses
python main.py --help        # all options
```

**Requirements:** Linux, cryoDRGN 4.3.1 in a conda env or module (the GUI uses that env's Python, 3.10 or later), Tk (part of the cryoDRGN env), and NVIDIA GPUs with `nvidia-smi` for GPU jobs run directly on a node.

## Repository layout

```
main.py                  the program: python main.py
cryodrgn_gui/            the GUI, one module per part
install.sh               new Python environment, or a copy of these files
pyproject.toml           pip install -e .  (used by the environment install)
LICENSE                  GNU GPL v3 or later
docs/manual/manual.pdf   the user guide
docs/setup.md            installation, site settings, storage and permissions
CHANGELOG.md             what changed in each version
```

| Module | What it does |
|---|---|
| `site_config.py` | **Site setup: edit once when installing.** |
| `version.py` | The version, and the program the GUI runs for its helper jobs (`main.py`). |
| `locations.py` | Where each person's settings and caches live; the per-session library caches. |
| `shared_defs.py` | Settings files, job-type lists and job states used everywhere. |
| `command_forms.py` | Finding cryoDRGN's commands; the job forms' description, made by a helper process. |
| `gpu_monitor.py` | `nvidia-smi` in the background; which GPUs are free. |
| `slurm_jobs.py` | SLURM: sbatch scripts, submission, `squeue` / `sacct` in the background. |
| `storage_checks.py` | Checks for node-local disks, scratch purges and data folders. |
| `project_files.py` | Projects: their files, the project list and settings. |
| `project_locks.py` | One GUI or queue runner drives a project's queue at a time. |
| `project_sharing.py` | Sharing a project read-only with a group. |
| `gpu_board.py` | The shared GPU reservation board. |
| `job_staging.py` | Staged analysis folders and dashboard view folders. |
| `dashboards.py` | Starting dashboards, stopping unused ones, and their browser. |
| `scheduler.py` | The job queue: starting, watching and finishing jobs; the background queue runner. |
| `form_autofill.py` | Filling in job forms: output names, inputs, epochs, `.csg` files. |
| `job_menus.py` | What each input takes, so its Job… menu lists only fitting files. |
| `importing.py` | Importing command-line results, and jobs from other projects. |
| `disk_order.py` | downsample / backproject_voxel: reading a `.star`'s images in the order they lie on disk. |
| `memory.py` | Job memory estimates, CPU priority, handing memory back to the system. |
| `form_links.py` | Links between a form's fields: analysis folders, epochs, index files, batch size. |
| `widgets.py` | GUI building blocks: file browser, scrolling and wrapping frames. |
| `command_form.py` | A job's form: one row per cryoDRGN option. |
| `ui_helpers.py` | Clipboard, text size and styles. |
| `dialogs.py` | Small dialogs: forms and SLURM settings. |
| `import_dialogs.py` | The Import… and Share dialogs. |
| `job_dialog.py` | The job window. |
| `app_window.py` | The main window. |
| `cli.py` | Command-line entry point: the GUI, the queue runner and the helper jobs. |

### For developers

- **How modules refer to each other:** as `module.name` (e.g. `gpu_monitor.smi_snapshot()`), never `from module import name`. A few values are set while the GUI runs (e.g. `locations.SESSION_CACHE`), and this way every module sees the current one.
- **Load order:** `cryodrgn_gui/__init__.py` loads the modules in a fixed order. A module may use another module's names at load time only if that module comes earlier in the list; inside functions any module can be used. Modules used only inside functions are imported at the end of a module, to keep the load order.
- **Helper jobs:** the GUI runs `main.py` again for its helpers (`--dashboard`, `--disk-order`, `--describe-commands`, `--warm-caches`, `--import-run`, `--run-queue`, `--make-csg`), so `main.py` must stay next to the package.
- **Changes:** each version's changes are listed in [CHANGELOG.md](CHANGELOG.md). Update `GUI_VERSION` in `version.py` with them.

## License

GNU General Public License v3 or any later version. The full text is in [LICENSE](LICENSE).

The authors of this GUI are Aaron Ferrell and Nathan Levinzon, from the group of Peter Shen at the University of Utah.

Cite cryoDRGN, not this GUI, when the work depends on the reconstruction method:

- CryoDRGN: Reconstruction of heterogeneous cryo-EM structures using neural networks. Ellen D. Zhong, Tristan Bepler, Bonnie Berger\*, Joseph H Davis\*. Nature Methods 2021. https://doi.org/10.1038/s41592-020-01049-4
- Reconstructing continuous distributions of 3D protein structure from cryo-EM images. Ellen D. Zhong, Tristan Bepler, Joseph H. Davis\*, Bonnie Berger\*. ICLR 2020. https://arxiv.org/abs/1909.05215

Software: https://github.com/ml-struct-bio/cryodrgn
