"""downsample / backproject_voxel: reading a .star's images in the order they lie on disk."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from importlib import import_module

from . import locations, storage_checks


# --------------------------------------------------------------------------- #
# downsample / backproject_voxel jobs: read a .star's images in the order they lie on disk
#
# cryoDRGN reads a .star's images in the order the file lists them; when one micrograph's
# particles are spread over the file (common in RELION classification output), every image
# becomes a separate seek and read, which on cluster storage can take hours. These jobs
# therefore work on a copy of the .star sorted by micrograph:
#   downsample          the new stack's images are then put back in the .star's own order,
#                       so poses, CTF, filter_star and write_star keep using the original
#   backproject_voxel   poses and CTF are put in the copy's order too, and every particle
#                       stays in the same half-map (the halves alternate by position)
# The original .star (and everything else in its folder) is only ever read: the copies go
# in the job's own folder, never next to it.
# --------------------------------------------------------------------------- #
DISK_ORDER_CMDS = {"downsample", "backproject_voxel"}
REORDERED_STAR = "particles_reordered.star"  # kept in the job's folder


def _star_particle_rows(lines):
    """(first row, end of rows, column of _rlnImageName) of the particle table, or None."""
    i, n = 0, len(lines)
    while i < n:
        if lines[i].strip().startswith("data_"):
            j = i + 1
            while j < n and not lines[j].strip().startswith(("loop_", "data_", "_")):
                j += 1
            if j < n and lines[j].strip() == "loop_":
                j += 1
            headers = []
            while j < n and lines[j].strip().startswith("_"):
                headers.append(lines[j].split()[0])
                j += 1
            if "_rlnImageName" in headers:
                start = j
                while start < n and not lines[start].strip():
                    start += 1
                end = start
                while end < n and lines[end].strip() and \
                        not lines[end].strip().startswith(("data_", "loop_", "#")):
                    end += 1
                return start, end, headers.index("_rlnImageName")
            i = j
        else:
            i += 1
    return None


def _image_key(row, col):
    """('stack path', index) from a particle row's 000123@path/to/stack.mrcs."""
    idx, _, path = row.split()[col].partition("@")
    return path, int(idx)


def _copy_folder(star):
    """Where the sorted copies go: the folder the job runs in - unless that is the folder
    of the .star itself (nothing is ever written next to the original)."""
    here = os.path.abspath(os.getcwd())
    if os.path.realpath(here) == os.path.dirname(os.path.realpath(star)):
        return tempfile.mkdtemp(prefix="cryodrgn_disk_order.")
    return here


def reorder_star(star, out_star, ind=None, first=None, keep_parity=False):
    """Write a copy of `star` holding its particles (those in `ind`, in that order, then the
    first `first` of them, if given) sorted by stack file and position in it; with
    `keep_parity`, even and odd positions are sorted separately and interleaved again, so
    each particle keeps the parity of its position. The original is only read.
    Returns (picks, order, rows in the .star, stacks, runs): order[k] = position in the
    picked list of the particle at row k of the copy; picks = its .star rows."""
    if os.path.realpath(out_star) == os.path.realpath(star):
        raise SystemExit(f"Refusing to write over {star}")
    with open(star) as fh:  # read only
        lines = fh.readlines()
    found = _star_particle_rows(lines)
    if found is None:
        raise SystemExit(f"{star}: no particle table with _rlnImageName")
    start, end, col = found
    rows = lines[start:end]
    picks = list(ind) if ind is not None else list(range(len(rows)))
    if first:
        picks = picks[:first]
    keys = [_image_key(rows[p], col) for p in picks]
    runs = 1 + sum(keys[k][0] != keys[k - 1][0] for k in range(1, len(keys)))
    if keep_parity:
        order = [None] * len(picks)
        order[0::2] = sorted(range(0, len(picks), 2), key=lambda k: keys[k])
        order[1::2] = sorted(range(1, len(picks), 2), key=lambda k: keys[k])
    else:
        order = sorted(range(len(picks)), key=lambda k: keys[k])
    with open(out_star, "w") as fh:
        fh.writelines(lines[:start] + [rows[picks[k]] for k in order] + lines[end:])
    return picks, order, len(rows), len({k[0] for k in keys}), runs


