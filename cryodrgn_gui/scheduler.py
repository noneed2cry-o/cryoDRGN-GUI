"""The job queue: starting, watching and finishing jobs; the background queue runner."""

import os
import shlex
import signal
import subprocess
import sys
import time
import zlib
from collections import Counter

from . import version, locations, shared_defs, gpu_monitor, slurm_jobs, storage_checks, project_files, project_locks, project_sharing, gpu_board, job_staging, dashboards


class Scheduler:
    def __init__(self, projects):
        self.projects = projects
        self.procs = {}  # jobdir -> Popen, for jobs started by this process

    def all_jobs(self):
        return [(p, j) for p in self.projects for j in p.jobs()]

    def update(self, paused, max_parallel, per_gpu=1, respect_external=True, busy_mib=1024,
               job_nice=True, memory_check=True):
        """Reap finished jobs and start queued ones. Returns True if anything changed.

        A GPU takes at most `per_gpu` of our jobs at once, and (if `respect_external`)
        none while something else - e.g. another user's job - is using it. `job_nice`:
        jobs run at lower CPU priority; `memory_check`: a job whose data won't fit in the
        memory the node has free waits while our other jobs run (job_memory_estimate).
        """
        self.job_nice = job_nice
        self.mem_wait = {}  # job folder -> bytes it needs, for jobs waiting for memory
        if "_loading" not in self.__dict__:
            self._loading = {}
        changed = False
        for p, j in self.all_jobs():
            if j["status"] == "stopping":
                self._escalate(j)
            if j["status"] in shared_defs.ACTIVE and self._reap(j, p):
                p.save()
                changed = True
        if paused:
            gpu_board.drop_tickets()  # a paused queue doesn't hold anyone else up
            return changed
        active = [j for _, j in self.all_jobs() if j["status"] in shared_defs.ACTIVE and not gpu_monitor.elsewhere(j)]
        running = sum(j["cmd"] not in job_staging.INTERACTIVE_CMDS and not gpu_monitor.on_slurm(j) for j in active)
        submitted = sum(gpu_monitor.on_slurm(j) for j in active)
        slurm_cfg = slurm_jobs.load_slurm()
        usage = Counter(g for j in active for g in gpu_monitor.gpu_list(j))
        queued = sorted(((p, j) for p, j in self.all_jobs() if j["status"] == "queued"),
                        key=lambda pj: pj[1].get("order", 0))
        state = None
        gpu_blind = False  # no usable nvidia-smi snapshot yet: GPU jobs wait this round
        if any(j.get("uses_gpu") and not gpu_monitor.on_slurm(j) for _, j in queued) and \
                running < max_parallel:
            if gpu_monitor.gpu_snapshot_usable():
                state = gpu_monitor.gpu_state({j["pid"] for j in active if j.get("pid")}, usage, busy_mib)
            else:
                gpu_blind = True
        external = state["external"] if (state and respect_external) else set()

        others = {}

        def taken_by_others(g):
            if g not in others:
                others[g] = gpu_board.busy_for_others(g)
            return others[g]

        def free_for(gs, queued_at):
            return all(usage[g] < per_gpu and g not in external and not taken_by_others(g)
                       and not gpu_board.others_ahead(g, queued_at) for g in gs)

        waiting = set()  # (gpu, tag) tickets to keep on the shared board
        for p, j in queued:
            if j.get("editing"):
                continue  # held while its edit window is open
            deps = [p.job(d) for d in j.get("deps", [])]
            deps = [d for d in deps if d is not None]  # incl. an open dashboard: wait for Close
            deps = [d for d in deps if not form_autofill.stopped_but_usable(d, j)]  # (checked every round)
            dead = [d for d in deps if d["status"] in shared_defs.DEAD]
            if dead:
                j.update(status="blocked", ended=project_files.now(),
                         blocked_by=", ".join(f"{d['id']} {d['status']}" for d in dead))
                p.save()
                changed = True
                continue
            after = [d for d in deps if d["status"] != "done"]
            if after and not (gpu_monitor.on_slurm(j) and slurm_jobs.chainable(j, after)):
                continue  # wait for the job(s) it depends on
            if gpu_monitor.on_slurm(j):  # SLURM picks the node and GPUs; we only limit how many we submit
                if submitted >= int(slurm_cfg.get("max_submitted") or 20):
                    continue
                # jobs it needs that are in SLURM already: SLURM starts it after them
                self.start(p, j, after=after)
                submitted += j["status"] in shared_defs.ACTIVE
                changed = True
                continue
            interactive = j["cmd"] in job_staging.INTERACTIVE_CMDS
            if running >= max_parallel and not interactive:
                continue  # our own limit: wait without holding anyone else up
            if j.get("uses_gpu") and gpu_blind:
                continue
            need = 0 if interactive else memory.job_memory_estimate(j, p.datadir)
            if memory_check and need and not self._memory_fits(need, active):
                self.mem_wait[j["jobdir"]] = need
                continue  # our running jobs will free memory: start it after them
            pick, tag = None, None
            if j.get("uses_gpu"):
                tag = f"{zlib.crc32(j['jobdir'].encode()):08x}-{j['id']}"
                queued_at = j.get("order", 0)
                if j.get("gpu") == "auto":
                    wanted = sorted((state or {}).get("all") or ["0"], key=lambda g: usage[g])
                    pick = next((g for g in wanted if free_for([g], queued_at)), None)
                else:
                    wanted = gpu_monitor.gpu_list(j)
                claims = None
                if pick is not None or (j.get("gpu") != "auto" and free_for(wanted, queued_at)):
                    claims = gpu_board.reserve_gpus([pick] if pick is not None else wanted, tag, queued_at)
                if claims is None:
                    # Busy (or someone queued first): hold our place in line. A pinned job
                    # queues for its GPU(s); an "any free GPU" job queues for all of them
                    # and takes whichever frees up first.
                    others.clear()
                    for g in wanted:
                        gpu_board.post_ticket(g, tag, queued_at)
                        waiting.add((g, tag))
                    continue
                j["gpu_claims"] = claims
            if pick is not None:
                j["gpu_assigned"] = pick
            self.start(p, j)
            if j["status"] in shared_defs.ACTIVE:
                running += 0 if interactive else 1
                usage.update(gpu_monitor.gpu_list(j))
                if need:
                    self._loading[j["jobdir"]] = (time.time(), need)
                    active.append(j)  # (later jobs in this round see it running)
                    free = memory.memory_budget()
                    if need > free:
                        try:
                            with open(os.path.join(j["jobdir"], "job.log"), "a") as fh:
                                fh.write(f"Note: this job needs about {memory._fmt_gb(need)} of memory; "
                                         f"{memory._fmt_gb(free)} was free when it started, so the "
                                         "node may have to use swap (slow).\n")
                        except OSError:
                            pass
            changed = True
        gpu_board.drop_tickets(keep=waiting)
        return changed

    def _memory_fits(self, need, active):
        """Would a job needing `need` bytes fit now? What the node has free, less what our
        jobs started in the last MEMORY_SETTLE_S may still load, less a margin. A job that
        doesn't fit only waits while one of our own jobs runs here (they will free memory),
        and never for longer than that (it could wait forever on someone else's job)."""
        now_t = time.time()
        running = {j["jobdir"] for j in active}
        self._loading = {k: v for k, v in self._loading.items()
                         if now_t - v[0] < memory.MEMORY_SETTLE_S and k in running}
        loading = sum(n for _, n in self._loading.values())
        if need <= memory.memory_budget() - loading - memory.MEMORY_MARGIN:
            return True
        ours = [j for j in active if j["cmd"] not in job_staging.INTERACTIVE_CMDS and not gpu_monitor.on_slurm(j)]
        return not ours or need > memory.memory_total()

    _loading = {}  # job folder -> (started, bytes) of jobs that may still be loading data
    job_nice = True
    mem_wait = {}

    def start(self, p, j, after=()):
        jobdir = j["jobdir"]
        os.makedirs(jobdir, exist_ok=True)
        j["cache_dir"] = locations.SESSION_CACHE  # kept until this job has ended (sweep_cache)
        exit_file = os.path.join(jobdir, ".exit_code")
        for f in (exit_file, os.path.join(jobdir, gpu_monitor.STOP_FILE)):
            if os.path.exists(f):
                os.remove(f)
        argv = j["argv"]
        if j.get("outdir") and j["outdir"] != jobdir and not importing.in_place(j):
            try:
                if j["cmd"] in shared_defs.IMPORT_CMDS and shared_defs.IMPORT_DIR_NAME in j["outdir"]:
                    storage_checks.make_import_dir(j["outdir"].split(shared_defs.IMPORT_DIR_NAME)[0] + shared_defs.IMPORT_DIR_NAME)
                os.makedirs(j["outdir"], exist_ok=True)
            except OSError as e:
                with open(os.path.join(jobdir, "job.log"), "a") as fh:
                    fh.write(f"Could not make the output folder {j['outdir']}: {e}\n")
                j.update(status="failed", started=project_files.now(), ended=project_files.now(), exit_code=None)
                gpu_board.release_gpus(j.get("gpu_claims"))
                p.save()
                return
        for key, path in (j.get("outputs") or {}).items():
            if (j["cmd"], key) in form_autofill.MAKE_OUTPUT_DIRS and not j.get("imported"):
                try:  # cryoDRGN expects these to exist
                    os.makedirs(path, exist_ok=True)
                except OSError:
                    pass
        for path in [] if j.get("imported") else (j.get("outputs") or {}).values():
            # cryoDRGN makes an output folder but not the folders above it
            # (e.g. analyze_landscape_full's <job>/landscape.N/landscape_full)
            parent = os.path.dirname(path.rstrip(os.sep))
            if parent and not os.path.isdir(parent):
                try:
                    os.makedirs(parent, exist_ok=True)
                except OSError:
                    pass
        with open(os.path.join(jobdir, "command.sh"), "w") as fh:
            fh.write(f"#!/bin/sh\n# {j['id']} ({j['workspace']}) queued {j['queued']}\n"
                     f"cd {shlex.quote(jobdir)}\n{shlex.join(argv)}\n")
        gpu_note = (f"GPU(s): {','.join(gpu_monitor.gpu_list(j))}" if j.get("uses_gpu")
                    else "no GPU selection (CPU command)")
        with open(os.path.join(jobdir, "job.log"), "a") as fh:
            fh.write(f"=== {j['id']} started {project_files.now()}  |  {gpu_note} ===\n"
                     f"$ {shlex.join(argv)}\n\n")
        project_sharing.share_open(p, jobdir, os.path.join(jobdir, "job.log"), os.path.join(jobdir, "command.sh"))
        if j.get("stage") and j["stage"].get("kind") != "imported":
            try:
                with open(os.path.join(jobdir, "job.log"), "a") as fh:
                    fh.write(f"Preparing {j['stage']['dst']} from {j['stage']['src']}:\n")
                    if j["stage"].get("kind") == "view":
                        job_staging.assemble_view(j["stage"], p, fh)
                    else:
                        job_staging.stage_inputs(j["stage"], fh)
                    fh.write("\n")
            except Exception as e:
                with open(os.path.join(jobdir, "job.log"), "a") as fh:
                    fh.write(f"Could not prepare the analysis folder: {e}\n")
                j.update(status="failed", started=project_files.now(), ended=project_files.now(), exit_code=None)
                gpu_board.release_gpus(j.get("gpu_claims"))
                p.save()
                return
        if j["cmd"] in job_staging.DASHBOARD_CMDS:  # the GUI opens the browser; pick a port that's free
            argv = [t for t in argv]
            if "--no-browser" not in argv:
                argv.append("--no-browser")
            if not ({"--port", "-p"} & set(argv)):
                argv += ["--port", str(dashboards.free_port())]
            port = argv[argv.index("--port") + 1] if "--port" in argv else \
                argv[argv.index("-p") + 1]
            j["url"] = f"http://127.0.0.1:{port}/"
            j["opened"] = False
            for name in (dashboards.DASHBOARD_ACTIVITY, dashboards.DASHBOARD_KEEP):  # (from an earlier run)
                try:
                    os.remove(os.path.join(jobdir, name))
                except OSError:
                    pass
            idle = dashboards.dashboard_idle_hours()
            with open(os.path.join(jobdir, "job.log"), "a") as fh:
                fh.write(f"Dashboard address: {j['url']}  (runs until you press Stop"
                         + (f", or until it has gone {dashboards._fmt_hours(idle)} without use"
                            if idle else "") + ")\n"
                         f"$ {shlex.join(argv)}\n(started from cryoDRGN's dashboard module "
                         "directly, which skips loading all the other cryoDRGN commands)\n\n")
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        if j["cmd"] in job_staging.DASHBOARD_CMDS:
            env["CRYODRGN_GUI_JOB_DIR"] = jobdir  # (where it records when it was last used)
        if j.get("uses_gpu") and not gpu_monitor.on_slurm(j):
            env["CUDA_VISIBLE_DEVICES"] = ",".join(gpu_monitor.gpu_list(j))
        if gpu_monitor.on_slurm(j):
            env.pop("CUDA_VISIBLE_DEVICES", None)  # SLURM sets it for the GPUs it gives
        log = shlex.quote(os.path.join(jobdir, "job.log"))
        run_dir = j.get("run_dir") or jobdir
        if j.get("run_dir") and j["cmd"] in shared_defs.RELATIVE_ARGS_CMDS:
            # e.g. clean only takes paths relative to where it runs
            argv = argv[:2] + [os.path.relpath(t, run_dir) if t.startswith(os.sep)
                               and os.path.exists(t) else t for t in argv[2:]]
        if run_dir != jobdir:
            with open(os.path.join(jobdir, "job.log"), "a") as fh:
                fh.write(f"(runs in {run_dir})\n$ {shlex.join(argv)}\n\n")
        exe = gpu_monitor.resolve_exec(argv[0]) + argv[1:]
        if j["cmd"] in job_staging.DASHBOARD_CMDS and argv[1:2] == ["dashboard"]:
            # cryoDRGN's dashboard module itself (dashboard_run), not the cryodrgn command
            exe = [sys.executable, version.PROGRAM, "--dashboard", "--"] + argv[2:]
        if j["cmd"] in disk_order.DISK_ORDER_CMDS and not j.get("imported"):
            # reads a .star's images in disk order (disk_order_run); imports just copy
            exe = [sys.executable, version.PROGRAM, "--disk-order", "--"] + exe
        if self.job_nice and not gpu_monitor.on_slurm(j) and j["cmd"] not in job_staging.INTERACTIVE_CMDS:
            low = memory.low_priority_prefix()
            if low:  # the desktop and this window get the CPU first when every core is busy
                exe = low + exe
                with open(os.path.join(jobdir, "job.log"), "a") as fh:
                    fh.write(f"(runs at lower CPU priority: {' '.join(low)})\n")
        inner = shlex.join(exe) + f" >> {log} 2>&1"
        if j.get("csg"):  # then the cryoSPARC .csg (+ filtered passthrough file)
            inner += (" && " + shlex.join([sys.executable, version.PROGRAM,
                                           "--make-csg", j["csg"]["in"], j["csg"]["out"]])
                      + f" >> {log} 2>&1")
        if j["cmd"] in shared_defs.IMPORT_CMDS and j.get("outdir") and j["outdir"] != jobdir \
                and not j.get("imported"):
            # keep a copy of what went to cryoSPARC in the job folder, for tracking/backup
            inner += (f" && cp -rp {shlex.quote(j['outdir'] + '/.')} {shlex.quote(jobdir + '/')}"
                      f" && echo {shlex.quote(f'Copied the files to {jobdir} as a backup.')}"
                      f" >> {log}")
        script = (f"cd {shlex.quote(run_dir)} && {inner}; "
                  f"echo $? > {shlex.quote(exit_file)}")
        if p.d.get("shared_group"):  # shared read-only: the group can read what it makes
            script = f"umask {project_sharing.share_umask():03o}; " + script
        if j.get("gpu_claims"):  # the job frees its GPU reservation itself when it ends
            script += "; rm -f " + " ".join(shlex.quote(f) for f in j["gpu_claims"])
        if gpu_monitor.on_slurm(j):
            self._submit(p, j, run_dir, script, env, after)
            return
        # while the job runs: a heartbeat, and stop requests from a GUI on another machine
        # ($$ is the job's shell, which leads the job's process group)
        alive, stopf = (shlex.quote(os.path.join(jobdir, f)) for f in (gpu_monitor.ALIVE_FILE, gpu_monitor.STOP_FILE))
        script = (f'( trap "" INT TERM; while kill -0 $$ 2>/dev/null; do touch {alive}; '
                  f'if [ -s {stopf} ]; then s=$(cat {stopf}); rm -f {stopf}; '
                  f'kill -s "$s" -- "-$$" 2>/dev/null; fi; sleep {gpu_monitor.ALIVE_EVERY}; done; '
                  f'[ -e {shlex.quote(exit_file)} ] || : > {shlex.quote(exit_file)} ) & '
                  + script)  # (an empty .exit_code: the shell was killed)
        try:
            proc = subprocess.Popen(["/bin/sh", "-c", script], cwd=jobdir, env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            with open(os.path.join(jobdir, "job.log"), "a") as fh:
                fh.write(f"Failed to start: {e}\n")
            j.update(status="failed", started=project_files.now(), ended=project_files.now())
            gpu_board.release_gpus(j.get("gpu_claims"))
            p.save()
            return
        self.procs[jobdir] = proc
        for f in j.get("gpu_claims") or []:
            info = project_files.read_json(f, None)
            if isinstance(info, dict):
                info.update(job_pid=proc.pid, job_start=project_locks.proc_start(proc.pid))
                project_files.write_json(f, info, mode=0o644)
        j.update(status="running", started=project_files.now(), started_t=time.time(), ended=None,
                 pid=proc.pid, host=project_locks.HOST,
                 exit_code=None, stop_requested=None, closing=None)
        p.save()

    def _submit(self, p, j, run_dir, body, env, after=()):
        log = os.path.join(j["jobdir"], "job.log")
        cfg = slurm_jobs.load_slurm()
        # a GUI inside a SLURM allocation (salloc, an interactive desktop) has SLURM_*
        # variables of its own: they describe that allocation, not this job
        env = {k: v for k, v in env.items() if not k.startswith("SLURM_") or k == "SLURM_CONF"}
        j["slurm_after"] = [d["id"] for d in after]
        j["slurm_dependency"] = ("afterok:" + ":".join(str(d["slurm_id"]) for d in after)
                                 if after else None)
        try:
            script = slurm_jobs.write_sbatch_script(j, cfg, run_dir, body)
            jobid = slurm_jobs.slurm_submit(script, env)
        except Exception as e:
            with open(log, "a") as fh:
                fh.write(f"Could not submit to SLURM: {e}\n")
            if after and "dependency" in str(e).lower():
                # a job it needs has only just ended: look again, then decide (start it
                # without the dependency, or mark it blocked)
                with open(log, "a") as fh:
                    fh.write("(a job it needs has just ended; trying again)\n")
                slurm_jobs._SQUEUE["t"] = 0.0
                return
            j.update(status="failed", started=project_files.now(), ended=project_files.now(), exit_code=None)
            p.save()
            return
        with open(log, "a") as fh:
            fh.write(f"Submitted to SLURM as job {jobid} ({script}):\n" +
                     "".join(f"    #SBATCH {ln}\n" for ln in slurm_jobs.sbatch_header(j, cfg, run_dir)) +
                     "Waiting for SLURM to start it...\n\n")
        slurm_jobs._SQUEUE["t"] = 0.0
        j.update(status="running", slurm_id=jobid, slurm_state="PENDING", submitted=project_files.now(),
                 submitted_t=time.time(), started=None, ended=None, pid=None, exit_code=None,
                 stop_requested=None, closing=None)
        p.save()

    @staticmethod
    def _slurm_job_wrote_log(j):
        """Did SLURM job j get far enough to write its first line ("=== SLURM job ...")
        into job.log?"""
        path = os.path.join(j["jobdir"], "job.log")
        try:
            with open(path, errors="replace") as fh:
                fh.seek(max(0, os.path.getsize(path) - 2_000_000))
                text = fh.read()
        except OSError:
            return False
        return "=== SLURM job" in text.rsplit(f"Submitted to SLURM as job {j['slurm_id']} (",
                                              1)[-1]

    def _poll_slurm(self, j, p=None):
        """Follow a submitted job in squeue; when it has left the queue, settle how it ended
        (its own exit code, else what sacct says). True if anything changed."""
        states = slurm_jobs.slurm_states()
        if states is None:
            return False  # can't ask SLURM right now: try again later
        st = states.get(str(j["slurm_id"]))
        young = time.time() - (j.get("submitted_t") or 0) < 90  # squeue can lag a new job
        if st in slurm_jobs.SLURM_ACTIVE or (st is None and young):
            changed = bool(st) and st != j.get("slurm_state")
            if st:
                j["slurm_state"] = st
            if st == "RUNNING" and not j.get("started"):
                j["started"] = project_files.now()
                changed = True
            return changed
        rc = None
        try:
            with open(os.path.join(j["jobdir"], ".exit_code")) as fh:
                rc = int(fh.read().strip())
        except (OSError, ValueError):
            pass
        res = slurm_jobs.slurm_final_state(j["slurm_id"]) if rc is None or rc != 0 else ("", None)
        if res is slurm_jobs.SLURM_ASKING:
            return False  # sacct hasn't answered yet: settle it on a later round
        state, _ = res
        dead = [d for d in (p.job(x) for x in j.get("slurm_after") or []) if d is not None
                and d["status"] in shared_defs.DEAD] if p is not None and j.get("slurm_dependency") else []
        if j["status"] == "stopping":
            status = "killed"
        elif rc == 0:
            status = "done"
        elif dead and rc is None:  # SLURM dropped it because a job it needed failed
            j.update(status="blocked", exit_code=None, ended=project_files.now(), slurm_state=state or "ENDED",
                     blocked_by=", ".join(f"{d['id']} {d['status']}" for d in dead))
            with open(os.path.join(j["jobdir"], "job.log"), "a") as fh:
                fh.write(f"\nSLURM did not start job {j['slurm_id']}: {j['blocked_by']}.\n")
            return True
        elif state and state.startswith("CANCELLED"):
            status = "killed"
        elif rc is None and not state:
            status = "interrupted"
        else:
            status = "failed"
        notes = {"TIMEOUT": "it reached its time limit (raise --time in the SLURM settings)",
                 "OUT_OF_MEMORY": "it ran out of memory (raise --mem)",
                 "NODE_FAIL": "its node failed", "PREEMPTED": "it was preempted",
                 "CANCELLED": "it was cancelled"}
        why = next((v for k, v in notes.items() if state and state.startswith(k)), None)
        if why and j["status"] != "stopping":
            with open(os.path.join(j["jobdir"], "job.log"), "a") as fh:
                fh.write(f"\nSLURM job {j['slurm_id']} ended {state}: {why}.\n")
        if rc is None and status in ("failed", "interrupted") and \
                not self._slurm_job_wrote_log(j):
            sid = j["slurm_id"]
            with open(os.path.join(j["jobdir"], "job.log"), "a") as fh:
                fh.write(f"\nSLURM job {sid} ended ({state or 'state unknown'}) without writing "
                         f"a line to this log, so it never got going in "
                         f"{j.get('run_dir') or j['jobdir']}.\nMost "
                         "likely the node it ran on can't see this folder: keep the project "
                         "on storage that every node sees (not /tmp or this machine's own "
                         "disk). Other possible causes: an sbatch option or a setup command "
                         f"in SLURM settings. `sacct -j {sid}` and `scontrol show job {sid}` "
                         "say more.\n")
        j.update(status=status, exit_code=rc, ended=project_files.now(), slurm_state=state or "ENDED")
        return True

    def _reap(self, j, p=None):
        if gpu_monitor.on_slurm(j) and j.get("slurm_id"):
            return self._poll_slurm(j, p)
        proc = self.procs.get(j["jobdir"])
        if proc is not None:
            if proc.poll() is None:
                return False
            self.procs.pop(j["jobdir"], None)
        elif gpu_monitor.elsewhere(j):  # can't see its process from here: go by its files
            if not os.path.exists(os.path.join(j["jobdir"], ".exit_code")):
                try:
                    beat = os.path.getmtime(os.path.join(j["jobdir"], gpu_monitor.ALIVE_FILE))
                except OSError:
                    beat = 0
                stale = 3 * gpu_monitor.ALIVE_EVERY if j["status"] == "stopping" else gpu_monitor.ALIVE_STALE
                if time.time() - max(beat, j.get("started_t") or 0) < stale:
                    return False
        elif job_staging.pid_matches(j.get("pid"), j["jobdir"]):
            return False
        rc = None
        try:
            with open(os.path.join(j["jobdir"], ".exit_code")) as fh:
                rc = int(fh.read().strip())
        except (OSError, ValueError):
            pass
        if j["status"] == "stopping" and j.get("closing"):
            status = "done"  # a dashboard closed with the Close dashboard button
        elif j["status"] == "stopping":
            status = "killed"
        elif rc == 0:
            status = "done"
        elif rc is None:
            status = "interrupted"
        else:
            status = "failed"
        j.update(status=status, exit_code=rc, ended=project_files.now())
        gpu_board.release_gpus(j.get("gpu_claims"))
        return True

    def stop(self, p, j):
        if j["status"] not in shared_defs.ACTIVE:
            return
        if gpu_monitor.on_slurm(j) and j.get("slurm_id"):
            slurm_jobs.slurm_cancel(j["slurm_id"])
            j.update(status="stopping", stop_requested=time.time())
            p.save()
            return
        if gpu_monitor.elsewhere(j):
            gpu_monitor.request_stop(j, "INT")
        else:
            try:
                os.killpg(j["pid"], signal.SIGINT)
            except (ProcessLookupError, PermissionError, TypeError):
                pass
        j.update(status="stopping", stop_requested=time.time())
        p.save()

    def kill(self, p, j):
        """Terminate immediately (SIGKILL to the job's whole process group)."""
        if j["status"] not in shared_defs.ACTIVE:
            return
        if gpu_monitor.on_slurm(j) and j.get("slurm_id"):
            slurm_jobs.slurm_cancel(j["slurm_id"])
            j.update(status="stopping", stop_requested=time.time() - 30)
            p.save()
            return
        if gpu_monitor.elsewhere(j):
            gpu_monitor.request_stop(j, "KILL")
        else:
            try:
                os.killpg(j["pid"], signal.SIGKILL)
            except (ProcessLookupError, PermissionError, TypeError):
                pass
        j.update(status="stopping", stop_requested=time.time() - 30)
        p.save()

    def _escalate(self, j):
        if gpu_monitor.on_slurm(j):
            return  # scancel already does this (SIGTERM, then SIGKILL after KillWait)
        waited = time.time() - (j.get("stop_requested") or time.time())
        sig = signal.SIGKILL if waited > 25 else signal.SIGTERM if waited > 8 else None
        if sig and gpu_monitor.elsewhere(j):
            gpu_monitor.request_stop(j, "KILL" if sig == signal.SIGKILL else "TERM")
        elif sig:
            try:
                os.killpg(j["pid"], sig)
            except (ProcessLookupError, PermissionError, TypeError):
                pass


def runner_pid():
    try:
        with open(shared_defs.RUNNER_PID) as fh:
            pid = int(fh.read().strip())
    except (OSError, ValueError):
        return None
    return pid if job_staging.pid_matches(pid, "--run-queue") else None


def stop_background_runner():
    """The GUI takes over scheduling; running jobs are unaffected."""
    pid = runner_pid()
    if pid is None:
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(100):
        if not job_staging.pid_matches(pid, "--run-queue"):
            break
        time.sleep(0.1)


def run_queue_headless():
    """Keep starting queued jobs until nothing is queued or running."""
    if runner_pid():
        sys.exit("A background queue runner is already active.")
    os.makedirs(locations.CONFIG_DIR, exist_ok=True)
    with open(shared_defs.RUNNER_PID, "w") as fh:
        fh.write(str(os.getpid()))
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    print(f"[{project_files.now()}] queue runner started", flush=True)
    projects = []
    for p in project_files.load_projects():
        holder = project_locks.lock_holder(p)
        if holder:
            print(f"[{project_files.now()}] skipping {p.name}: in use by {holder.get('user')}@"
                  f"{holder.get('host')}", flush=True)
        else:
            project_locks.claim_lock(p, "runner")
            projects.append(p)
    sched = Scheduler(projects)
    locations.start_cache_session()
    swept = 0.0
    try:
        while not stop:
            st = project_files.load_settings()
            sched.update(False, st["max_parallel"], st["per_gpu"], st["respect_external"],
                         st["busy_mib"], st["job_nice"], st["memory_check"])
            for p in projects:
                project_locks.touch_lock(p)
            locations.touch_cache_session()
            memory.reclaim_memory()  # (every few seconds is fine: the runner holds very little)
            if time.time() - swept > 60 * locations.cache_sweep_minutes():
                swept = time.time()
                locations.sweep_cache()
            jobs = [j for _, j in sched.all_jobs()]
            if not any(j["status"] in shared_defs.ACTIVE + ("queued",) for j in jobs):
                break
            time.sleep(5)
    finally:
        for p in projects:
            project_locks.release_lock(p)
        try:
            locations.end_cache_session()
        except Exception as e:  # never stops the runner from tidying up
            print(f"[{project_files.now()}] could not tidy the caches: {e}", flush=True)
        if runner_pid() in (None, os.getpid()):
            try:
                os.remove(shared_defs.RUNNER_PID)
            except OSError:
                pass
        print(f"[{project_files.now()}] queue runner exiting", flush=True)


# (used only inside functions: imported last, so that the package loads in order)
from . import form_autofill, importing, disk_order, memory  # noqa: E402
