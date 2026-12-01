#!/usr/bin/env bash
# Install cryoDRGN GUI from this directory.
#
# Two ways. Pick one when the script asks, or set INSTALL_MODE first.
#
#   INSTALL_MODE=env
#     Create a new Python environment and install this GUI into it.
#     The environment can be cloned from one that already has cryoDRGN
#     (that keeps its PyTorch), or started empty. An empty one then
#     gets cryoDRGN 4.3.1 from PyPI, which is often a CPU build of
#     PyTorch. Afterward, activate the environment and type:
#       cryodrgn-gui
#     This directory has to stay where it is: helper jobs run main.py
#     next to the cryodrgn_gui package.
#
#   INSTALL_MODE=dir
#     Copy the project files into a directory you name (DEST=...).
#     Nothing is installed into Python. From a terminal that already
#     has cryoDRGN active:
#       python /that/directory/main.py
#     Copying the same files by hand is the same install.
#
# Other values you can export to skip questions:
#   ENV_TOOL=conda|venv     how to create the new environment
#   ENV_NAME=cryodrgn-gui   conda name, or a path if it contains a slash
#   CRYODRGN_BIN=/path      existing cryodrgn, its bin folder, or the env prefix
#   CONDA_BASE=/path        directory that contains etc/profile.d/conda.sh
#   PYTHON=python3          interpreter used to create a venv (3.10 or newer)
#   DEST=/path              directory for INSTALL_MODE=dir
#   INSTALL_OVERWRITE=1     copy into a directory that already has files

# No `set -u`: conda's own scripts are not written for it.
set -o pipefail

CRYODRGN_VERSION="${CRYODRGN_VERSION:-4.3.1}"
HERE="$(cd "$(dirname "$0")" && pwd)"

say()  { echo "install.sh: $*" >&2; }
fail() { say "$*"; exit 1; }

# ask NAME "Prompt" default
# Keeps a value that was exported before this script started.
ask() {
    local name="$1" prompt="$2" default="$3" current answer
    current="${!name:-}"
    if [ -n "$current" ]; then
        return 0
    fi
    if [ ! -t 0 ]; then
        fail "$name is not set. Export it, then run this script again."
    fi
    if [ -n "$default" ]; then
        read -r -p "$prompt [$default]: " answer || fail "could not read $name"
        printf -v "$name" '%s' "${answer:-$default}"
    else
        read -r -p "$prompt: " answer || fail "could not read $name"
        printf -v "$name" '%s' "$answer"
    fi
}

choose() {
    local name="$1" prompt="$2" answer
    if [ -n "${!name:-}" ]; then
        return 0
    fi
    if [ ! -t 0 ]; then
        fail "$name is not set. Export it, then run this script again."
    fi
    read -r -p "$prompt " answer || fail "could not read $name"
    printf -v "$name" '%s' "$answer"
}

find_conda() {
    local start="$1" d
    if [ -n "${CONDA_BASE:-}" ] && [ -r "${CONDA_BASE}/etc/profile.d/conda.sh" ]; then
        printf '%s\n' "${CONDA_BASE%/}"
        return 0
    fi
    d="${start%/}"
    while [ -n "$d" ] && [ "$d" != "/" ]; do
        if [ -r "$d/etc/profile.d/conda.sh" ]; then
            printf '%s\n' "$d"
            return 0
        fi
        d="$(dirname "$d")"
    done
    if command -v conda >/dev/null 2>&1; then
        d="$(conda info --base 2>/dev/null || true)"
        if [ -n "$d" ] && [ -r "$d/etc/profile.d/conda.sh" ]; then
            printf '%s\n' "$d"
            return 0
        fi
    fi
    return 1
}

load_conda() {
    local base
    base="$(find_conda "${1:-$HOME}" 2>/dev/null || true)"
    [ -n "$base" ] || fail "conda was not found. Set CONDA_BASE to the directory that contains etc/profile.d/conda.sh, or choose venv."
    # shellcheck disable=SC1091
    . "$base/etc/profile.d/conda.sh" || fail "could not load conda from $base"
    CONDA_BASE="$base"
    say "conda: $CONDA_BASE"
}

