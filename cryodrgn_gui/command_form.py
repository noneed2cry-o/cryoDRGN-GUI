"""A job's form: one row per cryoDRGN option."""

import argparse
import os
import re
import shlex

import tkinter as tk
from tkinter import ttk

from . import command_forms, form_autofill, widgets


class Field:
    """One argparse argument rendered as a row of widgets."""

    def __init__(self, parent, action, on_change, provider=None):
        a = self.a = action
        self.provider = provider
        self.positional = not a.option_strings
        self.flag_only = isinstance(a, widgets.FLAG_ONLY) or a.nargs == 0
        self.always_on = a.required or self.positional
        self.flag = max(a.option_strings, key=len) if a.option_strings else None
        self.title = self.flag or (a.metavar if isinstance(a.metavar, str) else a.dest)
        self.numeric = a.type in (int, float)
        # "epoch" means a number (z.N.pkl / weights.N.pkl), even where cryoDRGN declares it as
        # text (analyze_landscape, make_movies): no file buttons, whole numbers only
        self.is_epoch = a.dest == "epoch"
        self.many = a.nargs not in (None, "?")

        self.enabled = tk.BooleanVar(value=self.always_on)
        self.untick_hooks = []  # run when you untick this setting yourself
        self.value = tk.StringVar(value=self._default_text())
        self.enabled.trace_add("write", lambda *_: (self._sync(), on_change()))
        self.value.trace_add("write", lambda *_: on_change())

        self.frame = ttk.Frame(parent, padding=(4, 3))
        self.frame.columnconfigure(1, weight=1)
        if self.always_on:  # (indented like a tick box's name, so the text boxes line up)
            name = ttk.Label(self.frame, text=self.title, style="Req.TLabel", width=24,
                             anchor="w", padding=(ui_helpers.tick_pad(self.frame), 0, 0, 0))
            name.tick_aligned = True
            name.grid(row=0, column=0, sticky="w")
        else:
            ttk.Checkbutton(self.frame, text=self.title, variable=self.enabled, width=24,
                            command=self._clicked).grid(row=0, column=0, sticky="w")

        self.widget, self.buttons = None, []
        if not self.flag_only:
            if a.choices:
                self.widget = ttk.Combobox(self.frame, textvariable=self.value,
                                           values=[str(c) for c in a.choices])
            elif self.is_epoch:  # type a number, or pick one of the epochs that exist
                self.widget = ttk.Combobox(self.frame, textvariable=self.value, width=10,
                                           values=[])
            else:
                self.widget = ttk.Entry(self.frame, textvariable=self.value)
            self.widget.grid(row=0, column=1, sticky="w" if self.is_epoch else "ew",
                             padx=(4, 4))
            if not a.choices and not self.numeric and not self.is_epoch:
                specs = [("File…", lambda: self._browse(False)),
                         ("Folder…", lambda: self._browse(True))]
                if provider is not None:
                    specs.append(("Job…", lambda: self._pick_job()))
                for col, (label, cmd) in enumerate(specs, start=2):
                    b = ttk.Button(self.frame, text=label, width=7, command=cmd)
                    b.grid(row=0, column=col, padx=1)
                    self.buttons.append(b)

        help_text = self._help_text()
        if help_text:
            widgets.autowrap(ttk.Label(self.frame, text=help_text, style="Help.TLabel",
                               justify="left")).grid(row=1, column=0, columnspan=5, sticky="ew",
                                                     padx=(24 if not self.always_on else 2, 0))
        self.search_text = f"{self.title} {a.dest} {help_text}".lower()
        self._sync()

    def _clicked(self):
        """You ticked / unticked this setting's box. Unticked, it shows cryoDRGN's default
        again (an unticked setting isn't passed to cryoDRGN, so its default is what is
        used). Settings without a default, e.g. a path, keep what you typed, in case you
        tick them again. (Only your clicks do this, not the GUI filling in the form.)"""
        if self.enabled.get():
            return
        d = self._default_text()
        if d and not self.flag_only and self.value.get() != d:
            self.value.set(d)
        for hook in self.untick_hooks:
            hook()

    def _default_text(self):
        d = self.a.default
        if d is None or d is argparse.SUPPRESS or isinstance(d, bool):
            return ""
        if isinstance(d, (list, tuple)):
            return " ".join(str(x) for x in d)
        return str(d)

    def _help_text(self):
        a, h = self.a, self.a.help or ""
        if "%(" in h:
            try:
                h = h % {**vars(a), "prog": "", "default": a.default}
            except Exception:
                pass
        h = " ".join(h.split())
        extras = []
        if isinstance(a.nargs, int) and a.nargs > 1:
            extras.append(f"{a.nargs} values, space-separated")
        elif a.nargs in ("+", "*"):
            extras.append("one or more values, space-separated")
        if a.type in (int, float):
            extras.append(a.type.__name__)
        if self._default_text() and not self.positional and "default" not in h.lower():
            extras.append(f"default: {self._default_text()}")
        return h + (f"  [{'; '.join(extras)}]" if extras else "")

    def _sync(self):
        on = self.enabled.get()
        if self.widget is not None:
            if isinstance(self.widget, ttk.Combobox):
                # (unticked: shows the value greyed out; an epoch locked to an analyze job's
                # epoch can't be changed either)
                self.widget.configure(state=("normal" if self.is_epoch else "readonly")
                                      if on and not getattr(self, "locked", False)
                                      else "disabled")
            else:
                self.widget.configure(state="normal" if on else "disabled")
        for b in self.buttons:
            b.configure(state="normal" if on else "disabled")

    def _put(self, paths):
        if not paths:
            return
        if not self.always_on:  # picking a file for an optional setting switches it on
            self.enabled.set(True)
        if self.many:
            joined = " ".join(shlex.quote(p) for p in paths)
            self.value.set(f"{self.value.get().strip()} {joined}".strip())
        else:
            self.value.set(paths[0])

    def _browse(self, folder):
        """File... / Folder...: opens at the workspace folder (job windows set
        browse_start); the value changes only when a file or folder is picked."""
        start = getattr(self, "browse_start", None)
        if not start or not os.path.isdir(start):  # else near what is filled in
            raw = self.value.get().strip()
            if self.many and raw:
                try:
                    raw = shlex.split(raw)[-1]
                except ValueError:
                    raw = ""
            cur = os.path.expanduser(raw)
            start = cur if os.path.isdir(cur) else os.path.dirname(cur)
            if not os.path.isdir(start or ""):
                start = None
        mode = "dir" if folder else ("files" if self.many else "file")
        self._put(widgets.browse(self.frame, mode, start, f"{self.title}", widgets.exts_from_help(self.a.help)))

    def _pick_job(self):
        btn = self.buttons[-1]
        menu = tk.Menu(btn, tearoff=0)
        items = self.provider(self)
        if not items:
            menu.add_command(label="(no matching workspace files or job outputs yet)",
                             state="disabled")
        self._fill_menu(menu, items)
        menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())

    def _fill_menu(self, menu, items):
        """items: (label, path), (label, path, then) where then() runs after picking,
        (label, [items...]) for a sub-menu, or (label, function) for a sub-menu filled
        with function()'s items only when it is opened (a folder's files)."""
        for item in items:
            label, what = item[0], item[1]
            if callable(what):
                sub = tk.Menu(menu, tearoff=0)

                def fill(sub=sub, what=what):
                    if sub.index("end") is None:  # (first time it is opened)
                        got = what()
                        if got:
                            self._fill_menu(sub, got)
                        else:
                            sub.add_command(label="(nothing here)", state="disabled")
                sub.configure(postcommand=fill)
                menu.add_cascade(label=label, menu=sub)
            elif isinstance(what, list):
                sub = tk.Menu(menu, tearoff=0)
                if what:
                    self._fill_menu(sub, what)
                else:
                    sub.add_command(label="(nothing yet)", state="disabled")
                menu.add_cascade(label=label, menu=sub)
            else:
                then = item[2] if len(item) > 2 else None
                menu.add_command(label=label, command=lambda p=what, t=then: (
                    self._put([p]), t and t()))

    def is_dir_field(self):
        h = (self.a.help or "").lower()
        return self.a.dest in ("workdir", "outdir", "datadir", "traindir", "sel_dir") or \
            "director" in h or "folder" in h

    def set_auto(self, value, enable):
        self.value.set(value)
        if not self.always_on:
            self.enabled.set(enable)

    def tokens(self):
        """(argv tokens, error message or None)."""
        a = self.a
        if not self.enabled.get():
            return [], None
        if self.flag_only:
            return [self.flag], None
        raw = self.value.get().strip()
        if not raw:
            if self.positional and a.nargs in ("?", "*"):
                return [], None
            if self.always_on:
                return [], f"{self.title} is required."
            if a.nargs in ("?", "*"):
                return [self.flag], None
            return [], f"{self.title} is ticked but has no value."
        if not self.many:
            vals = [raw]
        else:
            try:
                vals = shlex.split(raw)
            except ValueError as e:
                return [], f"{self.title}: {e}"
            if isinstance(a.nargs, int) and len(vals) != a.nargs:
                return [], f"{self.title} needs exactly {a.nargs} values (got {len(vals)})."
        if a.choices and vals[0] not in [str(c) for c in a.choices]:
            return [], f"{self.title} must be one of: {', '.join(map(str, a.choices))}"
        if self.is_epoch and not all(re.fullmatch(r"-?\d+", v) for v in vals):
            return [], (f"{self.title}: enter just the epoch number (e.g. 19 for z.19.pkl), "
                        "not a file path.")
        if self.numeric:
            for v in vals:
                try:
                    a.type(v)
                except ValueError:
                    return [], f"{self.title}: '{v}' is not a valid {a.type.__name__}."
        vals = [os.path.expanduser(v) if v.startswith("~") else v for v in vals]
        return (vals if self.positional else [self.flag] + vals), None

    def state(self):
        return {"enabled": self.enabled.get(), "value": self.value.get()}

    def load(self, st):
        if not self.always_on:
            self.enabled.set(bool(st.get("enabled")))
        if "value" in st:
            self.value.set(st["value"])


