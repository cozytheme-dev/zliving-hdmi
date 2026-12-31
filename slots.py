"""Trusted program store candidate. No privileged CLI, device writes or ZIP imports."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

import full
from lifecycle import Transaction, atomic_write, digest, encode, snapshot, sync_directory

BASE = "/usr/local/lib/zliving"
ACTIVE = "/active"
GATE = "zliving-recover.service"
PROGRAM = {Path(p).name for p in full.ALLOWED if not p.startswith(full.UNITS + "/")}
OPTIONAL = full.z.CALENDAR


def build(device, portal="", calendar=None):
    """Render from reviewed local sources only. Bootstrap is separate from each update."""
    options = full.Options(True, True, True, portal=portal, isolated_profiles=True)
    payload, enabled = full.render(options, device)
    units = {Path(p).name: data for p, data in payload.items() if p.startswith(full.UNITS + "/")}
    program = {Path(p).name: data for p, data in payload.items() if not p.startswith(full.UNITS + "/")}
    if calendar is not None:
        full.z.check_calendar(calendar)
        program[OPTIONAL] = calendar
    key_for(program)
    entry = f"/usr/bin/python3 -IB {BASE}/launch.py"
    for name, data in units.items():
        text = data.decode()
        needs = GATE + (" hdmi-player.socket" if name == "hdmi-tv.service" else "")
        text = text.replace("[Unit]\n", f"[Unit]\nRequires={needs}\nAfter={needs}\n", 1)
        if name == "hdmi-tv.service":
            text = text.replace(f"ConditionPathExists={full.TV}/start.sh\n", "")
            text = text.replace(f"WorkingDirectory={full.TV}\nExecStart=/bin/sh {full.TV}/start.sh",
                                f"WorkingDirectory={BASE}\nRuntimeDirectory=zliving-tv\n"
                                f"RuntimeDirectoryMode=0700\nEnvironment=ZL_DATA_DIR={full.TV}\n"
                                f"Environment=ZL_RUNTIME_DIR=/run/zliving-tv\nExecStart={entry} desktop")
        elif name == "hdmi-player@.service":
            text = text.replace(f"ExecStart=/usr/bin/python3 -I {full.PLAYER}/player.py --socket",
                                f"ExecStart={entry} player")
        if (f"Requires={needs}\n" not in text or
                (name.endswith(".service") and f"ExecStart={entry} " not in text)):
            raise ValueError("启动模板发生变化")
        units[name] = text.encode()
    return program, dict(units=units, launcher=full.source("launch.py"), enabled=enabled)


def key_for(files):
    if set(files) not in (PROGRAM, PROGRAM - {OPTIONAL}) or not all(
            type(body) is bytes and body for body in files.values()):
        raise ValueError("版本文件清单不符")
    return digest(encode({name: digest(body) for name, body in files.items()}))


def check_directory(path, mode):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != mode):
        raise ValueError("程序目录身份或权限异常")


def verify(base, key):
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("无效版本号")
    directory = base / key
    check_directory(directory, 0o755)
    files = {}
    for path in directory.iterdir():
        info = path.lstat()
        if (path.name not in PROGRAM or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o644
                or info.st_size > full.z.LIMIT):
            raise ValueError("程序文件不可信")
        files[path.name] = path.read_bytes()
    if key_for(files) != key:
        raise ValueError("程序内容变化")


class ProgramStore(Transaction):
    # The service must be able to read the selector, but never the private journal.
    def __init__(self, base, initialize, stop, activate):
        self.base = base
        self.stop = stop
        self.activate = activate
        self.work = base / ".state"
        super().__init__({ACTIVE: 0o644}, {})
        if initialize:
            if os.path.lexists(base / "active"):
                raise ValueError("已有版本，不允许重新初始化")
            self.work.mkdir(mode=0o700)
            sync_directory(base)
        check_directory(self.work, 0o700)
        self._open(initialize)
        if initialize:
            sync_directory(self.work)
        if "pending" not in self.state():
            self.validate_target(self.current())

    def path(self, name):
        if name != ACTIVE:
            raise ValueError("仅允许切换程序版本")
        return self.base / "active"

    def stage(self, files):
        if "pending" in self.check():
            raise ValueError("有未完成事务")
        key = key_for(files)
        dest = self.base / key
        if not os.path.lexists(dest):
            with TemporaryDirectory(dir=self.base, prefix=".stage-") as temp:
                folder = Path(temp)
                for name, data in files.items():
                    atomic_write(folder / name, data, 0o644)
                folder.chmod(0o755)
                sync_directory(folder)
                folder.rename(dest)
                sync_directory(self.base)
        verify(self.base, key)
        return snapshot({ACTIVE: key.encode()})

    def validate_target(self, image):
        if image == snapshot({}):
            return
        if set(image["files"]) != {ACTIVE}:
            raise ValueError("非法版本切换")
        key = self._bytes(image, ACTIVE).decode("ascii")
        verify(self.base, key)
        if image != snapshot({ACTIVE: key.encode()}):
            raise ValueError("非法自启变化")

    def _before_changes(self, old, new, *, reverting, attempted):
        self.validate_target(old)
        if not reverting:
            self.validate_target(new)
        if self.stop() is not True:
            raise ValueError("未确认服务已停止")

    def _change(self, name, before, after):
        if after is not None:
            verify(self.base, after[1].decode("ascii"))
        super()._change(name, before, after)

    def confirm(self, image):
        self.validate_target(image)
        self._verify(image, self.allowed)
        if self.activate(image) is not True:
            raise ValueError("运行验收未通过")
        self.validate_target(image)
        self._verify(image, self.allowed)

    def _before_recovery_commit(self, old):
        self.confirm(old)


@contextmanager
def locked(base, *, initialize=False, stop, activate):
    """Caller supplies a pre-created, fixed, trusted directory, never a profile."""
    if not base.is_absolute() or ".." in base.parts:
        raise ValueError("程序路径不可信")
    for parent in reversed(base.parents):
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, os.geteuid()) or st.st_mode & 0o022:
            raise ValueError("程序上级目录不可信")
    check_directory(base, 0o755)
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield ProgramStore(base, initialize, stop, activate)
    finally:
        os.close(fd)
