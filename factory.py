"""First installation on a clean ZOS host. No takeover of vendor units or profiles."""
import os
from pathlib import Path
import stat

import deployment as d
from deployment import require
import full as f
import service_plan as plan

PROFILE = Path("/var/lib/zliving-profile")
UNITS = (*plan.PAIRS.values(), *plan.RESERVED)


def profile(uid, gid, retained):
    try:
        info = PROFILE.lstat()
    except FileNotFoundError:
        return True
    return (retained and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
            and (info.st_uid, info.st_gid) == (uid, gid))


def checks(bundled, retained=False):
    options = f.Options(True, True, True, isolated_profiles=True)
    device, rows = f.inspect(options, bundled=bundled)
    if not device:
        return rows
    screens = plan.m.b.display() or []
    rows.extend([
        ("ZOS 与系统版本可识别", f.z.zos_hint() and bool(plan.previous.release_evidence()["zos"])),
        ("本机 :0 单路 HDMI 1080p 60 Hz", device.display == ":0" and len(screens) == 1
         and screens[0]["hdmi"] and screens[0]["size"] == "1920x1080"
         and 59.9 <= (screens[0]["hz"] or 0) <= 60.1),
        ("独立资料目录安全", profile(device.uid, device.gid, retained)),
        ("程序库状态匹配", plan.m.b.metadata(str(d.Site.base))["kind"] ==
         ("directory" if retained else "missing")),
        ("无残余桌面运行目录", plan.m.b.metadata("/run/zliving-tv")["kind"] == "missing"),
    ])
    rows.extend(("没有同名单元 " + unit, f.unit_clear(unit)) for unit in UNITS)
    return rows


class FactorySite(d.Site):
    old = ()
    drops = ()

    def render(self):
        program, launcher, files = super().render()
        for drop in plan.DROPS.values():
            del files[drop]
        key = str(self.system / plan.TV)
        old = f"Environment=ZL_DATA_DIR={f.TV}\n".encode()
        require(files[key].count(old) == 1, "桌面资料目录模板变化")
        files[key] = files[key].replace(old, (
            f"StateDirectory={PROFILE.name}\nStateDirectoryMode=0700\n"
            f"Environment=ZL_DATA_DIR={PROFILE}\n").encode())
        return program, launcher, files

    def original(self):
        require(f.z.deployment()[1], "发现旧部署或无法核验，禁止首次安装")
        require(profile(self.uid, self.settings["device"]["gid"], os.path.lexists(self.base)),
                "独立资料目录异常")
        return {"mode": "factory"}

    def idle(self):
        name = self.new[1]
        return d.prop(name, "LoadState") == "not-found" or d.prop(name, "NConnections") == "0"

    def running(self, active):
        return super().running(True) if active else self.inactive()

    def inactive(self):
        return not os.path.lexists(self.endpoint) and all(
            d.prop(name, "LoadState") == "not-found" or d.prop(name, "ActiveState") == "inactive"
            for name in self.pair)

    def stop(self):
        for name in self.pair:
            require(self.idle(), "播放器仍有活动连接")
            if d.prop(name, "LoadState") != "not-found":
                require(d.prop(name, "FragmentPath") == str(self.system / name), "同名服务来源不符")
                d.ctl("stop", name)
        require(self.inactive(), "极客厅未完全退出")
        return True

    def probe(self, image):
        if image["files"]:
            return super().probe(image)
        require(self.inactive(), "极客厅未完全退出")
        return True

    def activate(self, image):
        return super().activate(image) if image["files"] else self.probe(image)
