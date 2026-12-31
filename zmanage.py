"""ZLiving administrator entry point, distributed only as a verified, immutable zipapp."""
import argparse
import io
import json
import os
from pathlib import Path
import pwd
import re
import select
import signal
import stat
import subprocess
import sys
import termios
import time
import zipfile

import deployment as d
import factory
from deployment import require
from lifecycle import digest, encode, private_data
import service_plan as p
import slots

ADMIN = Path("/usr/local/lib/zliving-admin")
BASE = Path(slots.BASE)
RECOVERY = BASE / ".state" / "recovery.pyz"
ACTIONS = ("install", "upgrade", "rollback", "uninstall", "recover")


class ZOSSite(d.Site):
    def original(self):
        records = super().original()
        info = Path(slots.full.TV).lstat()
        require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and
                (info.st_uid, info.st_gid) == (self.uid, self.settings["device"]["gid"]),
                "用户资料目录身份或权限变化")
        records["profile"] = [info.st_dev, info.st_ino, info.st_uid, info.st_gid]
        return records


def bundle(body):
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        require(archive.testzip() is None and len(set(archive.namelist())) == len(archive.namelist()),
                "管理包校验失败")
        data = {n: archive.read(n) for n in archive.namelist() if n.startswith("hdmi-source/")}
    def source(name):
        value = data["hdmi-source/" + name]
        if name.endswith(".py"):
            compile(value, name, "exec")
        return value
    slots.full.source = source
    return data.get("hdmi-source/" + slots.OPTIONAL)


def observe(request):
    require(os.geteuid() > 0, "只读探测必须以普通账号执行")
    if request.get("mode") == "factory" and request["action"] == "install":
        rows = factory.checks(request["bundled"], request["retained"])
        require(rows and all(ok for _, ok in rows), "原厂环境未通过检查")
    elif request["action"] == "install":
        prior = request["digest"]
        require(isinstance(prior, str) and re.fullmatch("[0-9a-f]{64}", prior), "缺少接管摘要")
        report = p.preview(request["legacy"], prior, portal=request["portal"], retained=request["retained"])
        require(report["review"]["status"] == "review" and report["compared"]
                and not report["review"]["blockers"] and not report["review"]["differences"],
                "原版预检仍有阻断或机型待确认")
    else:
        require(p.m.z.model_evidence() == "matched" and p.m.z.zos_hint(), "机型未核验")
    f = slots.full
    sink = f.hdmi_sink(p.m.b.query("pactl", "-s", f.SERVER, "list", "short", "sinks") or "")
    drm = f.connected_drm()
    screen = p.m.b.display() or []
    chrome = next((n for n in f.CHROME if Path(n).is_file() and os.access(n, os.X_OK)), "")
    require(len(screen) == 1 and screen[0]["hdmi"] and screen[0]["size"] == "1920x1080"
            and 59.9 <= (screen[0]["hz"] or 0) <= 60.1 and sink and drm and chrome,
            "需要单路 HDMI 1080p 60 Hz、音频和浏览器")
    device = f.Device(os.geteuid(), os.getegid(), ":0", chrome, sink, drm)
    return vars(device)


