"""Site setup: edit once when installing (None = the default)."""


# >>> site setup >>>  (edit once when installing; None = the default)
# SITE_USER_DIR: each person's own folder (private to them), in quotes; ~ is their home
# folder. It holds user/ (project list, settings, the job forms' description) and cache/
# (library caches, dashboard browser profiles). Default "~/.cryodrgn_gui". On a cluster
# with a small home quota, a folder on scratch can be given instead, e.g.
# "/scratch/{user}/cryodrgn_gui" ({user} is replaced by each person's username).
# SITE_SHARED_DIR: a folder everyone using this GUI can reach (e.g. on scratch), in quotes,
# e.g. "/scratch/lab/cryodrgn_gui". It holds only the GPU queue (gpu_claims/), which keeps
# people's jobs off each other's GPUs. Default: inside the cryoDRGN env
# (<env>/var/cryodrgn_gui), when it can be written. A missing folder is made by the first
# person who opens the GUI, open to all like /tmp (everyone may add, no one may touch
# another person's files); to keep it to one group, make it yourself first:
#   mkdir -p DIR && chgrp yourgroup DIR && chmod 3770 DIR
# SITE_USE_ENV = False: never write anything inside the cryoDRGN env - for an env you
# don't own (an HPC module, a lab install). The GPU queue then needs SITE_SHARED_DIR.
# (An env owned by root is never written to.)
SITE_USER_DIR = None       # each person's own folder (default: "~/.cryodrgn_gui")
SITE_USE_ENV = True        # True: use the env when it can be written; False: never
SITE_SHARED_DIR = None     # the GPU queue, shared by everyone (default: in the env)
SITE_CACHE_MAX_MB = None   # cap on each person's caches, in MB (None: 1024)
SITE_CACHE_SWEEP_MIN = None  # minutes between cache clean-ups (None: 5)
SITE_TMP_DIR = None        # temporary / fallback folders (default: the system's, e.g. /tmp)
SITE_JOB_NICE = None       # default for "Lower CPU priority for jobs" (None: on)
SITE_MEMORY_CHECK = None   # default for "Wait for free memory" (None: on)
SITE_DASHBOARD_IDLE_H = None  # hours without use before a dashboard stops (None: 3; 0: never)
# <<< site setup <<<
