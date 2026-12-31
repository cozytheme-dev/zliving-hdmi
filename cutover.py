"""Shared cutover protocol; the locked store and service controls are supplied by the lab."""
import math
import select
import time

from installer import Installer
from lifecycle import digest, encode


class Cutover:
    """Mixin for a transaction store with probes and a reviewed runtime epoch."""

    def review(self, action, release):
        engine = Installer(self, release, None)
        plan = engine.plan(action)
        evidence = self.probes.check(plan["current"])
        return dict(plan, runtime=evidence, approval=digest(encode([plan, evidence])))

    def switch(self, action, release, approval, response, timeout):
        if not (math.isfinite(timeout) and 0 < timeout <= 120):
            raise ValueError("验收时限无效")
        plan = self.review(action, release)
        if plan["approval"] != approval:
            raise ValueError("服务或候选已变化，需复核")

        def accept(image):
            version = digest(encode(image))
            self._start(version)
            epoch = self.probes.check(version)
            # One private socket pair per trial. Reject buffered approval from before activation.
            if select.select([response], [], [], 0)[0]:
                raise ValueError("验收响应过早或通道已关闭")
            deadline = time.monotonic() + timeout
            response.settimeout(timeout)
            response.sendall(b"?")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([response], [], [], remaining)[0]:
                raise TimeoutError("未按时确认新版，撤销切换")
            response.settimeout(max(0, deadline - time.monotonic()))
            if response.recv(1) != b"Y" or time.monotonic() >= deadline:
                raise ValueError("验收未通过")
            if self.probes.check(version) != epoch:
                raise ValueError("验收期间服务或连接已变化")

        self.reviewed = plan["runtime"]
        try:
            return Installer(self, release, accept).execute(action, plan["confirmation"])
        finally:
            self.reviewed = None

    def _before_changes(self, old, new, *, reverting, attempted):
        p = self.probes
        original = digest(encode(old))
        if reverting and not attempted:
            # Even the first file intent was never logged. Keep any new playback alive.
            return
        if not reverting:
            if p.check(original) != self.reviewed:
                raise ValueError("切换前服务状态已变化")
        else:
            versions = (None, original, digest(encode(new)))
            if p.desktop not in versions or p.listener not in versions:
                raise ValueError("服务归属不明，保留恢复日志")
            if p.connections != 0:
                raise ValueError("播放未结束，保留恢复日志")
        accepted = p.accepted
        if p.desktop is not None:
            p.stop_desktop()
        if p.connections != 0 or p.accepted != accepted:
            raise ValueError("关闭桌面期间出现新连接")
        if p.listener is not None:
            p.stop_listener()
        if p.accepted != accepted:
            raise ValueError("停止监听期间出现新连接")
        p.check(None)

    def _change(self, name, before, after):
        self.probes.check(None)
        super()._change(name, before, after)

    def _start(self, version):
        p = self.probes
        if p.listener is None and p.desktop is None:
            p.start_listener(version)
        if p.desktop is None and p.listener == version:
            p.start_desktop(version)
        p.check(version, idle=False)

    def _before_recovery_commit(self, old):
        super()._before_recovery_commit(old)
        self._start(digest(encode(old)))