resolve_cryodrgn() {
    local given="$1"
    given="${given%/}"
    [ -n "$given" ] || fail "the path to cryodrgn is required"
    if [ -f "$given" ] && [ -x "$given" ]; then
        CRYODRGN_BIN="$given"
    elif [ -x "$given/cryodrgn" ]; then
        CRYODRGN_BIN="$given/cryodrgn"
    elif [ -x "$given/bin/cryodrgn" ]; then
        CRYODRGN_BIN="$given/bin/cryodrgn"
    else
        fail "no cryodrgn program at $given. Give the program, the folder that contains it, or the environment prefix."
    fi
    BINDIR="$(dirname "$CRYODRGN_BIN")"
    if [ -x "$BINDIR/python" ]; then
        PYTHON="$BINDIR/python"
    elif [ -x "$BINDIR/python3" ]; then
        PYTHON="$BINDIR/python3"
    else
        fail "no python next to $CRYODRGN_BIN"
    fi
    if [ "$(basename "$BINDIR")" = "bin" ]; then
        CRYODRGN_ENV="$(dirname "$BINDIR")"
    else
        CRYODRGN_ENV="$BINDIR"
    fi
    "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || \
        fail "Python in $PYTHON is older than 3.10."
    say "cryodrgn: $CRYODRGN_BIN"
    say "python:   $PYTHON ($("$PYTHON" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))'))"
}

install_gui_into() {
    local py="$1"
    say "installing cryoDRGN GUI from $HERE"
    "$py" -m pip install --no-user -U pip "setuptools>=77" wheel || fail "could not upgrade pip"
    "$py" -m pip install --no-user -e "$HERE" || fail "could not install cryodrgn-gui"
    local env_bin
    env_bin="$(dirname "$py")"
    [ -x "$env_bin/cryodrgn-gui" ] || fail "cryodrgn-gui was not installed into $env_bin"
    PYTHONNOUSERSITE=1 "$py" -c "import cryodrgn, cryodrgn_gui" || \
        fail "this environment cannot import cryodrgn and cryodrgn_gui"
    if ! "$py" -c "import tkinter" >/dev/null 2>&1; then
        fail "this Python cannot import tkinter. Install Tk into the environment and run this script again."
    fi
    if ! "$py" -c "import torch; raise SystemExit(0 if torch.cuda.is_available() else 1)" >/dev/null 2>&1; then
        say "PyTorch in this environment cannot see a GPU."
        say "The window will open. Training needs the CUDA build of PyTorch your site documents."
        say "Install that build into this same environment. This script does not choose a CUDA wheel."
    fi
    say "ready."
    say "Keep this directory where it is. Helper jobs run $HERE/main.py."
    if [ "${ENV_TOOL:-}" = "conda" ]; then
        say "Open a new terminal and type:"
        say "  conda activate ${ENV_NAME}"
        say "  cryodrgn-gui"
    else
        say "Open a new terminal and type:"
        say "  source ${ENV_PREFIX}/bin/activate"
        say "  cryodrgn-gui"
    fi
}

