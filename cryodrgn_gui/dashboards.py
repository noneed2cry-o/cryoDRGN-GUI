"""Dashboards: starting them, stopping unused ones, and their browser."""

import argparse
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import threading
import time
from importlib import import_module

from . import site_config, locations, gpu_monitor, storage_checks, project_files, project_locks, job_staging


def free_port(start=5050, tries=200):
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
            try:
                sk.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.settimeout(0.3)
        return sk.connect_ex(("127.0.0.1", int(port))) == 0


# A dashboard nobody uses stops by itself after dashboard_idle_hours() (SITE_DASHBOARD_IDLE_H):
# "use" is a request from a browser (any page, plot, volume or progress check), a process of
# its own still running (a ChimeraX render, volume generation) or "Keep it open" in the GUI.
# The dashboard writes the time of its last use to its job folder, and the GUI warns
# DASHBOARD_IDLE_WARN_MIN before it stops.
DASHBOARD_IDLE_WARN_MIN = 15
DASHBOARD_CHECK_S = 60
DASHBOARD_ACTIVITY = ".dashboard_activity"  # in the job folder: {"last", "limit"} (dashboard)
DASHBOARD_KEEP = ".dashboard_keep"          # in the job folder: touched by "Keep it open"


def dashboard_idle_hours():
    """Hours without use before a dashboard stops: $CRYODRGN_GUI_DASHBOARD_IDLE_H, else
    SITE_DASHBOARD_IDLE_H, else 3. 0 means never."""
    for v in (os.environ.get("CRYODRGN_GUI_DASHBOARD_IDLE_H"), site_config.SITE_DASHBOARD_IDLE_H):
        try:
            if v not in (None, "") and float(v) >= 0:
                return float(v)
        except (TypeError, ValueError):
            pass
    return 3.0


def _fmt_hours(h):
    """3 -> '3 h', 1.5 -> '1 h 30 min', 0.25 -> '15 min'."""
    m = int(round(h * 60))
    return (f"{m // 60} h" if m >= 60 else "") + (" " if m >= 60 and m % 60 else "") + \
        (f"{m % 60} min" if m % 60 or m < 60 else "")


def _watch_dashboard_use(jobdir, limit_s):
    """In the dashboard's own process: stop it after `limit_s` seconds without use (see
    above), writing the time of the last use to its job folder once a minute."""
    import flask
    last = [time.time()]
    orig = flask.Flask.__call__

    def tracked(self, environ, start_response):  # every request from a browser
        last[0] = time.time()
        return orig(self, environ, start_response)
    flask.Flask.__call__ = tracked
    me = str(os.getpid())

    def has_children():
        for d in os.listdir("/proc"):
            if d.isdigit():
                try:
                    with open(f"/proc/{d}/stat") as fh:
                        if fh.read().rsplit(")", 1)[1].split()[1] == me:
                            return True
                except (OSError, IndexError):
                    pass
        return False

    def loop():
        while True:
            time.sleep(DASHBOARD_CHECK_S)
            t = time.time()
            if has_children():
                last[0] = t
            try:
                last[0] = max(last[0], os.path.getmtime(os.path.join(jobdir, DASHBOARD_KEEP)))
            except OSError:
                pass
            try:
                project_files.write_json(os.path.join(jobdir, DASHBOARD_ACTIVITY),
                           {"last": last[0], "limit": limit_s, "pid": os.getpid()})
            except OSError:
                pass
            if t - last[0] >= limit_s:
                print(f"\nStopped after {_fmt_hours(limit_s / 3600)} without use. Open "
                      "dashboard (or Re-queue) starts it again; the time limit is "
                      "SITE_DASHBOARD_IDLE_H in cryodrgn_gui/site_config.py.", flush=True)
                os._exit(0)
    threading.Thread(target=loop, daemon=True, name="idle-stop").start()


def dashboard_run(args):
    """A dashboard job: cryoDRGN's dashboard command, started from its own module. The
    `cryodrgn` command would first load every cryoDRGN command (umap and numba included:
    several seconds, and many more files to read from cluster storage) just to run this
    one; it is used instead only if this cryoDRGN's dashboard can't be started this way."""
    try:
        mod = import_module("cryodrgn.commands.dashboard")
        add_args, run = mod.add_args, mod.main
    except Exception as e:
        print(f"(starting the dashboard through the cryodrgn command instead: {e})", flush=True)
        exe = gpu_monitor.resolve_exec("cryodrgn") + ["dashboard"] + list(args)
        os.execv(exe[0], exe)
    parser = argparse.ArgumentParser(prog="cryodrgn dashboard")
    add_args(parser)
    jobdir, hours = os.environ.get("CRYODRGN_GUI_JOB_DIR"), dashboard_idle_hours()
    if jobdir and hours > 0:
        try:
            _watch_dashboard_use(jobdir, hours * 3600)
        except Exception as e:
            print(f"(this dashboard won't stop by itself when unused: {e})", flush=True)
    return run(parser.parse_args(args))


