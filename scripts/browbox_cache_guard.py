#!/usr/bin/python3 -I
"""Narrow Browbox launch guard; install only after target-container tests."""
import os
import stat
import sys

CONFIG = "/home/browsec/.config/browsec-desktop/browbox-config.json"
REAL = "/opt/Browsec/resources/xray/.npcore-original/browbox"
RUN_ARGS = ["run", "--disable-color", "-c", CONFIG]
SUFFIXES = ("", "-wal", "-shm", "-journal")


def open_directory(path):
    """Pin each component; never follow symlinks in the cache path."""
    if not path.startswith("/"):
        raise ValueError("absolute directory required")
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags)
    try:
        for part in path.split("/")[1:]:
            if not part or part in (".", ".."):
                raise ValueError("invalid directory component")
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def repair_cache(directory, owner=65534, group=0, old_group=65534):
    """Only repair existing, singly-linked, known-owner regular cache files."""
    dfd = open_directory(directory)
    fds = []
    try:
        ds = os.fstat(dfd)
        if (ds.st_uid, ds.st_gid, stat.S_IMODE(ds.st_mode)) != (owner, group, 0o2730):
            raise PermissionError("unexpected cache directory metadata")
        # Validate all known files before performing any repair.
        for suffix in SUFFIXES:
            name = "browbox-cache.db" + suffix
            try:
                fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC,
                             dir_fd=dfd)
            except FileNotFoundError:
                continue
            fds.append((name, fd))
            s = os.fstat(fd)
            if (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1
                    or s.st_uid != owner or s.st_gid not in (group, old_group)
                    or stat.S_IMODE(s.st_mode) != 0o660):
                raise PermissionError("unexpected cache file metadata")
        for name, fd in fds:
            s = os.fstat(fd)
            if s.st_gid != group:
                # O_PATH pins the inode; ordinary fchown cannot use O_PATH.
                # /proc/self/fd refers to the pinned file, not the user path.
                os.chown(f"/proc/self/fd/{fd}", -1, group)
            s = os.fstat(fd)
            current = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            if (s.st_gid != group or s.st_uid != owner or s.st_nlink != 1
                    or stat.S_IMODE(s.st_mode) != 0o660
                    or (s.st_dev, s.st_ino) != (current.st_dev, current.st_ino)):
                raise PermissionError("cache changed during repair")
    finally:
        for _, fd in fds:
            os.close(fd)
        os.close(dfd)


def main():
    args = sys.argv[1:]
    if os.geteuid() == 0 and args and args[0] == "run":
        if args != RUN_ARGS:
            print("NPCORE_CACHE_GUARD: unexpected run arguments", file=sys.stderr)
            return 1
        try:
            repair_cache(os.path.dirname(CONFIG))
        except (OSError, ValueError):
            print("NPCORE_CACHE_GUARD: cache access verification failed", file=sys.stderr)
            return 1
    # Preserve basename browbox for pgrep/pkill and the fail-closed keeper.
    os.execv(REAL, [REAL, *args])


if __name__ == "__main__":
    sys.exit(main())
