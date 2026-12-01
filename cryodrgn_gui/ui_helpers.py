"""Clipboard, text size and styles."""

import os
import shlex
import sys

import tkinter as tk
from tkinter import ttk

from . import locations, project_files, widgets


# --------------------------------------------------------------------------- #
# Copy / paste that also works from a Mac keyboard over FastX or X11 forwarding
# --------------------------------------------------------------------------- #
def _clip_text(w):
    """Clipboard text, falling back to the highlighted ('primary') selection."""
    for sel in ("CLIPBOARD", "PRIMARY"):
        try:
            return w.selection_get(selection=sel) if sel == "PRIMARY" else w.clipboard_get()
        except tk.TclError:
            continue
    return None


def _editable(w):
    try:
        return str(w.cget("state")) not in ("disabled", "readonly")
    except tk.TclError:
        return False


def _paste(event):
    w = event.widget
    if not _editable(w):
        return "break"
    text = _clip_text(w)
    if text is None:
        return "break"
    is_text = isinstance(w, tk.Text)
    if not is_text:  # single-line fields: newlines from a copied path become nothing
        text = " ".join(part.strip() for part in text.splitlines() if part.strip())
    try:
        w.delete("sel.first", "sel.last")
    except tk.TclError:
        pass
    w.insert("insert", text)
    if is_text:
        w.see("insert")
    return "break"


def _copy(event, cut=False):
    w = event.widget
    try:
        text = w.selection_get()
    except tk.TclError:
        return "break"
    w.clipboard_clear()
    w.clipboard_append(text)
    if cut and _editable(w):
        try:
            w.delete("sel.first", "sel.last")
        except tk.TclError:
            pass
    return "break"


def _select_all(event):
    w = event.widget
    if isinstance(w, tk.Text):
        w.tag_add("sel", "1.0", "end-1c")
    else:
        w.selection_range(0, "end")
        w.icursor("end")
    return "break"


def _context_menu(event):
    w = event.widget
    try:
        w.focus_set()
    except tk.TclError:
        pass
    m = tk.Menu(w, tearoff=0)
    can_edit = _editable(w)
    try:
        has_sel = bool(w.selection_get())
    except tk.TclError:
        has_sel = False
    m.add_command(label="Cut", state="normal" if can_edit and has_sel else "disabled",
                  command=lambda: _copy(type("E", (), {"widget": w}), cut=True))
    m.add_command(label="Copy", state="normal" if has_sel else "disabled",
                  command=lambda: _copy(type("E", (), {"widget": w})))
    m.add_command(label="Paste", state="normal" if can_edit else "disabled",
                  command=lambda: _paste(type("E", (), {"widget": w})))
    m.add_separator()
    m.add_command(label="Select all", command=lambda: _select_all(type("E", (), {"widget": w})))
    m.tk_popup(event.x_root, event.y_root)
    return "break"


def install_clipboard(root):
    """Ctrl, Cmd (arrives as Super/Meta) and Alt shortcuts plus a right-click menu."""
    for cls in ("TEntry", "Entry", "TCombobox", "TSpinbox", "Text"):
        root.bind_class(cls, "<<Paste>>", _paste)
        root.bind_class(cls, "<<Copy>>", _copy)
        root.bind_class(cls, "<<Cut>>", lambda e: _copy(e, cut=True))
        root.bind_class(cls, "<<SelectAll>>", _select_all)
        root.bind_class(cls, "<Button-3>", _context_menu)
    for virtual, key in (("<<Paste>>", "v"), ("<<Copy>>", "c"), ("<<Cut>>", "x"),
                         ("<<SelectAll>>", "a")):
        for mod in ("Control", "Mod4", "Meta", "Mod1"):  # Mod4/Meta: Mac Cmd; Mod1: Alt/Option
            for k in (key, key.upper()):
                try:
                    root.event_add(virtual, f"<{mod}-{k}>")
                except tk.TclError:
                    pass


_UI_SCALE = []


def ui_scale(win):
    """How much larger than on a standard 96-dpi screen to draw text and windows:
    --scale / $CRYODRGN_GUI_SCALE or "ui_scale" in settings.json if set (e.g. 1.5), else
    what the screen reports. Remote desktops (FastX, VNC) often report 96 dpi whatever the
    monitor, so on a high-resolution screen set it yourself."""
    if not _UI_SCALE:
        scale = None
        for v in (os.environ.get("CRYODRGN_GUI_SCALE"), project_files.read_json(locations.SETTINGS, {}).get("ui_scale")):
            try:
                scale = float(v) if v not in (None, "") else None
            except (TypeError, ValueError):
                scale = None
            if scale:
                break
        if not scale:
            try:
                scale = win.winfo_fpixels("1i") / 96.0
            except tk.TclError:
                scale = 1.0
        _UI_SCALE.append(min(max(scale, 0.75), 4.0))
    return _UI_SCALE[0]


def px(win, n):
    """n pixels on a 96-dpi screen, in this screen's pixels."""
    return int(round(n * ui_scale(win)))


def fit_geometry(win, width, height):
    """Open at the preferred size (scaled like the text), but never bigger than the screen."""
    w = min(px(win, width), win.winfo_screenwidth() - 40)
    h = min(px(win, height), win.winfo_screenheight() - 80)
    win.geometry(f"{max(w, 400)}x{max(h, 300)}")


