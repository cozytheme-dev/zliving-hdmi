"""Administrator-side coordinator. No user-selected destination or command."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager

import handoff
from installer import Installer
from lifecycle import atomic_write, digest, encode, private_data, snapshot, sync_directory
import service_plan as plan
import slots
from unit_store import UnitFiles


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def trusted(directory):
    for path in (*reversed(directory.parents), directory):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                "系统目录不可信：" + str(path))


def boot():
    return digest(Path("/proc/sys/kernel/random/boot_id").read_bytes())


def ctl(*args, missing=False):
    task = subprocess.run(["/usr/bin/systemctl", "--system", "--no-pager", *args],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=35)
    require(task.returncode == 0 or (missing and task.stdout.strip() == "not-found"),
            "服务管理器操作失败：" + args[0])
    return task.stdout.strip()


def prop(name, field):
    return ctl("show", name, "-p", field, "--value", missing=field == "LoadState")


class LiveUnits(UnitFiles):
    def path(self, name):
        require(name in self.allowed or name in self.directories, "非受管单元")
        path = Path(name)
        require(path.is_absolute() and ".." not in path.parts and path.is_relative_to(plan.SYSTEM),
                "非系统单元路径")
        trusted(path.parent.parent if name in self.drops else path.parent)
        if name in self.drops and os.path.lexists(path.parent):
            trusted(path.parent)
        return path

    def _actual(self, name):
        item = super()._actual(name)
        if item is not None:
            require(self.path(name).lstat().st_gid == 0, "系统单元属组异常")
        return item


class Site:
    base = Path(slots.BASE)
    ready = Path("/run/zliving-recovery.json")
    entry = "recovery.pyz"
    old = (plan.boot.TV, plan.boot.SOCKET, plan.m.TEMPLATE)
    new = (plan.TV, plan.SOCKET, plan.WORKER)
    protection = plan.RESERVED
    endpoint = Path(plan.m.SOCKET)
    drops = tuple(plan.DROPS.values())
    links = plan.LINKS
    system = Path(plan.SYSTEM)

    def __init__(self, settings):
        self.settings = settings
        self.uid = settings["device"]["uid"]
        self.gate, self.post, self.fail = self.protection
        self.pair = (*self.old[:2], *self.new[:2])
        self.state = self.base / ".state"

    def render(self):
        device = plan.m.f.Device(**self.settings["device"])
        portal = self.settings["portal"]
        program, entry = slots.build(device, portal)
        files, _ = plan.render(device, portal)
        return program, entry["launcher"], files

    def layout(self):
        program, launcher, files = self.render()
        pair = " ".join(self.pair)
        cmd = f"/usr/bin/python3 -IB {self.state / self.entry}"
        link = str(self.system / "multi-user.target.wants" / self.post)
        target = "../" + self.post
        # Recovery must exist before any dependency refers to it, and disappear last.
        units = {
            str(self.system / self.gate): f"""[Unit]
