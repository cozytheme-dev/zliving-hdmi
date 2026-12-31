"""Service adoption protocol. The platform owns locking, identity and service control."""
import math
import select
import time

from installer import Installer
from lifecycle import digest, encode, private_data


def routing(base, gate, listener):
    # This selector lives under the trusted program directory, not the desktop HOME.
    path = str(base / "active")
    deps = f"Requires={gate}\nAfter={gate}\n"
    old = "[Unit]\n" + deps + f"ConditionPathExists=!{path}\n"
    candidate = deps + f"ConditionPathExists={path}\n"
    return old, candidate, candidate + f"Requires={listener}\nAfter={listener}\n"


def evidence(store, boot, baseline):
    return dict(boot=boot, baseline=baseline, journal=digest(private_data(store.journal)),
                current=store.state()["current"], pending="pending" in store.state())


def early(store, boot, baseline, inactive):
    """Run before either listener. Never ask systemd to start jobs from here."""
    if inactive() is not True:
        raise ValueError("服务已运行，拒绝启动前恢复")
    before = evidence(store, boot, baseline)
    if before["pending"]:
        store.recover(defer_commit=True)
    store.check()
    old = store.current()
    store.validate_target(old)
    store._verify(old, store.allowed)
    if inactive() is not True or evidence(store, boot, baseline) != before:
        raise ValueError("启动期间状态变化")
    return before


def complete(store, boot, baseline, ready, probe):
    """Commit only after an independent live probe. Never replace live files."""
    state = store.check()
    if ready != evidence(store, boot, baseline):
        raise ValueError("启动证据已失效")
    current = store.current()
    store.validate_target(current)
    store._verify(current, store.allowed)
    if probe(current) is not True:
        raise ValueError("服务应答异常")
    store.validate_target(current)
    store._verify(current, store.allowed)
    if ready != evidence(store, boot, baseline) or store.check() != state:
        raise ValueError("运行验收期间状态变化")
    if "pending" in state:
        if state["pending"]["added"] or store.directories:
            raise ValueError("拒绝提交目录迁移")
        del state["pending"]
        store._commit(state)
        return True
    return False


def change(store, action, candidate, approval, channel, idle, timeout=30):
    """One private connection per approval. Timeout or disconnect rolls back."""
    if not math.isfinite(timeout) or not 0 < timeout <= 120:
        raise ValueError("验收时限无效")
    if idle() is not True:
        raise ValueError("有正在使用的服务")

    def accept(image):
        store.confirm(image)
        if select.select([channel], [], [], 0)[0]:
            raise ValueError("验收响应过早")
        end = time.monotonic() + timeout
        channel.settimeout(timeout)
        channel.sendall(b"?")
        if not select.select([channel], [], [], max(0, end - time.monotonic()))[0]:
            raise TimeoutError("验收超时")
        if channel.recv(1) != b"Y" or time.monotonic() >= end:
            raise ValueError("未确认切换")
        if idle() is not True:
            raise ValueError("验收期间服务状态变化")
        store.validate_target(image)

    return Installer(store, candidate, accept).execute(action, approval)
