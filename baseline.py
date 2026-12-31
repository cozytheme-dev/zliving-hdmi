"""Standalone read-only inventory for an existing HDMI desktop. No backup or install."""
from contextlib import contextmanager
import json
import os
import platform
import re
import stat
import subprocess
import sys


TV = "/var/lib/hdmi-tv"
UNITS = ("hdmi-tv.service", "hdmi-player.socket")
PATHS = (TV, "/usr/local/lib/hdmi-player", "/run/hdmi-player.sock",
         *(TV + "/" + name for name in ("profile", "web-profile", "video-profile",
                                         "series-skip.sqlite", "stable", "vendor", "lunar150.zip")),
         *("/etc/systemd/system/" + unit for unit in (*UNITS, "hdmi-player@.service")))


@contextmanager
def parent_fd(name):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        *dirs, leaf = name.lstrip("/").split("/")
        for part in dirs:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, leaf
    finally:
        os.close(fd)


def metadata(name):
    # Do not traverse directory links or open the leaf, including user profiles.
    try:
        with parent_fd(name) as (fd, leaf):
            info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        mode = info.st_mode
        kind = ("directory" if stat.S_ISDIR(mode) else "socket" if stat.S_ISSOCK(mode)
                else "file" if stat.S_ISREG(mode) and info.st_nlink == 1 else "unexpected")
        owner = "self" if info.st_uid == os.geteuid() else "system" if info.st_uid == 0 else "other"
        return dict(kind=kind, owner=owner, mode=format(stat.S_IMODE(mode), "04o"))
    except FileNotFoundError:
        return dict(kind="missing")
    except OSError:
        return dict(kind="unknown")


def query(*args):
    env = dict(PATH="/usr/bin:/bin", LC_ALL="C")
    for key in ("HOME", "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    try:
        return subprocess.check_output(args, env=env, stdin=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=5, text=True,
                                       errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None


def service(unit):
    fields = {
        "LoadState": {"loaded", "masked", "not-found", "error", "bad-setting"},
        "ActiveState": {"active", "inactive", "failed", "activating", "deactivating", "reloading"},
        "UnitFileState": {"enabled", "enabled-runtime", "disabled", "masked", "masked-runtime",
                          "static", "indirect", "generated", "linked", "linked-runtime", "alias"},
    }
    raw = query("systemctl", "--system", "--no-pager", "show", "--property=" + ",".join(fields), unit)
    result = dict.fromkeys(fields, "unknown")
    for row in (raw or "").splitlines():
        key, _, value = row.partition("=")
        if value in fields.get(key, ()):
            result[key] = value
    return result


def display():
    if not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", os.getenv("DISPLAY", "")):
        return None
    raw = query("xrandr", "--current")
    if not raw:
        return None
    active = []
    current = None
    for line in raw.splitlines():
        if not line[:1].isspace():
            match = re.match(r"^(\S+) connected (?:primary )?(\d+x\d+)[+-]", line)
            current = None
            if match:
                current = dict(hdmi=match[1].startswith("HDMI"), size=match[2], hz=None)
                active.append(current)
        elif current is not None:
            rate = re.search(r"\s(\d{1,3}(?:\.\d{1,4})?)\*", line)
            if rate:
                current["hz"] = float(rate[1])
    return active


def inventory():
    if platform.system() != "Linux" or os.geteuid() == 0:
        raise ValueError("仅供已授权的极空间宿主机普通账号使用")
    sinks = query("pactl", "-s", "unix:/run/pulse/native", "list", "short", "sinks")
    count = None if sinks is None else sum(
        len(row) > 1 and "hdmi" in row[1].lower() for row in map(str.split, sinks.splitlines()))
    return dict(format="ZLiving.baseline/1", paths={name: metadata(name) for name in PATHS},
                services={unit: service(unit) for unit in UNITS}, active_outputs=display(),
                hdmi_sinks=count)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("只读盘点不接受参数")
    try:
        print(json.dumps(inventory(), indent=2))
    except ValueError as error:
        sys.exit(str(error))
