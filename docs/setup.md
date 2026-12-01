# Installation and storage setup

## Installing

The GUI is this repository: `main.py` plus the `cryodrgn_gui/` package next to it. `bash install.sh` does one of two installs:

1. **A new Python environment.** Conda or a venv. It can be cloned from an environment that already has cryoDRGN, which keeps that PyTorch, or started empty. An empty environment then gets cryoDRGN 4.3.1 from PyPI. The script installs this GUI into the new environment with `pip install -e .` (`pyproject.toml`). Leave this directory where it is: helper jobs run `main.py` beside the package. Activate the new environment and type `cryodrgn-gui`.
2. **A directory.** The script copies `main.py`, `cryodrgn_gui/`, the docs, the license, and `pyproject.toml` into a folder you name. Nothing is installed into Python. Copying those files by hand is the same thing. Activate the cryoDRGN you already have, then run `python /that/folder/main.py`.

To set it up without the script:

1. Put the repository somewhere every user can read, e.g. `git clone <your repository URL> /data/lab/cryodrgn-gui`, or unpack the download there.
2. Edit `cryodrgn_gui/site_config.py` for your site, as described below.
3. Activate cryoDRGN (`conda activate ...` or `module load ...`), then run the GUI from the same terminal. The window opens on the display that terminal already has (`$DISPLAY`).

```bash
module load cryodrgn          # or: conda activate cryodrgn
python /path/to/cryodrgn-gui/main.py
```

Use the same python as the cryoDRGN env: the GUI runs cryoDRGN from whichever env it is started in.

A small launcher script saves typing:

```bash
#!/bin/bash
module load cryodrgn                       # or: source ~/miniconda3/etc/profile.d/conda.sh; conda activate cryodrgn
python /path/to/cryodrgn-gui/main.py "$@"
```

To check where everything goes at any time, run `python main.py --where`. It prints your folder (`~/.cryodrgn_gui`), the settings and cache inside it, the GPU queue, the temporary folder and any setup notes.

---

## What the GUI stores, and where

| What | Size | Lifetime | Where it goes |
|---|---|---|---|
| **Projects and jobs** | your data | permanent | each project's own output folder (you choose it when creating the project) |
| **Settings + project list** (queue and SLURM settings) | a few KB | permanent, one set per person | `~/.cryodrgn_gui/user/` |
| **Job forms' description** (`forms-<key>.json`) | about 400 KB | kept; made again automatically after a cryoDRGN update | `~/.cryodrgn_gui/user/` |
| **Library caches** (numba, matplotlib, torch kernels) | about 2 MB per open GUI; capped (default 1 GB per person) | nothing is kept between sessions: each GUI fills its own folder in the background when it starts, and it is deleted when the GUI closes, or once the jobs it started have ended | `~/.cryodrgn_gui/cache/` |
| **Dashboard browser profiles** | about 10–30 MB each | one per node and desktop session; removed after 30 days unused | `~/.cryodrgn_gui/cache/browser/<node>-<display>/` |
| **GPU queue** (reservations) | tiny files | each file is removed when its job ends; the folder stays | `<shared folder>/gpu_claims/`, shared by everyone |
| **Temporary files** | small | deleted when the job ends | system `/tmp` (or `$TMPDIR`), unless `SITE_TMP_DIR` is set |

