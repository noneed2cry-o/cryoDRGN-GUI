# cryoDRGN GUI changelog

The version is shown in the window title and by `python main.py --where`. Versions up to 2026-11-04 were a single file (`cryodrgn_gui.py`); the "beta" and "isolated" variants mentioned below were kept alongside it and are not part of this repository.

---

## 2026-11-20 (current)

### Changed
- **Updated version number for release:** `version.py` now reads as GUI_VERSION = "1.0.0" instead of the date of last change.

## 2026-11-13

### Changed
- **A repository instead of a single file:** `main.py` plus the `cryodrgn_gui/` package, one module per part of the GUI (see README.md). Run it with `python main.py` instead of `python cryodrgn_gui.py`.
- **Site setup moved:** it's now in `cryodrgn_gui/site_config.py` instead of the top of the script. The settings are the same, and so is everything the GUI does; only the files changed.
- **Helper jobs run `main.py`** (dashboards, `--disk-order`, the job forms' helper, imports, the queue runner).
- **User guide in `docs/manual/manual.pdf`**, updated for this version: starting with `main.py`, a new *Dashboards* section (stopping when unused, the warning, starting a finished dashboard again), blocked jobs and Re-queue, the epoch box, NVIDIA GPUs only.

### Fixed
- **The job table's Status column cut long statuses off,** e.g. *queued (needs ~6.0 GB memory)* or *running (unused: stops in 14 min)*. It now widens to fit, like the Inputs column.
- **A running job's status in the table only changed when the whole table was redrawn,** so a dashboard's *unused: stops in N min* could fail to show. Running jobs' status is now updated every second along with their runtime.

## 2026-11-04 (plain version: distribution, and beta as 2026-11-04-beta)

### Fixed
- **Stopping a job could make the jobs waiting for it start on its unfinished output.**
  - **What happened:** after a downsample was stopped, the training job waiting for it decided the (partly written) particle file was ready. It dropped the downsample from what it waits for, started at once and failed. Re-queuing it then started it immediately again, without waiting for the re-queued downsample.
  - **Now:** a job waiting for a stopped job is *blocked* (it shows which job stopped). The only exception is a training run stopped early: its epoch files count once finished, so an analysis of a completed epoch still runs, but not an epoch file being written as the run was stopped.
  - **Dependencies are never dropped:** they're checked again on every round.
- **Re-queuing restores what a job waits for** (its Inputs), so a job that lost them to this bug waits properly again.
- **Re-queuing a stopped job also re-queues the jobs it blocked:** they're queued again after it ("J2, blocked because it stopped, queued again too"), so you don't have to re-queue each one.

## 2026-11-03.1 (plain version: distribution, and beta as 2026-11-03.1-beta)

The beta file is the same, plus the code that moves settings from the beta versions' folders (see 2026-11-02.1).

### Dashboards
- **Stop by themselves after 3 hours without use** (`SITE_DASHBOARD_IDLE_H` at the top of the script; `$CRYODRGN_GUI_DASHBOARD_IDLE_H` per person; `0` = never).
  - **Use** means a request from the browser (pages, plots, volumes, renders, and progress checks during long renders), or a render or calculation still running.
  - **When it stops:** the job ends as *done*, with a line in its log.
- **Warning 15 minutes before:** a small window with **Keep it open** / **Stop now**, and *running (unused: stops in N min)* in the status column.
- **Closing the GUI asks about open dashboards:** stop them now, or keep them running.
- **Open dashboard on a finished dashboard job starts it again,** after asking. Indices saved in its folder are kept.
- **Short starting-page address:** while the dashboard starts, the browser shows `127.0.0.1:<port>/cryodrgn_dashboard_starting.html` instead of the full path of a file in your cache folder.

## 2026-11-03 (plain version only)

### Removed (before distribution)
- **Code that only served the beta versions:**
  - copying the project list and settings from where earlier versions kept them (`<env>/var/cryodrgn_gui/<user>/`, `~/.config/cryodrgn_gui/`);
  - deleting their old cache folders (`<shared>/<user>/cache`, `cache/persistent/`), their `gpus-<node>.json` records and caches next to the settings.

  The GUI now never deletes anything it didn't make itself. Folders left by beta versions can be deleted by hand.

## 2026-11-02.1 (plain version only)

The isolated version stays at 2026-11-02 for now.

### Changed
- **One folder of your own: `~/.cryodrgn_gui`** (private, `700`), holding:
  - `user/`: the project list, settings, SLURM settings and the job forms' description;
  - `cache/`: library caches and the dashboard browser profiles.

  `SITE_USER_DIR` (for everyone) or `$CRYODRGN_GUI_HOME` (for yourself) can put it elsewhere, e.g. on scratch when home quotas are very small.
- **The shared folder now holds only the GPU queue.** `SITE_SHARED_DIR`, or the env, holds just `gpu_claims/`. Settings and caches are never written there.
- **The job forms' description is kept again,** in `user/forms-<key>.json`.
  - It's made once and again after a cryoDRGN update, so other starts show the forms at once (0.7 s instead of 20–35 s, with no ~1 GB helper run).
  - On those starts, a lighter helper (~15 s, ~470 MB) still fills the session's numba and matplotlib caches in the background. Both helpers stop when the GUI closes.
- **Moving from an earlier version:**
  - **Settings:** the project list and settings are copied once from `<env>/var/cryodrgn_gui/<user>/` or `~/.config/cryodrgn_gui/`. The old copy is left as a backup.
  - **Old caches:** old cache folders in the shared folder or the env are removed once no open GUI or running job uses them.

## 2026-11-02

### Changed
- **NVIDIA GPUs only** (cryoDRGN uses CUDA). AMD support is removed: `amd-smi` / `rocm-smi`, the per-node GPU record (`gpu_claims/gpus-<node>.json`), the PyTorch fallback and `HIP_VISIBLE_DEVICES`. `nvidia-smi` still runs only in the background, so the window never waits for it. Without `nvidia-smi`, no GPUs are listed, and the job window asks for GPU numbers as before.
- **No caches kept between sessions.** `cache/persistent/` is gone. Each GUI fills its own session folder in the background when it starts, and the folder is deleted when the GUI closes (or once the jobs it started have ended).
  - **What it holds:** numba's compiled code, matplotlib's font list and the job forms' description, about 2 MB.
  - **Cost:** each start runs the forms helper again, about 20–35 s in the background with up to ~1 GB of memory, which is freed when it exits. The job window shows the forms once it's done. The GUI's own memory is unchanged (~40–60 MB).
  - **Leftovers:** what earlier versions kept (`cache/persistent/`, your own `gpus-<node>.json` records) is removed when the GUI starts, or by `--clear-cache`.

## 2026-10-30.4

### Fixed
- **The epoch dropdown could be used while `--epoch` was unticked** (dashboard, filter and the analysis commands). Choosing a job turned the dropdown back on. Unticked, it now shows the latest epoch greyed out, and you can pick or type an epoch only after ticking the box. An epoch locked to an analyze job's epoch stays locked even when ticked.

## 2026-10-30.3

### Fixed
- **Unticking `--epoch` in dashboard and filter (and the analysis commands) showed cryoDRGN's `-1`.** It now goes back to the latest epoch of the job or training folder currently chosen. For an analyze job, that's the epoch it was set up for.
- **Choosing another job kept the previous job's epoch** whenever the new one also had it (e.g. J2's 8 after switching to J1, which goes to 20). While `--epoch` is unticked, it now always shows the latest epoch of the job you choose. An epoch you ticked and picked yourself is kept if the new job has it.

