"""Reproducible private administration zipapp. Build on Mac, never in a user profile on a NAS."""
import argparse
import io
import os
from pathlib import Path
import stat
import sys
import zipfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from lifecycle import digest
import slots

ROOT = Path(__file__).resolve().parent
MODULES = ("baseline", "boot_review", "deployment", "factory", "full", "handoff", "installer", "lifecycle",
           "migration", "migration_preview", "service_plan", "service_trial", "slots", "unit_store", "zliving")


def read(name):
    path = ROOT / name
    if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("源码路径异常")
    return path.read_bytes()


def pack(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, body in sorted(files.items()):
            if name.endswith(".py"):
                compile(body, name, "exec")
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, body, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def build(calendar=None):
    files = {name + ".py": read(name + ".py") for name in MODULES}
    files["__main__.py"] = read("zmanage.py")
    for name in sorted((slots.PROGRAM - {slots.OPTIONAL}) | {
            "launch.py", "hdmi-player.socket.in", "hdmi-player@.service.in", "hdmi-tv.service.in"}):
        files["hdmi-source/" + name] = read("hdmi-source/" + name)
    if calendar:
        slots.full.z.check_calendar(calendar)
        files["hdmi-source/" + slots.OPTIONAL] = calendar
    return pack(files)


def save(folder, data):
    name = digest(data) + ".pyz"
    for leaf, contents in [(name, data), (name + ".sha256", (digest(data) + "  " + name + "\n").encode())]:
        path = folder / leaf
        if not os.path.lexists(path):
            with path.open("xb") as fp:
                fp.write(contents)
        if path.is_symlink() or path.read_bytes() != contents:
            raise ValueError("已有交付文件冲突")
    return folder / name


if __name__ == "__main__":
    if os.geteuid() == 0:
        sys.exit("只在普通账号下构建")
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("output", type=Path)
    parser.add_argument("--calendar", nargs=2, metavar=("ZIP", "SHA256"))
    args = parser.parse_args()
    data = None
    if args.calendar:
        data = Path(args.calendar[0]).read_bytes()
        if digest(data) != args.calendar[1]:
            sys.exit("农历来源不符")
    print(save(args.output, build(data)))
