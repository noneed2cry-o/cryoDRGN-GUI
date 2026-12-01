"""The GUI's version, and the program the GUI starts again for its helper jobs."""

import os


GUI_VERSION = "1.0.0"  # shown in the window title and by --where (see CHANGELOG.md)

# The program to run for the GUI's helper jobs (dashboards, the queue runner, the job forms'
# description, imports, ...): the repository's main.py, run with the same Python.
PROGRAM = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
