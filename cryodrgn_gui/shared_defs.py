"""Settings files, job-type lists and states shared by every part of the GUI."""

import os
import re

from . import locations


REGISTRY = os.path.join(locations.CONFIG_DIR, "projects.json")
RUNNER_PID = os.path.join(locations.CONFIG_DIR, "queue_runner.pid")
RUNNER_LOG = os.path.join(locations.CONFIG_DIR, "queue_runner.log")
PROJECT_FILE = "cryodrgn_project.json"  # older projects; new ones: <name>_cryodrgn_project.json
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PARTICLE_EXTS = (".mrcs", ".star", ".cs", ".txt")
# these write straight into the workspace folder instead of a J<n>_<cmd> folder
# particle sets to bring back into cryoSPARC / RELION go in
# <datadir>/cryoDRGN_import_particles/J<n>_<cmd> (a copy also stays in the job folder).
# In a RELION project that is a top-level folder next to Import/, Extract/, Refine3D/...:
# RELION never writes there, and its Import job can read it with a project-relative path.
IMPORT_CMDS = {"filter_cs", "write_cs", "filter_star", "write_star"}
# their outputs are named <workspace>_<job>_<command>[.<ext>], <job> = nickname or J<n>.
# Only commands whose output names nothing else relies on: later jobs find these through
# the job records. (Not epoch-named analysis folders, workspace-wide pose/CTF/particle
# files, or files cryoDRGN names itself inside its own folders.)
JOB_NAMED_CMDS = IMPORT_CMDS | {
    # particle selections (.pkl indices)
    "select_clusters", "select_random", "concat_pkls", "filter_pkl",
    # particle stacks and volumes
    "filter_mrcs", "flip_hand", "invert_contrast", "add_psize", "eval_vol",
    "backproject_voxel",
    # plots
    "plot_fsc",
    # training runs: the output folder (files inside keep cryoDRGN's names)
    "train_vae", "train_nn", "train_dec", "abinit", "abinit_het_old", "abinit_homo_old"}
IMPORT_DIR_NAME = "cryoDRGN_import_particles"
OLD_IMPORT_DIR_NAMES = ("import_particles",)  # used by GUI versions before 2026-10-16.2
SHARED_OUTPUT_CMDS = {"parse_pose_star", "parse_pose_csparc", "parse_ctf_star",
                      "parse_ctf_csparc", "parse_star", "downsample"}
# where a job runs (default: its job folder). RELION's tomograms.star names tilt-series
# files relative to the RELION project, so parse_relion runs in the project's data folder;
# clean only accepts relative paths, so it runs in the workspace folder
RUN_IN_DATADIR = {"parse_relion"}
RUN_IN_WORKSPACE = {"clean"}
RELATIVE_ARGS_CMDS = {"clean"}
KNOWN_EXTS = (".mrcs", ".mrc", ".pkl", ".star", ".txt", ".png", ".cs")
ACTIVE = ("running", "stopping")
DEAD = ("failed", "killed", "interrupted", "blocked")
