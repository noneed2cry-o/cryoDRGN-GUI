"""Import… and Share dialogs."""

import os
import re
import shlex
import sys
import time

import tkinter as tk
from tkinter import messagebox, ttk

from . import version, locations, shared_defs, project_files, project_sharing, form_autofill, importing, form_links, widgets, ui_helpers


class ImportDialog(widgets.ReleasingToplevel):
    """Bring results made on the command line into a workspace as an (imported) job."""

    def __init__(self, app, project, ws_name, kind="files"):
        super().__init__(app)
        self.app, self.p, self.ws_name = app, project, ws_name
        self.planned = project.peek_id()
        self.title(f"Import results as job {self.planned} — {project.name} / {ws_name}")
        self.transient(app)
        ui_helpers.fit_geometry(self, 860, 560)
        self.cmds = {}  # cmd -> (prog, pkg)
        for prog, pkg, cmds in app.catalog:
            for c in cmds:
                if c not in importing.IMPORT_SKIP:
                    self.cmds.setdefault(c, (prog, pkg))
        first = [c for c in ("train_vae", "train_nn", "train_dec", "abinit", "analyze",
                             "analyze_landscape", "analyze_landscape_full", "downsample",
                             "parse_pose_csparc", "parse_ctf_csparc", "parse_pose_star",
                             "parse_ctf_star", "backproject_voxel", "eval_vol", "filter",
                             "select_clusters") if c in self.cmds]
        order = first + sorted(c for c in self.cmds if c not in first)

        outer = widgets.ScrollFrame(self)  # scrolls by the content's real height (see SlurmDialog)
        outer.pack(fill="both", expand=True)
        top = ttk.Frame(outer.inner, padding=(12, 12, 12, 0))
        top.pack(fill="x")
        ttk.Label(top, text="Import:", style="Req.TLabel").pack(side="left")
        self.kind = tk.StringVar(value=kind)
        for value, text in (("files", "Files made on the command line"),
                            ("project", "A job in another project (yours or someone else's)")):
            ttk.Radiobutton(top, text=text, value=value, variable=self.kind,
                            command=self._kind_changed).pack(side="left", padx=(8, 0))
        body = ttk.Frame(outer.inner, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        self.help_lbl = widgets.autowrap(ttk.Label(body, style="Help.TLabel", justify="left"),
                                 minimum=300)
        self.help_lbl.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 10))
        self.cl_widgets = []  # the "files made on the command line" rows
        lab = ttk.Label(body, text="Made by cryoDRGN command:", style="Req.TLabel")
        lab.grid(row=1, column=0, sticky="w")
        self.cmd = tk.StringVar(value="train_vae" if "train_vae" in self.cmds else order[0])
        cb = ttk.Combobox(body, textvariable=self.cmd, values=order, state="readonly", width=30)
        cb.grid(row=1, column=1, sticky="w", padx=6, pady=3)
        cb.bind("<<ComboboxSelected>>", lambda e: self._changed())

        lab2 = ttk.Label(body, text="Folder or file:", style="Req.TLabel")
        lab2.grid(row=2, column=0, sticky="w")
        self.src = tk.StringVar()
        ent = ttk.Entry(body, textvariable=self.src)
        ent.grid(row=2, column=1, sticky="ew", padx=6)
        b1 = ttk.Button(body, text="File…", width=7, command=lambda: self._browse(False))
        b1.grid(row=2, column=2)
        b2 = ttk.Button(body, text="Folder…", width=7, command=lambda: self._browse(True))
        b2.grid(row=2, column=3)
        self.hint = widgets.autowrap(ttk.Label(body, style="Help.TLabel", justify="left"), minimum=300)
        self.hint.grid(row=3, column=1, columnspan=3, sticky="ew", padx=6)
        self.cl_widgets = [lab, cb, lab2, ent, b1, b2, self.hint]

        # "a job in another project" rows
        pj = self.pj = ttk.Frame(body)
        pj.grid(row=1, column=0, columnspan=4, sticky="ew")
        pj.columnconfigure(1, weight=1)
        ttk.Label(pj, text="Project:", style="Req.TLabel").grid(row=0, column=0, sticky="w")
        self.sp_var = tk.StringVar()
        self.sp_cb = ttk.Combobox(pj, textvariable=self.sp_var, state="readonly", width=60)
        self.sp_cb.grid(row=0, column=1, sticky="ew", padx=6, pady=3)
        self.sp_cb.bind("<<ComboboxSelected>>", lambda e: self._project_changed())
        ttk.Button(pj, text="Browse…", command=self._browse_project).grid(row=0, column=2)
        ttk.Label(pj, text="Job:", style="Req.TLabel").grid(row=1, column=0, sticky="w")
        self.sj_var = tk.StringVar()
        self.sj_cb = ttk.Combobox(pj, textvariable=self.sj_var, state="readonly", width=60)
        self.sj_cb.grid(row=1, column=1, columnspan=2, sticky="ew", padx=6, pady=3)
        self.sj_cb.bind("<<ComboboxSelected>>", lambda e: self._job_changed())
        ttk.Label(pj, text="Also import:").grid(row=2, column=0, sticky="nw", pady=(4, 0))
        self.dep_box = ttk.Frame(pj)
        self.dep_box.grid(row=2, column=1, columnspan=2, sticky="ew", padx=6, pady=(4, 0))
        self.dep_vars = []  # [(their job, BooleanVar)]
        self.ws_fill = tk.BooleanVar(value=True)
        self.ws_fill_cb = ttk.Checkbutton(pj, variable=self.ws_fill, command=self._refresh)
        self.extra_projects = []  # picked with Browse…
        self.sp, self.sx = None, None  # the chosen project and job

        self.base_lbl = ttk.Label(body, text="Training run it belongs to:")
        self.base = tk.StringVar()
        self.base_cb = ttk.Combobox(body, textvariable=self.base, state="readonly", width=60)
        self.base_note = widgets.autowrap(ttk.Label(body, style="Help.TLabel", justify="left", text=(
            "Lets dashboards and later analyses connect it to that training run. "
            "Leave as is to keep it with the command-line training folder.")), minimum=300)
        self.ep_lbl = ttk.Label(body, text="Epoch:")
        self.epoch = tk.StringVar()
        self.ep_entry = ttk.Entry(body, textvariable=self.epoch, width=8)

        ttk.Label(body, text="How:").grid(row=7, column=0, sticky="nw", pady=(8, 0))
        self.mode = tk.StringVar(value="copy")
        mf = ttk.Frame(body)
        mf.grid(row=7, column=1, columnspan=3, sticky="w", padx=6, pady=(8, 0))
        self.rb_inplace = ttk.Radiobutton(
            mf, text="Use their files in place (nothing is copied; their files are only read)",
            value="inplace", variable=self.mode, command=self._refresh)
        self.rb_copy = ttk.Radiobutton(mf, text="Copy the files", value="copy",
                                       variable=self.mode, command=self._refresh)
        self.rb_copy.pack(anchor="w")
        ttk.Radiobutton(mf, text="Hard-link them (no extra space; same disk only, falls back "
                                 "to copying)", value="link", variable=self.mode,
                        command=self._refresh).pack(anchor="w")
        self.preview = tk.Text(body, height=7, wrap="word", font="TkFixedFont",
                               background="#f6f6f6")
        self.preview.grid(row=9, column=0, columnspan=4, sticky="nsew", pady=8)
        body.rowconfigure(9, weight=1)
        # nickname + Import / Cancel: fixed to the bottom of the window (see JobDialog)
        bar = ttk.Frame(self)
        bar.pack(side="bottom", fill="x", before=outer)
        ttk.Separator(bar, orient="horizontal").pack(fill="x")
        row = widgets.WrapFrame(bar, align="right", padding=(8, 6))
        row.pack(fill="x")
        nick_box = ttk.Frame(row)
        ttk.Label(nick_box, text="Nickname (optional):").pack(side="left")
        self.nickname = tk.StringVar()
        ttk.Entry(nick_box, textvariable=self.nickname, width=24).pack(side="left", padx=4)
        row.add(nick_box)
        row.add(ttk.Button(row, text="Import", style="Accent.TButton", command=self._import))
        row.add(ttk.Button(row, text="Cancel", command=self.destroy), gap=6)
        for v in (self.src, self.base, self.epoch, self.nickname):
            v.trace_add("write", lambda *_: self._refresh())
        self._kind_changed()

    # -- files made on the command line, or a job in another project ------------------
    HELP_FILES = ("Copies a result you made with cryoDRGN on the command line into this "
                  "workspace as a job, renamed the way this GUI names its own jobs' outputs, so "
                  "later jobs can pick it with Job… (and analyses / dashboards find it). The "
                  "original files are left untouched.")
    HELP_PROJECT = ("Brings a job from another project - someone else's (shared with you "
                    "read-only) or another of yours - into this workspace, keeping its nickname, "
                    "epoch and --ind, so you can continue from it here: later jobs pick it with "
                    "Job…, and index routing (--parent-ind / --N-orig) keeps working. Their "
                    "project and files are never changed, and their queue isn't followed: if "
                    "their job isn't finished yet, Re-queue the import here once it is.")

    def _project_mode(self):
        return self.kind.get() == "project"

    def _kind_changed(self):
        proj = self._project_mode()
        self.help_lbl.configure(text=self.HELP_PROJECT if proj else self.HELP_FILES)
        self.preview.configure(height=14 if proj else 7)  # (one entry per job it brings)
        for w in self.cl_widgets:
            w.grid_remove() if proj else w.grid()
        if proj:
            for w in (self.base_lbl, self.base_cb, self.base_note, self.ep_lbl, self.ep_entry):
                w.grid_remove()
            self.pj.grid()
            self.rb_inplace.pack(anchor="w", before=self.rb_copy)
            self.mode.set("inplace")
            self._fill_projects()
        else:
            self.pj.grid_remove()
            self.rb_inplace.pack_forget()
            if self.mode.get() == "inplace":
                self.mode.set("copy")
            self._changed()
        self._refresh()

    def _project_choices(self):
        out = list(self.app.viewing) + [q for q in self.app.projects if q is not self.p]
        return out + [q for q in self.extra_projects if all(q.path != o.path for o in out)]

    @staticmethod
    def _proj_label(q):
        return f"{q.name}  ({q.owner or '?'})  —  {q.root}"

    def _fill_projects(self):
        qs = self._project_choices()
        self.sp_cb.configure(values=[self._proj_label(q) for q in qs])
        if self.sp is None and qs:
            self.sp_var.set(self._proj_label(qs[0]))
            self._project_changed()

    def _browse_project(self):
        got = widgets.browse(self, "dir", title="Choose the project's folder")
        if not got:
            return
        try:
            q = project_files.Project.load(got[0])
        except ValueError:
            messagebox.showerror("Not a project", f"No project file (*{shared_defs.PROJECT_FILE}) can be "
                                 f"read in\n{got[0]}\n\nIf it is someone else's, ask them to "
                                 "right-click it in their list > Share read-only with group…",
                                 parent=self)
            return
        if q.path == self.p.path:
            messagebox.showinfo("Same project", "That is this project.", parent=self)
            return
        q.read_only = q.owner not in (None, locations.USER) or q.read_only
        if all(o.path != q.path for o in self._project_choices()):
            self.extra_projects.append(q)
        self.sp_cb.configure(values=[self._proj_label(o) for o in self._project_choices()])
        self.sp_var.set(self._proj_label(q))
        self._project_changed()

    def _project_changed(self):
        lab = self.sp_var.get()
        self.sp = next((q for q in self._project_choices() if self._proj_label(q) == lab), None)
        jobs = importing.importable_jobs(self.sp) if self.sp else []
        self.sj_cb.configure(values=[self._job_label(x) for x in jobs])
        self.sx = None
        self.sj_var.set("")
        self._job_changed()

    @staticmethod
    def _job_label(x):
        return f"{form_autofill.job_tag(x)}   [{x['workspace']}]   {x['status']}"

    def _job_changed(self):
        lab = self.sj_var.get()
        self.sx = next((x for x in (importing.importable_jobs(self.sp) if self.sp else [])
                        if self._job_label(x) == lab), None)
        for w in self.dep_box.winfo_children():
            w.destroy()
        self.dep_vars = []
        if self.sx is None:
            ttk.Label(self.dep_box, text="(choose a job)", style="Help.TLabel").pack(anchor="w")
        else:
            self.nickname.set(self.sx.get("nickname") or "")
            for x in importing.built_from(self.sp, self.sx["id"]):
                v = tk.BooleanVar(value=True)
                ttk.Checkbutton(self.dep_box, variable=v, command=self._refresh,
                                text=f"{self._job_label(x)}  (it was built from this)").pack(
                    anchor="w")
                self.dep_vars.append((x, v))
            if not self.dep_vars:
                ttk.Label(self.dep_box, style="Help.TLabel",
                          text="(nothing else: it doesn't use another job's files)").pack(
                    anchor="w")
        theirs = self._their_ws()
        mine = self.p.ws(self.ws_name) or {}
        if theirs and theirs.get("particles") and not mine.get("particles"):
            self.ws_fill_cb.configure(text=(
                f"Also use their workspace's particles / poses / CTF settings here (this "
                f"workspace has none yet): {os.path.basename(theirs['particles'])}"))
            self.ws_fill_cb.grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))
        else:
            self.ws_fill_cb.grid_remove()
        self._refresh()

    def _their_ws(self):
        return self.sp.ws(self.sx["workspace"]) if self.sp and self.sx else None

    def _plan_project(self):
        picks = [x for x, v in self.dep_vars if v.get()] + [self.sx]
        return importing.plan_from_project(self.p, self.ws_name, self.sp, picks, self.mode.get(),
                                 {self.sx["id"]: self.nickname.get().strip()})

    def _project_problems(self):
        if self.sp is None:
            return "Choose the project (Browse… for one that isn't in your list)."
        if self.sx is None:
            return "Choose the job to import."
        if self.mode.get() != "inplace":
            what = importing._source_path(self.sx)
            if not what or not os.path.exists(what):
                return (f"{what or 'Its output'} can't be read from here, so it can't be copied "
                        "(not made yet, or not shared with you).")
        return None

    def _project_notes(self):
        notes = []
        for x in [x for x, v in self.dep_vars if v.get()] + [self.sx]:
            if x["status"] != "done":
                notes.append(f"{x['id']} is {x['status']} in their project: its files may not "
                             "be complete yet.")
        a, b = self.sp.datadir, self.p.datadir
        if a and os.path.realpath(a) != os.path.realpath(b or "/@@"):
            notes.append(f"Their data folder is {a}; this project's is {b or '(not set)'}. Jobs "
                         "that write files for RELION / cryoSPARC (filter_star, write_cs, ...) "
                         "need the data folder their particles came from: Edit project… to "
                         "use the same one.")
        return notes

    # which training runs an analysis can belong to
    def _train_jobs(self):
        return [j for j in sorted(self.p.jobs(self.ws_name), key=form_autofill.job_num, reverse=True)
                if j["cmd"] in form_autofill.TRAIN_CMDS and form_links._job_outdir(j)]

    def _changed(self):
        if self._project_mode():
            return
        cmd = self.cmd.get()
        self.hint.configure(text="Choose " + importing.import_hint(cmd) + ".")
        analysis = cmd in ("analyze", "analyze_landscape", "analyze_landscape_full")
        for w, r, c, kw in ((self.base_lbl, 4, 0, {}), (self.base_cb, 4, 1, {"columnspan": 3}),
                            (self.base_note, 5, 1, {"columnspan": 3}),
                            (self.ep_lbl, 6, 0, {}), (self.ep_entry, 6, 1, {})):
            if analysis:
                w.grid(row=r, column=c, sticky="w" if w is not self.base_note else "ew",
                       padx=6 if c else 0, pady=2, **kw)
            else:
                w.grid_remove()
        self._guess()
        self._refresh()

    def _browse(self, folder):
        cur = os.path.expanduser(self.src.get().strip())
        start = cur if os.path.isdir(cur) else os.path.dirname(cur) or None
        got = widgets.browse(self, "dir" if folder else "file",
                     start if start and os.path.isdir(start) else None, "Import from")
        if got:
            self.src.set(got[0])
            self._guess()

    def _guess(self):
        """Fill the epoch and training run from the chosen folder when they can be told."""
        cmd, src = self.cmd.get(), self.src.get().strip().rstrip(os.sep)
        if cmd not in ("analyze", "analyze_landscape", "analyze_landscape_full"):
            return
        e = importing.epoch_from_name(src, "analyze") or importing.epoch_from_name(src, "landscape") or \
            importing.epoch_from_name(os.path.dirname(src), "landscape")
        if e:
            self.epoch.set(e)
        keep = "(the command-line training folder)"
        labels = [keep] + [f"{form_autofill.job_tag(j)}  →  {self._rel(form_links._job_outdir(j))}"
                           for j in self._train_jobs()]
        self.base_cb.configure(values=labels)
        parent = os.path.dirname(src) if cmd != "analyze_landscape_full" else \
            os.path.dirname(os.path.dirname(src))
        match = next((lab for lab, j in zip(labels[1:], self._train_jobs())
                      if os.path.abspath(parent) in (os.path.abspath(form_links._job_outdir(j)),
                                                     (j.get("imported") or {}).get("src"))),
                     None)
        if match or not self.base.get():
            self.base.set(match or keep)

    def _rel(self, path):
        where = os.path.relpath(path.rstrip(os.sep), self.p.ws_dir(self.ws_name))
        return path if where.startswith("..") else where

    def _base_path(self):
        lab = self.base.get()
        for l2, j in zip([f"{form_autofill.job_tag(j)}  →  {self._rel(form_links._job_outdir(j))}"
                          for j in self._train_jobs()], self._train_jobs()):
            if l2 == lab:
                return form_links._job_outdir(j)
        return ""

    def _plan(self):
        src = self.src.get().strip()
        if not src:
            return None
        return importing.import_plan(self.p, self.ws_name, self.planned, self.cmd.get(), src,
                           self._base_path(), self.epoch.get().strip(),
                           self.nickname.get().strip())

    def _problems(self):
        if self._project_mode():
            return self._project_problems()
        cmd, src = self.cmd.get(), os.path.expanduser(self.src.get().strip())
        if not src:
            return "Choose the folder or file to import."
        if not os.path.exists(src):
            return f"{src} does not exist."
        isdir = os.path.isdir(src)
        if cmd in form_autofill.TRAIN_CMDS:
            if not isdir:
                return "A training run is imported as its whole output folder."
            names = os.listdir(src)
            if not any(re.fullmatch(r"weights(\.\d+)?\.pkl", n) for n in names):
                return "That folder has no weights.N.pkl - is it a training output folder?"
        elif cmd in ("analyze", "analyze_landscape", "analyze_landscape_full"):
            if not isdir:
                return "Analysis results are imported as their folder."
            if not self.epoch.get().strip().isdigit():
                return "Enter the epoch this analysis is for."
        elif cmd in form_autofill.POSE_CMDS | form_autofill.CTF_CMDS and not src.endswith(".pkl"):
            return "Pose / CTF results are a .pkl file."
        elif cmd == "downsample":
            if isdir or not src.lower().endswith((".mrcs", ".mrc", ".star", ".cs", ".txt")):
                return "Downsampled particles are a .mrcs stack, or a .star / .cs / .txt file."
            if src.lower().endswith((".star", ".cs", ".txt")):
                full_src = os.path.abspath(src)
                base, stacks = importing.particle_stacks(full_src, (self.p.datadir,) if self.p.datadir
                                               else ())
                if not stacks:
                    return f"No image stacks are named in {os.path.basename(src)}."
                missing = [n for n, full in stacks if not os.path.isfile(full)]
                if missing:
                    return (f"{len(missing)} of the {len(stacks)} image stacks it names can't be "
                            f"found (looked in {base} and the folders above), e.g. "
                            f"{missing[0]}. Set the project's data folder to where they are.")
                if src.lower().endswith(".txt") and any(
                        importing.stack_copy_name(n) != os.path.normpath(n) for n, _ in stacks
                        if not os.path.isabs(n)):
                    return ("The .txt names stacks outside its own folder (../); import a "
                            ".txt whose stacks are in or below its folder.")
                dsts = [importing.stack_copy_name(n) for n, _ in stacks]
                dsts = [d for d in dsts if d]
                if len(set(dsts)) != len(dsts):
                    return ("Two of the stacks it names would get the same name in the "
                            "workspace; they can't both be imported.")
        return None

    def _refresh(self):
        if not hasattr(self, "preview"):
            return  # (still being built)
        if self._project_mode():
            return self._refresh_project()
        plan, err = (self._plan() if os.path.exists(os.path.expanduser(
            self.src.get().strip() or "@@")) else None), self._problems()
        lines = []
        if err:
            lines.append("! " + err)
        if plan:
            lines += [f"job {self.planned} {self.cmd.get()} (imported)",
                      f"job folder: {plan['jobdir']}"]
            for a, b in plan["copies"][:12]:
                lines.append(f"{a}\n    -> {b}")
            if len(plan["copies"]) > 12:
                lines.append(f"... and {len(plan['copies']) - 12} more files")
        self._show_preview(lines)

    def _show_preview(self, lines):
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", "\n".join(lines))
        self.preview.configure(state="disabled")

    def _refresh_project(self):
        err, lines = self._project_problems(), []
        if err:
            lines.append("! " + err)
        if self.sp is not None and self.sx is not None:
            lines += ["! " + n for n in self._project_notes()]
            lines.append(f"From {self.sp.owner or '?'}'s project {self.sp.name}:")
            for job, spec in self._plan_project():
                fr = job["imported"]["from"]
                how = {"inplace": "in place", "copy": "copied", "link": "hard-linked"}[
                    job["imported"]["mode"]]
                lines.append(f"job {job['id']} {job['cmd']} (imported, {how})  <-  their "
                             f"{fr['job']}" + (f' "{job["nickname"]}"' if job["nickname"]
                                               else ""))
                if job["imported"]["mode"] == "inplace":
                    for path in spec["check"][:3]:
                        lines.append(f"    uses {path}")
                else:
                    for a, b in spec["copies"][:4]:
                        lines.append(f"    {a}\n      -> {b}")
                    if len(spec["copies"]) > 4:
                        lines.append(f"    ... and {len(spec['copies']) - 4} more files")
        self._show_preview(lines)

    def _import_project(self):
        notes = self._project_notes()
        if notes and not messagebox.askyesno("Import anyway?", "\n\n".join(notes)
                                             + "\n\nImport anyway?", parent=self):
            return
        planned = self._plan_project()
        theirs = self._their_ws()
        if self.ws_fill.get() and self.ws_fill_cb.winfo_ismapped() and theirs:
            w = self.p.ws(self.ws_name)
            for k in ("particles", "poses", "ctf"):
                if not w.get(k) and theirs.get(k):
                    w[k] = theirs[k]
        importing.add_planned(self.p, planned)
        self.app.after_queue(self.p, planned[-1][0])
        self.destroy()

    def _import(self):
        err = self._problems()
        if err:
            messagebox.showwarning("Can't import yet", err, parent=self)
            return
        if self._project_mode():
            return self._import_project()
        cmd = self.cmd.get()
        jid = self.p.take_id()
        self.planned = jid
        plan = self._plan()
        prog, pkg = self.cmds[cmd]
        src = os.path.abspath(os.path.expanduser(self.src.get().strip())).rstrip(os.sep)
        os.makedirs(plan["jobdir"], exist_ok=True)
        spec = os.path.join(plan["jobdir"], "import.json")
        project_files.write_json(spec, {"src": src, "cmd": cmd, "mode": self.mode.get(),
                          "copies": plan["copies"]}, mode=0o644)
        job = {"id": jid, "workspace": self.ws_name, "prog": prog, "pkg": pkg, "cmd": cmd,
               "argv": [sys.executable, version.PROGRAM, "--import-run", spec],
               "fields": plan["fields"], "outputs": plan["outputs"], "jobdir": plan["jobdir"],
               "outdir": plan["outdir"], "deps": [], "inputs": [], "uses_gpu": False, "gpu": "",
               "stage": plan["stage"], "nickname": self.nickname.get().strip(),
               "imported": {"src": src, "mode": self.mode.get()},
               "status": "queued", "queued": project_files.now(), "order": time.time(),
               "started": None, "ended": None, "pid": None, "exit_code": None}
        self.p.d["jobs"].append(job)
        self.p.save()
        self.app.after_queue(self.p, job)
        self.destroy()


