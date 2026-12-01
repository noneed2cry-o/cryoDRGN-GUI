"""The job window."""

import os
import re
import time
from collections import Counter

import tkinter as tk
from tkinter import messagebox, ttk

from . import locations, shared_defs, command_forms, gpu_monitor, slurm_jobs, storage_checks, project_files, gpu_board, job_staging, form_autofill, job_menus, importing, form_links, widgets, command_form, ui_helpers, dialogs


class JobDialog(widgets.ReleasingToplevel):
    """Pick a command, fill its form (pre-filled from the workspace), and queue it."""

    def __init__(self, app, project, ws_name, clone=None, edit=None):
        super().__init__(app)
        self.app, self.p, self.ws_name = app, project, ws_name
        self.ws = project.ws(ws_name)
        self.edit = edit
        self.planned = edit["id"] if edit else project.peek_id()
        self.title(f"Edit job {edit['id']} ({edit['cmd']}) — {project.name} / {ws_name}" if edit
                   else f"New job {self.planned} — {project.name} / {ws_name}")
        ui_helpers.fit_geometry(self, 1250, 880)
        self.forms, self.current = {}, None
        self.bind("<KeyPress>", self._touched, add="+")  # (any widget in this window)
        self.bind("<ButtonPress>", self._touched, add="+")
        self._user_picked = bool(clone or edit)
        self.protocol("WM_DELETE_WINDOW", self._close)
        if edit:  # hold the job so it can't start while being edited
            edit["editing"] = True
            project.save()

        # The whole window scrolls (scroll bar on the far right) once it is too short to
        # show the form plus everything below it, so "Add to queue" is always reachable.
        self.outer = widgets.ScrollFrame(self, min_height=lambda: self._min_content_height())
        self.outer.pack(fill="both", expand=True)
        panes = ttk.PanedWindow(self.outer.inner, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.Frame(panes, padding=4)
        self.cmd_filter = tk.StringVar()
        self.cmd_filter.trace_add("write", lambda *_: self._fill_tree())
        ttk.Entry(left, textvariable=self.cmd_filter).pack(fill="x", pady=(0, 4))
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        panes.add(left, weight=0)

        right = ttk.Frame(panes)
        panes.add(right, weight=1)
        # the lower section is packed first so that, when space runs short, the option list
        # above it shrinks (it scrolls on its own) and the lower section is never cut off
        bottom = self.bottom = ttk.Frame(right, padding=6)
        bottom.pack(side="bottom", fill="x")
        self.form_host = ttk.Frame(right)
        self.form_host.pack(side="top", fill="both", expand=True)
        self.placeholder = ttk.Label(self.form_host, text="← Choose a command for this job",
                                     style="Title.TLabel")
        self.placeholder.pack(expand=True)
        bottom.bind("<Configure>", lambda e: self.outer.after_idle(self.outer.refresh))
        self.routes = form_autofill.routed(project, ws_name, exclude=edit["id"] if edit else None)
        form_links.warm_selection_counts(project, ws_name)  # so the selection menus open at once
        src = ttk.LabelFrame(bottom, text="Inputs routed from this workspace", padding=(6, 2))
        src.pack(fill="x", pady=(0, 4))
        prow = ttk.Frame(src)
        prow.pack(fill="x")
        ttk.Label(prow, text="Particle stack:").pack(side="left")
        self.particle_choice = ttk.Combobox(prow, state="readonly", width=30,
                                            values=[s[0] for s in self.routes["particles"]])
        self.particle_choice.pack(side="left", padx=4, fill="x", expand=True)
        self.particle_choice.bind("<<ComboboxSelected>>", lambda e: self._apply_particles())
        if self.routes["default_particles"]:
            self.particle_choice.set(self.routes["default_particles"][0])
        pc = [f"{k.capitalize()}: " + (f"{os.path.basename(v)} ({how})" if v else
              "(none yet - run parse_" + ("pose" if k == "poses" else "ctf") + "_star/_csparc)")
              for k, (v, how) in ((k, self.routes[k]) for k in ("poses", "ctf"))]
        widgets.autowrap(ttk.Label(src, text="     ".join(pc), style="Help.TLabel")).pack(
            anchor="w", fill="x")
        widgets.autowrap(ttk.Label(bottom, style="Help.TLabel",
                           text="Fields filled from the workspace/project can still be edited. "
                                "Relative paths are resolved from the job folder. "
                                "Use Job… to pick another job's output (this job then waits "
                                "for it).")).pack(anchor="w", fill="x")
        self.preview = tk.Text(bottom, height=7, wrap="word", font="TkFixedFont",
                               background="#f6f6f6")
        self.preview.pack(fill="x", pady=4)
        base = clone or edit or {}
        self._build_gpu_picker(bottom, base.get("gpu", "") if base.get("uses_gpu") else "")
        self._build_slurm_panel(bottom, base)
        if edit:
            widgets.autowrap(ttk.Label(bottom, style="Help.TLabel",
                               text=f"{edit['id']} keeps its number, folder and place in the "
                                    "queue. It is held (won't start) until you save or cancel."
                               )).pack(anchor="w", fill="x", pady=(6, 0))
        # nickname + Add to queue / Cancel: a bar fixed to the bottom of the window, outside
        # the scrolling area, so it is always visible however long the form is
        bar = ttk.Frame(self)
        bar.pack(side="bottom", fill="x", before=self.outer)
        ttk.Separator(bar, orient="horizontal").pack(fill="x")
        row = widgets.WrapFrame(bar, align="right", padding=(8, 6))
        row.pack(fill="x")
        nick_box = ttk.Frame(row)
        ttk.Label(nick_box, text="Nickname (optional):").pack(side="left")
        self.nickname = tk.StringVar(value=(edit or {}).get("nickname", ""))
        self._last_nick = (edit or clone or {}).get("nickname", "")
        self._clone_nick = (clone or {}).get("nickname", "")
        self.nickname.trace_add("write", lambda *_: self._nickname_changed())
        ttk.Entry(nick_box, textvariable=self.nickname, width=24).pack(side="left", padx=4)
        row.add(nick_box)
        row.add(ttk.Button(row, text="Save changes" if edit else "Add to queue",
                           style="Accent.TButton", command=self._queue))
        row.add(ttk.Button(row, text="Cancel", command=self._close), gap=6)

        self._fill_tree()
        if clone:
            self.show(clone["prog"], clone["pkg"], clone["cmd"], wait=True)
            if self.current is not None:
                self.current.load(clone.get("fields", {}))
                if clone["cmd"] in job_staging.DASHBOARD_CMDS:
                    self._dash_prefer = next(iter((clone.get("stage") or {}).get("prefer")
                                                  or []), None)
                    self._sync_dashboard_picker()
                if self.current.make_csg is not None:  # older jobs: on
                    self.current.make_csg.set(clone.get("csg", True) is not None)
                if clone.get("outdir"):
                    self.current.retarget(clone["outdir"], self._outdir(clone["cmd"]))
                self.current.retarget(clone["jobdir"], self._jobdir(clone["cmd"]))
                for f in self.current.output_fields:  # never reuse the old job's names
                    if not getattr(f, "epoch_named", False):
                        f.value.set(self._unique(f.value.get().strip()))
                used = next((f.value.get() for f in self.current.particle_fields), None)
                match = next((s[0] for s in self.routes["particles"] if s[1] == used), None)
                self.particle_choice.set(match or ("(as in cloned job)" if used else ""))
                self._refresh()
        if edit:
            self.show(edit["prog"], edit["pkg"], edit["cmd"], wait=True)
            if self.current is not None:
                self.current.load(edit.get("fields", {}))
                if edit["cmd"] in job_staging.DASHBOARD_CMDS:
                    self._dash_prefer = next(iter((edit.get("stage") or {}).get("prefer")
                                                  or []), None)
                    self._sync_dashboard_picker()
                if self.current.make_csg is not None:  # older jobs: on
                    self.current.make_csg.set(edit.get("csg", True) is not None)
                used = next((f.value.get() for f in self.current.particle_fields), None)
                match = next((s[0] for s in self.routes["particles"] if s[1] == used), None)
                self.particle_choice.set(match or ("(as set in this job)" if used else ""))
                self._gpu_changed()
                if self.tree.exists(f"{edit['prog']}|{edit['pkg']}|{edit['cmd']}"):
                    self.tree.selection_set(f"{edit['prog']}|{edit['pkg']}|{edit['cmd']}")

    def _staging(self, form, jobdir, argv, outputs):
        """analyze: run on the job's own copy of the training folder (filled in when the job
        starts), so its results sit next to that epoch's weights/z files like in a training
        folder. Rewrites argv/outputs in place and returns the plan (or None)."""
        if form.cmd in job_staging.DASHBOARD_CMDS:
            return self._dashboard_view(form, jobdir, argv, outputs)
        if form.cmd not in job_staging.STAGED_CMDS:
            return None
        wd = next((f for f in form.fields if f.a.dest == "workdir"), None)
        ep = next((f for f in form.fields if f.is_epoch), None)
        if wd is None or ep is None or not wd.value.get().strip():
            return None
        src = os.path.abspath(os.path.expanduser(wd.value.get().strip()))
        if src.startswith(jobdir.rstrip(os.sep) + os.sep):
            return None  # already pointing into this job's own folder
        dst = form_links.staged_dir(jobdir, src)
        for i, t in enumerate(argv):
            if i >= 2 and os.path.abspath(os.path.expanduser(t)) == src:
                argv[i] = dst
                break
        outputs["results folder"] = dst
        return {"src": src, "dst": dst, "epoch": ep.value.get().strip()}

    def _dashboard_base(self, form):
        """The training folder behind the folder chosen for a dashboard (an analyze job's
        folder points back to the training folder it came from)."""
        f = next((x for x in form.fields if x.positional and x.a.dest == "outdir"), None)
        if f is None or not f.value.get().strip():
            return None
        here = os.path.abspath(os.path.expanduser(f.value.get().strip())).rstrip(os.sep)
        j = next((j for j in self.p.jobs(self.ws_name) if j.get("stage")
                  and j["stage"].get("kind") != "view"
                  and j["stage"]["dst"].rstrip(os.sep) == here), None)
        return (j["stage"]["src"].rstrip(os.sep) if j else here), here

    def _dashboard_view(self, form, jobdir, argv, outputs):
        got = self._dashboard_base(form)
        if not got:
            return None
        base, chosen = got
        dst = form_links.staged_dir(jobdir, base)
        for i, t in enumerate(argv):
            if i >= 2 and os.path.abspath(os.path.expanduser(t)).rstrip(os.sep) == chosen:
                argv[i] = dst
                break
        outputs["dashboard folder"] = dst
        prefer = getattr(self, "_dash_prefer", None)
        return {"kind": "view", "src": base, "dst": dst, "ws": self.ws_name,
                "prefer": [prefer] if prefer else []}

    def _nickname_changed(self):
        """Outputs named after the job (W1_J35_filter_cs.cs) follow the nickname as it is
        typed, so the preview shows the final names."""
        new = self.nickname.get()
        for form in self.forms.values():
            form_autofill.name_after_job(form, self.planned, new, self._last_nick)
        self._last_nick = new

    def _min_content_height(self):
        """Room for the form's header and a few option rows, plus everything below it."""
        return self.bottom.winfo_reqheight() + ui_helpers.px(self, 300)

    def _close(self):
        if self.edit is not None:
            self.edit.pop("editing", None)
            self.p.save()
            self.app.refresh_table(rebuild=True)
        self.destroy()

    # -- GPU selection -------------------------------------------------------- #
    def _build_gpu_picker(self, parent, preset):
        box = self.gpu_box = ttk.LabelFrame(parent, text="GPU(s) for this job", padding=(6, 2))
        box.pack(fill="x")
        self.gpu_vars, self.gpu_widgets, self.gpus = {}, [], []
        # new jobs default to "any free GPU"; an edited/cloned job keeps its own choice
        self.gpu_auto = tk.BooleanVar(value=(preset in ("auto", "")))
        self.gpu_manual = tk.StringVar(value="")
        self.gpu_manual.trace_add("write", lambda *_: self._gpu_changed())
        style = ttk.Style(self)
        style.configure("Wrap.TCheckbutton", wraplength=400)
        box.bind("<Configure>", lambda e: style.configure(
            "Wrap.TCheckbutton", wraplength=max(150, e.width - 50)), add="+")
        ttk.Checkbutton(box, text="Any free GPU (picked when the job starts; lets jobs run "
                                  "side by side on different GPUs)", style="Wrap.TCheckbutton",
                        variable=self.gpu_auto, command=self._gpu_changed).pack(anchor="w")
        self.gpu_list_frame = ttk.Frame(box)
        self.gpu_list_frame.pack(fill="x")
        self.gpu_note = widgets.autowrap(ttk.Label(box, style="Help.TLabel", text=""))
        self.gpu_note.pack(anchor="w", fill="x")
        self._fill_gpu_list(preset)

    def _build_slurm_panel(self, parent, base):
        """Submit-to-SLURM choices (shown when SLURM is switched on in the SLURM settings)."""
        cfg = self.slurm_cfg = slurm_jobs.load_slurm()
        js = base.get("slurm") if isinstance(base.get("slurm"), dict) else {}
        self._slurm_user_set = bool(base)  # an edited / cloned job keeps its own choice
        self.slurm_on = tk.BooleanVar(value=gpu_monitor.on_slurm(base) if base else bool(cfg["default_on"]))
        self.slurm_gpus = tk.StringVar(value=str(js.get("gpus", cfg["gpus"])))
        self.slurm_time = tk.StringVar(value=js.get("time") or cfg["time"])
        self.slurm_part = tk.StringVar(value=js.get("partition") or cfg["partition"])
        self.slurm_acct = tk.StringVar(value=js.get("account") or cfg["account"])
        self.slurm_mem = tk.StringVar(value=js.get("mem") or cfg["mem"])
        self.slurm_extra = tk.StringVar(value=js.get("extra") or "")
        # a new job's partition follows the kind of command (GPU or CPU partition) until
        # it is typed over; an edited / cloned job keeps its own
        self._fixed_part = bool(base)
        self._part_default = str(cfg["partition"]).strip()
        self.slurm_parent = parent
        box = self.slurm_box = ttk.LabelFrame(parent, text="SLURM (optional)", padding=(6, 2))
        top = widgets.WrapFrame(box)
        top.pack(fill="x")
        self.slurm_check = top.add(ttk.Checkbutton(
            top, variable=self.slurm_on, command=self._slurm_toggled,
            text="Submit to SLURM (sbatch) instead of running on this machine"))
        top.add(ttk.Button(top, text="SLURM settings…", command=self._slurm_settings), gap=10)
        row = widgets.WrapFrame(box)
        row.pack(fill="x")
        self.slurm_widgets = []
        for label, var, width, kind in (("GPUs:", self.slurm_gpus, 3, "spin"),
                                        ("Time:", self.slurm_time, 11, "entry"),
                                        ("Partition:", self.slurm_part, 12, "entry"),
                                        ("Account:", self.slurm_acct, 12, "entry"),
                                        ("Memory:", self.slurm_mem, 8, "entry"),
                                        ("Other sbatch options:", self.slurm_extra, 30, "entry")):
            f = ttk.Frame(row)
            ttk.Label(f, text=label).pack(side="left")
            w = (ttk.Spinbox(f, from_=0, to=16, width=width, textvariable=var) if kind == "spin"
                 else ttk.Entry(f, width=width, textvariable=var))
            w.pack(side="left", padx=(2, 0))
            self.slurm_widgets.append(w)
            if kind == "spin":
                self.slurm_gpu_widget = w
            row.add(f, gap=10)
        self.slurm_note = widgets.autowrap(ttk.Label(box, style="Help.TLabel", justify="left"))
        self.slurm_note.pack(anchor="w", fill="x")
        for v in (self.slurm_gpus, self.slurm_time, self.slurm_part, self.slurm_acct,
                  self.slurm_mem, self.slurm_extra):
            v.trace_add("write", lambda *_: self._refresh())
        self._gpu_changed()

    def _slurm_settings(self):
        """Edit the saved defaults; fields this job hasn't changed follow the new values."""
        old = dict(self.slurm_cfg)

        def saved():
            new = self.slurm_cfg = slurm_jobs.load_slurm()
            fields = [(self.slurm_gpus, "gpus"), (self.slurm_time, "time"),
                      (self.slurm_acct, "account"), (self.slurm_mem, "mem")]
            if self._fixed_part:  # otherwise _sync_slurm picks the new GPU / CPU partition
                fields.append((self.slurm_part, "partition"))
            for var, key in fields:
                if var.get().strip() == str(old[key]).strip():
                    var.set(str(new[key]))
            self._gpu_changed()
        dialogs.SlurmDialog(self, on_save=saved)

    def _slurm_toggled(self):
        self._slurm_user_set = True
        self._gpu_changed()

    def _slurm_wanted(self):
        return getattr(self, "slurm_box", None) is not None and self.current is not None \
            and slurm_jobs.slurm_offered(self.current.pkg, self.current.cmd) and self.slurm_on.get()

    def _slurm_choice(self, uses_gpu):
        """What the job records for SLURM (None: run on this machine)."""
        if not self._slurm_wanted():
            return None
        try:
            n = max(0, int(self.slurm_gpus.get().strip() or 0))
        except ValueError:
            n = int(self.slurm_cfg["gpus"])
        return {"gpus": n if uses_gpu else 0, "time": self.slurm_time.get().strip(),
                "partition": self.slurm_part.get().strip(),
                "account": self.slurm_acct.get().strip(),
                "mem": self.slurm_mem.get().strip(),
                "extra": self.slurm_extra.get().strip()}

    def _sync_slurm(self, uses):
        """Show what SLURM will do for the current command; returns True if it submits."""
        box = getattr(self, "slurm_box", None)
        if box is None or self.current is None:
            return False
        if not slurm_jobs.slurm_offered(self.current.pkg, self.current.cmd):
            box.pack_forget()  # dashboards and filter windows always run on this machine
            return False
        if not box.winfo_manager():
            box.pack(fill="x", pady=(4, 0), after=self.gpu_box)
        cfg = self.slurm_cfg
        if not self._slurm_user_set:  # a new job: the default for this kind of command
            self.slurm_on.set(bool(cfg["default_on" if uses else "default_on_cpu"]))
        if not self._fixed_part and self.slurm_part.get().strip() == self._part_default:
            want = str(cfg["partition"] if uses else
                       (cfg["cpu_partition"] or cfg["partition"])).strip()
            self._part_default = want
            if self.slurm_part.get().strip() != want:
                self.slurm_part.set(want)
        have = slurm_jobs.slurm_available()
        if not have:
            self.slurm_on.set(False)
        self.slurm_check.configure(state="normal" if have else "disabled")
        on = self._slurm_wanted()
        for w in self.slurm_widgets:
            w.configure(state="normal" if on and (uses or w is not self.slurm_gpu_widget)
                        else "disabled")
        if not have:
            text = ("sbatch / squeue / scancel were not found on this machine, so this job "
                    "runs here. (Only needed on clusters where jobs go through SLURM.)")
        elif on:
            text = ("Submitted with sbatch when its turn comes (after any jobs it needs); SLURM "
                    "picks the node" + (" and GPU(s)" if uses else "") + ", and the output "
                    "still goes to this job's job.log. Empty fields use the cluster's defaults. "
                    "Memory is e.g. 64G or 200G; more options (CPUs, setup lines) are in "
                    "SLURM settings….")
        elif uses:
            text = "Runs on this machine's GPUs (choose them above)."
        else:
            text = "Runs on this machine."
            if not os.environ.get("SLURM_JOB_ID"):  # i.e. not inside a SLURM allocation
                text += (" If this is a cluster login node, heavier commands (downsample, "
                         "backproject_voxel, filter_mrcs on big stacks ...) can break the "
                         "cluster's rules or be stopped: tick Submit to SLURM to run it on a "
                         "compute node.")
        self.slurm_note.configure(text=text)
        return on

    def _fill_gpu_list(self, preset):
        """List the GPUs from the latest nvidia-smi snapshot; if there isn't one yet (the GUI
        just opened), say so and fill the list in as soon as it arrives."""
        if not self.winfo_exists():
            return
        for w in self.gpu_list_frame.winfo_children():
            w.destroy()
        self.gpu_vars, self.gpu_widgets = {}, []
        if gpu_monitor._SMI["gpus"] is None:
            ttk.Label(self.gpu_list_frame, style="Help.TLabel",
                      text="Checking GPUs…").pack(anchor="w")
            self.after(250, lambda: self._fill_gpu_list(preset))
            self._gpu_changed()
            return
        chosen = {g.strip() for g in preset.split(",") if g.strip() and g != "auto"}
        in_use = {}
        active = [j for _, j in self.app.sched.all_jobs()
                  if j["status"] in shared_defs.ACTIVE and not gpu_monitor.elsewhere(j)]
        for j in active:
            for g in gpu_monitor.gpu_list(j):
                in_use.setdefault(g, []).append(j["id"])
        others = gpu_monitor.gpu_state({j["pid"] for j in active if j.get("pid")},
                           Counter(g for j in active for g in gpu_monitor.gpu_list(j)),
                           self.app.settings["busy_mib"])["external"]
        self.gpus = gpu_monitor.detect_gpus()
        box = self.gpu_list_frame
        if self.gpus:
            for idx, desc in self.gpus:
                v = self.gpu_vars[idx] = tk.BooleanVar(value=idx in chosen)
                v.trace_add("write", lambda *_: self._gpu_changed())
                notes = []
                if idx in in_use:
                    notes.append(f"your {', '.join(in_use[idx])}")
                people = [u for u in gpu_board.gpu_holders(idx) if u != locations.USER]
                if people:
                    notes.append(", ".join(people) + " (your job will queue for it)")
                elif idx in others:
                    notes.append("another program/user")
                busy = f"  — in use by {' and '.join(notes)}" if notes else ""
                cb = ttk.Checkbutton(box, text=f"GPU {idx}: {desc}{busy}", variable=v,
                                     style="Wrap.TCheckbutton")
                cb.pack(anchor="w")
                self.gpu_widgets.append(cb)
        else:
            if preset != "auto" and not self.gpu_manual.get():
                self.gpu_manual.set(preset)
            r = widgets.WrapFrame(box)
            r.pack(fill="x")
            r.add(ttk.Label(r, text="No GPUs detected on this machine. GPU IDs (e.g. 0 or 0,1):"))
            self.gpu_widgets.append(r.add(ttk.Entry(r, textvariable=self.gpu_manual, width=10)))
        self._gpu_changed()

    def selected_gpus(self):
        if self.gpu_auto.get():
            return ["auto"]
        if self.gpus:
            ids = [i for i, v in self.gpu_vars.items() if v.get()]
        else:
            ids = [g.strip() for g in self.gpu_manual.get().split(",") if g.strip()]
        return ids or ["auto"]  # nothing chosen: any free GPU

    def _gpu_changed(self):
        uses = self.current is not None and gpu_monitor.gpu_capable(self.current.pkg, self.current.cmd)
        slurm = self._sync_slurm(uses)
        for w in self.gpu_widgets:
            w.configure(state="normal" if uses and not self.gpu_auto.get() and not slurm
                        else "disabled")
        if self.current is None:
            text = ""
        elif slurm:
            text = ("Submitted to SLURM: SLURM gives the job its GPU(s), not this list." if uses
                    else "Submitted to SLURM as a CPU job: no GPU is asked for.")
        elif not uses:
            text = f"{self.current.cmd} runs on the CPU, so no GPU is assigned."
        elif self.selected_gpus() == ["auto"]:
            text = ("Will run on whichever GPU is free when its turn comes (least busy "
                    "first), whether the GPUs are busy with your jobs or other people's. "
                    "Untick 'Any free GPU' to pin this job to specific GPUs.")
        else:
            ids = self.selected_gpus()
            text = f"Will run on GPU {','.join(ids)}"
            mg = next((f for f in self.current.fields if f.a.dest == "multigpu"), None)
            if len(ids) > 1:
                text += (". --multigpu will be switched on so all of them are used."
                         if mg else f". Note: {self.current.cmd} only uses one GPU.")
            n = self.app.settings["per_gpu"]
            text += (f"  If that GPU already has {n} of your jobs" if n > 1 else
                     "  If that GPU is busy") + ", this job waits for it."
        self.gpu_note.configure(text=text)
        self._refresh()

    def _jobdir(self, cmd):
        return self.p.job_dir(self.ws_name, self.planned, cmd)

    def _outdir(self, cmd):
        return self.p.out_dir(self.ws_name, self.planned, cmd)

    def _unique(self, path):
        return form_autofill.uniquify(path, form_autofill.taken_names(self.p, self.ws_name,
                                          self.edit["id"] if self.edit else None))

    def _fill_tree(self):
        q = self.cmd_filter.get().strip().lower()
        self.tree.delete(*self.tree.get_children())
        for prog, pkg, cmds in self.app.catalog:
            parent = self.tree.insert("", "end", text=prog, open=True)
            for c in cmds:
                if not q or q in c.lower():
                    self.tree.insert(parent, "end", iid=f"{prog}|{pkg}|{c}", text=c)

    def _on_select(self, _=None):
        sel = self.tree.selection()
        if sel and sel[0].count("|") == 2:
            if self.edit and sel[0].split("|")[2] != self.edit["cmd"]:
                messagebox.showinfo("Command can't change",
                                    f"Editing keeps {self.edit['id']} as {self.edit['cmd']}. To "
                                    "run a different command, cancel and add a new job.",
                                    parent=self)
                self.tree.selection_set(f"{self.edit['prog']}|{self.edit['pkg']}|"
                                        f"{self.edit['cmd']}")
                return
            prog, pkg, cmd = sel[0].split("|")
            if getattr(self, "_pick_after", None):
                self.after_cancel(self._pick_after)
                self._pick_after = None
            if (prog, cmd) in self.forms:
                self.show(prog, pkg, cmd)  # (built already: instant)
            else:  # built only once you stop on it, not for each command clicked past
                self._pick_after = self.after(command_forms.PICK_DELAY_MS, lambda: (
                    setattr(self, "_pick_after", None), self.show(prog, pkg, cmd)))

    def show(self, prog, pkg, cmd, wait=False):
        key = (prog, cmd)
        self._wanted = key
        if key in command_forms._PARSER_ERRORS:
            messagebox.showerror("Could not load command",
                                 f"{prog} {cmd}:\n{command_forms._PARSER_ERRORS[key]}", parent=self)
            return
        if key not in self.forms and not command_forms.parser_ready(prog, pkg, cmd) and not wait:
            # not ready yet: put it first in line and keep the window responsive meanwhile
            command_forms.request_load(prog, pkg, cmd, urgent=True)
            if self.current is not None:
                self.current.pack_forget()
                self.current = None
            self.placeholder.configure(text=(
                "Preparing the job forms… (the first time, and after a cryoDRGN update: about 20–40 s)"
                if command_forms._FORMS["state"] in ("idle", "building") else
                f"Loading {cmd}… (only slow the first time after the GUI opens)"))
            self.placeholder.pack(expand=True)
            self.after(100, lambda: self.winfo_exists() and self._wanted == key
                       and self.show(prog, pkg, cmd))
            return
        if key not in self.forms:
            if not self._user_picked:
                self.particle_choice.set(self._default_particles_for(cmd))
            self.config(cursor="watch")
            self.update_idletasks()
            try:
                form = command_form.CommandForm(self.form_host, prog, pkg, cmd, self._refresh,
                                   provider=self._provider)
                form_autofill.autofill(form, self.p, self.ws, self._outdir(cmd), self._particles_path(),
                         self.routes, self._unique)
                if cmd in job_staging.DASHBOARD_CMDS:
                    self._add_dashboard_picker(form)
                if hasattr(self, "nickname") and self.nickname.get().strip():
                    form_autofill.name_after_job(form, self.planned, self.nickname.get())
                self.forms[key] = form
                self._drop_old_forms(keep=key)
            except Exception as e:
                messagebox.showerror("Could not load command", f"{prog} {cmd}:\n{e}", parent=self)
                return
            finally:
                self.config(cursor="")
        self.placeholder.pack_forget()
        if self.current is not None:
            self.current.pack_forget()
        self.current = self.forms[key]
        self.current.pack(fill="both", expand=True)
        used = next((f.value.get() for f in self.current.particle_fields), None)
        match = next((s[0] for s in self.routes["particles"] if s[1] == used), None)
        if match:
            self.particle_choice.set(match)
        self.particle_choice.configure(
            state="readonly" if self.current.particle_fields else "disabled")
        self._gpu_changed()

    def _drop_old_forms(self, keep):
        """Keep the forms of the last FORMS_KEPT commands shown (switching back to them is
        instant); older ones you haven't typed or clicked in are released, and built again
        if you go back to them. Forms you worked in are always kept."""
        self._form_order = [k for k in getattr(self, "_form_order", []) if k in self.forms
                            and k != keep] + [keep]
        spare = [k for k in self._form_order[:-command_forms.FORMS_KEPT]
                 if not getattr(self.forms[k], "touched", False)
                 and self.forms[k] is not self.current]
        for k in spare:
            form = self.forms.pop(k)
            self._form_order.remove(k)
            widgets.release_window(form)
            form.destroy()

    def _touched(self, event):
        """You typed or clicked in the current form: it is kept (see _drop_old_forms)."""
        cur = self.current
        if cur is not None and str(event.widget).startswith(str(cur)):
            cur.touched = True

    def _default_particles_for(self, cmd):
        """Downsample starts from the original stack; everything else from the newest one."""
        stacks = self.routes["particles"]
        if cmd == "downsample" and stacks and stacks[0][2] is None:
            return stacks[0][0]
        d = self.routes["default_particles"]
        return d[0] if d else ""

    def _particles_path(self):
        label = self.particle_choice.get()
        return next((s[1] for s in self.routes["particles"] if s[0] == label), "")

    def _apply_particles(self):
        self._user_picked = True
        path = self._particles_path()
        if not path:
            return
        for form in self.forms.values():
            if form.cmd in shared_defs.IMPORT_CMDS and importing.is_downsampled(self.routes, path):
                continue  # exports keep the original particles (pick another with File…)
            for f in form.particle_fields:
                accepted = widgets.exts_from_help(f.a.help)
                if not accepted or path.lower().endswith(accepted):
                    f.set_auto(path, True)
            dd = getattr(form, "datadir_field", None)
            if dd is not None and not dd.always_on:
                dd.enabled.set(path.lower().endswith((".star", ".cs", ".txt")))
        self._refresh()

    def _provider(self, field=None):
        """Earlier jobs' outputs for the Job… menu - only folders for a folder field and only
        files for a file field (a job's results folder, not the job folder around it)."""
        want = None
        if field is not None:
            want = "dir" if field.is_dir_field() else ("file" if widgets.exts_from_help(field.a.help)
                                                        else None)
            # a training folder (workdir): only folders that work as one - training results
            # and analyze jobs' own folders, not the analyze.N folders inside them
            has_epoch = self.current is not None and any(f.is_epoch for f in self.current.fields)
            if self.current is not None and self.current.cmd in job_staging.DASHBOARD_CMDS and \
                    field.positional and field.a.dest == "outdir":
                return [it[:3] for it in self._dashboard_sources()]
            if field.a.dest in ("workdir", "traindir", "outglobs") or (
                    has_epoch and field.positional and field.a.dest == "outdir"):
                return self._training_folders()
            if field.a.dest in job_staging.INDEX_FIELDS or (field.a.dest == "input" and self.current
                                                 is not None and self.current.cmd
                                                 == "concat_pkls"):
                return self._index_files()
            if field.a.dest in form_autofill.ANALYSIS_INPUTS:  # e.g. --analysis-dir: that command's results
                return [(f"{form_autofill.job_tag(j)} [{j['status']}]  →  {self._rel(form_links._job_outdir(j))}",
                         form_links._job_outdir(j))
                        for j in sorted(self.p.jobs(self.ws_name), key=form_autofill.job_num, reverse=True)
                        if j["cmd"] == form_autofill.ANALYSIS_INPUTS[field.a.dest] and form_links._job_outdir(j)
                        and (self.edit is None or j["id"] != self.edit["id"])]
            kind = job_menus.field_kind(self.current.cmd, field) if self.current is not None else None
            if kind:
                return self._kind_items(kind, widgets.exts_from_help(field.a.help))

        def is_file(path):
            return os.path.splitext(path.rstrip(os.sep))[1].lower() in shared_defs.KNOWN_EXTS

        items = []
        accepted = widgets.exts_from_help(field.a.help) if field is not None else None
        fits = (lambda path: not accepted or path.lower().endswith(accepted))
        if want != "dir":
            for k in ("particles", "poses", "ctf"):
                if self.ws.get(k) and fits(self.ws[k]):
                    items.append((f"Workspace {k}: {os.path.basename(self.ws[k])}", self.ws[k]))
        for j in sorted(self.p.jobs(self.ws_name), key=form_autofill.job_num, reverse=True):
            if self.edit is not None and j["id"] == self.edit["id"]:
                continue
            outs = list(j.get("outputs", {}).values())
            for path in outs:
                if (want == "dir" and is_file(path)) or (want == "file" and not is_file(path)) \
                        or (want == "file" and not fits(path)):
                    continue
                where = os.path.relpath(path.rstrip(os.sep), self.p.ws_dir(self.ws_name))
                if where.startswith(".."):
                    where = path
                items.append((f"{form_autofill.job_tag(j)} [{j['status']}]  →  {where}", path))
            if not outs and want != "file" and j["cmd"] not in shared_defs.SHARED_OUTPUT_CMDS:
                items.append((f"{form_autofill.job_tag(j)} [{j['status']}]  →  job folder", j["jobdir"]))
        return items

    # -- Job… menus by kind of input ------------------------------------------- #
    def _menu_jobs(self):
        return [j for j in sorted(self.p.jobs(self.ws_name), key=form_autofill.job_num, reverse=True)
                if (self.edit is None or j["id"] != self.edit["id"])
                and j["cmd"] not in job_staging.DASHBOARD_CMDS]

    def _same(self, a, b):
        return bool(a) and bool(b) and os.path.abspath(a) == os.path.abspath(b)

    def _out_kind(self, j, key, path, seen=()):
        """What a job's output .pkl holds: 'pose', 'ctf', 'z', 'ind', or None."""
        cmd = j["cmd"]
        if cmd in form_autofill.POSE_CMDS:
            return "pose"
        if cmd in form_autofill.CTF_CMDS:
            return "ctf"
        if cmd == "parse_star":
            return "pose" if key in job_menus.POSE_OUT_KEYS else "ctf" if key in job_menus.CTF_OUT_KEYS else None
        if cmd == "filter_pkl" and j["id"] not in seen:  # same kind as what it filtered
            return self._path_kind(form_autofill._job_value(j, "input"), seen + (j["id"],))
        if cmd == "eval_images":
            return "z" if key == "--out-z" else None
        if cmd in job_staging.INDEX_MAKERS:
            return "ind"
        return None

    def _path_kind(self, path, seen=()):
        if self._same(path, self.ws.get("poses")):
            return "pose"
        if self._same(path, self.ws.get("ctf")):
            return "ctf"
        for j in self.p.jobs(self.ws_name):
            for key, v in (j.get("outputs") or {}).items():
                if self._same(v, path):
                    return self._out_kind(j, key, v, seen)
        name = os.path.basename(path or "").lower()
        return "pose" if "pose" in name else "ctf" if "ctf" in name else None

    def _status(self, j):
        return f"{form_autofill.job_tag(j)} [{j['status']}]"

    def _pkl_items(self, kind):
        """Workspace setting + job outputs that hold `kind` ('pose' / 'ctf' / 'z')."""
        items = []
        ws_key = {"pose": "poses", "ctf": "ctf"}.get(kind)
        if ws_key and self.ws.get(ws_key):
            items.append((f"Workspace {ws_key}: {os.path.basename(self.ws[ws_key])}",
                          self.ws[ws_key]))
        for j in self._menu_jobs():
            for key, v in (j.get("outputs") or {}).items():
                if v.endswith(".pkl") and self._out_kind(j, key, v) == kind and \
                        (j["status"] not in shared_defs.DEAD or os.path.exists(v)):
                    items.append((f"{self._status(j)}  →  {os.path.basename(v)}", v))
        return items

    def _training_files(self, pattern, label=lambda n: n):
        """Per training job: its files whose names match `pattern` (newest epoch first)."""
        groups = []
        for j in self._menu_jobs():
            st = job_staging.analysis_stage(j)
            if j["cmd"] in form_autofill.TRAIN_CMDS:
                folder = form_links._job_outdir(j)
            elif st and not os.path.isdir(st["src"]):  # its training folder is gone
                folder = st["dst"]
            else:
                continue
            try:
                names = [n for n in os.listdir(folder) if re.fullmatch(pattern, n)]
            except (OSError, TypeError):
                continue
            paths = sorted((os.path.join(folder, n) for n in names), key=job_menus._epoch_sort)
            if paths:
                groups.append((self._status(j), [(label(os.path.basename(p)), p)
                                                 for p in paths]))
        return groups

    def _labels_items(self):
        """Per job: its per-particle cluster labels - analyze.N/kmeansK/labels.pkl (training
        runs, analyze jobs), kmeansK/labels.pkl (analyze_landscape) and clustering/
        *_labels.pkl (analyze_landscape_full). Only those places are looked at, by name:
        walking every folder of every result (thousands of volumes) is slow on cluster
        storage. (Not analyze_landscape's state_labels.pkl: one state per k-means volume,
        numbered from 1, not per particle.)"""
        import glob
        groups = []
        for j in self._menu_jobs():
            files = []
            for top in job_menus.job_result_dirs(j):
                found = []
                for pattern in job_menus.LABELS_PLACES:
                    found += glob.glob(os.path.join(glob.escape(top), pattern))
                for f in sorted(set(found)):
                    if os.path.basename(f) != "state_labels.pkl" and os.path.isfile(f):
                        files.append((os.path.relpath(f, top), f))
            if files:
                groups.append((self._status(j), files))
        return groups

    def _folder_items(self, keep):
        """Per job: the files in its result folders for which keep(name) is true, with
        each sub-folder a sub-menu that is listed only when opened - so a job with
        thousands of volumes (analyze_landscape's kmeans1000) costs nothing until you look
        inside it."""
        groups = []
        for j in self._menu_jobs():
            tops = job_menus.job_result_dirs(j)
            if not tops or j["cmd"] in job_menus.NO_VOLUME_CMDS:
                continue
            if len(tops) == 1:
                groups.append((self._status(j), lambda t=tops[0]: job_menus.folder_menu(t, keep)))
            else:
                groups.append((self._status(j), [
                    (os.path.basename(t) + os.sep, lambda t=t: job_menus.folder_menu(t, keep))
                    for t in tops]))
        return groups

    def _fsc_items(self):
        """Per job: its FSC curves - outputs named *fsc*.txt (cryodrgn_utils fsc -o ...)
        and *fsc*.txt files in its result folders (backproject_voxel's fsc-vals.txt)."""
        groups = []
        for j in self._menu_jobs():
            found = [v for v in (j.get("outputs") or {}).values()
                     if v.lower().endswith(".txt") and "fsc" in os.path.basename(v).lower()
                     and os.path.isfile(v)]
            for top in job_menus.job_result_dirs(j):
                try:
                    found += [os.path.join(top, n) for n in os.listdir(top)
                              if n.lower().endswith(".txt") and "fsc" in n.lower()]
                except OSError:
                    pass
            files = [(os.path.basename(f), f) for f in sorted(set(found))]
            if files:
                groups.append((self._status(j), files))
        return groups

    def _walked(self, keep, cmds=None):
        """Per job: files in its result folders for which keep(relpath) is true."""
        groups = []
        for j in self._menu_jobs():
            if cmds is not None and j["cmd"] not in cmds:
                continue
            files = []
            for top in job_menus.job_result_dirs(j):
                for f in job_menus._walk_files(top, keep, limit=400):
                    files.append((os.path.relpath(f, top), f))
            if len(files) > 25:  # e.g. a landscape job's maps: job ▸ folder ▸ file
                by_dir = {}
                for rel, f in files:
                    by_dir.setdefault(os.path.dirname(rel), []).append(
                        (os.path.basename(rel), f))
                if len(by_dir) > 1:
                    nested = []
                    for d, fs in by_dir.items():
                        if len(fs) == 1:  # a lone file stays a plain entry
                            nested.append((os.path.join(d, fs[0][0]), fs[0][1]))
                        else:
                            nested.append((d or "(top folder)", fs))
                    files = nested
            if files:
                groups.append((self._status(j), files))
        return groups

    def _kind_items(self, kind, accepted=None):
        if "+" in kind:
            out = []
            for k in kind.split("+"):
                out += self._kind_items(k, accepted)
            return out
        epoch = lambda n: n.replace(".pkl", "") + (
            "  (latest)" if re.fullmatch(r"[a-z]+\.pkl", n) else "")
        if kind in ("pose", "ctf"):
            items = self._pkl_items(kind)
            if kind == "pose":  # poses refined during training (abinit, --do-pose-sgd)
                items += self._training_files(r"pose(\.\d+)?\.pkl")
        elif kind == "weights":
            items = self._training_files(r"weights(\.\d+)?\.pkl", epoch)
        elif kind == "config":
            items = self._training_files(r"config\.(yaml|pkl)")
        elif kind == "z":
            items = self._pkl_items("z") + self._training_files(r"z(\.\d+)?\.pkl", epoch)
        elif kind == "ztxt":  # z values as text (eval_vol --zfile)
            items = self._ztxt_items()
        elif kind == "anchors":  # kmeans centres' indices (graph/direct_traversal --anchors)
            items = []
            for j in self._menu_jobs():
                if j["cmd"] in form_autofill.TRAIN_CMDS or j["cmd"] in ("analyze", "analyze_landscape"):
                    found = self._z_folders(j, names=("centers_ind.txt",))
                    if found:
                        items.append((self._status(j) + (f"  ({found.epoch})" if found.epoch
                                                         else ""), list(found)))
        elif kind == "labels":  # per-particle cluster labels
            items = self._labels_items()
        elif kind == "volume":  # each result folder; sub-folders listed when opened
            items = self._folder_items(lambda n: n.lower().endswith((".mrc", ".map")))
        elif kind == "fsc":
            items = self._fsc_items()
        elif kind == "per-particle":  # filter_pkl: poses, CTF or z values
            items = self._kind_items("pose") + self._kind_items("ctf") + \
                self._kind_items("z")
        elif kind == "particles":
            items = [(label, path) for label, path, _ in
                     form_autofill.routed(self.p, self.ws_name,
                            exclude=self.edit["id"] if self.edit else None)["particles"]]
        else:
            items = []
        if accepted:
            items = job_menus._keep_exts(items, accepted)
        return items

    def _rel(self, path):
        where = os.path.relpath(path.rstrip(os.sep), self.p.ws_dir(self.ws_name))
        return path if where.startswith("..") else where

    def _planned_pcs(self, j):
        """The PCs a pc_traversal job writes pc<N>.txt for: its --pc choice, else all of the
        training run's latent dimensions (from config.yaml next to its z file)."""
        try:
            pcs = [int(x) for x in form_autofill._job_value(j, "pc").split()]
            if pcs:
                return pcs
            import yaml
            cfg = os.path.join(os.path.dirname(form_autofill._job_value(j, "zfile")), "config.yaml")
            with open(cfg) as fh:
                c = yaml.safe_load(fh) or {}
            zdim = (c.get("model_args") or {}).get("zdim") or c.get("zdim")
            return list(range(1, int(zdim) + 1))
        except (OSError, ValueError, TypeError, AttributeError):
            return []
        except Exception:  # an unreadable config.yaml
            return []

    def _ztxt_items(self):
        """Per job, the text files of z values that eval_vol --zfile can read (np.loadtxt),
        including those of jobs that haven't run yet (this job then waits for them).
        Never index files (centers_ind.txt, graph_traversal --outind) or .pkl files."""
        groups = []
        for j in self._menu_jobs():
            cmd, files = j["cmd"], []
            later = f"  (when {j['id']} has run)"
            if cmd == "pc_traversal":
                folder = form_links._job_outdir(j)
                have = sorted((n for n in os.listdir(folder) if re.fullmatch(r"pc\d+\.txt", n)),
                              key=lambda n: int(n[2:-4])) \
                    if folder and os.path.isdir(folder) else []
                if have:
                    files = [(n, os.path.join(folder, n)) for n in have]
                elif folder and j["status"] not in shared_defs.DEAD:
                    files = [(f"pc{k}.txt{later}", os.path.join(folder, f"pc{k}.txt"))
                             for k in self._planned_pcs(j)]
            elif cmd in ("graph_traversal", "direct_traversal"):
                for key, v in (j.get("outputs") or {}).items():
                    if v.endswith(".txt") and key in ("--outtxt", "-o") and \
                            (os.path.exists(v) or j["status"] not in shared_defs.DEAD):
                        files.append((os.path.basename(v) + ("" if os.path.exists(v) else later),
                                      v))
            elif cmd in form_autofill.TRAIN_CMDS or cmd in ("analyze", "analyze_landscape",
                                              "analyze_convergence"):
                files = self._z_folders(j)
            if files:
                label = self._status(j)
                if getattr(files, "epoch", ""):  # one analysis: say which
                    label += f"  ({files.epoch})"
                groups.append((label, list(files)))
            elif cmd == "pc_traversal" and j["status"] not in shared_defs.DEAD:
                groups.append((f"{self._status(j)}  (its PCs aren't known until it runs)", []))
        return groups

    def _z_folders(self, j, names=None):
        """The analysis folders of a training or analyze job that hold z values, as menu
        items: picking pc1 puts <...>/analyze.N/pc1/z_values.txt in. A training job's
        folders come from the analysis it runs itself for its last epoch. With one analysis
        the folders are listed straight away (pc1, pc2, ..., kmeans20); with several,
        under one sub-menu per analyze.N / landscape.N."""
        class Items(list):
            epoch = ""

        def keep(rel):
            n = os.path.basename(rel)
            if names:
                return n in names
            return n in ("z_values.txt", "centers.txt") or \
                (n.startswith("latent_representative.") and n.endswith(".txt"))
        main = names[0] if names else "z_values.txt"  # listed by its folder's name

        def natural(label):  # pc folders first, pc2 before pc10
            return (not label.startswith("pc"),
                    [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", label)])
        groups = {}
        wanted = list(names) if names else ["z_values.txt", "centers.txt"]
        for top in job_menus.job_result_dirs(j):
            found = [f for f in job_menus.find_named(top, wanted, latent=not names)
                     if keep(os.path.relpath(f, top))]
            has_z = {os.path.dirname(f) for f in found if f.endswith(os.sep + "z_values.txt")}
            for f in found:
                folder, name = os.path.split(f)
                if name == "centers.txt" and folder in has_z:
                    continue  # the same z values as that folder's z_values.txt
                parts = os.path.relpath(f, top).split(os.sep)
                k = next((i for i, x in enumerate(parts[:-1])
                          if re.fullmatch(r"(analyze|landscape)\.\d+", x)), None)
                where = os.sep.join(parts[:k + 1]) if k is not None else ""
                sub = os.sep.join(parts[k + 1 if k is not None else 0:-1])
                label = sub if name == main and sub else \
                    os.path.join(sub, name) if sub else name
                groups.setdefault(where, []).append((label, f))
        epoch_of = (lambda w: int(w.rsplit(".", 1)[1]) if re.search(r"\.\d+$", w) else -1)
        if len(groups) == 1:
            where, items = next(iter(groups.items()))
            out = Items(sorted(items, key=lambda it: natural(it[0])))
            out.epoch = where
            return out
        return Items((w or "(top folder)", sorted(items, key=lambda it: natural(it[0])))
                     for w, items in sorted(groups.items(), key=lambda wi: epoch_of(wi[0])))

    def _index_files(self):
        """Particle selections (.pkl indices), one sub-menu per job, with their particle
        counts (see index_file_groups / selection_counts)."""
        groups = form_links.index_file_groups(self.p, self.ws_name,
                                   self.edit["id"] if self.edit is not None else None)
        counts = form_links.selection_counts([path for _, files in groups for _, path in files])
        return [(label, [(name + counts.get(path, ""), path) for name, path in files])
                for label, files in groups]

    def _add_dashboard_picker(self, form):
        """A dashboard shows one training run: pick it (or one analysis of it) up front."""
        box = ttk.Frame(form.top)
        box.pack(fill="x", pady=(2, 6), before=form.top_bar)
        row = ttk.Frame(box)
        row.pack(fill="x")
        ttk.Label(row, text="Show in the dashboard:", style="Req.TLabel").pack(side="left")
        form.dash_var = tk.StringVar()
        form.dash_cb = ttk.Combobox(row, textvariable=form.dash_var, state="readonly",
                                    width=60)
        form.dash_cb.pack(side="left", fill="x", expand=True, padx=4)
        widgets.autowrap(ttk.Label(box, style="Help.TLabel", justify="left",
                           text="A training run shows it with all of its analyses; an analyze "
                                "or analyze_landscape job shows that analysis (and sets the "
                                "epoch). Folder… / Job… below also work.")).pack(
            anchor="w", fill="x")
        form.dash_items = []

        def picked(_e=None):
            item = next((it for it in form.dash_items if it[0] == form.dash_var.get()), None)
            if item is None:
                return
            f = next((x for x in form.fields if x.positional and x.a.dest == "outdir"), None)
            if f is not None:
                f.enabled.set(True)
                f.value.set(item[1])
            item[2]()
        form.dash_cb.bind("<<ComboboxSelected>>", picked)
        form.dash_picked = picked
        ep = next((x for x in form.fields if x.is_epoch), None)
        if ep is not None:
            def unticked():
                """Epoch unticked with an analysis chosen above: show that analysis's epoch
                (a training run: its latest epoch, from the folder link) - it stays unticked."""
                item = next((it for it in form.dash_items if it[0] == form.dash_var.get()), None)
                j = self.p.job(item[3]) if item and item[3] else None
                e = ((j.get("stage") or {}).get("epoch") or form_autofill._job_value(j, "epoch")) if j else None
                if e:
                    ep.value.set(str(e))
            ep.untick_hooks.append(unticked)
        self._sync_dashboard_picker(form, fill=True)

    def _sync_dashboard_picker(self, form=None, fill=False):
        """Show which source the dashboard form is set to (after Job…/Folder… too)."""
        form = form or self.current
        if form is None or not hasattr(form, "dash_cb"):
            return
        if fill or not form.dash_items:
            form.dash_items = self._dashboard_sources()
            form.dash_cb.configure(values=[it[0] for it in form.dash_items])
        f = next((x for x in form.fields if x.positional and x.a.dest == "outdir"), None)
        here = os.path.abspath(f.value.get().strip()).rstrip(os.sep) \
            if f is not None and f.value.get().strip() else ""
        prefer = getattr(self, "_dash_prefer", None)
        got = self._dashboard_base(form)
        base = got[0] if got else here
        match = next((it for it in form.dash_items if it[1].rstrip(os.sep) == base
                      and it[3] == prefer), None)
        if match:
            text = match[0]
        elif not form.dash_items:
            text = "(nothing to show yet: no training runs in this workspace)"
        elif here:
            text = f"(other folder: {self._rel(here)})"
        else:
            text = ""
        if form.dash_var.get() != text:
            form.dash_var.set(text)

    def _dashboard_sources(self):
        """For a dashboard: a training run (everything analysed for it), or one analysis job
        - which then sets the epoch and is the one shown for that epoch."""
        items, jobs = [], sorted(self.p.jobs(self.ws_name), key=form_autofill.job_num, reverse=True)

        def base_of(path):
            path = path.rstrip(os.sep)
            j = next((x for x in jobs if x.get("stage") and x["stage"].get("kind") != "view"
                      and x["stage"]["dst"].rstrip(os.sep) == path), None)
            return j["stage"]["src"] if j else path

        def choose(j, epoch):
            def then():
                self._dash_prefer = j["id"] if j else None
                ep = next((f for f in self.current.fields if f.is_epoch), None)
                if ep is not None and epoch:
                    ep.enabled.set(True)
                    ep.value.set(str(epoch))
                self._refresh()
            return then
        for j in jobs:
            if j["status"] in shared_defs.DEAD or (self.edit is not None and j["id"] == self.edit["id"]):
                continue
            if j["cmd"] in form_autofill.TRAIN_CMDS and j["cmd"] not in form_autofill.HOMO_TRAIN_CMDS and form_links._job_outdir(j):
                items.append((f"{form_autofill.job_tag(j)} [{j['status']}]  →  training run (all its "
                              f"analyses)", form_links._job_outdir(j), choose(None, None), None))
            elif j.get("stage") and j["stage"].get("kind") != "view":
                e = j["stage"]["epoch"]
                items.append((f"{form_autofill.job_tag(j)} [{j['status']}]  →  analysis of epoch {e}",
                              j["stage"]["src"], choose(j, e), j["id"]))
            elif j["cmd"] in ("analyze_landscape", "analyze_landscape_full") and \
                    form_autofill._job_value(j, "workdir"):
                e = form_autofill._job_value(j, "epoch")
                items.append((f"{form_autofill.job_tag(j)} [{j['status']}]  →  landscape of epoch {e}",
                              base_of(form_autofill._job_value(j, "workdir")), choose(j, e), j["id"]))
        return items

    def _training_folders(self):
        items = []
        for j in sorted(self.p.jobs(self.ws_name), key=form_autofill.job_num, reverse=True):
            if self.edit is not None and j["id"] == self.edit["id"]:
                continue
            if job_staging.analysis_stage(j) and self.current is not None and \
                    self.current.cmd in form_autofill.ALL_EPOCH_CMDS | {"clean"}:
                continue
            if job_staging.analysis_stage(j):
                # analyze itself only needs an analyze job's folder if the training folder it
                # came from is gone (its files are hard links, so they survive a deletion);
                # otherwise the training folder gives the same epoch, and every other one
                if self.current is not None and self.current.cmd in job_staging.STAGED_CMDS and \
                        os.path.isdir(j["stage"]["src"]):
                    continue
                path = j["stage"]["dst"]
                note = f"  (epoch {j['stage']['epoch']})"
            elif j["cmd"] in form_autofill.TRAIN_CMDS and form_links._job_outdir(j):
                if j["cmd"] in form_autofill.HOMO_TRAIN_CMDS and self.current is not None and \
                        self.current.cmd in form_autofill.Z_CMDS:
                    continue  # no latent space to analyse
                path, note = form_links._job_outdir(j), ""
            else:
                continue
            items.append((f"{form_autofill.job_tag(j)} [{j['status']}]  →  {self._rel(path)}{note}", path))
        return items

    def _refresh(self):
        if getattr(self, "_pending", False):
            return
        self._pending = True
        self.after_idle(self._do_refresh)

    def _do_refresh(self):
        self._pending = False
        if self.current is None or not self.winfo_exists():
            return
        cmd = self.current.cmd
        where = (f"# outputs go in the workspace folder {self._outdir(cmd)}\n"
                 f"# log: {self._jobdir(cmd)}/job.log" if cmd in shared_defs.SHARED_OUTPUT_CMDS
                 else f"# job folder: {self._jobdir(cmd)}")
        if cmd in shared_defs.IMPORT_CMDS:
            prog = "cryoSPARC" if cmd.endswith("_cs") else "RELION"
            where = (f"# outputs go in the {prog} project: {self._outdir(cmd)}\n"
                     f"# job folder (log + a backup copy of the outputs): {self._jobdir(cmd)}"
                     if self.p.datadir else
                     where + f"\n# set the project's data folder (--datadir) to your {prog} "
                             f"project to write these into its {shared_defs.IMPORT_DIR_NAME} folder")
        if cmd in job_staging.STAGED_CMDS:
            wdf = next((f for f in self.current.fields if f.a.dest == "workdir"), None)
            if wdf is not None and wdf.value.get().strip():
                where += (f"\n# runs on {form_links.staged_dir(self._jobdir(cmd), wdf.value.get().strip())}"
                          f" - this epoch's weights/z, config.yaml and run.log from the "
                          f"training folder are linked in there when the job starts")
        if cmd in job_staging.DASHBOARD_CMDS:
            self._sync_dashboard_picker()
            got = self._dashboard_base(self.current)
            if got:
                parts = job_staging.view_parts(self.p, self.ws_name, got[0],
                                   [getattr(self, "_dash_prefer", None)])
                where += ("\n# the dashboard gets a folder combining the training run with: "
                          + (", ".join(f"{n} ({jid})" for n, jid in
                                       [(n, jid) for n, _, jid in parts]) or
                             "no analysis jobs yet")
                          + "\n# it starts right away (no queue slot) and opens in your "
                            "browser; press Stop when you're done with it")
        text = ui_helpers.preview_text(self.current, where)
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", text)
        self.preview.configure(state="disabled")

    def _queue(self):
        form = self.current
        if form is None:
            return
        uses_gpu = gpu_monitor.gpu_capable(form.pkg, form.cmd)
        slurm = self._slurm_choice(uses_gpu)
        gpus = self.selected_gpus() if uses_gpu and slurm is None else []
        if slurm and slurm["gpus"] > 1:
            gpus = ["auto"] * slurm["gpus"]  # only to switch on --multigpu below
        if len(gpus) > 1:
            mg = next((f for f in form.fields if f.a.dest == "multigpu"), None)
            if mg is not None:
                mg.enabled.set(True)
        args, errors, _, _ = form.argv()
        if errors:
            messagebox.showwarning("Missing or invalid values", "\n".join(errors), parent=self)
            return
        if slurm:
            gpus = []
            # everything the job reads and writes must be visible from the node it runs on
            paths = [self.p.root] + [t for t in args if t.startswith(os.sep)]
            warn = storage_checks.unacknowledged(self.p, storage_checks.slurm_path_warnings(paths))
            if warn:
                if not messagebox.askyesno(
                        "SLURM jobs may not see these files",
                        "This job will run on another node, but:\n\n"
                        + "\n\n".join(t for _, t in warn) + "\n\nIf SLURM runs jobs on this "
                        "same machine that is fine; otherwise the job fails. Keep projects and "
                        "data on storage every node sees.\n\nSubmit it anyway? (You won't be "
                        "asked again about these places in this project.)",
                        icon="warning", parent=self):
                    return
                storage_checks.acknowledge(self.p, warn)
        if self.edit is not None:
            self._save_edit(form, uses_gpu, gpus, slurm)
            return
        jid = self.p.take_id()
        if jid != self.planned:  # another job was queued while this dialog was open
            form.retarget(self._outdir(form.cmd), self.p.out_dir(self.ws_name, jid, form.cmd))
            form.retarget(self._jobdir(form.cmd), self.p.job_dir(self.ws_name, jid, form.cmd))
            self.planned = jid
        form_autofill.name_after_job(form, jid, self.nickname.get(), self._clone_nick)
        taken, renamed = form_autofill.taken_names(self.p, self.ws_name), []
        for f in form.output_fields:  # last check that nothing gets overwritten
            v = f.value.get().strip()
            if getattr(f, "epoch_named", False):
                continue  # in this job's own folder, and later jobs rely on the exact name
            if f.enabled.get() and v:
                nv = form_autofill.uniquify(v, taken)
                if nv != v:
                    f.value.set(nv)
                    renamed.append(f"{os.path.basename(v)}  ->  {os.path.basename(nv)}")
                taken.add(os.path.basename(nv.rstrip(os.sep)))
        args, _, _, _ = form.argv()
        jobdir = self.p.job_dir(self.ws_name, jid, form.cmd)
        argv = [form.prog, form.cmd] + args
        outputs = {f.title: f.value.get().strip() for f in form.output_fields
                   if f.enabled.get() and f.value.get().strip()}
        stage = self._staging(form, jobdir, argv, outputs)
        csg = self._csg(form, jobdir, outputs)
        produces = form_autofill.job_produces
        needs = argv[2:] + ([stage["src"]] if stage else [])  # incl. the training folder
        if stage and stage.get("kind") == "view":
            needs += [src for _, src, _ in job_staging.view_parts(self.p, self.ws_name, stage["src"])]
        deps = sorted({j["id"] for j in self.p.jobs() if any(produces(j, t) for t in needs)},
                      key=lambda s: int(s[1:]))
        job = {"id": jid, "workspace": self.ws_name, "prog": form.prog, "pkg": form.pkg,
               "cmd": form.cmd, "argv": argv, "fields": form.state(), "outputs": outputs,
               "jobdir": jobdir, "outdir": self.p.out_dir(self.ws_name, jid, form.cmd),
               "deps": deps, "inputs": list(deps),
               "uses_gpu": uses_gpu, "gpu": ",".join(gpus), "stage": stage,
               "slurm": slurm,
               "nickname": self.nickname.get().strip(), "csg": csg,
               "run_dir": self._run_dir(form.cmd),
               "status": "queued", "queued": project_files.now(), "order": time.time(),
               "started": None, "ended": None, "pid": None, "exit_code": None}
        if job["outdir"] != jobdir:  # e.g. <datadir>/cryoDRGN_import_particles/J35_write_cs
            try:
                os.makedirs(job["outdir"], exist_ok=True)
            except OSError as e:
                messagebox.showerror("Can't write there",
                                     f"Could not make {job['outdir']}:\n{e.strerror}\n\nThe "
                                     "data folder (--datadir) of this project must be writable "
                                     "for you.", parent=self)
                return
        os.makedirs(jobdir, exist_ok=True)
        self.p.d["jobs"].append(job)
        self.p.save()
        self.app.after_queue(self.p, job)
        self.destroy()
        if renamed:
            messagebox.showinfo("Renamed to avoid overwriting",
                                "These outputs already existed, so new names were used:\n\n"
                                + "\n".join(renamed), parent=self.app)

    def _run_dir(self, cmd):
        if cmd in shared_defs.RUN_IN_DATADIR and self.p.datadir:
            return self.p.datadir
        if cmd in shared_defs.RUN_IN_WORKSPACE:
            return self.p.ws_dir(self.ws_name)
        return None

    @staticmethod
    def _csg(form, jobdir, outputs):
        """filter_cs/write_cs with the .csg box ticked: what the job hands to --make-csg."""
        if getattr(form, "make_csg", None) is None or not form.make_csg.get():
            return None
        vals = {f.a.dest: f.value.get().strip() for f in form.fields}
        src, out = vals.get("particles", ""), vals.get("output", "")
        if not (src.endswith(".cs") and out.endswith(".cs")):
            return None
        src, out = (v if os.path.isabs(v) else os.path.join(jobdir, v) for v in (src, out))
        outputs["cryoSPARC .csg"] = form_autofill.csg_paths(out)[0]
        return {"in": src, "out": out}

    def _save_edit(self, form, uses_gpu, gpus, slurm=None):
        j = self.edit
        if not form_autofill.editable(j):
            messagebox.showerror("Job already started",
                                 f"{j['id']} is {j['status']} and can no longer be edited. Use "
                                 "Clone… to make an edited copy.", parent=self)
            return
        form_autofill.name_after_job(form, j["id"], self.nickname.get(), j.get("nickname", ""))
        taken, renamed = form_autofill.taken_names(self.p, self.ws_name, exclude=j["id"]), []
        for f in form.output_fields:
            v = f.value.get().strip()
            if getattr(f, "epoch_named", False):
                continue  # in this job's own folder, and later jobs rely on the exact name
            if f.enabled.get() and v:
                nv = form_autofill.uniquify(v, taken) if v not in j.get("outputs", {}).values() else v
                if nv != v:
                    f.value.set(nv)
                    renamed.append(f"{os.path.basename(v)}  ->  {os.path.basename(nv)}")
                taken.add(os.path.basename(nv.rstrip(os.sep)))
        args, _, _, _ = form.argv()
        argv = [form.prog, form.cmd] + args
        outputs = {f.title: f.value.get().strip() for f in form.output_fields
                   if f.enabled.get() and f.value.get().strip()}
        stage = self._staging(form, j["jobdir"], argv, outputs)
        j["csg"] = self._csg(form, j["jobdir"], outputs)

        produces = form_autofill.job_produces
        deps = sorted({x["id"] for x in self.p.jobs() if x["id"] != j["id"]
                       and any(produces(x, t) for t in argv[2:] + ([stage["src"]] if stage
                                                                     else []))},
                      key=lambda s: int(s[1:]))
        # later jobs that use this job's outputs follow a renamed output
        moved = {old: outputs[k] for k, old in j.get("outputs", {}).items()
                 if k in outputs and outputs[k] != old}
        followers = []
        for x in self.p.jobs():
            if x is j or not form_autofill.editable(x) or not moved:
                continue
            hit = False
            for old, new in moved.items():
                st_ = x.get("stage") or {}
                in_stage = isinstance(st_.get("src"), str) and old in st_["src"]
                in_fields = any(isinstance(v.get("value"), str) and old in v["value"]
                                for v in (x.get("fields") or {}).values())
                if any(old in t for t in x["argv"]) or in_stage or in_fields:
                    x["argv"] = [t.replace(old, new) for t in x["argv"]]
                    for st in x.get("fields", {}).values():
                        if isinstance(st.get("value"), str):
                            st["value"] = st["value"].replace(old, new)
                    if in_stage:  # e.g. an analyze job's training folder
                        st_["src"] = st_["src"].replace(old, new)
                    hit = True
            if hit:
                followers.append(x["id"])
        lost = [x["id"] for x in self.p.jobs() if x is not j and j["id"] in x.get("deps", [])
                and not any(produces({"jobdir": j["jobdir"], "outputs": outputs}, t)
                            for t in x["argv"][2:] + ([x["stage"]["src"]] if
                                                      (x.get("stage") or {}).get("src")
                                                      else []))]
        status = "queued" if j["status"] in ("blocked", "killed") else j["status"]
        j.update(argv=argv, fields=form.state(), outputs=outputs, deps=deps,
                 inputs=list(deps), stage=stage,
                 nickname=self.nickname.get().strip(),
                 uses_gpu=uses_gpu, gpu=",".join(gpus), status=status, ended=None,
                 gpu_assigned=None, gpu_claims=None, edited=project_files.now(), slurm=slurm,
                 slurm_id=None, slurm_state=None)
        j.pop("editing", None)
        self.p.save()
        self.app.after_queue(self.p, j)
        self.app._update_info()
        self.destroy()
        notes = []
        if renamed:
            notes.append("Renamed to avoid overwriting:\n" + "\n".join(renamed))
        if followers:
            notes.append(f"Updated {', '.join(followers)} to use the new output name(s).")
        if lost:
            notes.append(f"Note: {', '.join(lost)} still point to outputs this job no longer "
                         "makes; edit them too.")
        if notes:
            messagebox.showinfo(f"{j['id']} updated", "\n\n".join(notes), parent=self.app)
