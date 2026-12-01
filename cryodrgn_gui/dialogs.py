"""Small dialogs: forms and SLURM settings."""

import os

import tkinter as tk
from tkinter import messagebox, ttk

from . import gpu_monitor, slurm_jobs, widgets, ui_helpers


class FormDialog(widgets.ReleasingToplevel):
    """Small modal dialog. rows: (key, label, kind, editable[, start]) with kind
    text|dir|file; start: the folder its Browse... opens at, or a function of the values
    typed so far that gives it."""

    def __init__(self, master, title, rows, values, note=""):
        super().__init__(master)
        self.title(title)
        self.transient(master)
        self.result = None
        self.vars = {}
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        r = 0
        if note:
            widgets.autowrap(ttk.Label(body, text=note, style="Help.TLabel", justify="left"),
                     minimum=200).grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
            r = 1
        self.starts = {}
        for row in rows:
            key, label, kind, editable = row[:4]
            self.starts[key] = row[4] if len(row) > 4 else None
            v = self.vars[key] = tk.StringVar(value=values.get(key, "") or "")
            ttk.Label(body, text=label).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Entry(body, textvariable=v, width=44,
                      state="normal" if editable else "readonly").grid(
                row=r, column=1, sticky="ew", padx=6)
            if kind in ("dir", "file") and editable:
                ttk.Button(body, text="Browse…",
                           command=lambda v=v, k=kind, key=key: self._browse(v, k, key)
                           ).grid(row=r, column=2)
            r += 1
        btns = ttk.Frame(body)
        btns.grid(row=r, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="OK", style="Accent.TButton", command=self._ok).pack(
            side="right", padx=6)
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()  # can't be shrunk so far that OK/Cancel are cut off
        self.minsize(320, self.winfo_reqheight())
        self.grab_set()
        self.wait_window()

    def _browse(self, var, kind, key=None):
        start = self.starts.get(key)
        if callable(start):
            start = start({k: v.get().strip() for k, v in self.vars.items()})
        if not start or not os.path.isdir(start):  # else near what is typed in
            cur = os.path.expanduser(var.get().strip())
            start = cur if os.path.isdir(cur) else os.path.dirname(cur) or os.getcwd()
        if not os.path.isdir(start):
            start = os.getcwd()
        got = widgets.browse(self, "dir" if kind == "dir" else "file", start,
                     exts=None if kind == "dir" else (".mrcs", ".star", ".cs", ".txt", ".pkl"))
        if got:
            var.set(got[0])

    def _ok(self):
        self.result = {k: v.get().strip() for k, v in self.vars.items()}
        self.destroy()