**Your own folder** is `~/.cryodrgn_gui` (hidden, so it doesn't clutter your home folder, and separate from wherever you keep the script). `SITE_USER_DIR` can put it somewhere else. Only you can open it:

```
~/.cryodrgn_gui/                 drwx------   only you
├── user/                        settings.json, projects.json, slurm.json,
│                                forms-<key>.json (the job forms' description)
└── cache/
    ├── browser/node1-12.0/      the dashboard browser for node1, display :12.0
    └── node1-4242-x7k2q9ab/     one GUI session's own caches (numba, matplotlib),
                                 removed when that GUI closes
```

The **shared folder** holds only the GPU queue. It is `SITE_SHARED_DIR` if you set one; otherwise it is `<env>/var/cryodrgn_gui`, but only when the env can be written and `SITE_USE_ENV = True`.

```
<shared folder>/                 drwxrwxrwt (or drwxrws--T for one group)
└── gpu_claims/                  drwxrwxrwt   everyone's GPU reservations
```

- **Missing folders are made automatically.** That happens at launch, and also while the GUI runs if, for example, a scratch purge deleted them.
- **Each start:**
  - **First start, and after a cryoDRGN update:** a helper process describes cryoDRGN's commands for the job forms, about 20–35 s in the background with up to ~1 GB of memory, then it exits.
  - **Other starts:** the forms are ready at once. A lighter helper (~15 s, ~470 MB) fills the session's numba and matplotlib caches, so jobs started from the GUI don't compile numba's code themselves.
  - **Closing the GUI** stops these helpers.
- **Dashboards open in a browser of their own.** The GUI uses the first of `firefox`, `google-chrome`, `chromium`, `chromium-browser`, `microsoft-edge`, `epiphany` or `konqueror` found on your `PATH`.
  - With Firefox, Chrome, Chromium or Edge, it starts a separate browser with its own profile as soon as a dashboard job starts, so the browser is ready by the time the dashboard is. Each dashboard then opens as a tab in that window, and a browser you already have open (e.g. with cryoSPARC) is never used.
  - Each node and desktop session gets its own profile, because a browser profile can only be open in one place. The profile keeps no web-page cache, passwords or form data.
  - With no browser found, the dashboard's address is copied to the clipboard and shown.
  - While the dashboard starts, the browser shows a short page at `127.0.0.1:<port>/cryodrgn_dashboard_starting.html`, served by the GUI itself, instead of a long file path.
- **Dashboards stop by themselves when unused,** so a forgotten one doesn't keep holding memory on the node.
  - **The limit:** 3 hours by default (`SITE_DASHBOARD_IDLE_H`).
  - **What counts as use:** anything the browser asks the dashboard for (pages, plots, volumes, selections, ChimeraX renders, and progress checks while a long render or volume generation runs), and any render or calculation the dashboard still has running. A tab left open but untouched doesn't count, nor does only rotating or zooming a plot that's already drawn.
  - **Warning:** 15 minutes before the stop, the GUI shows a small window (**Keep it open** gives it another full period) and the job's status shows *running (unused: stops in N min)*.
  - **When it stops:** the job is *done*, with a line in its log. **Open dashboard** on a finished dashboard job starts it again after asking. It runs in the same folder, so indices you saved there are kept; saving again under the same name replaces that file.
  - **Closing the GUI** asks about dashboards still open on this node: stop them now, or keep them running (they then stop by themselves when unused).
- **Caches are always per person, never shared.** The libraries run the compiled code they find in the cache, so a cache anyone can write to would let one person's files run inside another person's jobs.
- **A small home quota:** the folder normally stays well under 100 MB (the cap is 1 GB). If your home quota is very small, set `SITE_USER_DIR` (for everyone) or `CRYODRGN_GUI_HOME` (for yourself) to a folder on a bigger disk, or make `~/.cryodrgn_gui/cache` a link to one.

---

## The site setup block

These settings are in `cryodrgn_gui/site_config.py`. Give paths in quotes; `None` means use the default.

```python
SITE_USER_DIR = None       # each person's own folder (default: "~/.cryodrgn_gui")
SITE_USE_ENV = True        # True: use the env when it can be written; False: never
SITE_SHARED_DIR = None     # the GPU queue, shared by everyone (default: in the env)
SITE_CACHE_MAX_MB = None   # cap on each person's caches, in MB (None: 1024)
SITE_CACHE_SWEEP_MIN = None  # minutes between cache clean-ups (None: 5)
SITE_TMP_DIR = None        # temporary / fallback folders (default: the system's, e.g. /tmp)
SITE_JOB_NICE = None       # default for "Lower CPU priority for jobs" (None: on)
SITE_MEMORY_CHECK = None   # default for "Wait for free memory" (None: on)
SITE_DASHBOARD_IDLE_H = None  # hours without use before a dashboard stops (None: 3; 0: never)
```

| Setting | What it does | Recommendation |
|---|---|---|
| `SITE_USER_DIR` | Each person's own folder for settings, the project list, the job forms' description and caches. `~` is their home folder, and `{user}` is replaced by their username, e.g. `"/scratch/{user}/cryodrgn_gui"`. | Leave `None` (`~/.cryodrgn_gui`). Set it only if home quotas are very small, and then to storage the compute nodes can see. |
| `SITE_USE_ENV` | Whether the GPU queue may go inside the cryoDRGN env (`<env>/var/cryodrgn_gui/gpu_claims`) when no `SITE_SHARED_DIR` is set. `False` means nothing is ever written inside the env. An env owned by root is never written to, whatever this says. | `True` only for a cryoDRGN env that you (or your group) installed and own. `False` for module installs and any env you don't own. |
| `SITE_SHARED_DIR` | Parent folder for the GPU queue (`gpu_claims/`), shared by everyone using GPUs on the same machines. | Needed on a machine with its own GPUs used by several people, unless the env holds the queue. A folder every user (and every node) can reach, e.g. `/data/lab/cryodrgn_gui`. It holds only tiny files. Not needed for SLURM. |
| `SITE_CACHE_MAX_MB` | Cap on each person's caches. | `1024` (the default) is enough. |
| `SITE_CACHE_SWEEP_MIN` | How often finished sessions' caches are deleted. | `5` (the default). |
| `SITE_TMP_DIR` | Where fallback and temporary folders go. | Leave `None`: node-local `/tmp` is fastest and cleaned automatically. Set it only if `/tmp` is tiny or unreliable. |
| `SITE_JOB_NICE` | The default for the toolbar's **Lower CPU priority for jobs** (each person's own choice in the toolbar wins). | Leave `None` (on). |
| `SITE_MEMORY_CHECK` | The default for the toolbar's **Wait for free memory**. | Leave `None` (on). |
| `SITE_DASHBOARD_IDLE_H` | Hours a dashboard may go without use before it stops by itself (see "Dashboards stop by themselves when unused" above). `0` means never. | Leave `None` (3 hours). |