def probe_user(request):
    if request.get("mode") == "factory":
        user = pwd.getpwuid(request["uid"])
        require(user.pw_name.isdecimal() and user.pw_gid > 0, "必须使用个人空间普通账号")
        return run_probe(request, user)
    meta = Path(slots.full.TV).lstat()
    require(stat.S_ISDIR(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o700 and meta.st_uid > 0,
            "旧版目录异常")
    user = pwd.getpwuid(meta.st_uid)
    require(user.pw_gid > 0 and meta.st_gid == user.pw_gid, "旧版目录属组待独立复核")
    return run_probe(request, user)


def run_probe(request, user):
    task = subprocess.run(["/usr/bin/python3", "-IB", sys.argv[0], "inspect"],
                          input=encode(request), capture_output=True, timeout=100,
                          user=user.pw_uid, group=user.pw_gid, extra_groups=os.getgrouplist(user.pw_name, user.pw_gid),
                          env=dict(PATH="/usr/bin:/bin", DISPLAY=":0", HOME=user.pw_dir, LC_ALL="C.UTF-8"))
    require(task.returncode == 0 and len(task.stdout) < 2048, "普通账号复检失败，停止变更")
    result = json.loads(task.stdout)
    require(result["uid"] == user.pw_uid and result["gid"] == user.pw_gid, "运行账号变化")
    return result


def policy(approval, fresh=False):
    fields = {"mode", "uid", "calendar_sha256", "vendor_verified"} if fresh else {"legacy", "digest"}
    require(isinstance(approval, dict) and set(approval) == {
        *fields, "portal", "zos", "persistence_verified", "backup_verified", "window_verified"
    }, "缺少完整维护审批")
    require(all(approval[n] is True for n in ("persistence_verified", "backup_verified", "window_verified")),
            "持久性、独立备份或维护窗口尚未核验")
    require(approval["zos"] and approval["zos"] == p.previous.release_evidence()["zos"],
            "系统版本与维护记录不符")
    if fresh:
        require(approval["mode"] == "factory" and approval["vendor_verified"] is True
                and type(approval["uid"]) is int and 0 < approval["uid"] < 2**32 - 1,
                "原厂桌面共存或普通账号未确认")
    else:
        p.m.validate(approval["legacy"])
    slots.full.Options(browser=True, portal=approval["portal"]).validate()


def acceptance():
    def cancel(*_):
        raise ValueError("确认会话中断")
    old = {s: signal.signal(s, cancel) for s in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)}
    try:
        return read_confirmation()
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


def read_confirmation():
    # Discard input typed before the new services actually became ready.
    fd = sys.stdin.fileno()
    termios.tcflush(fd, termios.TCIFLUSH)
    print("请确认电视桌面和声音正常，退出播放后在 90 秒内输入 YES 回车。否则回退。", flush=True)
    deadline = time.monotonic() + 90
    if not select.select([fd], [], [], 90)[0]:
        return False
    return os.read(fd, 16) == b"YES\n" and time.monotonic() < deadline


def site_for(config):
    return (factory.FactorySite if config.get("mode") == "factory" else ZOSSite)(config)


def manage(args, body, calendar):
    action = "install" if args.action == "factory-install" else args.action
    startup = action in ("gate", "post")
    require(sys.platform == "linux" and os.geteuid() == os.getegid() == 0 and sys.flags.isolated
            and sys.dont_write_bytecode and p.m.z.zos_hint() and p.m.platform.machine() == "x86_64"
            and Path("/proc/1/comm").read_text().strip() == "systemd", "仅限已核验的 ZOS 管理环境")
    actual = Path(sys.argv[0])
    expected = RECOVERY if startup else ADMIN / (digest(body) + ".pyz")
    require(actual == expected, "只能从受保护的固定版本目录启动")
    d.trusted(actual.parent)
    st = actual.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1 and not st.st_mode & 0o022,
            "管理包属主或权限异常")
    os.environ.clear()
    os.environ.update(PATH="/usr/bin:/bin", LC_ALL="C.UTF-8")
    os.umask(0o022)
    if startup:
        config = json.loads(private_data(BASE / ".state/baseline.json"))["settings"]
        d.Deployment(site_for(config)).startup(action)
        return

    with d.exclusive(ADMIN):
        present = os.path.lexists(BASE)
        if present:
            d.trusted(BASE / ".state")
            config = json.loads(private_data(BASE / ".state/baseline.json"))["settings"]
        if action == "status" and not present:
            return dict(installed=False, configured=False, recovery_required=False)
        approval = None
        if action in ("install", "upgrade"):
            require(present or action == "install", "尚未安装")
            fresh = args.action == "factory-install" or (action == "upgrade" and config.get("mode") == "factory")
            require(not present or fresh == (config.get("mode") == "factory"), "不能混用首次安装和旧版接管")
            receipt = "factory.json" if fresh else "approval.json"
            approval = json.loads(private_data(ADMIN / receipt), object_pairs_hook=p.previous.unique_keys)
            policy(approval, fresh)
            request = dict(approval, action=action, retained=present, bundled=calendar is not None)
            device = probe_user(request)
            current = dict(device=device, portal=approval["portal"])
            if fresh:
                current["mode"] = "factory"
            require(not present or config == current, "设备或门户变化，禁止作为程序升级")
            config = current
            require(calendar is not None, "正式全组件包必须包含独立校验的农历资源")
            expected_cal = (approval["calendar_sha256"] if fresh else
                            approval["legacy"]["files"][p.m.f.TV + "/" + slots.OPTIONAL][0])
            require(digest(calendar) == expected_cal,
                    "离线农历资源与已核验原版不一致")
            slots.full.z.check_calendar(calendar)
        else:
            require(present, "无已登记部署")
        site = site_for(config)
        manager = d.Deployment(site)
        if calendar:
            manager.program[slots.OPTIONAL] = calendar
        status = manager.status() if present else dict(installed=False, configured=False)
        if action == "status":
            return status
        if action != "recover":
            require(not status.get("recovery_required"), "需要先恢复")
            require((action == "install") != status["installed"], "当前状态不支持此操作")
        if action == "rollback":
            with manager.store() as store:
                require(status["previous"] and store._load(status["previous"])["files"], "没有可回退的已安装版本")
                store.validate_target(store._load(status["previous"]))
        review = dict(action=action, before=status, manager=digest(body), boot=d.boot(),
                      original=digest(encode(site.original())), settings=digest(encode(config)),
                      units={n: digest(data) for n, data in manager.files.items()},
                      release=slots.key_for(manager.program) if approval else None,
                      approval=digest(encode(approval)))
        key = digest(encode(review))
        if not args.confirm:
            return dict(action=args.action, state=status, confirmation=key, release=review["release"],
                        service_files=list(manager.files), program_root=str(BASE), acceptance_seconds=90,
                        preserved=["original units", "original enablement", "user data", "version history"])
        require(sys.stdin.isatty() and sys.stdout.isatty() and args.confirm == key, "需要终端和当前清单的确认摘要")
        require(site.idle(), "播放中不能变更")
        if approval:
            require(probe_user(request) == config["device"], "维护期间账号或设备变化")
        require(digest(encode(site.original())) == review["original"], "维护期间原版发生变化")
        if not present:
            manager.initialize(body)
        changed = manager.perform(action, acceptance)
        return dict(action=action, changed=changed is not False, state=manager.status())


