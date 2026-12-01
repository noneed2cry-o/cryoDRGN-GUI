"""GUI building blocks: file browser, scrolling and wrapping frames."""

import argparse
import os
import re
import sys
from datetime import datetime

import tkinter as tk
from tkinter import messagebox, ttk

from . import project_files


# --------------------------------------------------------------------------- #
# GUI
# --------------------------------------------------------------------------- #

SKIP = (argparse._HelpAction, argparse._VersionAction)
FLAG_ONLY = (argparse._StoreTrueAction, argparse._StoreFalseAction,
             argparse._StoreConstAction, argparse._AppendConstAction,
             argparse._CountAction)
GENERIC_GROUPS = {"positional arguments", "options", "optional arguments"}
STATUS_COLORS = {"queued": "#5b6b80", "running": "#1f5fbf", "stopping": "#b36b00",
                 "done": "#1d7a35", "failed": "#b3261e", "killed": "#b36b00",
                 "interrupted": "#b36b00", "blocked": "#7a3db3"}


_LAST_BROWSE_DIR = [None]


def _fmt_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def release_window(obj, keep=()):
    """Unregister the Tcl callbacks ("traces") of the tkinter variables a closed window or
    dropped job form used. Tcl holds those callbacks where Python's garbage collection can't
    see them, and they refer back to the window, so without this every closed window stays
    in memory. Only variables inside `obj` are touched (never the main window's: `keep`)."""
    import types
    keep = {id(v) for v in keep}
    inside = str(obj) if isinstance(obj, tk.Misc) else None
    seen, todo = set(), [obj]
    while todo:
        o = todo.pop()
        if id(o) in seen:
            continue
        seen.add(id(o))
        if isinstance(o, tk.Variable):
            if id(o) not in keep:
                try:
                    for mode, cb in o.trace_info():
                        o.trace_remove(mode, cb)
                except tk.TclError:
                    pass
            continue
        if isinstance(o, (tk.Tk, project_files.Project)):
            continue  # the main window, a project: never followed
        if isinstance(o, tk.Misc):
            if inside and not str(o).startswith(inside):
                continue  # a widget outside the window
            todo.extend(v for k, v in vars(o).items() if k not in ("master", "tk"))
        elif isinstance(o, dict):
            todo.extend(o.values())
        elif isinstance(o, (list, tuple, set)):
            todo.extend(o)
        elif isinstance(o, types.MethodType):
            todo.append(o.__self__)
        elif isinstance(o, types.FunctionType):
            todo.extend(c.cell_contents for c in (o.__closure__ or ())
                        if c.cell_contents is not None)
        elif type(o).__module__.startswith(__package__ + ".") and hasattr(o, "__dict__"):
            todo.extend(vars(o).values())  # e.g. a Field


class ReleasingToplevel(tk.Toplevel):
    """A window that gives its memory back when it closes (release_window)."""

    def destroy(self):
        try:
            app = self.nametowidget(".")
            release_window(self, keep=[v for v in vars(app).values()
                                       if isinstance(v, tk.Variable)])
        except Exception as e:  # never stop a window from closing
            print("could not release a closed window:", e, file=sys.stderr)
        super().destroy()