## 2026-10-30.2

### Fixed
- **Closed windows stayed in memory.** The job window (and the other dialogs) left their settings' callbacks registered with Tcl, where Python couldn't free them. Every closed job window, and every form built in it, stayed in memory: about 4 MB more each time, and ~90–110 MB after clicking through many commands. Windows now release them when they close.
  - **Measured:** clicking through all 47 commands three times went 64 → 72 MB with the window open, growing each round; now it stays at 48 MB, and 47 MB after closing.
- **Clicking quickly through commands froze the window for a few seconds.** Every command clicked had its form built straight away, so quick clicks queued up builds. A form is now built only once you stop on a command (0.2 s), so the window stays responsive.

### Changed
- **The job window keeps the forms of the last 6 commands shown,** so switching back is instant. Older ones are released and rebuilt if you go back. Forms you typed or clicked in are always kept, with your values.
- **A new GUI version no longer rebuilds the job-forms description.** Only a cryoDRGN or Python update, or a change to the GUI's corrections to cryoDRGN's options, does.

## 2026-10-30.1

### Busy nodes: responsiveness and memory
- **Fix 1, no more freezes from slow `nvidia-smi`.** It runs only in the background, never on the window's thread, and its two queries run at the same time. GPU jobs wait rather than start blind if the GPU information is more than 90 s old. Measured: 27.9 s frozen out of 90 s → under 1 s, with `nvidia-smi` taking 3 s per call and 4 GPU jobs waiting.
- **Fix 2, less traffic on the shared GPU folder.** Waiting tickets are refreshed every 15 s instead of every second, and the folder is read once per check. Taking a GPU still reads it fresh, under its lock. Measured: 17.6 → 1.6 writes per second.
- **Fix 3, SLURM's `squeue` and `sacct` run in the background.** The window never waits on a slow SLURM controller.
- **Fix 4: "Lower CPU priority for jobs"** (toolbar checkbox, on by default; `SITE_JOB_NICE`). Jobs started on the node run under `nice -n 10` and `ionice`. SLURM jobs and dashboards aren't changed.
- **Fix 5, a small GUI.**
  - **How:** the job forms are built from a description of cryoDRGN's commands (`cache/persistent/forms-<key>.json`), written by a helper process once per cryoDRGN version. The GUI no longer loads PyTorch.
  - **Measured:** 922 MB → about 40–60 MB. One full garbage collection takes 0.34 s → 0.014 s.
  - **Checks:** all 722 options were checked against cryoDRGN's own. Custom value checks, such as `dashboard --cpus` ≥ 0, are still made in the form.
