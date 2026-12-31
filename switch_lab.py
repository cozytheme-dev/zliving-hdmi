"""Offline service cutover rehearsal. No systemd calls or real player access."""
from pathlib import Path
import socket
import threading

from cutover import Cutover
from lifecycle import digest, encode
from migration_lab import MigrationLab


class Probes:
    """Synthetic service identities and connection counters; no OS service controls."""

    def __init__(self, version):
        self.desktop = self.listener = version
        self.accepted = self.connections = self.epoch = 0
        self.events = []

    def stop_desktop(self):
        self.desktop = None
        self.epoch += 1
        self.events.append("desktop-")

    def stop_listener(self):
        if self.connections != 0 or self.desktop is not None:
            raise ValueError("入口未关闭或仍有播放连接")
        self.listener = None
        self.epoch += 1
        self.events.append("socket-")

    def start_listener(self, version):
        self.listener = version
        self.epoch += 1
        self.events.append("socket+")

    def start_desktop(self, version):
        if self.listener != version:
            raise ValueError("播放器未就绪")
        self.desktop = version
        self.epoch += 1
        self.events.append("desktop+")

    def check(self, version, *, idle=True):
        if (self.desktop, self.listener) != (version, version):
            raise ValueError("服务版本不符")
        if any(type(n) is not int or n < 0 for n in (self.accepted, self.connections, self.epoch)):
            raise ValueError("服务计数未知")
        if idle and self.connections:
            raise ValueError("正在播放，停止切换")
        return self.epoch, self.accepted


class SwitchLab(Cutover, MigrationLab):
    """Existing full deployments only. This journal must not use file-only recovery."""

    def __init__(self, probes, **kwargs):
        super().__init__(**kwargs)
        self.work = Path.home() / ".zliving-switch-lab-v1"
        self.probes = probes
        self.reviewed = None


def rehearse_switch(old, new):
    """Run only inside the recovery self-test's fresh temporary HOME."""
    baseline = digest(encode(old))
    probes = Probes(baseline)

    def trial(action, confirm):
        release = lambda: new
        approval = lab.review(action, release)["approval"]
        left, right = socket.socketpair()
        with left, right:
            if not confirm:
                return lab.switch(action, release, approval, left, 0.05)

            def acknowledge():
                if right.recv(1) == b"?":
                    right.sendall(b"Y")

            worker = threading.Thread(target=acknowledge)
            worker.start()
            try:
                return lab.switch(action, release, approval, left, 3)
            finally:
                left.close()
                worker.join()

    with SwitchLab(probes, seed=old) as lab:
        original = lab.check()
        try:
            trial("upgrade", False)
        except TimeoutError:
            if lab.check() != original or probes.events != ["desktop-", "socket-", "socket+", "desktop+"] * 2:
                raise ValueError("超时未完整撤销")
        else:
            raise ValueError("缺少验收确认仍然提交")
        probes.check(baseline)
        if not trial("upgrade", True) or not trial("uninstall", True):
            raise ValueError("切换或卸载未执行")
        if lab.check()["current"] != baseline:
            raise ValueError("未还原初始版本")
        probes.check(baseline)
