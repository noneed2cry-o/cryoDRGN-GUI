#!/usr/bin/env python
"""cryoDRGN GUI: a project / workspace / job-queue front end for cryoDRGN.

Activate the conda env (or load the module) where cryoDRGN is installed, then:

    python main.py               open the GUI
    python main.py --run-queue   run queued jobs without a window
    python main.py --where       show where settings and caches are kept
    python main.py --clear-cache delete library caches no open GUI or running job uses
    python main.py --help        all options

Site-wide settings (shared folder, caches, dashboards' idle time, ...) are in
cryodrgn_gui/site_config.py.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import cryodrgn  # noqa: F401
except ImportError:
    sys.exit("cryoDRGN is not importable. Activate the conda env where it is "
             "installed (e.g. `conda activate cryodrgn`) and run this again.")

from cryodrgn_gui.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