- **Fix 6, AMD GPUs.**
  - **Tools:** `amd-smi` (or `rocm-smi`) alongside `nvidia-smi`.
  - **Per-node record:** each node's GPU brand is detected once and remembered for everyone in `gpu_claims/gpus-<node>.json`. A wrong or stale record is corrected automatically.
  - **Jobs:** AMD jobs also get `HIP_VISIBLE_DEVICES`.
  - **No GPU tool:** PyTorch is asked once, in a separate process.
- **Fix 7: "Wait for free memory"** (toolbar checkbox, on by default; `SITE_MEMORY_CHECK`). A job whose particle images won't fit in the node's free memory shows *queued (needs ~N GB memory)* until one of your other jobs finishes. It never waits on other people's programs.
- **Memory handed back.** Once a minute, unused memory is returned to the system (garbage collection plus glibc `malloc_trim`), and threads use at most 2 memory pools. Measured: the GUI starts at ~38 MB instead of 58 MB, and shrinks back after briefly reading large files.

### Job forms
- **Downsample batch size.** A tick box under `-b`, off by default, that picks a batch size from the particles' **original** box size, keeping one batch under ~2 GB at the same speed. Examples: 256 px → 1300 instead of 5000, which needs ~8 GB. A value you type is kept, and unticking `-b` also unticks the box.
- **`--num-epochs` in a "Common options" section** right below the required settings, in train_vae, train_dec, abinit and train_nn. It's optional, and cryoDRGN's default is used until you tick it.
- **Unticking an option shows cryoDRGN's default again**, which is what's then used. Options without a default, such as paths, keep what you typed. Only your clicks do this, not the GUI filling in the form.
- **Text boxes line up.** Required settings' names are indented like optional ones, and stay lined up at any text size.

### Fixed
- **Memory jump:** ticking the automatic batch size, or estimating a job's memory, read the whole `.cs` / `.star` file into the GUI and kept a list of every image stack. Measured: 56 → 175 MB on your node, with a 403 MB peak in tests. The GUI now reads only the header and the first stack, so the peak is 66 MB.
- **The rebuilt forms** kept a fixed random `--seed` default, and lost "required" on `clean`'s positional argument.
- **Writing the shared GPU record** into someone else's file left temporary files behind.
- **The memory wait** could hold a job back for up to 3 minutes after the job before it had finished.

## 2026-10-29

### Faster dashboards
- **Direct start:** the dashboard starts from cryoDRGN's dashboard module directly, skipping the `cryodrgn` launcher, which loads every command (umap, numba). Measured: browser tab after 14–17 s → 4–5 s.
- **Kept caches:** numba's compiled code and matplotlib's font list are kept between sessions in `cache/persistent/`.
- **A dashboard browser of its own,** started as soon as the dashboard job starts. Each dashboard opens as a tab in its window, and your other browser windows (e.g. cryoSPARC) are never used.
  - **Profiles:** one per node and display, in `cache/browser/<node>-<display>/`. No web-page cache, passwords or form data are kept, and profiles are removed after 30 days unused.
  - **Firefox safety net:** if the tab hand-off hangs, the dashboard opens in a plain new window instead.