class ShareDialog(widgets.ReleasingToplevel):
    """Share a project read-only with one of your groups (see share_project)."""

    def __init__(self, app, project):
        super().__init__(app)
        self.app, self.p = app, project
        self.title(f"Share {project.name} read-only")
        self.transient(app)
        ui_helpers.fit_geometry(self, 760, 520)
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        widgets.autowrap(ttk.Label(body, style="Help.TLabel", justify="left", text=(
            "Lets the members of a group look at this project in their own cryoDRGN GUI "
            "(Open project… shows it read-only) and continue from its jobs in projects of "
            "their own (Import… > A job in another project). They can't change it, run "
            "anything in it, or write to its folder: only read permission is added. Your "
            "queue keeps running only in your GUI.")), minimum=300).grid(
            row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        ttk.Label(body, text="Group:", style="Req.TLabel").grid(row=1, column=0, sticky="w")
        groups = [g for g in project_sharing.my_groups() if g != locations.USER] or project_sharing.my_groups()
        try:
            import grp
            cur = grp.getgrgid(os.stat(project.root).st_gid).gr_name
        except (ImportError, KeyError, OSError):
            cur = ""
        self.group = tk.StringVar(value=project.d.get("shared_group") or
                                  (cur if cur in groups else groups[0] if groups else ""))
        cb = ttk.Combobox(body, textvariable=self.group, values=groups, width=24)
        cb.grid(row=1, column=1, sticky="w", padx=6, pady=3)
        cb.bind("<<ComboboxSelected>>", lambda e: self._refresh())
        self.group.trace_add("write", lambda *_: self._refresh())
        self.preview = tk.Text(body, height=12, wrap="word", font="TkFixedFont",
                               background="#f6f6f6")
        self.preview.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=8)
        body.rowconfigure(2, weight=1)
        btns = ttk.Frame(body)
        btns.grid(row=3, column=0, columnspan=2, sticky="e")
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="Share", style="Accent.TButton", command=self._share).pack(
            side="right", padx=6)
        self._refresh()

    def _refresh(self):
        g, p = self.group.get().strip(), self.p
        gid = project_sharing._gid(g)
        lines = []
        if gid is None:
            lines.append(f"! There is no group called {g or '(none)'}." if g else
                         "! Choose a group.")
        else:
            lines += [f"In {p.root} (and everything of yours in it):",
                      f"  group -> {g}, group can read (folders: enter, setgid)",
                      f"  {os.path.basename(p.path)}: readable by {g} (0640)",
                      "  nothing becomes writable for anyone else; no other folder changes",
                      f"Then tell them: Open project… > {p.root}"]
            blockers = project_sharing.share_blockers(p.root, gid)
            if blockers:
                lines += ["", f"! Members of {g} may not be able to reach it: these folders "
                              "above it don't let them pass through. Ask whoever owns them, "
                              "or run (lets others pass through, not list):"]
                for path, mine in blockers:
                    lines.append(f"    chmod o+x {shlex.quote(path)}" + ("" if mine
                                                                         else "   (not yours)"))
            if p.datadir and not project_sharing.group_can_read(p.datadir, gid):
                lines += ["", f"! The data folder {p.datadir} isn't readable by {g}: they need "
                              "it for the particles (ask its owner)."]
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", "\n".join(lines))
        self.preview.configure(state="disabled")

    def _share(self):
        g = self.group.get().strip()
        if project_sharing._gid(g) is None:
            messagebox.showwarning("Share", "Choose one of your groups.", parent=self)
            return
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            n, skipped, errors = project_sharing.share_project(self.p, g)
        except (OSError, ValueError) as e:
            self.configure(cursor="")
            messagebox.showerror("Share", str(e), parent=self)
            return
        msg = (f"{self.p.name} is shared read-only with {g} ({n} files and folders updated"
               + (f"; {skipped} that aren't yours were left alone" if skipped else "") + ").\n\n"
               f"Tell them: Open project… > {self.p.root}\n\nNew jobs' files are readable by "
               f"{g} too. Right-click the project > Stop sharing… to undo.")
        if errors:
            msg += "\n\nCould not change:\n" + "\n".join(errors[:10]) + \
                (f"\n... and {len(errors) - 10} more" if len(errors) > 10 else "")
        messagebox.showinfo("Shared", msg, parent=self.app)
        self.app._update_info()
        self.destroy()