ensure_cryodrgn() {
    local py="$1" have
    have="$("$py" -c 'import cryodrgn; print(cryodrgn.__version__)' 2>/dev/null || true)"
    if [ -z "$have" ]; then
        say "installing cryoDRGN ${CRYODRGN_VERSION} from PyPI"
        say "That often installs a CPU build of PyTorch. A CUDA build has to be installed separately."
        "$py" -m pip install --no-user "cryodrgn==${CRYODRGN_VERSION}" || \
            fail "could not install cryoDRGN ${CRYODRGN_VERSION}"
        return 0
    fi
    if [ "$have" = "$CRYODRGN_VERSION" ]; then
        say "cryoDRGN $have is already in the new environment"
        return 0
    fi
    say "cryoDRGN $have is in the new environment. This GUI was written against ${CRYODRGN_VERSION}."
    if [ -t 0 ]; then
        local answer
        read -r -p "Replace it with cryoDRGN ${CRYODRGN_VERSION}? [y/N] " answer || true
        case "$answer" in
            y|Y|yes|YES)
                "$py" -m pip install --no-user "cryodrgn==${CRYODRGN_VERSION}" || \
                    fail "could not install cryoDRGN ${CRYODRGN_VERSION}"
                ;;
            *) say "keeping cryoDRGN $have" ;;
        esac
    else
        say "keeping cryoDRGN $have"
    fi
}