- **`--where`** shows the kept caches and the browser profiles. `--clear-cache` removes them when they're not in use.

### Fixed
- **Imported downsample jobs crashed when run:** they were wrongly passed to the RELION disk-order reader.

## 2026-10-28

### Working with other people's projects
- **Right-click a project › Share read-only with group…** sets group read permission inside the project's folder, and makes the project file `0640`. **Stop sharing…** undoes it.
- **Open project… on someone else's project** shows it read-only: jobs, logs and folders are visible, and every button that would change something is greyed out.
- **Right-click › Make my own project from this…** gives you your own project with the same name, data folder and workspaces. It can also bring in their finished jobs, using their files in place.
- **Import… › A job in another project:**
  - **How:** in place (only read, nothing copied) or copied. It can bring in the jobs it was built from too.
  - **Kept:** the nickname, epoch and `--ind`. The Inputs column shows the source, e.g. `J4 [alice:Demo] (zdim8)`.
  - **Index routing** (`--parent-ind` / `--N-orig`) keeps working.

### Other
- **Faster Job… menus:**
  - particle counts of selections are remembered in `selection_counts.json`;
  - volume and label menus open folder by folder, as needed;
  - long volume lists come in blocks of 200;
  - k-means folders above 100 clusters are skipped.
- **select_clusters with a nickname** writes `<nickname>.pkl`.
- **File browsers** open where you'd look first: workspace particles in the data folder, poses / CTF in the workspace folder, job inputs in the workspace folder.
- **Exports for RELION / cryoSPARC** go in `cryoDRGN_import_particles/<user>/<project>/`, so two people using the same data folder never collide. There's also a guard against a data folder set to a job folder inside a RELION / cryoSPARC project.
- **Status column** widened (e.g. "queued (after J7)").
- **User manual** with annotated screenshots (HTML, PDF and a published page).

## 2026-10-27

- **Faster RELION `.star` reads** for downsample and backproject_voxel. Each stack's images are read in a few large blocks instead of one small read per image. The reordering step uses node-local disk and sequential reads, and its timing is logged. The output is byte-identical; the original `.star` is only read.
- **Text size control** in the toolbar: − / + and a typed percentage, changed live, with no window resizing. It's remembered in `settings.json`.
- **select_clusters on a run trained with `--ind`:** `--parent-ind` / `--N-orig` are filled in automatically, so selections stay in the original `.star` / `.cs` numbering through several rounds. That includes analyze, analyze_landscape(_full) and dashboard selections.
- **The Inputs column** never gets narrower than its longest entry; the table scrolls sideways instead.

## 2026-10-22

- **Inputs column** (it replaces the Output column): which earlier jobs each job uses, with their nickname, the epoch and the `--ind` file. Double-click a job to open its output folder.
- **Import downsampled particles** given as `.star` / `.cs` / `.txt`, together with every stack they name.
- **Exports** (filter_star, write_star, filter_cs, write_cs) start from the original particles, never a downsampled copy.
- **Project layout:** `<parent>/<name>/<name>_cryodrgn_project.json`. Several projects can share a parent folder, and one can never sit inside another's folder. Older projects still load.

## 2026-10-21

- **Storage set at the top of the script** (`SITE_USE_ENV`, `SITE_SHARED_DIR`, `SITE_CACHE_MAX_MB`, `SITE_CACHE_SWEEP_MIN`, `SITE_TMP_DIR`). No separate setup script, and each value can be overridden per person with environment variables.
- **One shared folder:** `gpu_claims/`, plus a private `<user>/cache/` for each person. Settings go in the env if it can be written, otherwise in `~/.config`. Folders removed by a scratch clean-up are made again.
- **`SITE_USE_ENV = False`:** nothing is ever written inside the cryoDRGN env (module installs).
- **Several nodes:**
  - jobs record their node and send a heartbeat;
  - a GUI on another node shows them as *running on <node>*, can stop them, and doesn't count them against its own GPUs.
- **Plain and isolated versions** split by how they get the display.

## 2026-10-20

- **Review fixes:** links between jobs' inputs and outputs.

## 2026-10-17.5-slurm1 (starting point)

- **The baseline we started from:** projects, workspaces and a job queue for cryoDRGN 4.3.1; SLURM submission; the shared GPU reservation board; dashboards; and the saved display key (isolated version).