def main():
    parser = argparse.ArgumentParser(description="极客厅管理器 · 仅限受信安装，默认只显示计划", allow_abbrev=False)
    parser.add_argument("action", choices=(*ACTIONS, "status", "preview", "inspect", "gate", "post", "self-test",
                                           "factory-check", "factory-install"))
    parser.add_argument("--confirm")
    parser.add_argument("--portal", default="")
    parser.add_argument("--prior")
    parser.add_argument("--retained", action="store_true")
    args = parser.parse_args()
    require(not args.confirm or args.action in (*ACTIONS, "factory-install"), "此入口不接受变更参数")
    require(args.action == "preview" or not (args.portal or args.prior or args.retained), "仅限预览参数")
    body = Path(sys.argv[0]).read_bytes()
    calendar = bundle(body)
    if args.action == "factory-check":
        require(os.geteuid() > 0, "原厂预检请使用普通账号")
        rows = factory.checks(calendar is not None)
        rows.append(("管理包带有离线农历资源", calendar is not None))
        print(json.dumps(dict(checks=rows, host_changes=False), ensure_ascii=False, indent=2))
        return 0 if all(ok for _, ok in rows) else 1
    if args.action == "self-test":
        require(os.geteuid() != 0, "自检只需普通账号")
        from service_trial import rehearse
        result = dict(checkpoints=rehearse(), calendar=calendar is not None, host_changes=False)
    elif args.action == "preview":
        require(os.geteuid() > 0 and not sys.stdin.isatty(), "普通账号只读预览需要标准输入旧版指纹")
        raw = sys.stdin.buffer.read(8193)
        require(len(raw) <= 8192, "指纹清单过大")
        result = p.preview(json.loads(raw, object_pairs_hook=p.previous.unique_keys),
                           args.prior, portal=args.portal, retained=args.retained)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["review"]["status"] == "review" else 1
    elif args.action == "inspect":
        require(os.geteuid() > 0, "禁止提权探测")
        result = observe(json.loads(sys.stdin.buffer.read(16384), object_pairs_hook=p.previous.unique_keys))
    else:
        result = manage(args, body, calendar)
    if result is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "检查或执行失败，保留现场，请先核对 status 和恢复日志")