mode_env() {
    choose ENV_TOOL "Create the environment with conda or venv? [conda/venv]"
    case "$ENV_TOOL" in
        conda|venv) ;;
        *) fail "ENV_TOOL must be conda or venv (got: $ENV_TOOL)" ;;
    esac
    local source_kind=""
    if [ -z "${CRYODRGN_BIN:-}" ]; then
        if [ -t 0 ]; then
            echo "The new environment can:" >&2
            echo "  1) be cloned from an existing cryoDRGN environment (keeps that PyTorch)" >&2
            echo "  2) start empty, then install cryoDRGN ${CRYODRGN_VERSION} from PyPI" >&2
            read -r -p "Which? [1/2] " source_kind || fail "could not read the choice"
        else
            source_kind=2
        fi
    else
        source_kind=1
    fi
    case "$source_kind" in
        1)
            ask CRYODRGN_BIN "Path to cryodrgn (the program, the bin folder, or the environment prefix)" ""
            resolve_cryodrgn "$CRYODRGN_BIN"
            ;;
        2) ;;
        *) fail "choose 1 or 2" ;;
    esac

    if [ "$ENV_TOOL" = "conda" ]; then
        load_conda "${CRYODRGN_ENV:-}"
        ask ENV_NAME "Name for the new conda environment" "cryodrgn-gui"
        case "$ENV_NAME" in
            */*) fail "for conda, ENV_NAME is an environment name, not a path" ;;
        esac
        if [ "$source_kind" = "1" ]; then
            say "cloning $CRYODRGN_ENV to $ENV_NAME"
            conda create -y --clone "$CRYODRGN_ENV" -n "$ENV_NAME" || fail "could not clone the environment"
        else
            say "creating conda environment $ENV_NAME with Python 3.12"
            conda create -y -n "$ENV_NAME" python=3.12 || fail "could not create the environment"
        fi
        conda activate "$ENV_NAME" || fail "conda activate $ENV_NAME failed"
        PYTHON="$(command -v python)"
        [ -n "$PYTHON" ] || fail "python was not found after conda activate"
        ensure_cryodrgn "$PYTHON"
        if ! "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
            say "installing Tk into the environment"
            conda install -y tk || fail "could not install Tk. The window needs tkinter."
        fi
        install_gui_into "$PYTHON"
        return 0
    fi
    fail "cloning or creating with conda was expected. Set ENV_TOOL=conda, or use venv."
}

mode_env_venv() {
    ask PYTHON "Python 3.10 or newer used to create the venv" "${PYTHON:-python3}"
    command -v "$PYTHON" >/dev/null 2>&1 || fail "python not found: $PYTHON"
    "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || \
        fail "$PYTHON is older than 3.10."
    ask ENV_NAME "Path for the new venv" "${HOME}/.venvs/cryodrgn-gui"
    ENV_PREFIX="${ENV_NAME%/}"
    say "creating venv at $ENV_PREFIX"
    "$PYTHON" -m venv "$ENV_PREFIX" || fail "could not create the venv"
    ensure_cryodrgn "$ENV_PREFIX/bin/python"
    install_gui_into "$ENV_PREFIX/bin/python"
}

mode_dir() {
    ask DEST "Directory to copy the GUI into" ""
    [ -n "$DEST" ] || fail "a destination directory is required"
    case "$DEST" in
        /*) ;;
        *) DEST="$(pwd)/$DEST" ;;
    esac
    DEST="${DEST%/}"
    local here_real dest_real
    here_real="$(cd "$HERE" && pwd)"
    if [ -d "$DEST" ]; then
        dest_real="$(cd "$DEST" && pwd)"
    else
        dest_real="$DEST"
    fi
    if [ "$dest_real" = "$here_real" ]; then
        fail "the destination is this directory. Name a different folder."
    fi
    case "$dest_real/" in
        "$here_real"/*) fail "the destination is inside this directory. Name a folder outside it." ;;
    esac
    if [ -d "$DEST" ] && [ -n "$(ls -A "$DEST" 2>/dev/null || true)" ] && [ "${INSTALL_OVERWRITE:-}" != "1" ]; then
        if [ ! -t 0 ]; then
            fail "$DEST already has files. Export INSTALL_OVERWRITE=1 to copy into it anyway."
        fi
        local answer
        read -r -p "$DEST already has files. Copy into it anyway? [y/N] " answer || true
        case "$answer" in
            y|Y|yes|YES) ;;
            *) fail "not copying" ;;
        esac
    fi
    mkdir -p "$DEST" || fail "could not create $DEST"
    local item
    for item in main.py cryodrgn_gui docs LICENSE README.md CHANGELOG.md pyproject.toml install.sh .gitignore; do
        [ -e "$HERE/$item" ] || fail "missing $HERE/$item"
        rm -rf "$DEST/$item"
        cp -a "$HERE/$item" "$DEST/$item" || fail "could not copy $item"
    done
    find "$DEST" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
    find "$DEST" -type f -name '*.pyc' -delete 2>/dev/null || true
    cat > "$DEST/cryodrgn-gui" <<EOF
#!/usr/bin/env bash
# Run this GUI with whatever python is on PATH. Activate the cryoDRGN
# environment first so that python is the one that has cryoDRGN.
HERE="\$(cd "\$(dirname "\$0")" && pwd)"
exec python "\$HERE/main.py" "\$@"
EOF
    chmod 755 "$DEST/cryodrgn-gui" || fail "could not make $DEST/cryodrgn-gui runnable"
    say "copied the GUI to $DEST"
    say "Nothing was installed into Python. Activate the environment that has cryoDRGN, then type:"
    say "  python $DEST/main.py"
    say "or, from that directory:"
    say "  ./cryodrgn-gui"
}

[ -f "$HERE/pyproject.toml" ] || fail "pyproject.toml is not next to this script ($HERE)"
[ -f "$HERE/main.py" ] || fail "main.py is not next to this script ($HERE)"
[ -d "$HERE/cryodrgn_gui" ] || fail "cryodrgn_gui/ is not next to this script ($HERE)"

say "This installs cryoDRGN GUI from $HERE."
say "Python must be 3.10 or newer. This GUI was written against cryoDRGN ${CRYODRGN_VERSION}."

choose INSTALL_MODE "Install into a new Python environment, or copy the files into a directory? [env/dir]"
case "$INSTALL_MODE" in
    env)
        choose ENV_TOOL "Create the environment with conda or venv? [conda/venv]"
        case "$ENV_TOOL" in
            conda) mode_env ;;
            venv)
                # mode_env also asks ENV_TOOL. Jump straight to the venv steps.
                ENV_TOOL=venv
                if [ -n "${CRYODRGN_BIN:-}" ]; then
                    fail "cloning an environment needs conda. Unset CRYODRGN_BIN or set ENV_TOOL=conda."
                fi
                mode_env_venv
                ;;
            *) fail "ENV_TOOL must be conda or venv" ;;
        esac
        ;;
    dir) mode_dir ;;
    *) fail "INSTALL_MODE must be env or dir (got: $INSTALL_MODE)" ;;
esac
