"""The main window."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime

import tkinter as tk
from tkinter import messagebox, ttk

import cryodrgn

from . import version, locations, shared_defs, command_forms, gpu_monitor, slurm_jobs, storage_checks, project_files, project_locks, project_sharing, job_staging, dashboards, scheduler, form_autofill, importing, memory, widgets, ui_helpers, dialogs, import_dialogs, job_dialog


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"cryoDRGN GUI {version.GUI_VERSION}  (using cryoDRGN {cryodrgn.__version__})")
        ui_helpers.fit_geometry(self, 1380, 900)
        ui_helpers.style_app(self)

        scheduler.stop_background_runner()  # the GUI takes over the queue; jobs keep running
        slurm_jobs._SLURM_BG[0] = True  # squeue / sacct in the background: the window never waits on them
        self.projects, self.locked = [], []  # locked: [(Project, holder info)]
        self.viewing = []  # other people's projects, shown read-only
        for p in project_files.load_projects():
            if p.owner and p.owner != locations.USER:
                p.read_only = True
                self.viewing.append(p)
                continue
            holder = project_locks.lock_holder(p)
            if holder:
                self.locked.append((p, holder))
            else:
                project_locks.claim_lock(p, "gui")
                self.projects.append(p)
        for p in self.projects:  # an edit window left open by a crashed GUI
            if any(j.pop("editing", None) for j in p.jobs()):
                p.save()
        self._last_touch = time.time()
        self.settings = project_files.load_settings()
        self.sched = scheduler.Scheduler(self.projects)
        self.catalog = command_forms.discover_commands()
        # slow work off the main thread: GPU status, and loading cryoDRGN's commands
        # (started just after the window appears, so opening the GUI stays quick)
        self.after(300, gpu_monitor.start_smi_thread)
        self.after(600, lambda: command_forms.start_loader(self.catalog))
        self.sel_project, self.sel_ws = None, None
        self._log_state = (None, None, -1)  # (log file, job status, bytes shown)
        self._browser_started = set()  # dashboard jobs whose browser has been started
        self._idle_left = {}    # job folder -> seconds before an unused dashboard stops
        self._idle_warned = set()
        self._idle_checked = 0.0

        # The whole window scrolls (bar on the far right) once it is too short to show the
        # toolbars, the job buttons and a usable table + log; taller than that, it just fits.
        self.outer = widgets.ScrollFrame(self, min_height=lambda: self._min_content_height())
        self.outer.pack(fill="both", expand=True)
        content = self.outer.inner

        # toolbar
        self.tool_buttons = {}
        tb = self.toolbar1 = widgets.WrapFrame(content, padding=(6, 6, 6, 0))
        tb.pack(fill="x")
        for text, cmd in (("New project…", self.new_project),
                          ("Open project…", self.open_project),
                          ("Edit project…", self.edit_project),
                          ("New workspace…", self.new_workspace),
                          ("Edit workspace…", self.edit_workspace),
                          ("Remove from list…", self.remove_tree_item),
                          ("SLURM settings…", self.slurm_settings)):
            self.tool_buttons[text] = tb.add(ttk.Button(tb, text=text, command=cmd))
        tb = self.toolbar2 = widgets.WrapFrame(content, align="right", padding=(6, 0, 6, 2))
        tb.pack(fill="x")
        self.queue_lbl = tb.add(ttk.Label(tb, text=""))
        self.pause_btn = tb.add(ttk.Button(tb, command=self.toggle_pause, width=14))
        self.max_par = tk.IntVar(value=self.settings["max_parallel"])
        self.per_gpu = tk.IntVar(value=self.settings["per_gpu"])
        for label, var, top in (("Jobs at once:", self.max_par, 32),
                                ("Jobs per GPU:", self.per_gpu, 8)):
            box = ttk.Frame(tb)
            ttk.Label(box, text=label).pack(side="left")
            sp = ttk.Spinbox(box, from_=1, to=top, width=3, textvariable=var,
                             command=self._save_settings)
            sp.pack(side="left", padx=(2, 0))
            sp.bind("<FocusOut>", lambda e: self._save_settings())
            tb.add(box, gap=8)
        self.ext_var = tk.BooleanVar(value=self.settings["respect_external"])
        tb.add(ttk.Checkbutton(tb, text="Avoid GPUs others are using", variable=self.ext_var,
                               command=self._save_settings), gap=8)
        # jobs at lower CPU priority (the desktop and this window stay responsive when every
        # core is busy); jobs whose data won't fit in free memory wait for our other jobs
        self.nice_var = tk.BooleanVar(value=self.settings["job_nice"])
        tb.add(ttk.Checkbutton(tb, text="Lower CPU priority for jobs", variable=self.nice_var,
                               command=self._save_settings), gap=8)
        self.mem_var = tk.BooleanVar(value=self.settings["memory_check"])
        tb.add(ttk.Checkbutton(tb, text="Wait for free memory", variable=self.mem_var,
                               command=self._save_settings), gap=8)
        box = ttk.Frame(tb)  # text size in %, changed live (also Ctrl + / Ctrl - / Ctrl 0)
        ttk.Label(box, text="Text size:").pack(side="left")
        ttk.Button(box, text="−", width=2, command=lambda: self._rescale(-0.1)).pack(
            side="left", padx=(2, 0))
        self.scale_var = tk.StringVar()  # type a percentage (Enter), or use - / +
        ent = ttk.Entry(box, textvariable=self.scale_var, width=6, justify="center")
        ent.pack(side="left", padx=2)
        ent.bind("<Return>", lambda e: self._typed_scale())
        ent.bind("<KP_Enter>", lambda e: self._typed_scale())
        ent.bind("<FocusOut>", lambda e: self._typed_scale())
        ttk.Button(box, text="+", width=2, command=lambda: self._rescale(0.1)).pack(
            side="left")
        tb.add(box, gap=8)
        self._show_scale()
        for keys, step in (("<Control-plus>", 0.1), ("<Control-equal>", 0.1),
                           ("<Control-KP_Add>", 0.1), ("<Control-minus>", -0.1),
                           ("<Control-KP_Subtract>", -0.1), ("<Control-0>", None)):
            self.bind_all(keys, lambda e, step=step: self._rescale(step))

        panes = ttk.PanedWindow(content, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=6, pady=6)
        left = ttk.Frame(panes)
        ttk.Label(left, text="Projects / workspaces", style="Req.TLabel").pack(anchor="w")
        self.tree_hint = ttk.Label(left, text=self.TREE_HINT, style="Help.TLabel")
        self.tree_hint.pack(anchor="w")
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.tree.pack(fill="both", expand=True, pady=(4, 0))
        self.tree.bind("<<TreeviewSelect>>", self._on_tree)
        self.tree.bind("<Button-3>", self._tree_menu)  # right-click: share, copy, ...
        self._install_tree_drag()
        panes.add(left, weight=0)

        # info text and job buttons sit above the table/log divider, so they always get
        # their full space; a short window squeezes the table and log instead
        rightbox = ttk.Frame(panes)
        panes.add(rightbox, weight=1)
        head = self.head = ttk.Frame(rightbox, padding=(6, 0))
        head.pack(side="top", fill="x")
        for w in (head, self.toolbar1, self.toolbar2):
            w.bind("<Configure>", lambda e: self.outer.after_idle(self.outer.refresh), add="+")
        self.info = widgets.autowrap(ttk.Label(head, text="", style="Info.TLabel", justify="left"))
        self.info.pack(anchor="w", fill="x")

        jb = widgets.WrapFrame(head)
        jb.pack(fill="x", pady=6)
        self.job_buttons = {}
        for text, cmd in (("New job…", self.new_job), ("Import…", self.import_job),
                          ("Edit…", self.edit_job),
                          ("Nickname…", self.nickname_job),
                          ("Open dashboard", self._dashboard_button),
                          ("Clone…", self.clone_job),
                          ("Stop", self.stop_job), ("Kill", self.kill_job),
                          ("Re-queue", self.requeue_job),
                          ("Move up", lambda: self.move_job(-1)),
                          ("Move down", lambda: self.move_job(1)),
                          ("Delete…", self.remove_job), ("Open folder", self.open_folder),
                          ("Copy command", self.copy_command)):
            b = ttk.Button(jb, text=text, command=cmd,
                           style="Accent.TButton" if text == "New job…" else "TButton")
            jb.add(b)
            self.job_buttons[text] = b

        right = ttk.PanedWindow(rightbox, orient="vertical")
        right.pack(fill="both", expand=True)
        top = ttk.Frame(right, padding=(6, 0))
        right.add(top, weight=3)
        cols = ("id", "nickname", "workspace", "command", "status", "gpu", "queued", "runtime",
                "inputs")  # (double-click a job for its output folder)
        widths = (60, 150, 110, 190, 150, 60, 150, 80, 380)  # (status: "queued (after J12)",
        # command: "select_clusters (imported)")
        tf = ttk.Frame(top)
        tf.pack(fill="both", expand=True)
        self.table = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse")
        for c, w in zip(cols, widths):  # scroll sideways when the window is narrow
            self.table.heading(c, text="GPU" if c == "gpu" else c.capitalize())
            self.table.column(c, width=ui_helpers.px(self, w), minwidth=ui_helpers.px(self, 40),
                              stretch=(c == "inputs"), anchor="w")
        ys = ttk.Scrollbar(tf, orient="vertical", command=self.table.yview)
        xs = ttk.Scrollbar(tf, orient="horizontal", command=self.table.xview)
        self.table.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        tf.rowconfigure(0, weight=1)
        tf.columnconfigure(0, weight=1)
        self.table.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        for st, color in widgets.STATUS_COLORS.items():
            self.table.tag_configure(st, foreground=color)
        self.table.bind("<<TreeviewSelect>>", lambda e: (self._show_log(force=True),
                                                         self._update_dash_button()))
        self.table.bind("<Double-1>", lambda e: self.open_dashboard()
                        if self._running_dashboard(self.sel_job()) else self.open_folder())

        bottom = ttk.Frame(right, padding=(6, 4))
        right.add(bottom, weight=2)
        head = ttk.Frame(bottom)
        head.pack(fill="x")
        self.log_wrap = tk.BooleanVar(value=self.settings.get("log_wrap", True))
        ttk.Checkbutton(head, text="Wrap long lines", variable=self.log_wrap,
                        command=self._set_log_wrap).pack(side="right", anchor="n")
        self.log_title = widgets.autowrap(ttk.Label(head, text="Job log", style="Req.TLabel"))
        self.log_title.pack(side="left", anchor="w", fill="x", expand=True)
        lf = ttk.Frame(bottom)
        lf.pack(fill="both", expand=True)
        lf.rowconfigure(0, weight=1)
        lf.columnconfigure(0, weight=1)
        self.log = tk.Text(lf, wrap="none", font="TkFixedFont", height=10,
                           background="#1e1e1e", foreground="#dcdcdc")
        lys = ttk.Scrollbar(lf, orient="vertical", command=self.log.yview)
        self.log_xs = ttk.Scrollbar(lf, orient="horizontal", command=self.log.xview)
        self.log.configure(yscrollcommand=lys.set, xscrollcommand=self.log_xs.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        lys.grid(row=0, column=1, sticky="ns")
        self.log_xs.grid(row=1, column=0, sticky="ew")
        self._set_log_wrap()

        self._update_pause_btn()
        self.refresh_tree()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(300, self._tick)
        if locations.SETUP_WARNINGS:  # e.g. no cache / GPU queue location yet
            self.after(700, lambda: messagebox.showwarning(
                "Check the storage locations", "\n\n".join(locations.SETUP_WARNINGS), parent=self))

    # -- settings & queue ---------------------------------------------------- #
    def _show_scale(self):
        self.scale_var.set(f"{ui_helpers.ui_scale(self):.0%}")

    def _typed_scale(self):
        """A percentage typed in the Text size box (e.g. 125 or 125%), 75 to 400."""
        raw = self.scale_var.get().strip().rstrip("%").strip()
        try:
            value = float(raw) / 100
        except ValueError:
            self._show_scale()  # not a number: show the current size again
            return
        if abs(value - ui_helpers.ui_scale(self)) < 0.005:
            self._show_scale()
            return
        self._rescale(None, to=value)

    def _rescale(self, step, to=None):
        """Larger / smaller text now (step None: back to what the screen reports, or to
        `to`); saved as "ui_scale" in settings.json, so the GUI opens at this size next
        time."""
        target = to if to is not None else \
            ui_helpers.screen_scale(self) if step is None else ui_helpers.ui_scale(self) + step
        new = ui_helpers.set_ui_scale(self, target)
        self._fit_column("inputs")  # (its text changed size)
        self._fit_column("status")
        self._show_scale()
        self.settings["ui_scale"] = new
        if getattr(self, "_scale_save", None):
            self.after_cancel(self._scale_save)
        self._scale_save = self.after(800, self._save_settings)  # once the clicking stops

    def _save_settings(self):
        for key, var in (("max_parallel", self.max_par), ("per_gpu", self.per_gpu)):
            try:
                self.settings[key] = max(1, int(var.get()))
            except (tk.TclError, ValueError):
                var.set(self.settings[key])
        self.settings["respect_external"] = bool(self.ext_var.get())
        self.settings["job_nice"] = bool(self.nice_var.get())
        self.settings["memory_check"] = bool(self.mem_var.get())
        try:
            project_files.write_json(locations.SETTINGS, self.settings)
        except OSError as e:
            print(f"could not save settings to {locations.SETTINGS}: {e}", file=sys.stderr)

    def _min_content_height(self):
        """Toolbars + info + job buttons, plus room for a few table rows and log lines."""
        return (self.toolbar1.winfo_reqheight() + self.toolbar2.winfo_reqheight()
                + self.head.winfo_reqheight() + ui_helpers.px(self, 300))

    def _set_log_wrap(self):
        wrap = bool(self.log_wrap.get())
        self.log.configure(wrap="char" if wrap else "none")
        if wrap:
            self.log_xs.grid_remove()  # nothing to scroll sideways
        else:
            self.log_xs.grid()
        self.settings["log_wrap"] = wrap
        try:
            project_files.write_json(locations.SETTINGS, self.settings)
        except OSError:
            pass

    def toggle_pause(self):
        self.settings["paused"] = not self.settings["paused"]
        self._save_settings()
        self._update_pause_btn()

    def _update_pause_btn(self):
        self.pause_btn.configure(text="Resume queue" if self.settings["paused"] else "Pause queue")

    def _tick(self):
        """Once a second: run the queue and refresh the window. Whatever goes wrong in one
        round, the next one is always scheduled (else the queue would silently stop)."""
        try:
            self._tick_once()
        except Exception as e:
            print("update error:", e, file=sys.stderr)
        finally:
            self.after(1000, self._tick)

    def _tick_once(self):
        try:
            st = self.settings
            changed = self.sched.update(st["paused"], st["max_parallel"], st["per_gpu"],
                                        st["respect_external"], st["busy_mib"],
                                        st["job_nice"], st["memory_check"])
        except Exception as e:  # never let the poll loop die
            changed = False
            print("scheduler error:", e, file=sys.stderr)
        jobs = [j for _, j in self.sched.all_jobs()]
        n_run = sum(j["status"] in shared_defs.ACTIVE for j in jobs)
        n_q = sum(j["status"] == "queued" for j in jobs)
        self._watch_dashboards()
        self._update_dash_button()
        if time.time() - getattr(self, "_last_trim", 0) > memory.RECLAIM_EVERY:
            self._last_trim = time.time()  # memory freed since is given back to the system
            memory.reclaim_memory(idle=not any(isinstance(w, tk.Toplevel) for w in self.winfo_children()))
        if time.time() - getattr(self, "_last_view", 0) > 10:  # others' projects
            self._last_view = time.time()
            self._reload_viewing()
        if time.time() - self._last_touch > 30:  # heartbeat for our project locks
            self._last_touch = time.time()
            for p in self.projects:
                project_locks.touch_lock(p)
            locations.touch_cache_session()
        if time.time() - getattr(self, "_last_sweep", 0) > 60 * locations.cache_sweep_minutes():
            self._last_sweep = time.time()
            try:
                locations.sweep_cache()
            except Exception as e:  # never let the poll loop die
                print("cache sweep error:", e, file=sys.stderr)
        state = "paused" if self.settings["paused"] else "running"
        self.queue_lbl.configure(text=f"Queue {state}: {n_run} running, {n_q} waiting")
        self.refresh_table(rebuild=changed)
        if changed:
            self._update_info()
        self._show_log()

    # -- tree ------------------------------------------------------------------ #
    def refresh_tree(self, select=None):
        self.tree.delete(*self.tree.get_children())
        for i, p in enumerate(self.projects):
            pid = f"P{i}"
            self.tree.insert("", "end", iid=pid, text=p.name, open=True)
            for w in p.d["workspaces"]:
                self.tree.insert(pid, "end", iid=f"{pid}|{w['name']}", text=w["name"])
        for i, (p, h) in enumerate(self.locked):
            self.tree.insert("", "end", iid=f"L{i}",
                             text=f"{p.name}  (in use by {h.get('user')})")
        for i, p in enumerate(self.viewing):
            rid = f"R{i}"
            self.tree.insert("", "end", iid=rid, open=True,
                             text=f"{p.name}  ({p.owner}, read-only)")
            for w in p.d["workspaces"]:
                self.tree.insert(rid, "end", iid=f"{rid}|{w['name']}", text=w["name"])
        target = select or (self.tree.get_children()[0] if self.tree.get_children() else None)
        if target and self.tree.exists(target):
            self.tree.selection_set(target)
            self.tree.see(target)
        else:
            self._on_tree()

    def _save_registry(self):
        project_files.save_registry(self.projects + [p for p, _ in self.locked] + self.viewing)

    def _reload_viewing(self):
        """Others' projects: show their jobs as their GUI last saved them."""
        for p in self.viewing:
            try:
                m = os.path.getmtime(p.path)
            except OSError:
                continue
            if m == getattr(p, "_mtime", None):
                continue
            p._mtime = m
            try:
                new = project_files.Project.load(p.path)
            except ValueError:
                continue
            names = [w["name"] for w in p.d["workspaces"]]
            p.d = new.d
            if [w["name"] for w in p.d["workspaces"]] != names:
                sel = self.tree.selection()
                self.refresh_tree(select=sel[0] if sel else None)
            elif p is self.sel_project:
                self.refresh_table(rebuild=True)
                self._update_info()

    def _ro(self):
        """Is the selected project someone else's (read-only)?"""
        return bool(getattr(self.sel_project, "read_only", False))

    RO_BUTTONS = ("Open folder", "Copy command")  # what works in someone else's project

    def _update_buttons(self):
        ro = self._ro()
        for text, b in self.job_buttons.items():
            if text != "Open dashboard":  # (see _update_dash_button)
                b.configure(state="disabled" if ro and text not in self.RO_BUTTONS
                            else "normal")
        for text in ("Edit project…", "New workspace…", "Edit workspace…"):
            self.tool_buttons[text].configure(state="disabled" if ro else "normal")
        self._update_dash_button()

    # -- right-click a project / workspace ------------------------------------ #
    def _tree_menu(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid or iid.startswith("L"):
            return
        self.tree.selection_set(iid)
        self._on_tree()
        p, ws = self.sel_project, self.sel_ws
        folder = p.ws_dir(ws) if ws else p.root
        m = tk.Menu(self, tearoff=0)
        if self._ro():
            m.add_command(label="Make my own project from this…", command=self.copy_project)
            m.add_command(label="Reload", command=lambda: (setattr(p, "_mtime", None),
                                                           self._reload_viewing()))
            m.add_command(label="Open folder", command=lambda: self._open_path(folder))
            m.add_separator()
            m.add_command(label="Remove from my list…", command=self.remove_tree_item)
        else:
            if ws:
                m.add_command(label="New job…", command=self.new_job)
                m.add_command(label="Import…", command=self.import_job)
                m.add_command(label="Import a job from another project…",
                              command=lambda: self.import_job("project"))
                m.add_command(label="Edit workspace…", command=self.edit_workspace)
                m.add_separator()
            g = p.d.get("shared_group")
            if g:
                m.add_command(label=f"Shared read-only with {g}: update permissions…",
                              command=self.share_dialog)
                m.add_command(label="Stop sharing…", command=self.stop_sharing)
            else:
                m.add_command(label="Share read-only with group…", command=self.share_dialog)
            m.add_command(label="Edit project…", command=self.edit_project)
            m.add_command(label="Open folder", command=lambda: self._open_path(folder))
            m.add_separator()
            m.add_command(label="Remove from list…", command=self.remove_tree_item)
        m.tk_popup(e.x_root, e.y_root)

    def share_dialog(self):
        p = self.sel_project
        if p is None or self._ro():
            return
        import_dialogs.ShareDialog(self, p)

    def stop_sharing(self):
        p = self.sel_project
        if p is None or self._ro() or not p.d.get("shared_group"):
            return
        if not messagebox.askyesno(
                "Stop sharing", f"Stop sharing {p.name} with {p.d['shared_group']}?\n\nIts "
                "project file becomes private again and its folder can then only be entered "
                f"by you ({p.root}). Projects that imported its jobs in place can no longer "
                "read them; copies they made are theirs."):
            return
        try:
            project_sharing.unshare_project(p)
        except OSError as e:
            messagebox.showerror("Stop sharing", f"Could not change {p.root}: {e.strerror}")
        self._update_info()

    def copy_project(self):
        """Someone else's project: a new project of your own with the same name, data
        folder and workspaces - and, if you like, their finished jobs, used in place."""
        src = self.sel_project
        if src is None or not self._ro():
            return
        p = self.new_project(copy_from=src)
        if p is None:
            return
        done = [x for x in importing.importable_jobs(src) if x["status"] == "done"]
        if done and messagebox.askyesno(
                "Bring in their jobs?",
                f"Also bring in {src.owner}'s {len(done)} finished job(s) from {src.name}, "
                "using their files in place (nothing is copied; their files are only read)?"
                "\n\nThey get new numbers in your project, keep their nicknames, and show "
                f"where they came from ([{src.owner}:{src.name}]) in the Inputs column. You can "
                "also import single jobs later: Import… > A job in another project."):
            importing.add_planned(p, importing.plan_from_project(p, None, src, done, "inplace"))
            self.refresh_table(rebuild=True)

    def _open_path(self, path):
        opener = shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, path], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        else:
            messagebox.showinfo("Folder", path)

    # -- drag to reorder projects and workspaces ------------------------------ #
    TREE_HINT = "Drag to reorder"

    def _install_tree_drag(self):
        """Drag a project to move it up/down the list, or a workspace to move it within its
        project. The order is saved (project list / project file) and only changes how
        they are listed: folders, jobs and the queue are not affected."""
        self._drag = None
        self._drop_line = tk.Frame(self.tree, height=2, background="#1f5fbf")
        t = self.tree
        t.bind("<ButtonPress-1>", self._drag_press, add="+")
        t.bind("<B1-Motion>", self._drag_motion, add="+")
        t.bind("<ButtonRelease-1>", self._drag_release, add="+")
        t.bind("<Escape>", lambda e: self._drag_finish(), add="+")

    def _drag_press(self, e):
        iid = self.tree.identify_row(e.y)
        # projects open elsewhere ("in use by ...") stay where they are
        self._drag = ({"iid": iid, "y": e.y, "active": False, "drop": None}
                      if iid and iid.startswith("P") else None)

    def _drag_motion(self, e):
        d = self._drag
        if not d:
            return
        if not d["active"]:
            if abs(e.y - d["y"]) < 6:  # a small wobble is still a click
                return
            d["active"] = True
        h = self.tree.winfo_height()
        if e.y < 12:  # scroll while dragging past the top / bottom edge
            self.tree.yview_scroll(-1, "units")
        elif e.y > h - 12:
            self.tree.yview_scroll(1, "units")
        d["drop"] = self._drop_spot(d["iid"], e.y)
        self._show_drop(d["drop"])
        return "break"

    def _row_bottom(self, iid):
        """Bottom edge of a project's block (its last visible row), or None."""
        rows = [iid] + list(self.tree.get_children(iid))
        boxes = [self.tree.bbox(r) for r in rows]
        boxes = [b for b in boxes if b]
        return boxes[-1][1] + boxes[-1][3] if boxes else None

    def _drop_spot(self, src, y):
        """Where `src` would go: (kind, project iid, new index, line y). kind is "proj",
        "ws", or "bad" (a workspace dragged onto another project)."""
        t = self.tree
        row = t.identify_row(y)
        src_p = src.split("|")[0]
        if "|" in src:  # a workspace: only within its own project
            kids = list(t.get_children(src_p))
            if not row:
                return None
            if row == src_p:  # its project's header row: to the top
                box = t.bbox(kids[0]) if kids else None
                return ("ws", src_p, 0, box[1] if box else None)
            if row.split("|")[0] != src_p:
                return ("bad", None, None, None)
            box = t.bbox(row)
            after = y > box[1] + box[3] / 2
            return ("ws", src_p, kids.index(row) + after, box[1] + (box[3] if after else 0))
        projects = [i for i in t.get_children("") if i.startswith("P")]
        if not row or row.startswith(("L", "R")):  # empty space, or in use / someone else's
            return ("proj", None, len(projects), self._row_bottom(projects[-1]))
        target = row.split("|")[0]
        box = t.bbox(target)
        if row == target and box and y < box[1] + box[3] / 2:
            return ("proj", None, projects.index(target), box[1])
        return ("proj", None, projects.index(target) + 1, self._row_bottom(target))

    def _show_drop(self, spot):
        bad = bool(spot) and spot[0] == "bad"
        self.tree.configure(cursor="X_cursor" if bad else "sb_v_double_arrow")
        self.tree_hint.configure(text="Workspaces stay in their own project (their folder is "
                                      "inside it)" if bad else self.TREE_HINT)
        if not spot or bad or spot[3] is None:
            self._drop_line.place_forget()
        else:
            self._drop_line.place(x=0, y=max(0, spot[3] - 1), relwidth=1.0)
            self._drop_line.lift()

    def _drag_finish(self):
        self._drag = None
        self._drop_line.place_forget()
        self.tree.configure(cursor="")
        self.tree_hint.configure(text=self.TREE_HINT)

    def _drag_release(self, e):
        d = self._drag
        self._drag_finish()
        if not d or not d["active"] or not d["drop"] or d["drop"][0] == "bad":
            return
        kind, pid, idx, _ = d["drop"]
        src = d["iid"]
        if kind == "proj":
            i = int(src.split("|")[0][1:])
            p = self.projects[i]
            idx -= idx > i  # the list closes the gap it leaves
            if idx != i:
                self.projects.insert(idx, self.projects.pop(i))  # same list the queue uses
                self._save_registry()
            self.refresh_tree(select=self._iid(p))
        else:
            p = self.projects[int(pid[1:])]
            name = src.split("|", 1)[1]
            names = [w["name"] for w in p.d["workspaces"]]
            i = names.index(name)
            idx -= idx > i
            if idx != i:
                p.d["workspaces"].insert(idx, p.d["workspaces"].pop(i))
                p.save()
            self.refresh_tree(select=self._iid(p, name))
        return "break"

    def _iid(self, p, ws=None):
        if any(p is q for q in self.viewing):
            return f"R{self.viewing.index(p)}" + (f"|{ws}" if ws else "")
        i = self.projects.index(p)
        return f"P{i}" + (f"|{ws}" if ws else "")

    def _on_tree(self, _=None):
        sel = self.tree.selection()
        if sel and sel[0].startswith("L"):
            p, h = self.locked[int(sel[0][1:])]
            if project_locks.lock_holder(p) is None:  # freed since we started: take it over
                self.locked.pop(int(sel[0][1:]))
                project_locks.claim_lock(p, "gui")
                self.projects.append(project_files.Project.load(p.path))
                self.refresh_tree(select=self._iid(self.projects[-1]))
                return
            self.sel_project = self.sel_ws = None
            self._update_buttons()
            self.info.configure(text=(
                f"Project {p.name} is open in another cryoDRGN GUI or queue runner:\n"
                f"  {h.get('user')} on {h.get('host')} (process {h.get('pid')}, since "
                f"{h.get('since', '?')})\n"
                "  Only one GUI can run a project's queue at a time. Select it again once "
                "they have closed it."))
            self.refresh_table(rebuild=True)
            return
        if not sel:
            self.sel_project = self.sel_ws = None
        else:
            pid, _, ws = sel[0].partition("|")
            self.sel_project = (self.viewing if pid[0] == "R" else self.projects)[int(pid[1:])]
            self.sel_ws = ws or None
        self._update_buttons()
        self._update_info()
        self.refresh_table(rebuild=True)

    def _update_info(self):
        p, ws = self.sel_project, self.sel_ws
        if p is not None and self._ro():
            text = (f"{p.owner}'s project {p.name}  (read-only)\n  Folder:  {p.root}\n"
                    f"  Data folder (--datadir):  {p.datadir or '(not set)'}\n"
                    f"  Shown as {p.owner}'s GUI last saved it (checked every 10 s). You can "
                    "read its jobs' logs and folders, but not change or run anything in it.\n"
                    "  To continue from one of its jobs: select one of your own workspaces, "
                    "then Import… > A job in another project (or right-click this project > "
                    "Make my own project from this…).")
            if ws:
                w = p.ws(ws) or {}
                text += f"\n  Workspace {ws}:  particles {w.get('particles') or '(not set)'}"
            self.info.configure(text=text)
            return
        if p is None:
            text = "Create a project to get started (New project…)."
        elif ws is None:
            g = p.d.get("shared_group")
            text = (f"Project {p.name}"
                    + (f"   (shared read-only with group {g})" if g else "")
                    + f"\n  Output folder:  {p.root}\n"
                    f"  Data folder (--datadir):  {p.datadir or '(not set)'}\n"
                    f"  Showing jobs from all {len(p.d['workspaces'])} workspace(s). "
                    f"Select a workspace to add jobs.")
        else:
            w, r = p.ws(ws), form_autofill.routed(p, ws)

            def show(k):
                path, how = r[k]
                return f"{path}  ({how})" if path else "(none yet)"
            stacks = len(r["particles"]) - (1 if w.get("particles") else 0)
            text = (f"Workspace {ws}   (project {p.name})\n"
                    f"  Folder:      {p.ws_dir(ws)}\n"
                    f"  Particles:   {w.get('particles') or '(not set)'}"
                    f"   (+{stacks} stack(s) made in this workspace)\n"
                    f"  Poses:       {show('poses')}\n"
                    f"  CTF:         {show('ctf')}\n"
                    f"  Data folder (--datadir, from project):  {p.datadir or '(not set)'}")
        self.info.configure(text=text)

    # -- projects & workspaces --------------------------------------------- #
    def new_project(self, copy_from=None):
        """A new project (returned). copy_from: someone else's project whose name, data
        folder and workspaces (with their particles / poses / CTF settings) it starts with."""
        vals = {}
        note = ("The project gets its own folder in the output parent folder, named after it "
                "(<parent>/<name>, with <name>_cryodrgn_project.json inside), so several "
                "projects can share a parent folder. Each workspace becomes a sub-folder of the "
                "project's folder. The data folder is passed as --datadir to commands that read "
                ".star/.cs/.txt particle lists (optional).")
        title = "New project"
        if copy_from is not None:
            vals = {"name": copy_from.name, "datadir": copy_from.datadir}
            title = f"My own project from {copy_from.owner}'s {copy_from.name}"
            note = (f"Makes a new project of your own, in a folder in the parent folder you "
                    f"choose, with the same name, data folder and workspaces ("
                    f"{', '.join(w['name'] for w in copy_from.d['workspaces']) or 'none'}) as "
                    f"{copy_from.owner}'s {copy_from.name}, including their particles / poses / "
                    "CTF settings. Nothing in their project is changed. Keep the same data "
                    "folder, so filter_star / write_cs and the like write into the RELION / "
                    "cryoSPARC project the particles came from.")
        while True:
            d = dialogs.FormDialog(self, title,
                           [("name", "Project name", "text", True),
                            ("root", "Output parent folder", "dir", True),
                            ("datadir", "Data folder (--datadir)", "dir", True)], vals,
                           note=note).result
            if d is None:
                return None
            vals = d
            if not d["name"] or not d["root"]:
                messagebox.showwarning("Missing values", "A name and an output folder are needed.")
                continue
            parent = os.path.abspath(os.path.expanduser(d["root"]))
            folder = project_files.project_folder_name(d["name"])
            # (a parent folder already named after the project is used as its folder)
            root = parent if os.path.basename(parent) == folder and \
                not project_files.project_file_in(parent) else os.path.join(parent, folder)
            known = [q.path for q in self.projects + self.viewing] + \
                [q.path for q, _ in self.locked]
            problem = project_files.project_conflict(root, known)
            if problem:
                messagebox.showerror("Could not create project", problem)
                continue
            datadir = os.path.abspath(os.path.expanduser(d["datadir"])) if d["datadir"] else ""
            datadir = storage_checks.check_datadir(self, datadir)  # not a job folder inside a project
            if datadir is None:
                continue
            vals["datadir"] = datadir
            warn = storage_checks.storage_warnings(root, datadir)
            if warn and not messagebox.askyesno(
                    "Check where the project goes", "\n\n".join(t for _, t in warn)
                    + "\n\nCreate the project here anyway?", icon="warning"):
                continue
            try:
                p = project_files.Project.create(d["name"], root, datadir, known)
            except (ValueError, OSError) as e:
                messagebox.showerror("Could not create project", str(e))
                continue
            if warn:
                storage_checks.acknowledge(p, warn)
            if copy_from is not None:  # the same workspaces, with their settings
                for w in copy_from.d["workspaces"]:
                    os.makedirs(p.ws_dir(w["name"]), exist_ok=True)
                    p.d["workspaces"].append(
                        {"name": w["name"], "particles": w.get("particles") or "",
                         "poses": w.get("poses") or "", "ctf": w.get("ctf") or "",
                         "created": project_files.now(),
                         "from": f"{copy_from.owner}:{copy_from.name}/{w['name']}"})
                p.save()
            project_locks.claim_lock(p, "gui")
            self.projects.append(p)
            self._save_registry()
            self.refresh_tree(select=self._iid(p))
            return p

    def open_project(self):
        got = widgets.browse(self, "dir", title="Choose a project's output folder")
        if not got:
            return
        d = got[0]
        try:
            p = project_files.Project.load(d)
        except ValueError:
            messagebox.showerror("Not a project", f"No project file (*{shared_defs.PROJECT_FILE}) in"
                                 f"\n{d}\n\n(or it belongs to someone else who hasn't shared "
                                 "it with you: they can right-click it in their list > Share "
                                 "read-only with group…)")
            return
        if any(q.path == p.path for q in self.projects + self.viewing
               + [x for x, _ in self.locked]):
            return
        if p.owner and p.owner != locations.USER:
            if not messagebox.askyesno(
                    "Someone else's project",
                    f"{p.name} belongs to {p.owner}.\n\nOpen it read-only? You can look at its "
                    "jobs, logs and folders, and continue from its jobs in projects of your own "
                    "(Import… > A job in another project, or right-click it > Make my own "
                    "project from this…), but not change it or run anything in it."):
                return
            p.read_only = True
            self.viewing.append(p)
            self._save_registry()
            self.refresh_tree(select=self._iid(p))
            return
        holder = project_locks.lock_holder(p)
        if holder:
            self.locked.append((p, holder))
            messagebox.showinfo("Project in use",
                                f"{p.name} is open in {holder.get('user')}'s cryoDRGN GUI on "
                                f"{holder.get('host')}. It is added to your list and you can "
                                "use it once they close it.")
            self._save_registry()
            self.refresh_tree(select=f"L{len(self.locked) - 1}")
            return
        project_locks.claim_lock(p, "gui")
        self.projects.append(p)
        self._save_registry()
        self.refresh_tree(select=self._iid(p))
        warn = storage_checks.unacknowledged(p, storage_checks.storage_warnings(p.root, p.datadir))
        if warn:  # once per project
            messagebox.showwarning(f"Check where {p.name} is kept",
                                   "\n\n".join(t for _, t in warn))
            storage_checks.acknowledge(p, warn)

    def edit_project(self):
        if self._ro():  # someone else's project
            return
        p = self.sel_project
        if p is None:
            return
        vals = {"name": p.name, "root": p.root, "datadir": p.datadir}
        while True:
            d = dialogs.FormDialog(self, "Edit project",
                           [("name", "Project name", "text", True),
                            ("root", "Project folder", "dir", False),
                            ("datadir", "Data folder (--datadir)", "dir", True)],
                           vals,
                           note="Changes apply to jobs you add from now on; queued jobs keep "
                                "the settings they were created with.").result
            if d is None:
                return
            vals = d
            datadir = os.path.abspath(os.path.expanduser(d["datadir"])) if d["datadir"] else ""
            datadir = storage_checks.check_datadir(self, datadir)  # not a job folder inside a project
            if datadir is not None:
                break
        warn = storage_checks.unacknowledged(p, storage_checks.storage_warnings(p.root, datadir))
        if warn and not messagebox.askyesno(
                "Check the project's folders", "\n\n".join(t for _, t in warn)
                + "\n\nSave these settings anyway?", icon="warning"):
            return
        p.d["name"] = d["name"] or p.name
        p.d["datadir"] = datadir
        if warn:
            storage_checks.acknowledge(p, warn)
        p.save()
        self.refresh_tree(select=self._iid(p, self.sel_ws))

    def new_workspace(self):
        if self._ro():  # someone else's project
            return
        p = self.sel_project
        if p is None:
            messagebox.showinfo("No project", "Create or select a project first.")
            return
        vals = {}
        while True:
            d = self._workspace_dialog("New workspace", vals, name_editable=True)
            if d is None:
                return
            vals = d
            err = self._check_ws_name(p, d["name"])
            if err:
                messagebox.showwarning("Workspace name", err)
                continue
            w = {"name": d["name"], "particles": d["particles"], "poses": d["poses"],
                 "ctf": d["ctf"], "created": project_files.now()}
            os.makedirs(p.ws_dir(w["name"]), exist_ok=True)
            project_sharing.share_open(p, p.ws_dir(w["name"]))
            p.d["workspaces"].append(w)
            p.save()
            self.refresh_tree(select=self._iid(p, w["name"]))
            return

    def _check_ws_name(self, p, name, current=None):
        if not shared_defs.NAME_RE.match(name or ""):
            return "Use letters, numbers, '.', '_' or '-' (no spaces); it becomes a folder name."
        if name != current and p.ws(name):
            return f"Workspace '{name}' already exists."
        return None

    def _workspace_dialog(self, title, vals, name_editable):
        p = self.sel_project
        # Browse... opens at: particles - the data folder (--datadir), else the project
        # folder; poses / CTF - the workspace folder once it exists, else the project folder
        data = p.datadir if p.datadir and os.path.isdir(p.datadir) else p.root

        def ws_folder(typed):
            here = p.ws_dir(typed.get("name") or "") if typed.get("name") else ""
            return here if here and os.path.isdir(here) else p.root
        res = dialogs.FormDialog(self, title,
                         [("name", "Workspace name", "text", name_editable),
                          ("particles", "Particles (.star / .cs / .mrcs)", "file", True, data),
                          ("poses", "Existing poses .pkl (optional)", "file", True, ws_folder),
                          ("ctf", "Existing CTF .pkl (optional)", "file", True, ws_folder)],
                         vals,
                         note="The name becomes the workspace folder and prefixes output "
                              "names. The particles file feeds parse_pose/parse_ctf and "
                              "downsample. Poses/CTF only need setting here if you already "
                              "have them: once a parse_pose_* or parse_ctf_* job is queued in "
                              "this workspace, its <workspace>_pose.pkl / _ctf.pkl is used "
                              "instead.").result
        if res:
            for k in ("particles", "poses", "ctf"):
                if res[k]:
                    res[k] = os.path.abspath(os.path.expanduser(res[k]))
        return res

    def edit_workspace(self):
        if self._ro():  # someone else's project
            return
        p, ws = self.sel_project, self.sel_ws
        if ws is None:
            return
        w = p.ws(ws)
        has_jobs = bool(p.jobs(ws))
        while True:
            d = self._workspace_dialog("Edit workspace", w, name_editable=not has_jobs)
            if d is None:
                return
            err = self._check_ws_name(p, d["name"], current=ws)
            if err:
                messagebox.showwarning("Workspace name", err)
                continue
            if d["name"] != ws:
                old = p.ws_dir(ws)
                if os.path.isdir(old) and not os.listdir(old):
                    os.rmdir(old)
                os.makedirs(p.ws_dir(d["name"]), exist_ok=True)
            w.update(name=d["name"], particles=d["particles"], poses=d["poses"], ctf=d["ctf"])
            p.save()
            self.refresh_tree(select=self._iid(p, d["name"]))
            return

    def remove_tree_item(self):
        p, ws = self.sel_project, self.sel_ws
        if p is None:
            return
        if self._ro():
            if not ws and messagebox.askyesno(
                    "Remove from your list", f"Remove {p.owner}'s {p.name} from your list?"
                    "\n\nNothing in their project changes; Open project… shows it again."):
                self.viewing.remove(p)
                self._save_registry()
                self.refresh_tree()
            return
        if ws:
            if p.jobs(ws):
                messagebox.showinfo("Workspace has jobs",
                                    "Remove its jobs first. (Files on disk are never deleted "
                                    "unless you ask when removing a job.)")
                return
            if messagebox.askyesno("Remove workspace", f"Remove workspace '{ws}' from the list?"):
                p.d["workspaces"] = [w for w in p.d["workspaces"] if w["name"] != ws]
                p.save()
                self.refresh_tree(select=self._iid(p))
            return
        if any(j["status"] in shared_defs.ACTIVE for j in p.jobs()):
            messagebox.showinfo("Jobs running", "This project has running jobs.")
            return
        if messagebox.askyesno("Remove project",
                               f"Remove '{p.name}' from the list?\n\nNothing is deleted; "
                               f"reopen it any time with Open project… ({p.root})."):
            project_locks.release_lock(p)
            self.projects.remove(p)
            self._save_registry()
            self.refresh_tree()

    # -- job table ------------------------------------------------------------ #
    def _visible_jobs(self):
        if self.sel_project is None:
            return []
        return sorted(self.sel_project.jobs(self.sel_ws), key=lambda j: int(j["id"][1:]))

    def _inputs_text(self, j):
        """The jobs whose files this job uses, e.g. 'J3 (lr-test), J5'; jobs in another
        workspace show it, e.g. 'J2 [W1]'."""
        p = self.sel_project
        if p is None:
            return ""
        ids = j.get("inputs")
        if ids is None:  # queued before this was recorded: work it out from the command
            needs = [t for t in j.get("argv", [])[2:] if isinstance(t, str)]
            if isinstance((j.get("stage") or {}).get("src"), str):
                needs.append(j["stage"]["src"])
            ids = [x["id"] for x in p.jobs() if x["id"] != j["id"]
                   and int(x["id"][1:]) < int(j["id"][1:])
                   and any(form_autofill.job_produces(x, t) for t in needs)]
            j["inputs"] = ids  # (kept in memory; saved with the project's next change)
        # the --ind file and the epoch(s) used, shown with the job they came from
        ind, epochs = form_autofill.job_ind_and_epochs(j)
        extra, loose = {}, []
        others = [x for x in p.jobs() if x["id"] != j["id"]]

        def source(path):
            if not path:
                return None
            x = next((x for x in others if form_autofill.job_produces(x, path)), None)
            return x["id"] if x else None

        for path, e in epochs:
            src = source(path)
            note = f"epoch {e}"
            if src is None:
                loose.append(note)
            elif note not in extra.setdefault(src, []):
                extra[src].append(note)
        if ind:
            src = source(ind)
            (extra.setdefault(src, []) if src else loose).append(
                f"ind: {os.path.basename(ind)}")
        out = []
        for i in sorted(set(ids) | set(extra), key=lambda s: int(s[1:])):
            x = p.job(i)
            if x is None:
                out.append(f"{i} (deleted)")
                continue
            label = i + (f" ({x['nickname']})" if x.get("nickname") else "")
            if x.get("workspace") != j.get("workspace"):
                label += f" [{x['workspace']}]"
            out.append(" ".join([label] + extra.get(i, [])))
        fr = (j.get("imported") or {}).get("from")
        if fr:  # from another project: e.g. 'J12 [alice:Demo] (zdim8) epoch 25'
            origin = f"{fr.get('job')} [{fr.get('user')}:{fr.get('project')}]"
            if fr.get("nickname"):
                origin += f" ({fr['nickname']})"
            loose = [" ".join([origin] + loose)]
        return ", ".join(out + loose)

    def _runtime(self, j):
        if not j.get("started"):
            return ""
        start = datetime.fromisoformat(j["started"])
        end = datetime.fromisoformat(j["ended"]) if j.get("ended") else datetime.now()
        s = int((end - start).total_seconds())
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"

    def _waiting_on(self, j):
        """Unfinished jobs a queued job is waiting for."""
        if j["status"] != "queued" or self.sel_project is None:
            return []
        deps = [self.sel_project.job(d) for d in j.get("deps", [])]
        return [d for d in deps if d is not None and d["status"] != "done"]

    def _status_text(self, j):
        if j.get("editing"):
            return "editing"
        if gpu_monitor.on_slurm(j) and j["status"] in shared_defs.ACTIVE and j.get("slurm_id"):
            sid = j["slurm_id"]
            if j["status"] == "stopping":
                return f"cancelling (SLURM {sid})"
            st = j.get("slurm_state") or "PENDING"
            after = [x for x in j.get("slurm_after") or [] if self.sel_project is not None
                     and (self.sel_project.job(x) or {}).get("status") != "done"]
            if st == "PENDING" and after:
                return f"waiting in SLURM ({sid}, after {', '.join(after)})"
            return (f"waiting in SLURM ({sid})" if st == "PENDING" else
                    f"running on SLURM ({sid})" if st == "RUNNING" else f"SLURM {st.lower()} ({sid})")
        if gpu_monitor.on_slurm(j) and j["status"] == "queued" and not self._waiting_on(j):
            return "queued (to SLURM)"
        if j.get("closing") and j["status"] == "stopping":
            return "closing"
        if j["status"] in shared_defs.ACTIVE and gpu_monitor.elsewhere(j):
            return f"{j['status']} on {gpu_monitor.elsewhere(j).split('.')[0]}"
        wait = self._waiting_on(j)
        if wait:
            return "queued (after " + ", ".join(d["id"] for d in wait) + ")"
        if j["status"] == "queued" and j["jobdir"] in self.sched.mem_wait:
            return f"queued (needs ~{memory._fmt_gb(self.sched.mem_wait[j['jobdir']])} memory)"
        left = getattr(self, "_idle_left", {}).get(j["jobdir"])
        if left is not None and j["status"] == "running":
            return f"running (unused: stops in {max(1, int(round(left / 60)))} min)"
        return j["status"]

    def refresh_table(self, rebuild=False):
        jobs = self._visible_jobs()
        ids = [j["id"] for j in jobs]
        if rebuild or list(self.table.get_children()) != ids:
            sel = self.table.selection()
            self.table.delete(*self.table.get_children())
            for j in jobs:
                self.table.insert("", "end", iid=j["id"], tags=(j["status"],), values=(
                    j["id"], j.get("nickname") or "", j["workspace"],
                    j["cmd"] + (" (imported)" if j.get("imported") else ""),
                    self._status_text(j), gpu_monitor.gpu_label(j), j["queued"].replace("T", " "),
                    self._runtime(j), self._inputs_text(j)))
            if sel and self.table.exists(sel[0]):
                self.table.selection_set(sel[0])
            self._fit_column("inputs")
            self._fit_column("status")
        else:  # just tick the running clocks (and their status, e.g. "stops in 14 min")
            for j in jobs:
                if j["status"] in shared_defs.ACTIVE:
                    self.table.set(j["id"], "runtime", self._runtime(j))
                    self.table.set(j["id"], "status", self._status_text(j))
            self._fit_column("status")

    def _fit_column(self, col):
        """A column is never narrower than its longest entry. Inputs (the last column)
        also stretches to fill the table; in a narrow window the table scrolls sideways
        far enough to show it all instead of cutting it off."""
        from tkinter import font as tkfont
        f = tkfont.nametofont("TkDefaultFont")
        texts = [self.table.set(i, col) for i in self.table.get_children()]
        need = max([f.measure(t) for t in texts if t] + [f.measure(col.capitalize()), ui_helpers.px(self, 60)])
        need += ui_helpers.px(self, 16)  # cell padding
        if col == "inputs":
            self.table.column(col, minwidth=need,
                              width=max(need, int(self.table.column(col, "width"))))
        elif need > int(self.table.column(col, "width")):
            self.table.column(col, width=need)

    def sel_job(self):
        sel = self.table.selection()
        return self.sel_project.job(sel[0]) if sel and self.sel_project else None

    def _show_log(self, force=False):
        j = self.sel_job()
        if j is None:
            if force:
                self.log_title.configure(text="Job log")
                self.log.delete("1.0", "end")
                self._log_state = (None, None, -1)
            return
        path = os.path.join(j["jobdir"], "job.log")
        try:
            size = os.path.getsize(path)
        except OSError:
            size = -1
        same = not force and self._log_state[:2] == (path, j["status"])
        if same and size == self._log_state[2]:
            return
        if same and 0 <= self._log_state[2] < size:  # the log grew: add just the new part
            at_end = self.log.yview()[1] > 0.999
            try:
                with open(path, "rb") as fh:
                    fh.seek(self._log_state[2])
                    new = fh.read(size - self._log_state[2])
            except OSError:
                return
            self._log_state = (path, j["status"], size)
            self.log.insert("end", new.decode(errors="replace"))
            lines = int(self.log.index("end-1c").split(".")[0])
            if lines > 20000:  # keep the view light: the newest 15000 lines
                self.log.delete("1.0", f"{lines - 15000}.0")
            if at_end:
                self.log.see("end")
            return
        self._log_state = (path, j["status"], size)
        self.log_title.configure(text=f"Job log — {j['id']} {j['cmd']} ({j['status']})   {path}")
        at_end = self.log.yview()[1] > 0.999 or force
        self.log.delete("1.0", "end")
        if j["status"] == "blocked":
            if j.get("blocked_by"):
                why = (f"it needs output from {j['blocked_by']}, and those files are "
                       "missing.\nFix: use Edit… to pick other inputs, or Re-queue that job "
                       "(then this one).")
            else:
                why = ("a job it depends on stopped before finishing.\nFix: Re-queue it - if "
                       "the files it needs exist after all, it runs; otherwise use Edit… to "
                       "pick other inputs.")
            self.log.insert("end", f"BLOCKED: {why}\n\n")
        if size < 0:
            self.log.insert("end", "(no log yet — the job has not started)\n"
                                   f"\n$ {shlex.join(j['argv'])}\n")
        else:
            with open(path, "rb") as fh:
                if size > 400_000:
                    fh.seek(size - 400_000)
                    fh.readline()
                self.log.insert("end", fh.read(max(0, size - fh.tell())).decode(errors="replace"))
        if at_end:
            self.log.see("end")

    # -- job actions -------------------------------------------------------- #
    def slurm_settings(self):
        dialogs.SlurmDialog(self)
        self.refresh_table(rebuild=True)

    def new_job(self):
        if self._ro():  # someone else's project
            return
        if self.sel_ws is None:
            messagebox.showinfo("Pick a workspace", "Select a workspace (under a project) first.")
            return
        job_dialog.JobDialog(self, self.sel_project, self.sel_ws)

    def import_job(self, kind="files"):
        if self._ro():
            return
        if self.sel_ws is None:
            messagebox.showinfo("Pick a workspace", "Select a workspace (under a project) first.")
            return
        import_dialogs.ImportDialog(self, self.sel_project, self.sel_ws, kind)

    def _running_dashboard(self, j):
        return j is not None and j["cmd"] in job_staging.DASHBOARD_CMDS and j["status"] == "running"

    def _dashboard_up(self, j):
        """Running and its server has answered (the browser was opened for it)."""
        return self._running_dashboard(j) and bool(j.get("opened"))

    def _update_dash_button(self):
        b = self.job_buttons.get("Open dashboard")
        if b is not None:
            j = self.sel_job()
            if self._ro():
                want, state = "Open dashboard", "disabled"
            elif self._dashboard_up(j):
                want, state = "Close dashboard", "normal"
            elif self._running_dashboard(j) or (j is not None and j["cmd"] in job_staging.DASHBOARD_CMDS
                                                and j["status"] == "queued"):
                want, state = "Dashboard starting…", "disabled"
            else:
                want, state = "Open dashboard", "normal"
            if b.cget("text") != want:
                b.configure(text=want)
            if str(b.cget("state")) != state:
                b.configure(state=state)

    def _dashboard_button(self):
        if self._ro():  # someone else's project
            return
        j = self.sel_job()
        if self._dashboard_up(j):
            self.close_dashboard(j)
        elif not self._running_dashboard(j):
            self.open_dashboard(j)

    def close_dashboard(self, j):
        """Shut the dashboard's server down; the job then counts as done, not killed."""
        j["closing"] = True
        self.sched.stop(self.sel_project, j)
        after = [x["id"] for x in self.sel_project.jobs()
                 if x["status"] == "queued" and j["id"] in x.get("deps", [])]
        self.status_note(f"Closing the dashboard ({j['id']})…"
                         + (f" {', '.join(after)} will start once it's closed." if after else ""))
        self.refresh_table(rebuild=True)
        self._update_dash_button()

    def open_dashboard(self, j=None):
        j = j or self.sel_job()
        if j and j["cmd"] in job_staging.DASHBOARD_CMDS and j["status"] not in shared_defs.ACTIVE + ("queued",):
            if self._ro():  # someone else's project
                return
            what = "has finished" if j["status"] == "done" else f"is {j['status']}"
            if not messagebox.askyesno(
                    "Start the dashboard again",
                    f"{j['id']} {what}. Start this dashboard again?\n\nIt runs in the same "
                    "folder, so indices you saved there are kept (saving again under the same "
                    "name replaces that file). It opens in the browser once it's ready."):
                return
            self._requeue(j)
            return
        if not j or not j.get("url"):
            messagebox.showinfo("Dashboard", "Select a running dashboard job first.")
            return
        if j["status"] not in shared_defs.ACTIVE:
            messagebox.showinfo("Dashboard", f"{j['id']} is {j['status']}; re-queue it to "
                                             "start the dashboard again.")
            return
        url = j["url"]
        self.clipboard_clear()
        self.clipboard_append(url)
        # a real browser, found on PATH (the generic "open URL" helpers report success even
        # when there is none); dashboards get one of their own (see open_in_browser)
        try:
            how = dashboards.open_in_browser(url)
        except OSError as e:
            how = None
            print("could not start the browser:", e, file=sys.stderr)
        if how == "wait":  # its browser was started moments ago: give it the tab in a second
            self.after(1000, lambda: self.open_dashboard(j))
            return
        if how:
            self.status_note(f"Opening the dashboard in {how}: {url}")
        else:
            messagebox.showinfo(
                "Open the dashboard",
                f"The dashboard is running at\n\n{url}\n\n(copied to the clipboard)\n\n"
                "No web browser could be started from the cryoDRGN environment. Open a "
                "browser on this FastX desktop (e.g. Firefox from its menu) and paste the "
                "address. It only works on this node, so use the browser in the same FastX "
                "session.")

    def status_note(self, text):
        self.queue_lbl.configure(text=text)

    def _watch_dashboards(self):
        """Start the dashboard browser as soon as a dashboard job starts (so it is ready by
        the time the dashboard is), and open each new dashboard in it once its server
        answers."""
        for p, j in self.sched.all_jobs():
            if j["cmd"] in job_staging.DASHBOARD_CMDS and j["status"] == "running" and j.get("url") \
                    and not j.get("opened"):
                key = (p.path, j["id"], j.get("started"))
                if key not in self._browser_started and not gpu_monitor.elsewhere(j):
                    self._browser_started.add(key)
                    try:
                        dashboards.prestart_browser()
                    except OSError as e:
                        print("could not start the browser:", e, file=sys.stderr)
                port = j["url"].rstrip("/").rsplit(":", 1)[-1]
                if port.isdigit() and dashboards.port_open(port):
                    j["opened"] = True
                    p.save()
                    self.open_dashboard(j)
        if time.time() - self._idle_checked >= 20:
            self._idle_checked = time.time()
            self._check_idle_dashboards()

    def _check_idle_dashboards(self):
        """Warn DASHBOARD_IDLE_WARN_MIN before an unused dashboard stops by itself (from the
        time of last use it records in its job folder)."""
        left_now = {}
        for p, j in self.sched.all_jobs():
            if j["cmd"] not in job_staging.DASHBOARD_CMDS or j["status"] != "running":
                continue
            info = project_files.read_json(os.path.join(j["jobdir"], dashboards.DASHBOARD_ACTIVITY), None)
            try:
                left = float(info["last"]) + float(info["limit"]) - time.time()
            except (TypeError, KeyError, ValueError):
                continue
            key = (p.path, j["id"], j.get("started"))
            if left > dashboards.DASHBOARD_IDLE_WARN_MIN * 60:
                self._idle_warned.discard(key)  # (used again since the warning)
                continue
            left_now[j["jobdir"]] = left
            if key not in self._idle_warned:
                self._idle_warned.add(key)
                self._idle_warning(p, j, float(info["limit"]), left)
        if left_now != self._idle_left:
            self._idle_left = left_now
            self.refresh_table()

    def _idle_warning(self, p, j, limit, left):
        """A small window: this dashboard hasn't been used and stops soon."""
        w = widgets.ReleasingToplevel(self)
        w.title("Dashboard unused")
        w.transient(self)
        mins = max(1, int(round(left / 60)))
        ttk.Label(w, padding=12, wraplength=ui_helpers.px(self, 420), justify="left", text=(
            f"The dashboard {j['id']}{' (' + j['nickname'] + ')' if j.get('nickname') else ''} "
            f"hasn't been used for {dashboards._fmt_hours(max(0, limit - left) / 3600)} and stops by "
            f"itself in about {mins} min.\n\nKeep it open to have it wait another "
            f"{dashboards._fmt_hours(limit / 3600)}.")).pack(fill="x")
        row = ttk.Frame(w, padding=(12, 0, 12, 12))
        row.pack(fill="x")

        def keep():
            try:
                path = os.path.join(j["jobdir"], dashboards.DASHBOARD_KEEP)
                with open(path, "a"):
                    pass
                os.utime(path)
            except OSError as e:
                messagebox.showwarning("Dashboard", f"Could not keep it open: {e}", parent=w)
            self._idle_left.pop(j["jobdir"], None)
            self.refresh_table()
            w.destroy()

        def stop_now():
            if j["status"] == "running":
                j["closing"] = True
                self.sched.stop(p, j)
                self.refresh_table(rebuild=True)
                self._update_dash_button()
            w.destroy()
        ttk.Button(row, text="Keep it open", command=keep).pack(side="left")
        ttk.Button(row, text="Stop now", command=stop_now).pack(side="left", padx=6)
        ttk.Button(row, text="OK", command=w.destroy).pack(side="right")

    def nickname_job(self):
        if self._ro():  # someone else's project
            return
        j, p = self.sel_job(), self.sel_project
        if not j:
            messagebox.showinfo("Nickname", "Select a job in the list first.")
            return
        d = dialogs.FormDialog(self, f"Nickname for {j['id']} ({j['cmd']})",
                       [("nickname", "Nickname", "text", True)],
                       {"nickname": j.get("nickname", "")},
                       note="Shown in the job list, and next to this job's outputs when you "
                            "pick them with Job… in later jobs. Leave empty to remove it.").result
        if d is None:
            return
        j["nickname"] = d["nickname"].strip()
        p.save()
        self.refresh_table(rebuild=True)

    def edit_job(self):
        if self._ro():  # someone else's project
            return
        j = self.sel_job()
        if not j:
            messagebox.showinfo("Edit job", "Select a job in the list first.")
            return
        if j.get("editing"):
            messagebox.showinfo("Edit job", f"{j['id']} is already open for editing.")
            return
        if j.get("imported"):
            messagebox.showinfo("Edit job", f"{j['id']} is an import. Delete it and use "
                                            "Import… again to change what it imports.")
            return
        if not form_autofill.editable(j):
            messagebox.showinfo("Edit job",
                                f"{j['id']} is {j['status']}; only jobs that haven't started "
                                "can be edited. Use Clone… to make an edited copy.")
            return
        job_dialog.JobDialog(self, self.sel_project, j["workspace"], edit=j)
        self.refresh_table(rebuild=True)

    def clone_job(self):
        if self._ro():  # someone else's project
            return
        j = self.sel_job()
        if j and j.get("imported"):
            messagebox.showinfo("Clone job", f"{j['id']} was imported; use Import… to import "
                                             "something else.")
        elif j:
            job_dialog.JobDialog(self, self.sel_project, j["workspace"], clone=j)

    def after_queue(self, p, job):
        self.refresh_table(rebuild=True)
        self._update_info()
        if self.table.exists(job["id"]):
            self.table.selection_set(job["id"])
            self.table.see(job["id"])

    def stop_job(self):
        if self._ro():  # someone else's project
            return
        j = self.sel_job()
        if self._running_dashboard(j):
            self.close_dashboard(j)  # stopping a dashboard is closing it: done, not killed
        elif j and j["status"] in shared_defs.ACTIVE:
            if messagebox.askyesno("Stop job", f"Stop {j['id']} ({j['cmd']})?"):
                self.sched.stop(self.sel_project, j)
                self.refresh_table(rebuild=True)
        elif j and j["status"] == "queued":
            self._cancel(j)

    def kill_job(self):
        if self._ro():  # someone else's project
            return
        j = self.sel_job()
        if j and j["status"] in shared_defs.ACTIVE:
            if messagebox.askyesno("Kill job",
                                   f"Kill {j['id']} ({j['cmd']}) immediately?\n\nThe process is "
                                   "terminated without a clean shutdown; Stop is gentler."):
                self.sched.kill(self.sel_project, j)
                self.refresh_table(rebuild=True)
        elif j and j["status"] == "queued":
            self._cancel(j)

    def _cancel(self, j):
        if messagebox.askyesno("Cancel job", f"Take {j['id']} ({j['cmd']}) out of the queue?"):
            j.update(status="killed", ended=project_files.now())
            self.sel_project.save()
            self.refresh_table(rebuild=True)

    def requeue_job(self):
        if self._ro():  # someone else's project
            return
        j = self.sel_job()
        if not j or j["status"] in shared_defs.ACTIVE + ("queued",):
            return
        if j["status"] == "done" and not messagebox.askyesno(
                "Re-run job", f"{j['id']} finished successfully. Run it again in the same "
                              f"folder (outputs may be overwritten)?"):
            return
        self._requeue(j)

    def _requeue(self, j):
        """Queue a job again. It waits again for every job it takes inputs from (its Inputs),
        and jobs that were blocked because this one stopped are queued again too, after it."""
        p = self.sel_project
        again, todo = [], [j]
        while todo:
            x = todo.pop(0)
            if x is not j:
                again.append(x["id"])
            x["deps"] = [i for i in dict.fromkeys(list(x.get("inputs") or []) +
                                                  list(x.get("deps") or []))
                         if i != x["id"] and p.job(i) is not None]
            x.update(status="queued", order=time.time() + len(again) * 1e-3, started=None,
                     ended=None, pid=None, exit_code=None, gpu_assigned=None, gpu_claims=None,
                     closing=None, blocked_by=None)
            todo += [y for y in p.jobs() if y["status"] == "blocked" and y not in todo
                     and x["id"] in y.get("deps", [])
                     and re.search(rf"\b{x['id']}\b", y.get("blocked_by") or "")]
        p.save()
        self.refresh_table(rebuild=True)
        self._update_dash_button()
        if again:
            self.status_note(f"{j['id']} queued again; {', '.join(again)}, blocked because it "
                             "stopped, queued again too (after it).")

    def move_job(self, step):
        if self._ro():
            return
        j, p = self.sel_job(), self.sel_project
        if not j or j["status"] != "queued":
            return
        q = sorted((x for x in p.jobs() if x["status"] == "queued"), key=lambda x: x["order"])
        i = q.index(j)
        k = i + step
        if 0 <= k < len(q):
            q[i]["order"], q[k]["order"] = q[k]["order"], q[i]["order"]
            p.save()
            self.refresh_table(rebuild=True)

    def remove_job(self):
        if self._ro():  # someone else's project
            return
        j, p = self.sel_job(), self.sel_project
        if not j:
            return
        if j["status"] in shared_defs.ACTIVE:
            messagebox.showinfo("Job running", "Stop or kill the job before deleting it.")
            return
        if j.get("editing"):
            messagebox.showinfo("Job open", f"{j['id']} is open for editing; close that first.")
            return
        shared = j["cmd"] in shared_defs.SHARED_OUTPUT_CMDS
        targets = [j["jobdir"]] + (list(j.get("outputs", {}).values()) if shared else [])
        if j["cmd"] in shared_defs.IMPORT_CMDS and j.get("outdir") and j["outdir"] != j["jobdir"]:
            targets.append(j["outdir"])  # its folder in <datadir>/cryoDRGN_import_particles
        if importing.in_place(j):  # its outputs are another project's files: only our job folder goes
            targets = [j["jobdir"]]
        listing = "\n".join(t for t in targets if os.path.exists(t)) or "(nothing on disk yet)"
        waiting = [x for x in p.jobs() if j["id"] in x.get("deps", []) and form_autofill.editable(x)]
        used = [x["id"] for x in p.jobs() if j["id"] in x.get("deps", []) and not form_autofill.editable(x)]
        note = ""
        if waiting:
            note += (f"\n\n{', '.join(x['id'] for x in waiting)} use(s) its outputs and haven't "
                     "run yet; they will be marked blocked (edit them to pick other inputs).")
        if used:
            note += f"\n\n{', '.join(used)} already used its outputs."
        if not messagebox.askyesno(
                "Delete job", f"Delete {j['id']} ({j['cmd']}) and everything it created?\n\n"
                              f"{listing}{note}\n\nThis can't be undone.", default="no"):
            return
        failed = []
        for t in targets:
            try:
                if os.path.isdir(t):
                    shutil.rmtree(t)
                elif os.path.lexists(t):
                    os.remove(t)
            except OSError as e:
                failed.append(f"{t}: {e.strerror}")
        for x in waiting:  # their input is gone: hold them until they are edited
            x["deps"] = [d for d in x.get("deps", []) if d != j["id"]]
            x.update(status="blocked", ended=project_files.now(), blocked_by=f"deleted {j['id']}")
        p.d["jobs"].remove(j)
        p.save()
        self.refresh_table(rebuild=True)
        self._update_info()
        self._show_log(force=True)
        if failed:
            messagebox.showwarning("Some files were not deleted",
                                   "These could not be removed:\n\n" + "\n".join(failed))

    def open_folder(self):
        j = self.sel_job()
        path = j.get("outdir", j["jobdir"]) if j else (self.sel_project.ws_dir(self.sel_ws) if self.sel_ws
                                      else self.sel_project.root if self.sel_project else None)
        if not path:
            return
        if not os.path.isdir(path):
            if self._ro() or (j and importing.in_place(j)):  # never make folders in others' projects
                messagebox.showinfo("Folder", f"{path}\n\ndoesn't exist (yet).")
                return
            os.makedirs(path, exist_ok=True)
        self._open_path(path)

    def copy_command(self):
        j = self.sel_job()
        if j:
            self.clipboard_clear()
            self.clipboard_append(f"cd {shlex.quote(j['jobdir'])} && {shlex.join(j['argv'])}")

    # -- closing ------------------------------------------------------------- #
    def on_close(self):
        self._save_settings()
        dash = [(p, j) for p, j in self.sched.all_jobs() if j["cmd"] in job_staging.DASHBOARD_CMDS
                and j["status"] == "running" and not gpu_monitor.elsewhere(j)]
        if dash:
            idle = dashboards.dashboard_idle_hours()
            ans = messagebox.askyesnocancel(
                "Close cryoDRGN GUI",
                f"{len(dash)} dashboard(s) still open: {', '.join(j['id'] for _, j in dash)}."
                "\n\nStop them now?\n\nYes = stop them\nNo = keep them running"
                + (f" (each stops by itself after {dashboards._fmt_hours(idle)} without use)"
                   if idle else ""))
            if ans is None:
                return
            if ans:
                for p, j in dash:
                    j["closing"] = True
                    self.sched.stop(p, j)
        jobs = [j for _, j in self.sched.all_jobs()]
        n_run = sum(j["status"] in shared_defs.ACTIVE for j in jobs)
        n_q = sum(j["status"] == "queued" for j in jobs)
        if n_q and not self.settings["paused"]:
            login = slurm_jobs.slurm_available() and not os.environ.get("SLURM_JOB_ID")
            ans = messagebox.askyesnocancel(
                "Close cryoDRGN GUI",
                f"{n_run} running job(s) will keep running after you close (and jobs "
                "already in SLURM's queue, including those waiting there for another SLURM "
                "job, are started by SLURM).\n"
                f"{n_q} job(s) are still waiting in the GUI's queue.\n\n"
                "Keep starting queued jobs in the background while the window is closed?\n\n"
                "Yes = background queue runner (stops when the queue is empty or you reopen "
                "the GUI)\nNo = queued jobs wait until you reopen the GUI"
                + ("\n\nOn a cluster login node, programs left running are often stopped "
                   "when you log out. The waiting jobs then simply wait until you open the "
                   "GUI again: nothing is lost." if login else ""))
            if ans is None:
                return
            for p in self.projects:
                project_locks.release_lock(p)
            if ans:
                os.makedirs(locations.CONFIG_DIR, exist_ok=True)
                with open(shared_defs.RUNNER_LOG, "a") as log:
                    subprocess.Popen([sys.executable, version.PROGRAM, "--run-queue"],
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     start_new_session=True)
        for p in self.projects:
            project_locks.release_lock(p)
        try:
            locations.end_cache_session()  # now, or once the jobs this window started have ended
        except Exception as e:
            print("could not tidy the caches:", e, file=sys.stderr)
        self.destroy()