class CommandForm(ttk.Frame):
    """The full form for one cryoDRGN command."""

    def __init__(self, master, prog, pkg, cmd, on_change, provider=None):
        super().__init__(master)
        self.prog, self.pkg, self.cmd = prog, pkg, cmd
        self.parser = command_forms.get_parser(prog, pkg, cmd)
        self.output_fields = []

        top = self.top = ttk.Frame(self, padding=(8, 6))
        top.pack(fill="x")
        ttk.Label(top, text=f"{prog} {cmd}", style="Title.TLabel").pack(anchor="w")
        if self.parser.description:
            widgets.autowrap(ttk.Label(top, text=self.parser.description, justify="left")).pack(
                anchor="w", fill="x", pady=(2, 4))
        if cmd in command_forms.COMMAND_NOTES:
            widgets.autowrap(ttk.Label(top, text="Note: " + command_forms.COMMAND_NOTES[cmd], justify="left",
                               foreground="#8a4b00")).pack(anchor="w", fill="x", pady=(0, 4))
        self.make_csg = None
        if cmd in form_autofill.CSG_CMDS:
            self.make_csg = tk.BooleanVar(value=True)
            ttk.Checkbutton(top, variable=self.make_csg, command=on_change,
                            text="Also write a cryoSPARC .csg (for Import Result Group)").pack(
                anchor="w")
            widgets.autowrap(ttk.Label(top, style="Help.TLabel", justify="left",
                               text="Uses the .csg next to the input .cs as the template. "
                                    "Fields kept in another file (a refinement's passthrough "
                                    "file) are filtered to the same particles by uid.")).pack(
                anchor="w", fill="x", padx=(22, 0), pady=(0, 4))
        bar = self.top_bar = widgets.WrapFrame(top)
        bar.pack(fill="x")
        box = ttk.Frame(bar)
        ttk.Label(box, text="Find option:").pack(side="left")
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_: self._apply_filter())
        ttk.Entry(box, textvariable=self.filter_var, width=28).pack(side="left", padx=4)
        bar.add(box)
        if self.parser.epilog:
            self.ex_btn = bar.add(ttk.Button(bar, text="Show examples",
                                             command=self._toggle_examples), gap=16)
            self.examples = tk.Text(top, height=12, wrap="none", font="TkFixedFont",
                                    background="#f6f6f6")
            self.examples.insert("1.0", self.parser.epilog)
            self.examples.configure(state="disabled")

        self.scroll = widgets.ScrollFrame(self)
        self.scroll.pack(fill="both", expand=True)
        body = self.scroll.inner
        self.fields, self.groups = [], []
        required = [a for a in self.parser._actions
                    if not isinstance(a, widgets.SKIP) and a.help != argparse.SUPPRESS
                    and (a.required or not a.option_strings)]
        common = [a for d in command_forms.FORM_COMMON.get(cmd, []) for a in self.parser._actions
                  if a.dest == d and a not in required]
        if required:
            self._add_group(body, "Required arguments / inputs", required, on_change, provider)
        if common:  # e.g. the number of epochs: optional, but often changed
            self._add_group(body, "Common options", common, on_change, provider)
        required = required + common  # (not listed again further down)
        for g in self.parser._action_groups:
            acts = [a for a in g._group_actions
                    if not isinstance(a, widgets.SKIP) and a.help != argparse.SUPPRESS
                    and a not in required]
            if acts:
                title = "General options" if g.title in widgets.GENERIC_GROUPS else g.title
                self._add_group(body, title, acts, on_change, provider)

        self._link_epochs()

    def _link_epochs(self):
        """When a training folder is chosen, offer the epochs it has (z.N.pkl) and default
        to the latest one."""
        ep = next((f for f in self.fields if f.is_epoch and f.widget is not None), None)
        wd = next((f for f in self.fields if f.a.dest in ("workdir", "traindir")
                   or (f.positional and f.a.dest == "outdir")), None)
        if ep is None or wd is None:
            return

        def update(*_):
            if getattr(self, "epochs_linked", False):
                return  # the job window keeps the epoch list (see _link_analysis)
            path = os.path.expanduser(wd.value.get().strip())
            try:
                names = os.listdir(path) if os.path.isdir(path) else []
            except OSError:
                names = []
            nums = sorted({int(m.group(1)) for n in names
                           if (m := re.fullmatch(r"(?:z|weights)\.(\d+)\.pkl", n))})
            ep.widget.configure(values=[str(n) for n in nums])
            if nums and (not ep.value.get().strip() or ep.value.get().strip() not in
                         [str(n) for n in nums]):
                ep.value.set(str(nums[-1]))
        wd.value.trace_add("write", update)
        update()

    def _add_group(self, body, title, actions, on_change, provider):
        lf = ttk.LabelFrame(body, text=title, padding=(4, 2))
        lf.pack(fill="x", padx=8, pady=5)
        fields = [Field(lf, a, on_change, provider) for a in actions]
        for f in fields:
            f.frame.pack(fill="x")
        self.fields.extend(fields)
        self.groups.append((lf, fields))

    def _toggle_examples(self):
        if self.examples.winfo_ismapped():
            self.examples.pack_forget()
            self.ex_btn.configure(text="Show examples")
        else:
            self.examples.pack(fill="x", pady=(6, 0))
            self.ex_btn.configure(text="Hide examples")

    def _apply_filter(self):
        q = self.filter_var.get().strip().lower()
        for lf, fields in self.groups:
            lf.pack_forget()
            for f in fields:
                f.frame.pack_forget()
        for lf, fields in self.groups:
            shown = [f for f in fields if not q or q in f.search_text]
            if shown:
                lf.pack(fill="x", padx=8, pady=5)
                for f in shown:
                    f.frame.pack(fill="x")
        self.scroll.canvas.yview_moveto(0)

    def argv(self):
        """(args after the command name, errors, positional token groups, option groups)."""
        pos, opt, errors = [], [], []
        by_action = {f.a: f for f in self.fields}
        for a in self.parser._actions:
            f = by_action.get(a)
            if f is None:
                continue
            toks, err = f.tokens()
            if err:
                errors.append(err)
            (pos if f.positional else opt).append(toks)
        return [t for grp in pos + opt for t in grp], errors, pos, opt

    def state(self):
        return {f.a.dest: f.state() for f in self.fields}

    def load(self, data):
        for f in self.fields:
            if f.a.dest in data:
                f.load(data[f.a.dest])

    def retarget(self, old, new):
        """Swap one job folder for another in every field value."""
        for f in self.fields:
            v = f.value.get()
            if old in v:
                f.value.set(v.replace(old, new))


# (used only inside functions: imported last, so that the package loads in order)
from . import ui_helpers  # noqa: E402
