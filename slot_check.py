"""Disposable selector transaction; never start programs, open profiles or install units."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def check():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import slots
    from installer import Installer
    from lifecycle import InterruptedTrial, snapshot

    device = slots.full.Device(1001, 1002, ":0", slots.full.CHROME[0], "alsa_output.test.hdmi-stereo",
                               "/sys/class/drm/card1-HDMI-A-1/status")
    files, bootstrap = slots.build(device)
    compile(bootstrap["launcher"], "launch.py", "exec")
    with TemporaryDirectory(prefix="zliving-offline-") as temp:
        root = Path(temp).resolve()
        # The enclosing directory is private, including on systems with a shared /tmp.
        base = root / "program"
        base.mkdir()
        data = root / "sample"
        data.write_bytes(b"sample")
        original = data.stat()

        def simulate(create=False):
            return slots.ProgramStore(base, create, lambda: True, lambda image: True)

        def apply(lab, action, image):
            engine = Installer(lab, lambda: image, lab.confirm)
            plan = engine.plan(action)
            if ([item["path"] for item in plan["files"]] != [slots.ACTIVE] or
                    not engine.execute(action, plan["confirmation"])):
                raise ValueError("切换清单异常")

        lab = simulate(True)
        old = lab.stage(dict(files, **{"desktop.py": files["desktop.py"] + b"\n# fixture\n"}))
        new = lab.stage(files)
        apply(lab, "install", old)
        try:
            lab.apply(new, interrupt_after=1)
        except InterruptedTrial:
            lab = simulate()
            if not lab.recover() or lab.recover() or lab.current() != old:
                raise ValueError("中断恢复异常")
        else:
            raise ValueError("未到达预期中断点")
        apply(lab, "upgrade", new)
        apply(lab, "rollback", None)
        if lab.current() != old:
            raise ValueError("回退异常")
        apply(lab, "uninstall", None)
        if (lab.current() != snapshot({}) or (base / "active").exists()
                or not os.path.samestat(original, data.stat()) or data.read_bytes() != b"sample"):
            raise ValueError("撤销或资料核对异常")
    print("离线版本切换自测通过：中断恢复、升级、回退、撤销；临时目录已清理。")


if __name__ == "__main__":
    if len(sys.argv) != 1 or os.geteuid() == 0 or not sys.flags.isolated:
        sys.exit("仅允许普通账号运行 python3 -IB slot_check.py")
    check()