class SlurmDialog(widgets.ReleasingToplevel):
    """Each person's own SLURM settings: the #SBATCH options their GPU jobs are submitted with."""
    FIELDS = (  # key, label, hint
        ("nodes", "Nodes (-N)", "cryoDRGN runs on one node: 1"),
        ("ntasks", "Tasks (-n)", "cryoDRGN is a single program: 1 (use CPUs per task for threads)"),
        ("cpus", "CPUs per task (--cpus-per-task)", "threads for loading images, e.g. 8"),
        ("ntasks_per_node", "Tasks per node (--ntasks-per-node)", "usually empty"),
        ("ntasks_per_socket", "Tasks per socket (--ntasks-per-socket)", "usually empty"),
        ("mem", "Memory (--mem)", "e.g. 50GB; empty: the cluster's default"),
        ("partition", "Partition (-p)", "the queue with GPU nodes, e.g. gpu"),
        ("cpu_partition", "Partition for CPU jobs", "for CPU commands sent to SLURM, e.g. "
         "cpu or general; empty: the same as above"),
        ("account", "Account (--account)", "the allocation to charge, if your cluster needs one"),
        ("qos", "QOS (--qos)", "only if your cluster uses them"),
        ("gpu_request", "How to ask for GPUs", "{n} becomes the number of GPUs: --gres=gpu:{n}, "
         "--gres=gpu:a100:{n}, --gpus={n} ..."),
        ("gpus", "GPUs per job", "default for new jobs; each job can change it"),
        ("time", "Time limit (-t)", "e.g. 24:00:00 or 2-00:00:00 (days-hours:minutes:seconds)"),
        ("mail_type", "Email when (--mail-type)", "e.g. END,FAIL or ALL; empty: no email"),
        ("mail_user", "Email address (--mail-user)", ""),
        ("max_submitted", "Most jobs in SLURM at once", "how many of your GUI jobs may wait or "
         "run in SLURM together; the rest wait in the GUI's queue"))

    def __init__(self, app, on_save=None):
        super().__init__(app)
        self.app, self.on_save = app, on_save
        self.title("My SLURM settings")
        self.transient(app)
        ui_helpers.fit_geometry(self, 920, 820)
        cfg = slurm_jobs.load_slurm()
        # scrolls by the content's real height: narrowing the window wraps the help text
        # onto more lines, and the scroll bar lets you reach everything below it
        outer = self.outer = widgets.ScrollFrame(self)
        outer.pack(fill="both", expand=True)
        # the buttons: a bar fixed to the bottom of the window, outside the scrolling area,
        # so they are always visible however long the settings are (as in the job window)
        bar = ttk.Frame(self)
        bar.pack(side="bottom", fill="x", before=outer)
        ttk.Separator(bar, orient="horizontal").pack(fill="x")
        row = widgets.WrapFrame(bar, align="right", padding=(8, 6))
        row.pack(fill="x")
        row.add(ttk.Button(row, text="Read from a script…", command=self._read_script))
        row.add(ttk.Button(row, text="Show example script", command=self._example), gap=6)
        row.add(ttk.Button(row, text="Test (sbatch --test-only)", command=self._test), gap=6)
        row.add(ttk.Button(row, text="Save", style="Accent.TButton", command=self._save), gap=6)
        row.add(ttk.Button(row, text="Cancel", command=self.destroy), gap=6)
        body = ttk.Frame(outer.inner, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        tools = {t: slurm_jobs.slurm_tool(t) for t in ("sbatch", "squeue", "scancel", "sacct")}
        found = ", ".join(f"{t}: {'found' if v else 'NOT found'}" for t, v in tools.items())
        widgets.autowrap(ttk.Label(body, style="Help.TLabel", justify="left", text=(
            "Only needed on a cluster where jobs go through SLURM. A "
            "job is submitted with sbatch when you tick \"Submit to SLURM\" in its job window; "
            "these are the #SBATCH options it is submitted with (the job window can change "
            "GPUs, time, partition and account per job). Empty fields are left out, like a "
            "##SBATCH line. The GUI sets the job name (J35_train_vae), the log (the job's "
            "job.log) and the folder itself. Easiest start: Read from a script… and choose an "
            "sbatch script that already works on your cluster.\n"
            f"On this machine - {found}.  Saved for you only, in {slurm_jobs.SLURM_USER_FILE}")),
            minimum=300).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.enabled = tk.BooleanVar(value=bool(cfg["default_on"]))
        ttk.Checkbutton(body, text="Tick \"Submit to SLURM\" by default for new GPU jobs",
                        variable=self.enabled).grid(row=1, column=0, columnspan=2, sticky="w")
        self.enabled_cpu = tk.BooleanVar(value=bool(cfg["default_on_cpu"]))
        ttk.Checkbutton(body, variable=self.enabled_cpu, text="... and for CPU commands "
                        "(downsample, parse_*, filter_*, backproject_voxel ...): best when this "
                        "GUI runs on a login node").grid(row=2, column=0, columnspan=2,
                                                          sticky="w")
        self.vars = {}
        r = 3
        for key, label, hint in self.FIELDS:
            ttk.Label(body, text=label).grid(row=r, column=0, sticky="w", pady=1)
            v = self.vars[key] = tk.StringVar(value=str(cfg[key]))
            ttk.Entry(body, textvariable=v, width=36).grid(row=r, column=1, sticky="w", padx=6)
            if hint:
                widgets.autowrap(ttk.Label(body, text=hint, style="Help.TLabel", justify="left"),
                         minimum=200).grid(row=r + 1, column=1, sticky="ew", padx=6)
            r += 2
        self.texts = {}
        for key, label, hint in (
                ("extra", "Other #SBATCH options", "one per line, e.g. --constraint=a100 or "
                 "--exclusive (with or without '#SBATCH'; '##' lines are ignored)"),
                ("setup", "Setup commands", "run first in every job, e.g.\n  module load "
                 "miniforge3\n  source activate cryodrgn\nSkip 'conda init' (it edits "
                 "~/.bashrc). Often not needed: jobs call this GUI's cryoDRGN directly.")):
            ttk.Label(body, text=label).grid(row=r, column=0, sticky="nw", pady=(8, 0))
            t = self.texts[key] = tk.Text(body, height=4, width=60, font="TkFixedFont")
            t.insert("1.0", cfg[key])
            t.grid(row=r, column=1, sticky="ew", padx=6, pady=(8, 0))
            widgets.autowrap(ttk.Label(body, text=hint, style="Help.TLabel", justify="left"),
                     minimum=200).grid(row=r + 1, column=1, sticky="ew", padx=6)
            r += 2
        self.out = tk.Text(body, height=12, wrap="word", font="TkFixedFont",
                           background="#f6f6f6")
        self.out.grid(row=r, column=0, columnspan=2, sticky="nsew", pady=8)
        self._example(reveal=False)

    def values(self):
        cfg = dict(slurm_jobs.SLURM_DEFAULTS, default_on=self.enabled.get(),
                   default_on_cpu=self.enabled_cpu.get())
        for key, v in self.vars.items():
            val = v.get().strip()
            if key in ("gpus", "max_submitted"):
                try:
                    val = int(val)
                except ValueError:
                    val = slurm_jobs.SLURM_DEFAULTS[key]
            cfg[key] = val
        for key, t in self.texts.items():
            cfg[key] = t.get("1.0", "end").strip()
        return cfg

    def apply(self, changes):
        for key, val in changes.items():
            if key in self.vars:
                self.vars[key].set(str(val))
            elif key in self.texts:
                self.texts[key].delete("1.0", "end")
                self.texts[key].insert("1.0", val)

    def _show(self, text, reveal=True):
        """Put `text` in the output box; reveal: scroll the window down to it (the buttons
        that write there sit in the fixed bar, possibly far from the box)."""
        self.out.delete("1.0", "end")
        self.out.insert("1.0", text)
        if reveal:
            self.update_idletasks()
            self.outer.refresh()
            self.outer.canvas.yview_moveto(1.0)

    def _read_script(self):
        """Pick an sbatch script that works on your cluster; its settings fill the fields."""
        got = widgets.browse(self, "file", None, "Choose an sbatch script (.sh / .sbatch / .slurm)")
        if got:
            self.read_script_file(got[0])

    def read_script_file(self, path):
        try:
            with open(path, errors="replace") as fh:
                text = fh.read()
        except OSError as e:
            messagebox.showerror("Could not read the script", str(e), parent=self)
            return
        if "#SBATCH" not in text:
            messagebox.showwarning("No #SBATCH lines", f"{path}\nhas no #SBATCH lines, so "
                                   "there is nothing to read.", parent=self)
            return
        changes, notes = slurm_jobs.parse_sbatch_script(text)
        self.apply(changes)
        self._example(head=f"Read from {path} - check the fields, then Save.\n" +
                      "".join(f"  - {n}\n" for n in notes) + "\n")

    def _example(self, head="", reveal=True):
        cfg = self.values()
        fake = {"id": "J35", "cmd": "train_vae", "workspace": "W1", "uses_gpu": True,
                "jobdir": "/path/to/project/W1/J35_train_vae", "slurm": {}}
        lines = "\n".join(f"#SBATCH {ln}" for ln in slurm_jobs.sbatch_header(fake, cfg, fake["jobdir"]))
        setup = cfg["setup"].strip()
        self._show(head + "Example: the script a train_vae job (J35, workspace W1) is "
                   "submitted with\n\n"
                   f"#!/bin/bash\n{lines}\n\n" + (f"{setup}\n\n" if setup else "") +
                   "cd /path/to/project/W1/J35_train_vae && "
                   f"{gpu_monitor.resolve_exec('cryodrgn')[0]} train_vae ... >> job.log 2>&1; "
                   "echo $? > .exit_code", reveal=reveal)

    def _test(self):
        ok, msg = slurm_jobs.slurm_test(self.values())
        self._show(("SLURM would accept a job with these settings:\n\n" if ok else
                    "SLURM did not accept a job with these settings:\n\n") + msg)

    def _save(self):
        slurm_jobs.save_slurm(self.values())
        if self.on_save:
            self.on_save()
        self.destroy()