Each person can override these without editing the file, for example in `~/.bashrc`. Their own setting wins over the file:

| Variable | Overrides |
|---|---|
| `CRYODRGN_GUI_HOME=/path` | `SITE_USER_DIR` |
| `CRYODRGN_GUI_USE_ENV=0` | `SITE_USE_ENV` |
| `CRYODRGN_GUI_SHARED_DIR=/path` | `SITE_SHARED_DIR` |
| `CRYODRGN_GUI_CACHE_MAX_MB=500` | `SITE_CACHE_MAX_MB` |
| `CRYODRGN_GUI_CACHE_SWEEP_MIN=10` | `SITE_CACHE_SWEEP_MIN` |
| `CRYODRGN_GUI_TMP=/path` | `SITE_TMP_DIR` |
| `CRYODRGN_GUI_DASHBOARD_IDLE_H=6` | `SITE_DASHBOARD_IDLE_H` |
| `CRYODRGN_GUI_CONFIG`, `CRYODRGN_GUI_CACHE`, `CRYODRGN_GUI_GPU_DIR` | one location exactly (settings, cache, GPU queue) |

### Permissions for the shared folder

Pick one of two ways to set it up:

- **Let the GUI make it.** The first person to launch must be able to write in its *parent* folder. The GUI then creates it open to everyone with the sticky bit (`drwxrwxrwt`, like `/tmp`): anyone can add GPU reservations, and no one can delete or change someone else's.
- **Restrict it to one group.** Make it yourself before anyone launches:

  ```bash
  mkdir -p /data/lab/cryodrgn_gui
  chgrp yourlab /data/lab/cryodrgn_gui
  chmod 3770 /data/lab/cryodrgn_gui      # group rwx + setgid + sticky; others no access
  ```

  Everyone in `yourlab` can then use it; people outside the group can't see in. Made by an admin or a service account, no ordinary user owns it, so no one can rename or remove other people's reservations.

Either way, every user needs **write and execute (rwx)** permission on the shared folder. The GUI never changes the permissions of a folder that already exists. Each person's own folder (`~/.cryodrgn_gui`) is made `700` (owner only).

