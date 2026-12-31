"""Offline rehearsal of the parallel unit files. No systemctl and no host root."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    if os.geteuid() == 0 or not sys.flags.isolated or len(sys.argv) != 1:
        sys.exit("仅允许普通账号运行 python3 -IB service_trial.py")
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from lifecycle import InterruptedTrial, snapshot
from unit_store import UnitFiles
import service_plan as plan


class ServiceTrial(UnitFiles):
    def __init__(self, work, device, create=False):
        selector = work / "rootfs" / plan.slots.BASE.lstrip("/") / "active"
        super().__init__(work, plan.render(device)[0], plan.LINKS, plan.DROPS.values(), selector, create)


def rehearse():
    device = plan.m.f.Device(1001, 1002, ":0", plan.m.f.CHROME[0], "alsa_output.test.hdmi-stereo",
                             "/sys/class/drm/card1-HDMI-A-1/status")
    with TemporaryDirectory(prefix="zliving-units-") as tmp:
        work = Path(tmp).resolve()
        trial = ServiceTrial(work, device, True)
        system = trial.root / plan.SYSTEM.lstrip("/")
        saved = {}
        for name in plan.PAIRS:
            path = system / name
            path.write_bytes(b"original")
            saved[path] = path.lstat()
        for name, target in plan.boot.LINKS.items():
            link = system / (target + ".wants") / name
            link.symlink_to("../" + name)
            saved[link] = link.lstat()

        for install in (True, False):
            before = trial.current()
            for index in range(1, len(plan.ORDER) + 1):
                try:
                    trial.switch(install, index)
                except InterruptedTrial:
                    trial = ServiceTrial(work, device)
                    if not trial.recover() or trial.recover() or trial.current() != before:
                        raise ValueError("中断恢复异常")
                    trial.check()
                else:
                    raise ValueError("未命中断点")
            if not trial.switch(install):
                raise ValueError("接管配置未切换")
            trial.check()
            if any(not os.path.samestat(meta, path.lstat()) or path.read_bytes() != b"original"
                   for path, meta in saved.items()):
                raise ValueError("旧版文件或链接变化")
        if trial.current() != snapshot({}) or any(trial.path(d).exists() for d in trial.directories):
            raise ValueError("撤销不完整")
    return len(plan.ORDER) * 2


if __name__ == "__main__":
    print(f"接管配置离线演练通过：{rehearse()} 个中断点，原文件与链接保留。未操作系统服务。")
