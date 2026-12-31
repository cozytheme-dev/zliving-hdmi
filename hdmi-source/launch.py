"""Stable non-root entry. Pin one program tree for this process and its children."""
import os
from pathlib import Path
import re
import stat
import sys


def selected(base):
    pointer = base / "active"
    meta = pointer.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size != 64
            or meta.st_uid != 0 or stat.S_IMODE(meta.st_mode) != 0o644):
        raise ValueError("invalid version selector")
    key = pointer.read_text(encoding="ascii")
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("invalid version")
    folder = base / key
    for directory in (base, folder):
        st = directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise ValueError("untrusted program directory")
    return folder


if __name__ == "__main__":
    if (os.geteuid() == 0 or not sys.flags.isolated
            or sys.argv[1:] not in (["desktop"], ["player"])):
        sys.exit("unprivileged service required")
    root = selected(Path(__file__).resolve().parent)
    if sys.argv[1] == "desktop":
        os.execl("/bin/sh", "sh", str(root / "start.sh"))
    os.execl("/usr/bin/python3", "python3", "-IB", str(root / "player.py"), "--socket")