class FileBrowser(ReleasingToplevel):
    """File/folder picker with a vertical, sortable list (Tk's own dialog scrolls sideways).

    mode: "file" (one file), "files" (several), "dir" (a folder), "save" (a new file name).
    """

    def __init__(self, parent, mode="file", start=None, title=None, exts=None):
        super().__init__(parent)
        self.mode, self.result = mode, []
        self.title(title or {"dir": "Choose a folder", "files": "Choose files",
                             "save": "Save as"}.get(mode, "Choose a file"))
        self.transient(parent.winfo_toplevel())
        ui_helpers.fit_geometry(self, 900, 560)
        self.minsize(360, 300)
        self.sort_key, self.sort_rev = "name", False

        top = ttk.Frame(self, padding=(8, 8, 8, 4))
        top.pack(fill="x")
        # buttons are packed before the path box so a narrow window shrinks the box, not them
        ttk.Button(top, text="Up", width=6, command=self._up).pack(side="left")
        ttk.Button(top, text="Refresh", command=lambda: self._go(self.cwd)).pack(
            side="right", padx=(4, 0))
        ttk.Button(top, text="Go", width=4,
                   command=lambda: self._go(self.path_var.get())).pack(side="right")
        self.path_var = tk.StringVar()
        pe = ttk.Entry(top, textvariable=self.path_var, width=10)
        pe.pack(side="left", fill="x", expand=True, padx=6)
        pe.bind("<Return>", lambda e: self._go(self.path_var.get()))

        opts = WrapFrame(self, padding=(8, 0, 8, 4))
        opts.pack(fill="x")
        self.filters = [("All files", None)]
        if exts and mode != "dir":
            pats = " ".join(f"*{e}" for e in exts)
            self.filters.insert(0, (f"Matching files ({pats})", tuple(exts)))
        box = ttk.Frame(opts)
        ttk.Label(box, text="Show:").pack(side="left")
        self.filter_var = tk.StringVar(value=self.filters[0][0])
        fc = ttk.Combobox(box, state="readonly", width=34, textvariable=self.filter_var,
                          values=[f[0] for f in self.filters])
        fc.pack(side="left", padx=4)
        opts.add(box)
        fc.bind("<<ComboboxSelected>>", lambda e: self._go(self.cwd))
        if mode == "dir":
            fc.configure(state="disabled")
        self.hidden = tk.BooleanVar(value=False)
        opts.add(ttk.Checkbutton(opts, text="Show hidden", variable=self.hidden,
                                 command=lambda: self._go(self.cwd)), gap=8)
        self.find_var = tk.StringVar()
        self.find_var.trace_add("write", lambda *_: self._fill())
        box = ttk.Frame(opts)
        ttk.Label(box, text="Find:").pack(side="left", padx=(0, 4))
        ttk.Entry(box, textvariable=self.find_var, width=18).pack(side="left")
        opts.add(box, gap=8)

        mid = ttk.Frame(self, padding=(8, 0, 8, 0))
        mid.pack(fill="both", expand=True)
        cols = ("size", "modified")
        self.tree = ttk.Treeview(mid, columns=cols, show="tree headings",
                                 selectmode="extended" if mode == "files" else "browse")
        self.tree.heading("#0", text="Name", command=lambda: self._sort("name"))
        self.tree.heading("size", text="Size", command=lambda: self._sort("size"))
        self.tree.heading("modified", text="Modified", command=lambda: self._sort("modified"))
        self.tree.column("#0", width=ui_helpers.px(self, 520), stretch=True)
        self.tree.column("size", width=ui_helpers.px(self, 100), stretch=False, anchor="e")
        self.tree.column("modified", width=ui_helpers.px(self, 150), stretch=False)
        self.tree.tag_configure("dir", foreground="#1f4e8c")
        self.tree.tag_configure("other", foreground="#999999")
        ys = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ys.set)
        ys.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        for seq, step in (("<Button-4>", -3), ("<Button-5>", 3)):
            self.tree.bind(seq, lambda e, s=step: (self.tree.yview_scroll(s, "units"), "break")[1])
        self.tree.bind("<MouseWheel>", lambda e: (self.tree.yview_scroll(
            -3 if e.delta > 0 else 3, "units"), "break")[1])
        self.tree.bind("<Double-1>", self._activate)
        self.tree.bind("<Return>", self._activate)
        self.tree.bind("<BackSpace>", lambda e: self._up())
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(fill="x", side="bottom", before=mid)  # keep the buttons when short
        ttk.Button(bottom, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bottom, style="Accent.TButton", command=self._ok,
                   text={"dir": "Use this folder", "save": "Save"}.get(mode, "Open")
                   ).pack(side="right", padx=6)
        self.name_var = tk.StringVar()
        if mode in ("file", "save"):
            ttk.Label(bottom, text="File name:").pack(side="left")
            ne = ttk.Entry(bottom, textvariable=self.name_var, width=10)
            ne.pack(side="left", fill="x", expand=True, padx=6)
            ne.bind("<Return>", lambda e: self._ok())
        else:
            self.status = autowrap(ttk.Label(
                bottom, style="Help.TLabel",
                text="Double-click a folder to open it. "
                + ("Ctrl/Shift-click to pick several files." if mode == "files" else
                   "Select a folder, or open it and press 'Use this folder'.")), minimum=60)
            self.status.pack(side="left", fill="x", expand=True)
        self.bind("<Escape>", lambda e: self.destroy())

        start = os.path.expanduser(start or "") if start else ""
        if start and not os.path.isdir(start):
            if mode == "save" and os.path.basename(start):
                self.name_var.set(os.path.basename(start))
            start = os.path.dirname(start)
        if not start or not os.path.isdir(start):
            start = _LAST_BROWSE_DIR[0] or os.getcwd()
        self._go(start)
        self.tree.focus_set()
        self.grab_set()
        self.wait_window()

    # -- listing -------------------------------------------------------------- #
    def _go(self, path):
        path = os.path.abspath(os.path.expanduser(path.strip() or "/"))
        if os.path.isfile(path) and self.mode != "dir":
            self.result = [path]
            self._finish()
            return
        if not os.path.isdir(path):
            messagebox.showerror("Not found", f"No such folder:\n{path}", parent=self)
            self.path_var.set(self.cwd)
            return
        try:
            names = os.listdir(path)
        except OSError as e:
            messagebox.showerror("Can't open folder", f"{path}\n\n{e.strerror}", parent=self)
            self.path_var.set(self.cwd)
            return
        self.cwd = path
        self.path_var.set(path)
        exts = dict(self.filters).get(self.filter_var.get())
        self.entries = []
        for n in names:
            if n.startswith(".") and not self.hidden.get():
                continue
            full = os.path.join(path, n)
            try:
                st = os.stat(full)
                isdir = os.path.isdir(full)
            except OSError:
                continue
            matches = isdir or exts is None or n.lower().endswith(exts)
            if self.mode == "dir" and not isdir:
                matches = False
            if not isdir and not matches and self.mode != "dir":
                continue  # hide non-matching files
            self.entries.append((n, isdir, st.st_size, st.st_mtime, matches))
        self._fill()

    def _fill(self):
        q = self.find_var.get().strip().lower()
        rows = [e for e in getattr(self, "entries", []) if not q or q in e[0].lower()]
        def natural(name):  # particles_2 before particles_10
            return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name.lower())]
        key = {"name": lambda e: natural(e[0]), "size": lambda e: e[2],
               "modified": lambda e: e[3]}[self.sort_key]
        rows.sort(key=key, reverse=self.sort_rev)
        rows.sort(key=lambda e: not e[1])  # folders first
        self.tree.delete(*self.tree.get_children())
        for n, isdir, size, mtime, matches in rows:
            self.tree.insert("", "end", iid=n, text=(n + "/") if isdir else n,
                             tags=("dir" if isdir else "file" if matches else "other",),
                             values=("" if isdir else _fmt_size(size),
                                     datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")))
        for col, label in (("#0", "Name"), ("size", "Size"), ("modified", "Modified")):
            k = "name" if col == "#0" else col
            arrow = (" ▼" if self.sort_rev else " ▲") if k == self.sort_key else ""
            self.tree.heading(col, text=label + arrow)
        kids = self.tree.get_children()
        if kids:
            self.tree.focus(kids[0])
        self.tree.yview_moveto(0)

    def _sort(self, key):
        self.sort_rev = (not self.sort_rev) if key == self.sort_key else (key != "name")
        self.sort_key = key
        self._fill()

    # -- actions -------------------------------------------------------------- #
    def _up(self):
        parent = os.path.dirname(self.cwd)
        if parent and parent != self.cwd:
            child = os.path.basename(self.cwd)
            self._go(parent)
            if self.tree.exists(child):
                self.tree.selection_set(child)
                self.tree.see(child)

    def _is_dir(self, iid):
        return os.path.isdir(os.path.join(self.cwd, iid))

    def _on_select(self, _=None):
        sel = self.tree.selection()
        if self.mode in ("file", "save") and len(sel) == 1 and not self._is_dir(sel[0]):
            self.name_var.set(sel[0])

    def _activate(self, event=None):
        if event is not None and getattr(event, "type", None) == tk.EventType.ButtonPress:
            pass
        item = self.tree.focus() or (self.tree.selection() or [None])[0]
        if not item:
            return "break"
        if self._is_dir(item):
            self._go(os.path.join(self.cwd, item))
        elif self.mode != "dir":
            self.tree.selection_set(item)
            self._ok()
        return "break"

    def _ok(self):
        sel = list(self.tree.selection())
        if self.mode == "dir":
            dirs = [s for s in sel if self._is_dir(s)]
            self.result = [os.path.join(self.cwd, dirs[0])] if dirs else [self.cwd]
        elif self.mode == "files":
            files = [os.path.join(self.cwd, s) for s in sel if not self._is_dir(s)]
            if not files:
                if len(sel) == 1:
                    self._go(os.path.join(self.cwd, sel[0]))
                return
            self.result = files
        else:
            name = self.name_var.get().strip()
            if not name and len(sel) == 1 and not self._is_dir(sel[0]):
                name = sel[0]
            if not name:
                if len(sel) == 1 and self._is_dir(sel[0]):
                    self._go(os.path.join(self.cwd, sel[0]))
                return
            full = os.path.join(self.cwd, os.path.expanduser(name))
            if os.path.isdir(full):
                self.name_var.set("")
                self._go(full)
                return
            if self.mode == "file" and not os.path.exists(full):
                messagebox.showerror("Not found", f"No such file:\n{full}", parent=self)
                return
            self.result = [full]
        self._finish()

    def _finish(self):
        if self.result:
            first = self.result[0]
            _LAST_BROWSE_DIR[0] = first if os.path.isdir(first) and self.mode == "dir" \
                else os.path.dirname(first)
        self.destroy()


def browse(parent, mode="file", start=None, title=None, exts=None):
    """List of chosen paths ([] if cancelled)."""
    return FileBrowser(parent, mode, start, title, exts).result


def exts_from_help(text):
    found = re.findall(r"\.(mrcs|mrc|star|cs|txt|pkl|png|yaml|pdb|cif)\b", text or "")
    return tuple(dict.fromkeys(f".{e}" for e in found)) or None


_SCROLLFRAMES = {}  # widget path -> ScrollFrame, for the shared mouse-wheel handler
NATIVE_WHEEL = ("Treeview", "Text", "Listbox", "TCombobox", "TSpinbox", "Spinbox")


class ScrollFrame(ttk.Frame):
    """A vertically scrolling frame; put children in `.inner`.

    min_height: None -> content keeps its natural height (a long form).
                int or callable -> content fills the visible area, but never gets shorter
                than this; below that, a scroll bar appears (a whole window that scrolls).
    """

    def __init__(self, master, min_height=None):
        super().__init__(master)
        self.min_height = min_height
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.refresh())
        _SCROLLFRAMES[str(self.canvas)] = self
        _SCROLLFRAMES[str(self.inner)] = self
        self.bind("<Destroy>", lambda e: (_SCROLLFRAMES.pop(str(self.canvas), None),
                                          _SCROLLFRAMES.pop(str(self.inner), None))
                  if e.widget is self else None)

    def refresh(self):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w <= 1:
            return
        if self.min_height is None:
            self.canvas.itemconfigure(self._win, width=w, height=0)  # 0 = natural height
        else:
            mh = self.min_height() if callable(self.min_height) else self.min_height
            self.canvas.itemconfigure(self._win, width=w, height=max(h, mh))
            # a whole-window scroll bar only shows up when the window is too short
            need = mh > h + 1
            if need and not self.bar.winfo_ismapped():
                self.bar.pack(side="right", fill="y", before=self.canvas)
            elif not need and self.bar.winfo_ismapped():
                self.bar.pack_forget()
                self.canvas.yview_moveto(0)
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def can_scroll(self, up):
        first, last = self.canvas.yview()
        return first > 0.0001 if up else last < 0.9999


def _route_wheel(event):
    """Scroll the innermost scrollable area under the pointer; when it is at its end,
    hand the wheel to the area around it (e.g. the job form, then the whole job window)."""
    w = event.widget
    if isinstance(w, str):
        return
    up = event.num == 4 or getattr(event, "delta", 0) > 0
    while w is not None:
        try:
            if w.winfo_class() in NATIVE_WHEEL:
                return  # lists, logs and drop-downs scroll themselves
        except tk.TclError:
            return
        sf = _SCROLLFRAMES.get(str(w))
        if sf is not None and sf.can_scroll(up):
            sf.canvas.yview_scroll(-3 if up else 3, "units")
            return
        w = w.master


def install_wheel(root):
    for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
        root.bind_all(seq, _route_wheel)


def autowrap(label, pad=12, minimum=120):
    """Let a label's text re-wrap to whatever width it is given."""
    label.configure(wraplength=300)
    label.bind("<Configure>", lambda e: label.configure(
        wraplength=max(minimum, e.width - pad)) if abs(
        int(str(label.cget("wraplength")) or 0) - (e.width - pad)) > 4 else None, add="+")
    return label


class WrapFrame(ttk.Frame):
    """A row of buttons/controls that flows onto more rows when the window is narrow.

    Create each control with this frame as its parent, then `.add()` it.
    align: "left" or "right" (which side each row hugs).
    """

    def __init__(self, master, align="left", padx=2, pady=2, **kw):
        super().__init__(master, **kw)
        self.align, self.padx, self.pady = align, padx, pady
        self.items, self._pending, self._last = [], False, None
        self.bind("<Configure>", lambda e: self.relayout())

    def add(self, widget, gap=0):
        """gap: extra space before this item (when it is not first on its row)."""
        self.items.append((widget, gap))
        widget.bind("<Configure>", lambda e: self.relayout(), add="+")
        self.relayout()
        return widget

    def relayout(self):
        if not self._pending:
            self._pending = True
            self.after_idle(self._layout)

    def _layout(self):
        self._pending = False
        if not self.winfo_exists():
            return
        # place() positions are measured inside the frame's padding
        try:
            pads = [int(float(str(v))) for v in self.cget("padding")]
        except (tk.TclError, ValueError, TypeError):
            pads = []
        pl = pads[0] if pads else 0
        pt = pads[1] if len(pads) > 1 else pl
        pr = pads[2] if len(pads) > 2 else pl
        pb = pads[3] if len(pads) > 3 else pt
        sizes = [(w, g, w.winfo_reqwidth(), w.winfo_reqheight()) for w, g in self.items]
        one_row = sum(ww + g + 2 * self.padx for _, g, ww, _ in sizes)
        width = self.winfo_width() - pl - pr
        if width <= 1:
            width = one_row
        rows, cur, x = [], [], 0
        for w, g, ww, hh in sizes:
            need = ww + 2 * self.padx + (g if cur else 0)
            if cur and x + need > width:
                rows.append((cur, x))
                cur, x, need = [], 0, ww + 2 * self.padx
            cur.append((w, x + (g if cur else 0) + self.padx, hh))
            x += need
        if cur:
            rows.append((cur, x))
        y, layout = 0, []
        for items, row_w in rows:
            rh = max(h for _, _, h in items) + 2 * self.pady
            shift = max(0, width - row_w) if self.align == "right" else 0
            for w, xx, h in items:
                layout.append((w, xx + shift, y + (rh - h) // 2))
            y += rh
        key = (width, tuple((str(w), xx, yy) for w, xx, yy in layout))
        if key == self._last:
            return
        self._last = key
        for w, xx, yy in layout:
            w.place(x=xx, y=yy)
        self.configure(height=max(y, 1) + pt + pb, width=one_row + pl + pr)


# (used only inside functions: imported last, so that the package loads in order)
from . import ui_helpers  # noqa: E402