def _mrc_layout(path):
    """(offset of the image data, number of images, box, numpy dtype) of an .mrc/.mrcs."""
    import numpy as np
    h = np.fromfile(path, dtype=np.int32, count=256)
    nx, ny, nz, mode, nsymbt = int(h[0]), int(h[1]), int(h[2]), int(h[3]), int(h[23])
    dtypes = {0: np.int8, 1: np.int16, 2: np.float32, 6: np.uint16, 12: np.float16}
    if mode not in dtypes or nx != ny:
        raise SystemExit(f"{path}: unexpected MRC mode {mode} or box {nx}x{ny}")
    return 1024 + nsymbt, nz, nx, np.dtype(dtypes[mode])


def unsort_mrcs(sorted_mrcs, order, out_mrcs, chunk=4096):
    """Write the images of `sorted_mrcs` (row k = particle order[k]) to `out_mrcs` in the
    original order, header unchanged. The sorted stack is read sequentially - all at once
    when memory allows, else in windows as large as memory allows - since reading it image
    by image is slow on cluster storage; the output is written in one sequential pass."""
    import numpy as np
    offset, n, box, dtype = _mrc_layout(sorted_mrcs)
    if n != len(order):
        raise SystemExit(f"{sorted_mrcs} has {n} images, expected {len(order)}")
    where = np.argsort(np.asarray(order))  # where[i] = row of particle i
    row = box * box * dtype.itemsize
    budget = int(memory.memory_budget() * 0.4)
    with open(sorted_mrcs, "rb") as fh:
        header = fh.read(offset)
    tmp = out_mrcs + ".partial"
    with open(tmp, "wb") as out:
        out.write(header)
        if n * row <= budget:  # one sequential read of the whole stack
            data = np.fromfile(sorted_mrcs, dtype=dtype, count=n * box * box,
                               offset=offset).reshape(n, box, box)
            for a in range(0, n, chunk):
                out.write(np.ascontiguousarray(data[where[a:a + chunk]]).tobytes())
            del data
        else:  # windows of the output, each read from the stack in file order
            src = np.memmap(sorted_mrcs, dtype=dtype, mode="r", offset=offset,
                            shape=(n, box, box))
            window = max(chunk, budget // row)
            for a in range(0, n, window):
                rows = where[a:a + window]
                pick = np.argsort(rows)  # read in file order, then put back in place
                block = np.empty((len(rows), box, box), dtype=dtype)
                block[pick] = src[rows[pick]]
                out.write(block.tobytes())
            del src
    os.replace(tmp, out_mrcs)


def _local_scratch(nbytes, near):
    """A new folder on this node's own disk ($TMPDIR, else the temporary folder) for an
    intermediate file of `nbytes`, if there is room and `near` isn't already on it."""
    for d in (os.environ.get("TMPDIR"), locations.TMP_ROOT):
        if not d or not os.path.isdir(d) or not storage_checks.node_local(d):
            continue
        try:
            if storage_checks.mount_of(d)[0] == storage_checks.mount_of(near)[0] or \
                    shutil.disk_usage(d).free < nbytes * 1.1 + 2 * 1024 ** 3:
                continue
            return tempfile.mkdtemp(prefix="cryodrgn_downsample.", dir=d)
        except OSError:
            continue
    return None


def _without(tokens, names):
    """`tokens` without the options in `names` (and their values)."""
    out, skip = [], False
    for t in tokens:
        if skip:
            skip = False
        elif t in names:
            skip = True
        elif not any(t.startswith(n + "=") for n in names):
            out.append(t)
    return out


def _with(tokens, names, value):
    """`tokens` with the value of option `names` (e.g. ("-o", "--outfile")) set to `value`."""
    tokens = list(tokens)
    for k, t in enumerate(tokens):
        if t in names:
            tokens[k + 1] = value
            return tokens
        if any(t.startswith(n + "=") for n in names):
            tokens[k] = f"{names[-1]}={value}"
            return tokens
    return tokens + [names[-1], value]


def _with_input(tokens, given, value):
    """`tokens` with the positional input `given` replaced by `value`."""
    src = os.path.abspath(given)
    k = next(k for k, t in enumerate(tokens) if not t.startswith("-")
             and os.path.abspath(t) == src)
    return tokens[:k] + [value] + tokens[k + 1:]


def _load_ind(path):
    import pickle
    if not path:
        return None
    with open(path, "rb") as fh:
        return [int(x) for x in pickle.load(fh)]


BLOCK_GAP = 32       # unneeded images read through rather than skipped with a new read
BLOCK_MAX = 4096     # images in one read at most


def fast_stack_reads():
    """Make cryoDRGN read a stack's selected images in a few large reads. It reads them
    in one go only when they are back to back; a selection (e.g. Class3D keeping some of
    each micrograph's particles) is otherwise read one image at a time - a seek and a
    small read per particle, which on cluster storage can take hours. Gaps of up to
    BLOCK_GAP images are read through and dropped. The images returned are the same."""
    import numpy as np
    from cryodrgn import source
    cls = source.MRCFileSource
    if getattr(cls, "_gui_block_reads", False):
        return
    plain = cls._images

    def _images(self, indices, data=None, tgt_indices=None, require_contiguous=False):
        idx = np.asarray(indices)
        if require_contiguous or len(idx) < 2 or \
                self.stride != np.dtype(self.dtype).itemsize * self.size or \
                np.all(idx == idx[0] + np.arange(len(idx))):
            return plain(self, indices, data=data, tgt_indices=tgt_indices,
                         require_contiguous=require_contiguous)
        if data is None:
            if tgt_indices is not None:
                raise ValueError("Target indices can only be specified when passing "
                                 "in a pre-allocated array using `data`!")
            data = np.zeros((len(idx), self.D, self.D), dtype=self.dtype)
        tgt = np.arange(len(idx)) if tgt_indices is None else np.asarray(tgt_indices)
        order = np.argsort(idx, kind="stable")
        s_idx = idx[order]
        cuts = np.where((np.diff(s_idx) > BLOCK_GAP))[0] + 1
        with open(self.mrcfile_path, "rb") as f:
            for part in np.split(np.arange(len(s_idx)), cuts):
                a = 0
                while a < len(part):  # reads of at most BLOCK_MAX images
                    lo = int(s_idx[part[a]])
                    b = a + int(np.searchsorted(s_idx[part[a:]], lo + BLOCK_MAX))
                    sub = part[a:b]
                    hi = int(s_idx[sub[-1]])
                    f.seek(self.start + lo * self.stride)
                    block = np.fromfile(f, dtype=self.dtype, count=self.size * (hi - lo + 1))
                    block = block.reshape(-1, self.ny, self.nx)
                    data[tgt[order[sub]], ...] = block[s_idx[sub] - lo]
                    a = b
        return data

    cls._images = _images
    cls._gui_block_reads = True


def disk_order_run(cmd):
    """Run `cmd` (a full `cryodrgn downsample|backproject_voxel ...` command), reading the
    .star's images in disk order when that is much faster. Returns the exit code."""
    name = next(c for c in DISK_ORDER_CMDS if c in cmd)
    i = cmd.index(name)
    head, args = list(cmd[:i + 1]), list(cmd[i + 1:])
    module = import_module(f"cryodrgn.commands.{name}")
    p = argparse.ArgumentParser(prog=f"cryodrgn {name}")
    module.add_args(p)
    a = p.parse_args(args)

    def run(c):
        """Run the cryoDRGN command here, with large block reads (fast_stack_reads)."""
        if list(c[:len(head)]) != head:
            return subprocess.run(c).returncode
        fast_stack_reads()
        sub = argparse.ArgumentParser(prog=f"cryodrgn {name}")
        module.add_args(sub)
        try:
            module.main(sub.parse_args(list(c[len(head):])))
        except SystemExit as e:
            return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except Exception:
            import traceback
            traceback.print_exc()
            return 1
        sys.stdout.flush()
        sys.stderr.flush()
        return 0

    if name == "downsample":
        star = a.input
        usable = star.endswith(".star") and not a.is_vol and not a.chunk and \
            a.outfile.lower().endswith((".mrcs", ".mrc"))
    else:
        star = a.particles
        usable = star.endswith(".star") and not a.tilt
    if not usable:
        return run(cmd)
    import time
    t0 = time.time()
    where = _copy_folder(star)
    copy = os.path.join(where, REORDERED_STAR)
    first = getattr(a, "first", None)
    picks, order, n_rows, stacks, runs = reorder_star(
        star, copy, _load_ind(a.ind), first,
        keep_parity=name == "backproject_voxel" and a.half_maps)
    print(f"{len(order)} particles in {stacks} image stacks; reading them in the .star's "
          f"order would switch stacks {runs} times", flush=True)
    if where != os.path.abspath(os.getcwd()):  # a temporary folder: removed when done
        import atexit
        atexit.register(shutil.rmtree, where, True)
    if runs <= 1.5 * stacks:  # already grouped by micrograph: nothing to gain
        os.remove(copy)
        print("The .star is already grouped by micrograph: running as it is (each stack's "
              "particles read in large blocks).\n", flush=True)
        return run(cmd)
    new = _with_input(_without(args, ("--ind", "--first")), star, copy)
    if not a.datadir:  # the image paths were relative to the original .star's folder
        new += ["--datadir", os.path.dirname(os.path.abspath(star))]

    if name == "backproject_voxel":
        import pickle
        import numpy as np
        rows = np.asarray([picks[k] for k in order])  # .star row of each row of the copy
        for opt, label in (("poses", "poses"), ("ctf", "CTF")):
            path = getattr(a, opt)
            if not path:
                continue
            with open(path, "rb") as fh:
                data = pickle.load(fh)
            parts = list(data) if isinstance(data, (tuple, list)) else [data]
            if any(len(x) != n_rows for x in parts):
                os.remove(copy)
                print(f"The {label} file doesn't have one entry per particle in the .star "
                      f"({n_rows}): running as it is.\n", flush=True)
                return run(cmd)
            parts = [np.asarray(x)[rows] for x in parts]
            out = os.path.join(where, f"{opt}_reordered.pkl")
            with open(out, "wb") as fh:
                pickle.dump(type(data)(parts) if isinstance(data, (tuple, list)) else parts[0],
                            fh)
            new = _with(new, (f"--{opt}",), out)
        print(f"Backprojecting a copy sorted by micrograph ({copy}), with the poses and CTF "
              "in the same order" + ("; every particle stays in the same half-map"
                                      if a.half_maps else "") + ".\n", flush=True)
        return run(head + new)

    print(f"Downsampling a copy sorted by micrograph ({copy}), then putting the images back "
          "in the .star's order.", flush=True)
    sorted_out = os.path.splitext(a.outfile)[0] + ".sorted.mrcs"
    local = _local_scratch(len(order) * a.D * a.D * 4 + 1024, os.path.dirname(a.outfile))
    if local:  # written and read back on this node's disk; only the result goes to storage
        import atexit
        atexit.register(shutil.rmtree, local, True)
        sorted_out = os.path.join(local, os.path.basename(sorted_out))
        print(f"(the intermediate sorted stack goes on this node's disk: {local})", flush=True)
    print("", flush=True)
    t_sort = time.time() - t0
    rc = run(head + _with(new, ("-o", "--outfile"), sorted_out))
    if rc != 0:
        return rc
    t1 = time.time()
    print(f"\nPutting the {len(order)} images back in the .star's order -> {a.outfile}",
          flush=True)
    unsort_mrcs(sorted_out, order, a.outfile)
    os.remove(sorted_out)
    t2 = time.time()
    print(f"Done: {a.outfile}\n  time: sorting the .star {t_sort:.0f} s, cryoDRGN downsample "
          f"{t1 - t0 - t_sort:.0f} s, reordering {t2 - t1:.0f} s; all in {t2 - t0:.0f} s",
          flush=True)
    return 0


# (used only inside functions: imported last, so that the package loads in order)
from . import memory  # noqa: E402