# ---- the dashboard's browser ---------------------------------------------------------- #
# Dashboards open in a browser of their own: a separate profile in
# <cache>/browser/<node>-<display>/, so they never go to a browser you already have open
# (e.g. one with cryoSPARC on another workspace), and each node and desktop session has its
# own (a profile can only be open in one place at a time). That browser is started as soon
# as a dashboard job starts, while the dashboard is still loading, and each dashboard opens
# as a tab in its window. Browsers without separate profiles here (epiphany, konqueror)
# just get the address once the dashboard is ready.
BROWSERS = ("firefox", "google-chrome", "chromium", "chromium-browser", "microsoft-edge",
            "epiphany", "konqueror")  # the first one found on PATH is used
PROFILE_BROWSERS = {"firefox": "firefox", "google-chrome": "chrome", "chromium": "chrome",
                    "chromium-browser": "chrome", "microsoft-edge": "chrome"}
OTHER_NEW_WINDOW = {"epiphany": ["--new-window"], "konqueror": []}
BROWSER_PROFILE_DAYS = 30  # profiles unused this long are removed (sweep_cache)
BROWSER_SETTLE_S = 3       # a browser started this recently gets its first tab a bit later
# no web-page cache (dashboards are served locally), no first-run pages or session restore,
# and no saved passwords or form data in case the window is used for other sites
FIREFOX_PREFS = {"browser.cache.disk.enable": False,
                 "browser.shell.checkDefaultBrowser": False,
                 "browser.startup.homepage_override.mstone": "ignore",
                 "startup.homepage_welcome_url": "",
                 "startup.homepage_welcome_url.additional": "",
                 "browser.aboutwelcome.enabled": False,
                 "datareporting.policy.dataSubmissionEnabled": False,
                 "datareporting.policy.firstRunURL": "",
                 "toolkit.telemetry.reportingpolicy.firstRun": False,
                 "browser.startup.page": 0,
                 "browser.sessionstore.resume_from_crash": False,
                 "signon.rememberSignons": False,
                 "signon.autofillForms": False,
                 "browser.formfill.enable": False,
                 "extensions.formautofill.addresses.enabled": False,
                 "extensions.formautofill.creditCards.enabled": False,
                 "browser.tabs.warnOnClose": False,
                 "browser.warnOnQuit": False}
CHROME_PREFS = {"credentials_enable_service": False,
                "profile": {"password_manager_enabled": False},
                "autofill": {"profile_enabled": False, "credit_card_enabled": False},
                "browser": {"check_default_browser": False}}
STARTING_PAGE = ("<!doctype html><meta charset='utf-8'><title>cryoDRGN dashboard</title>"
                 "<p style='font:16px sans-serif;margin:2em;max-width:40em'>The cryoDRGN "
                 "dashboard is starting. It opens in a new tab in this window as soon as it "
                 "is ready; dashboards you open later go into this window too.</p>")


STARTING_NAME = "cryodrgn_dashboard_starting.html"
_STARTING_SERVER = {"url": None}


def starting_page_url():
    """http://127.0.0.1:<port>/cryodrgn_dashboard_starting.html, served from this process by
    a tiny web server that has only that page, so the browser's address bar shows that
    instead of the long path of a file in your cache folder. None if it can't start."""
    if _STARTING_SERVER["url"]:
        return _STARTING_SERVER["url"]
    try:
        import http.server
        page = STARTING_PAGE.encode()

        class Page(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.split("?")[0] != "/" + STARTING_NAME:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True,
                         name="starting-page").start()
        _STARTING_SERVER["url"] = f"http://127.0.0.1:{server.server_port}/{STARTING_NAME}"
    except OSError:
        return None
    return _STARTING_SERVER["url"]


def find_browser():
    """(name, path) of the first browser in BROWSERS found on PATH, or (None, None)."""
    for name in BROWSERS:
        exe = shutil.which(name)
        if exe:
            return name, exe
    return None, None


def browser_profile_dir():
    """This node's and desktop session's dashboard browser profile, e.g.
    <cache>/browser/node1-12.0 for $DISPLAY :12.0."""
    disp = re.sub(r"[^A-Za-z0-9._-]", "_", os.environ.get("DISPLAY") or "").strip("_")
    return os.path.join(locations.CACHE_DIR, "browser", f"{project_locks.HOST.split('.')[0]}-{disp or 'nodisplay'}")


def _profile_locks(profile):
    return [os.path.join(profile, n) for n in ("lock", "SingletonLock")
            if os.path.lexists(os.path.join(profile, n))]