Description=ZLiving early recovery
DefaultDependencies=no
After=sysinit.target
Before={pair} shutdown.target
Conflicts=shutdown.target
[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=60
ExecStart={cmd} gate
""".encode(),
            str(self.system / self.fail): f"""[Unit]
Description=Stop ZLiving after verification failure
Conflicts={pair}
[Service]
Type=oneshot
ExecStart=/usr/bin/true
""".encode(),
            str(self.system / self.post): f"""[Unit]
Description=Verify ZLiving boot
Requires={self.gate}
After={self.gate} {pair}
OnFailure={self.fail}
[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=90
ExecStart={cmd} post
[Install]
WantedBy=multi-user.target
""".encode(),
            link: target.encode(), **files}
        return program, launcher, units, {link: target, **self.links}

    def original(self):
        records = {}
        for name in self.old:
            path = self.system / name
            trusted(path.parent)
            st = path.lstat()
            require(stat.S_ISREG(st.st_mode) and st.st_uid == st.st_gid == 0 and st.st_nlink == 1
                    and stat.S_IMODE(st.st_mode) == 0o644 and st.st_size < 65536, "原服务单元异常")
            records[name] = [st.st_dev, st.st_ino, path.read_text()]
        for name, folder in zip(self.old, ("multi-user", "sockets")):
            path = self.system / (folder + ".target.wants") / name
            trusted(path.parent)
            st = path.lstat()
            require(stat.S_ISLNK(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
                    and os.readlink(path) in ("../" + name, str(self.system / name)), "原自启链接异常")
            records[str(path)] = [st.st_dev, st.st_ino, os.readlink(path)]
        return records

    def idle(self):
        for name in (self.old[1], self.new[1]):
            if name == self.new[1] and prop(name, "LoadState") == "not-found":
                continue
            if prop(name, "NConnections") != "0":
                return False
        return True

    def inactive(self):
        return not os.path.lexists(self.endpoint) and all(
            prop(n, "ActiveState") == "inactive" for n in self.pair)

    def running(self, active):
        tv, sock = (self.new if active else self.old)[:2]
        other = (self.old if active else self.new)[:2]
        return (prop(tv, "SubState") == "running" and prop(sock, "SubState") == "listening"
                and all(prop(n, "ActiveState") == "inactive" for n in other))

    def stop(self):
        require(self.idle(), "播放器仍有活动连接")
        known = [n for n in self.pair if prop(n, "LoadState") != "not-found"]
        for suffix in (".service", ".socket"):
            require(self.idle(), "检测到新连接，停止切换")
            ctl("stop", *(n for n in known if n.endswith(suffix)))
        require(self.inactive(), "无法确认两组服务已停止")
        return True

    def response(self, candidate):
        if not candidate:
            # Legacy workers require a media descriptor. Never inject a test movie.
            return True
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as conn:
            conn.settimeout(8)
            conn.connect(str(self.endpoint))
            conn.sendall(b"ZLiving.health/1")
            return conn.recv(64) == b"ZLiving.ready/1"

    def probe(self, image):
        candidate = bool(image["files"])
        chosen, other = (self.new, self.old) if candidate else (self.old, self.new)
        tv, sock = chosen[:2]
        require(all(prop(n, "ActiveState") == "inactive" for n in other[:2]), "两套服务未互斥")
        info = self.endpoint.lstat()
        require(stat.S_ISSOCK(info.st_mode) and info.st_uid == self.uid
                and stat.S_IMODE(info.st_mode) == 0o600, "监听身份异常")
        require(prop(sock, "SubState") == "listening" and prop(tv, "SubState") == "running"
                and all(prop(n, "NeedDaemonReload") == "no" for n in (tv, sock)), "服务尚未就绪")
        pid = int(prop(tv, "MainPID"))
        require(pid > 1 and Path("/proc", str(pid)).stat().st_uid == self.uid, "桌面账号不符")
        require(self.idle() and self.response(candidate), "播放器未通过无媒体应答")
        for _ in range(50):
            if self.idle():
                break
            time.sleep(.1)
        require(self.idle() and prop(tv, "MainPID") == str(pid)
                and prop(tv, "SubState") == "running", "启动后进程变化")
        return True

    def activate(self, image):
        tv, sock = (self.new if image["files"] else self.old)[:2]
        ctl("start", sock)
        ctl("start", tv)
        return self.probe(image)


class Deployment:
    def __init__(self, site):
        self.site = site
        self.program, self.launcher, self.files, self.links = site.layout()

    def units(self, base, create=False):
        work = base / ".state" / "units"
        if create:
            work.mkdir(mode=0o700)
        slots.check_directory(work, 0o700)
        return LiveUnits(work, self.files, self.links, self.site.drops, base / "active", create)

    def initialize(self, recovery):
        site = self.site
        trusted(site.base.parent)
        require(not os.path.lexists(site.base), "程序库已经存在")
        require(shutil.disk_usage(site.base.parent).free >= 128 * 1024**2, "回滚空间不足")
        with tempfile.TemporaryDirectory(dir=site.base.parent, prefix=".zliving-init-") as tmp:
            base = Path(tmp)
            store = slots.ProgramStore(base, True, site.stop, site.activate)
            self.units(base, True)
            atomic_write(base / "launch.py", self.launcher, 0o644)
            atomic_write(store.work / site.entry, recovery)
            record = dict(original=site.original(), settings=site.settings, recovery=digest(recovery))
            atomic_write(store.work / "baseline.json", encode(record))
            sync_directory(store.work / "units")
            sync_directory(store.work)
            base.chmod(0o755)
            sync_directory(base)
            require(not os.path.lexists(site.base), "程序库冲突")
            base.rename(site.base)
            sync_directory(site.base.parent)

    def verify(self):
        site = self.site
        trusted(site.base)
        slots.check_directory(site.state, 0o700)
        data = private_data(site.state / "baseline.json")
        require(json.loads(data) == dict(original=site.original(), settings=site.settings,
                recovery=digest(private_data(site.state / site.entry))), "原版、配置或恢复程序变化")
        launcher = site.base / "launch.py"
        st = launcher.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == 0
                and stat.S_IMODE(st.st_mode) == 0o644 and launcher.read_bytes() == self.launcher,
                "启动器不符，拒绝跨版本变更启动协议")
        return digest(data)

    def store(self, early=False):
        return slots.locked(self.site.base, stop=self.site.inactive if early else self.site.stop,
                            activate=self.site.activate)

    def startup(self, phase):
        site = self.site
        with self.store(True) as store:
            baseline = self.verify()
            units = self.units(site.base)
            config = units.check()
            if "pending" in config or units.current() == snapshot({}):
                require(store.current() == snapshot({}) and "pending" not in store.check(),
                        "接管配置不完整，不能启动候选")
            binding = digest(encode([baseline, config]))
            if phase == "gate":
                ready = handoff.early(store, boot(), binding, site.inactive)
                atomic_write(site.ready, encode(ready))
            else:
                require(phase == "post", "未知启动步骤")
                ready = json.loads(private_data(site.ready))
                def live(image):
                    return site.probe(image) and self.verify() == baseline and units.check() == config
                handoff.complete(store, boot(), binding, ready, live)

    def status(self):
        self.verify()
        units = self.units(self.site.base)
        config = units.check()
        with self.store() as store:
            state = store.check()
            active = bool(store.current()["files"])
            managed = bool(units.current()["files"])
            return dict(installed=active, configured=managed, current=state["current"],
                        previous=state["previous"], recovery_required=(
                            "pending" in config or "pending" in state or managed != active
                            or not self.site.running(active)))

    def reload(self, managed):
        site = self.site
        ctl("daemon-reload")
        if managed:
            ctl("start", site.gate)
            require(prop(site.gate, "ActiveState") == "active", "恢复服务未运行")
            for name, path in zip(site.old, site.drops):
                require(prop(name, "DropInPaths").split() == [path], "附加配置未生效")
            for name in (*site.new[:2], *site.protection):
                require(prop(name, "FragmentPath") == str(site.system / name)
                        and not prop(name, "DropInPaths"), "候选单元加载位置不符")
        else:
            for n in site.old[:2]:
                require(not prop(n, "DropInPaths"), "原版仍依赖接管配置")

    def detach(self, units):
        site = self.site
        site.stop()
        for name in (site.post, site.gate):
            if prop(name, "LoadState") != "not-found":
                ctl("stop", name)
        units.switch(False)
        self.reload(False)
        site.activate(snapshot({}))
        self.verify()

    def recover(self):
        """Replay the selector first unless interrupted while configuring an empty slot."""
        site = self.site
        self.verify()
        require(site.idle(), "播放中不能恢复")
        units = self.units(site.base)
        config = units.check()
        with self.store() as store:
            state = store.check()
            if "pending" in config:
                require("pending" not in state and store.current() == snapshot({}),
                        "两类日志冲突，保留现场")
                site.stop()
                units.recover()
        managed = bool(units.current()["files"])
        if managed:
            site.stop()
            self.reload(True)
        with self.store() as store:
            require(managed or ("pending" not in store.check() and not store.current()["files"]),
                    "缺少候选服务，停止恢复")
            store.recover()
            current = store.current()
            installed = bool(current["files"])
        if managed and not installed:
            self.detach(units)
        elif installed:
            site.activate(current)
        else:
            self.reload(False)
            site.activate(snapshot({}))
        self.verify()
        require(not self.status()["recovery_required"], "恢复未完成")

    def perform(self, action, accept):
        site = self.site
        info = self.status()
        require(site.idle(), "播放器忙，拒绝操作")
        if action == "recover":
            return self.recover()
        require(action in ("install", "upgrade", "rollback", "uninstall"), "无效操作")
        require(not info["recovery_required"], "请先完成恢复")
        require((action == "install") != info["installed"], "安装状态不匹配")
        units = self.units(site.base)
        with self.store() as store:
            image = store.stage(self.program) if action in ("install", "upgrade") else None
            review = Installer(store, lambda: image, None).plan(action)
            if not review["files"]:
                return False
        try:
            if action == "install":
                site.stop()
                units.switch(True)
                self.reload(True)
            with self.store() as store:
                def verify(image):
                    store.confirm(image)
                    require(accept() is True, "未及时确认，撤销本次切换")
                    require(site.idle() and site.probe(image), "验收后状态变化")
                    self.verify()
                    require(units.check() == config, "验收期间接管配置变化")
                config = units.check()
                Installer(store, lambda: image, verify).execute(action, review["confirmation"])
            if action == "uninstall":
                self.detach(units)
        except Exception:
            if self.status()["recovery_required"]:
                self.recover()
            raise
        return True


@contextmanager
def exclusive(directory):
    trusted(directory)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)
