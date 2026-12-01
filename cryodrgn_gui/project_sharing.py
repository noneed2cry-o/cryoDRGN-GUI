"""Sharing a project read-only with a group."""

import os
import stat


# --------------------------------------------------------------------------- #
# Sharing a project read-only with a group
#
# A project belongs to the person who made it: only their GUI runs its queue or changes
# it. "Share read-only with group…" (right-click the project) lets the members of one of
# their groups look at it (Open project… shows it read-only) and build on its jobs in
# projects of their own (Import… > A job in another project). Only permissions inside the
# project's folder change: everything of the owner's in it gets that group and group read
# (folders: enter, and setgid so new files get the group too). Nothing becomes writable
# for anyone else, and no other folder is touched.
# --------------------------------------------------------------------------- #
def my_groups():
    """The groups this person is in (their primary group first)."""
    try:
        import grp
    except ImportError:
        return []
    out = []
    for g in [os.getgid()] + os.getgroups():
        try:
            name = grp.getgrgid(g).gr_name
        except KeyError:
            continue
        if name not in out:
            out.append(name)
    return out


def _gid(group):
    try:
        import grp
        return grp.getgrnam(group).gr_gid
    except (ImportError, KeyError, TypeError):
        return None


def share_umask():
    """This process's umask, but letting the group read / enter (a shared project's jobs)."""
    cur = os.umask(0)
    os.umask(cur)
    return cur & ~0o050


def _open_to_group(path, gid):
    """Give one file / folder of ours the group, and group read (folders: + enter, setgid).
    Others' files and symbolic links are left alone (False)."""
    st = os.lstat(path)
    if st.st_uid != os.getuid() or stat.S_ISLNK(st.st_mode):
        return False
    mode = stat.S_IMODE(st.st_mode)
    new = mode | 0o2050 if stat.S_ISDIR(st.st_mode) else \
        mode | 0o040 | (0o010 if mode & 0o100 else 0)
    if st.st_gid != gid:
        os.chown(path, -1, gid)
    if new != mode or st.st_gid != gid:  # (chown can clear setgid: always set the mode)
        os.chmod(path, new)
    return True


def share_open(p, *paths):
    """In a shared project: let its group read new files / folders the GUI made."""
    gid = _gid(p.d.get("shared_group"))
    if gid is None:
        return
    for path in paths:
        try:
            _open_to_group(path, gid)
        except OSError:
            pass


def share_project(p, group):
    """Share project p read-only with `group`: (items changed, others' items left alone,
    [errors])."""
    gid = _gid(group)
    if gid is None:
        raise ValueError(f"There is no group called {group}.")
    n, skipped, errors = 0, 0, []
    for top, dirs, files in os.walk(p.root):
        for path in [top] + [os.path.join(top, f) for f in files]:
            try:
                if _open_to_group(path, gid):
                    n += 1
                else:
                    skipped += 1
            except OSError as e:
                errors.append(f"{path}: {e.strerror}")
    p.d["shared_group"] = group
    p.save()  # the project file: group-readable (0640)
    return n, skipped, errors


def unshare_project(p):
    """Stop sharing: the project file is private again (0600), and the project folder can
    only be entered by its owner (the files in it keep their modes, but can't be reached)."""
    p.d.pop("shared_group", None)
    p.save()
    os.chmod(p.root, stat.S_IMODE(os.stat(p.root).st_mode) & ~0o077)


def share_blockers(folder, gid):
    """Folders above `folder` that members of the group may not be able to pass through:
    [(folder, is it ours)]."""
    out, up = [], os.path.dirname(os.path.abspath(folder))
    while True:
        try:
            st = os.stat(up)
            if not (st.st_mode & 0o001 or (st.st_gid == gid and st.st_mode & 0o010)):
                out.append((up, st.st_uid == os.getuid()))
        except OSError:
            pass
        parent = os.path.dirname(up)
        if parent == up:
            break
        up = parent
    return out[::-1]


def group_can_read(path, gid):
    try:
        st = os.stat(path)
    except OSError:
        return True  # (not there: nothing to say)
    return bool(st.st_mode & 0o004 or (st.st_gid == gid and st.st_mode & 0o040))