def profile_browser_running(profile):
    """Is a browser using this profile running on this machine? From its lock: Firefox's
    'lock' -> '<address>:+<pid>', Chrome's 'SingletonLock' -> '<host>-<pid>'."""
    for lock in _profile_locks(profile):
        try:
            m = re.search(r"(\d+)$", os.readlink(lock))
        except OSError:
            continue
        if m and job_staging.pid_matches(int(m.group(1)), profile):
            return True
    return False


def _prepare_profile(kind, profile):
    os.makedirs(profile, exist_ok=True)
    os.chmod(profile, 0o700)
    os.utime(profile)  # last used (see sweep_browser_profiles)
    if kind == "firefox":
        with open(os.path.join(profile, "user.js"), "w") as fh:
            fh.write("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                             for k, v in FIREFOX_PREFS.items()))
    elif not os.path.exists(os.path.join(profile, "Default", "Preferences")):
        project_files.write_json(os.path.join(profile, "Default", "Preferences"), CHROME_PREFS)


def browser_command(kind, exe, profile, url, running):
    """Open `url` with the dashboard profile: as a tab in its running browser, else in a
    new browser (a separate one from any you have open)."""
    if kind == "firefox":
        return [exe, "--profile", profile] + (["--new-tab", url] if running else
                                              ["--new-instance", url])
    return [exe, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disk-cache-size=1"] + ([url] if running else ["--new-window", url])


def _spawn(cmd):
    """Start a browser with your own environment: not the cache folders this GUI points
    cryoDRGN's libraries at (some browsers would put their own caches there)."""
    env = {k: v for k, v in os.environ.items()
           if not (k == "CRYODRGN_GUI_SESSION_CACHE" or
                   (k in dict(locations.CACHE_VARS) and storage_checks._inside(v, locations.CACHE_DIR)))}
    return subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def _tab_or_fallback(proc, fallback, wait=15):
    """Firefox hands a new tab to its running browser and exits within a second or two. If
    it is still there after `wait` s, it couldn't reach that browser (and is showing
    "Firefox is already running"): close it and open the address the plain way instead."""
    def watch():
        try:
            proc.wait(wait)
        except subprocess.TimeoutExpired:
            proc.kill()
            _spawn(fallback)
    threading.Thread(target=watch, daemon=True).start()


def prestart_browser():
    """When a dashboard job starts: start its browser on a "starting" page unless it is
    running already, so it is ready by the time the dashboard is. Returns the browser's
    name if one was started."""
    name, exe = find_browser()
    kind = PROFILE_BROWSERS.get(name)
    if not kind:
        return None
    profile = browser_profile_dir()
    if profile_browser_running(profile):
        return None
    _prepare_profile(kind, profile)
    url = starting_page_url()
    if url is None:  # (then from a file, with its full path in the address bar)
        url = os.path.join(profile, STARTING_NAME)
        with open(url, "w") as fh:
            fh.write(STARTING_PAGE)
        url = "file://" + url
    _spawn(browser_command(kind, exe, profile, url, running=False))
    return name


def open_in_browser(url):
    """Open a dashboard: a tab in the dashboard browser (started now if it isn't running).
    Returns the browser's name, "wait" if that browser was started moments ago (try again
    in a second, once it takes tabs), or None if no browser was found."""
    name, exe = find_browser()
    if not exe:
        return None
    kind = PROFILE_BROWSERS.get(name)
    if not kind:
        _spawn([exe] + OTHER_NEW_WINDOW.get(name, []) + [url])
        return name
    profile = browser_profile_dir()
    running = profile_browser_running(profile)
    if running:
        try:
            if time.time() - min(os.lstat(f).st_mtime for f in _profile_locks(profile)) \
                    < BROWSER_SETTLE_S:
                return "wait"
        except (OSError, ValueError):
            pass
    _prepare_profile(kind, profile)
    proc = _spawn(browser_command(kind, exe, profile, url, running))
    if running and kind == "firefox":
        _tab_or_fallback(proc, [exe, "--new-window", url])
    return name


def sweep_browser_profiles(days=None):
    """Remove dashboard browser profiles unused for `days` (BROWSER_PROFILE_DAYS) that no
    browser on this machine is using. Returns the bytes freed."""
    top = os.path.join(locations.CACHE_DIR, "browser")
    days = BROWSER_PROFILE_DAYS if days is None else days
    freed = 0
    try:
        names = os.listdir(top)
    except OSError:
        return 0
    for name in names:
        path = os.path.join(top, name)
        try:
            st = os.lstat(path)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                continue
            last = max([st.st_mtime] + [os.lstat(f).st_mtime for f in _profile_locks(path)])
        except OSError:
            continue
        if time.time() - last < days * 86400 or profile_browser_running(path):
            continue
        freed += locations.dir_size(path)
        shutil.rmtree(path, ignore_errors=True)
    return freed