### Permissions for the script and the env

- **The repository:** readable by everyone who runs it, e.g. `chmod -R a+rX cryodrgn-gui`, or group-writable (`chmod -R g+w`, folders `2775`) if several people should be able to edit it.
- **The cryoDRGN env:** readable and executable by its users, which is normal for a conda env or module. It only needs to be *writable* if the GPU queue goes inside it (`SITE_USE_ENV = True`, no `SITE_SHARED_DIR`).
- **Projects:** each project belongs to the person who created it. Other users' GUIs refuse to run jobs in it. The project's output folder must be writable by its owner.

---

## The 8 setups

"GPU node" means a machine with its own GPUs where jobs run directly on it (a workstation or the lab's own nodes). "SLURM" means a general or login node: jobs are sent to SLURM, which allocates the GPUs.

In every setup, each person's settings, project list and caches are in their own `~/.cryodrgn_gui`. The setups only differ in where the GPU queue goes.

### 1. Private env · GPU node · single user

```python
SITE_USE_ENV = True
SITE_SHARED_DIR = None
```

- **GPU queue:** inside your env, in `<env>/var/cryodrgn_gui/gpu_claims`.
- **Requirements:** you own the env, so it is writable.

### 2. Private env · GPU node · multiple users (lab-owned env)

```python
SITE_USE_ENV = False
SITE_SHARED_DIR = "/data/lab/cryodrgn_gui"
```

- **GPU queue:** `/data/lab/cryodrgn_gui/gpu_claims`.
- **Requirements:** every user can read and execute the env; every user has rwx on the shared folder (use the group setup above).
- **Why the GPU queue matters most here:** it is what stops two people's jobs landing on the same GPU.
- **Alternative:** keep `SITE_USE_ENV = True` and `SITE_SHARED_DIR = None`, so the queue goes in the env. That works too, but the env's owner then owns the queue's folder.

### 3. Private env · SLURM · single user

```python
SITE_USE_ENV = True
SITE_SHARED_DIR = None
```

- **GPU queue:** not used for SLURM jobs (SLURM allocates GPUs).
- **Requirements:**
  - The env and your home folder must be on filesystems the compute nodes can see. Home normally is; if it isn't, set `SITE_USER_DIR` to shared storage.
  - Projects and particle data must be on shared storage. The GUI warns you if a project is on `/tmp` or a local disk.
  - In the GUI's **SLURM settings**, add the setup lines that activate the env in the job, e.g. `source ~/miniconda3/etc/profile.d/conda.sh` then `conda activate cryodrgn`. Also fill in the partition, account and GPU request.

### 4. Private env · SLURM · multiple users

```python
SITE_USE_ENV = False
SITE_SHARED_DIR = None
```

- **GPU queue:** not used for SLURM jobs.
- **Requirements:** the same as setup 3, plus everyone can read and execute the env. Each person fills in their own SLURM settings, which are stored per person.

### 5. Module load · GPU node · single user

```python
SITE_USE_ENV = False            # (a root-owned module is never written to anyway)
SITE_SHARED_DIR = "/data/you/cryodrgn_gui"
```

- **GPU queue:** in `SITE_SHARED_DIR`.
- **Requirements:** rwx on `SITE_SHARED_DIR`.
- **Why set it:** without it, there is no GPU queue (the GUI shows a note at start-up), so GPUs are only shared by checking `nvidia-smi`.

### 6. Module load · GPU node · multiple users

```python
SITE_USE_ENV = False
SITE_SHARED_DIR = "/data/lab/cryodrgn_gui"
```

- **GPU queue:** in the shared folder, for everyone.
- **Requirements:** everyone has rwx on the shared folder (use the group setup above).
- **Recommendation:** the shared folder is **required** here, because without it people's jobs can land on the same GPU.

### 7. Module load · SLURM · single user

```python
SITE_USE_ENV = False
SITE_SHARED_DIR = None
```

- **GPU queue:** not needed: SLURM allocates GPUs, and a login node without GPUs shows no GPU note.
- **Requirements:**
  - Projects and data on shared storage.
  - In **SLURM settings**, set up lines such as `module load cryodrgn` (the exact module name and version), plus the partition, account and GPU request.

### 8. Module load · SLURM · multiple users

```python
SITE_USE_ENV = False
SITE_SHARED_DIR = None
```

- **Requirements:** the same as setup 7.
- **Option:** put the repository in a group folder and edit `cryodrgn_gui/site_config.py` once for everyone.

### Quick reference

| # | cryoDRGN from | Machine | Users | `SITE_USE_ENV` | `SITE_SHARED_DIR` (GPU queue) |
|---|---|---|---|---|---|
| 1 | own env | GPU node | 1 | `True` | `None` (queue in the env) |
| 2 | own env | GPU node | many | `False` | **required**: lab data space |
| 3 | own env | SLURM | 1 | `True` | `None` |
| 4 | own env | SLURM | many | `False` | `None` |
| 5 | module | GPU node | 1 | `False` | data disk (recommended) |
| 6 | module | GPU node | many | `False` | **required**: lab data space |
| 7 | module | SLURM | 1 | `False` | `None` |
| 8 | module | SLURM | many | `False` | `None` |

`SITE_USER_DIR`, `SITE_CACHE_MAX_MB`, `SITE_CACHE_SWEEP_MIN` and `SITE_TMP_DIR` can stay `None` in all eight.

---

## Several nodes (e.g. a lab's 3 GPU nodes)

Requirements:
- **The same paths on every node:** projects, particle data, home folders and `SITE_SHARED_DIR` must be on shared storage mounted at the **same path** on every node, because projects store full paths.
- **The same user accounts (UIDs) on every node**, usually through LDAP.
- **cryoDRGN available on every node:** the same env on shared storage, or the same module.

How it behaves:
- **One shared folder is enough for all nodes.** GPU reservations are tagged with the node's name, so GPU 0 on one node never blocks GPU 0 on another.
- **One GUI drives a project at a time.** If the project is open on another node, the GUI says so. The lock is released when that GUI closes, or 2 minutes after it crashes.
- **Jobs run on the node whose GUI started them,** and keep running after the GUI closes. A GUI on another node shows them as "running on nodeA", updates them when they finish, and can stop them.
- **If a node goes down,** its jobs are marked "interrupted" after 2 minutes.
- **The project list** is in your home folder (`~/.cryodrgn_gui/user`), so with shared home folders it follows you automatically; otherwise use **Open project…** once on each node.
- **Dashboards** are served on the node that started them, so open them from a browser on that node.

---

## Busy nodes: responsiveness and memory

On a node where every GPU and CPU is busy (cryoDRGN and cryoSPARC side by side), the GUI stays responsive:

- **The window never waits for slow tools.**
  - `nvidia-smi` runs only in the background. With the GPUs saturated it can take seconds to answer, and until now the window could freeze meanwhile.
  - SLURM's `squeue` and `sacct` also run in the background.
  - If the GPU information is more than 90 s old (the tool stopped answering), GPU jobs wait rather than start blind.
- **Little traffic on the shared GPU folder.** While jobs wait for a GPU, their waiting tickets are refreshed every 15 s instead of every second, and the folder is read once per check.
- **A small GUI.** The job forms come from a description of cryoDRGN's commands (`~/.cryodrgn_gui/user/forms-<key>.json`). A helper process writes it the first time, and again after a cryoDRGN update: about 20–35 s in the background with up to ~1 GB of memory, then it exits. The GUI itself uses about 40–60 MB instead of about 1 GB with PyTorch loaded, so there is little of it for the node to push out to swap.
  - **While the helper runs:** the job window says the forms are being prepared, and shows them as soon as they are ready.
  - **Checks:** typed values are still checked in the form, including cryoDRGN's own rules, such as `dashboard --cpus` being a whole number of 0 or more.
- **Memory is handed back.** Once a minute the GUI returns memory it no longer uses to the system (Python's garbage collection plus glibc's `malloc_trim`, about 0.02 s). After it briefly reads a big file, for example listing the image stacks of a large `.cs` in Import…, it shrinks again instead of staying at its peak. Closed windows give their memory back, and the job window keeps the forms of the last 6 commands shown (forms you typed in are always kept), building a form only once you stop on a command.
- **Lower CPU priority for jobs** (toolbar checkbox, on by default):
  - jobs started on the node run under `nice -n 10` (and `ionice`), so the desktop and the GUI get the CPU first when every core is busy;
  - GPU work isn't affected;
  - SLURM jobs aren't changed.
- **Wait for free memory** (toolbar checkbox, on by default):
  - **How it works:** before starting a job, the GUI estimates how much memory it will need and compares that with what the node has free. Training without `--lazy` holds every particle image (particles × box² × 4 bytes); downsample holds one batch (`-b`) at the original box size.
  - **When it doesn't fit:** the job waits, as *queued (needs ~N GB memory)*, until one of your other jobs finishes. It never waits on other people's programs: if none of your jobs are running, it starts anyway, with a note in its log.
- **Downsample batch size.** A tick box under `-b` in the downsample form, off by default.
  - **When ticked:** it picks a batch size that keeps one batch under ~2 GB, from the original box size of the particles you chose (read from their file; the new box size `-D` doesn't matter). cryoDRGN's default of 5000 needs ~8 GB at 256 px.
  - **Effect:** the job runs at the same speed. A value you type yourself is kept.
- **GPUs: NVIDIA only** (cryoDRGN uses CUDA). They are read with `nvidia-smi`; without it, no GPUs are listed. `python main.py --where` shows which `nvidia-smi` is used.

To see whether a node is short of memory while jobs run, check `free -g` and the `si`/`so` columns of `vmstat 1`. Non-zero values there mean the node is swapping.

---

## Working with other people's projects

Each project belongs to one person: only their GUI runs its queue or changes it. Others can build on it like this:

- **The owner shares it read-only:** right-click the project › **Share read-only with group…**, then pick a group you share with the colleague (e.g. `lab`). This only adds group read inside the project's folder: the folder and everything of the owner's in it get that group, the project file becomes `0640`, and folders get setgid so later files get the group too. Nothing becomes writable, and no other folder is changed. The window warns if a folder **above** the project doesn't let the group pass through (e.g. a `drwx------` home or scratch folder) and shows the command to fix it (`chmod o+x <folder>` lets others pass through it without listing it). **Stop sharing…** undoes it.
- **The colleague opens it:** **Open project…** › the project folder › *Open it read-only?* It appears in their list with the owner's name. Its jobs, statuses and logs are visible, but every button that would change it is greyed out.
- **The colleague continues in a project of their own.** There is no need to set anything up first:
  - Right-click the shared project › **Make my own project from this…** creates a project in the colleague's own folder. It gets the same name, data folder and workspaces (with their particles / poses / CTF settings), and can bring in all the finished jobs.
  - Or, in any of their workspaces: **Import…** › *A job in another project*. Pick a job, and optionally the jobs it was built from.

  Jobs come in either:
  - **in place:** nothing is copied, and the owner's files are only read;
  - **copied / hard-linked:** a copy of their own.

  They keep the nickname, epoch and `--ind`, so the Inputs column shows e.g. `J4 [alice:Demo] (zdim8)`, and `--parent-ind` / `--N-orig` routing keeps working. Deleting an imported job removes only the colleague's own job folder.
- **Requirements:** both people's GUIs need to see the same paths (shared storage), and the colleague needs read access to the data folder (the RELION / cryoSPARC project) as well.

---

## Display problems

The GUI opens on the display of the terminal you start it from:

- **FastX or a remote desktop:** open a terminal there, activate cryoDRGN, run the GUI.
- **SSH:** connect with `ssh -X` (or `ssh -Y`). macOS needs XQuartz; Windows needs MobaXterm or another X server.
- **Checking the display:** run `echo $DISPLAY` and a simple X program such as `xclock`.
  - If those work but the GUI can't connect, compare `echo $DISPLAY $XAUTHORITY` before and after `conda activate` / `module load`: activating cryoDRGN should leave them unchanged.
- **Screen size:** text too small or large on a high-resolution screen? Use `python main.py --scale 1.5`, or `"ui_scale": 1.5` in the settings file.