def style_app(root):
    install_clipboard(root)
    widgets.install_wheel(root)
    s = ttk.Style(root)
    if "clam" in s.theme_names():
        s.theme_use("clam")
    apply_fonts(root)
    try:
        if root.tk.call("::tk::pkgconfig", "get", "fontsystem") != "xft":
            print("Note: this Tk was built without Xft, so it can only use the X server's "
                  "fixed-size fonts: text jumps between a few sizes and can look uneven. A Tk "
                  "built with Xft fixes that (in a conda env: conda-forge's 'tk' package, xft "
                  "build).", file=sys.stderr)
    except tk.TclError:
        pass


def apply_fonts(root):
    """Size every font (and list row) from the current scale; run again after a change and
    every open window follows, since all text uses these named fonts."""
    s = ttk.Style(root)
    # Every font in pixels from one scale, so all text grows and shrinks together. (Tk's
    # own fonts are in pixels while sizes like 13 are in points, which follow the dpi the
    # display reports - that made some labels change size between displays and not others.)
    from tkinter import font as tkfont
    sizes = {"TkDefaultFont": 13, "TkTextFont": 13, "TkFixedFont": 13, "TkMenuFont": 13,
             "TkHeadingFont": 13, "TkCaptionFont": 13, "TkSmallCaptionFont": 12,
             "TkIconFont": 12, "TkTooltipFont": 12}
    for name, size in sizes.items():
        try:
            tkfont.nametofont(name).configure(size=-px(root, size))
        except tk.TclError:
            pass
    base = tkfont.nametofont("TkDefaultFont")

    def derived(name, size, weight="normal"):
        root._fonts = getattr(root, "_fonts", {})  # keep a reference (fonts die with it)
        f = root._fonts.get(name) or base.copy()
        f.configure(size=-px(root, size), weight=weight)
        root._fonts[name] = f
        return f
    s.configure("Title.TLabel", font=derived("title", 17, "bold"))
    s.configure("Req.TLabel", font=derived("req", 13, "bold"))
    s.configure("Help.TLabel", foreground="#666666", font=derived("help", 12))
    s.configure("Help.TCheckbutton", font=derived("help", 12))  # (a tick box inside a setting)
    s.configure("Info.TLabel", foreground="#333333")
    s.configure("Accent.TButton", font=derived("accent", 13, "bold"))
    # list rows tall enough for the text at any scale
    s.configure("Treeview", rowheight=base.metrics("linespace") + px(root, 6))


def screen_scale(win):
    """The scale the screen itself reports (what the GUI uses when nothing is set)."""
    try:
        return min(max(win.winfo_fpixels("1i") / 96.0, 0.75), 4.0)
    except tk.TclError:
        return 1.0


_TICK_PAD = {}  # text size -> pixels


def tick_pad(parent):
    """How much wider an optional setting's name is (tick box + gap + name) than a required
    setting's plain name of the same width; required names get it as a left margin, so
    every setting's text box starts at the same place. Measured for the current text size."""
    key = ui_scale(parent)
    if key not in _TICK_PAD:
        c = ttk.Checkbutton(parent, text="x", width=24)
        lab = ttk.Label(parent, text="x", width=24, style="Req.TLabel")
        _TICK_PAD[key] = max(0, c.winfo_reqwidth() - lab.winfo_reqwidth())
        c.destroy()
        lab.destroy()
    return _TICK_PAD[key]


def set_ui_scale(root, scale):
    """Change the text size now: fonts and list rows everywhere, and the fixed columns of
    open lists (and the project list's width) so their text still fits. Windows keep their
    size - resize them yourself if you like. Returns the scale used (between 0.75 and 4)."""
    old = ui_scale(root)
    new = round(min(max(scale, 0.75), 4.0), 2)
    if new == old:
        return new
    _UI_SCALE[0] = new
    apply_fonts(root)
    ratio = new / old
    todo = [root]
    while todo:
        w = todo.pop()
        todo.extend(w.winfo_children())
        if isinstance(w, ttk.PanedWindow) and str(w.cget("orient")) == "horizontal":
            for k in range(len(w.panes()) - 1):  # e.g. the project list beside the jobs
                try:
                    w.sashpos(k, int(w.sashpos(k) * ratio))
                except tk.TclError:
                    pass
        if getattr(w, "tick_aligned", False):  # a required setting's name (see tick_pad)
            w.configure(padding=(tick_pad(w), 0, 0, 0))
        if isinstance(w, ttk.Treeview):
            for c in ("#0",) + tuple(w["columns"]):
                if str(w.column(c, "stretch")) in ("1", "True", "true"):
                    continue  # (a stretching column takes whatever room is left)
                try:
                    w.column(c, width=max(20, int(w.column(c, "width") * ratio)),
                             minwidth=max(10, int(w.column(c, "minwidth") * ratio)))
                except tk.TclError:
                    pass
    return new


def preview_text(form, extra=""):
    _, errors, pos, opt = form.argv()
    head = shlex.join([form.prog, form.cmd] + [t for g in pos for t in g])
    text = " \\\n".join([head] + ["    " + shlex.join(g) for g in opt if g])
    if extra:
        text = extra + "\n" + text
    if errors:
        text += "\n\n# still needed:\n" + "\n".join(f"#  - {e}" for e in errors)
    return text
