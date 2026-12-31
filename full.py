"""ZLiving full-mode candidate planner. No system writes or service control."""
import argparse
from dataclasses import dataclass
import grp
import io
import ipaddress
import json
import os
from pathlib import Path
import platform
import pwd
import re
import stat
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import zliving as z
from lifecycle import InterruptedTrial, Lab, Trial, snapshot

TV = "/var/lib/hdmi-tv"
PLAYER = "/usr/local/lib/hdmi-player"
UNITS = "/etc/systemd/system"
CHROME = ("/opt/google/chrome/chrome", "/usr/bin/google-chrome-stable")
SERVER = "unix:/run/pulse/native"
BROWSER = ("browser.sh", "keyboard.py", "focus.py", "pinyin.py", "pointer.py",
           "controls.py", "index.html")
PYTHON = "/usr/bin/python3"
ISOLATED_PROFILES = "Environment=ZL_PROFILE_LAYOUT=isolated-v1"


@dataclass(frozen=True)
class Options:
    browser: bool = False
    player: bool = False
    autostart: bool = False
    portal: str = ""
    isolated_profiles: bool = False

    def validate(self):
        if (self.portal or self.player or self.isolated_profiles) and not self.browser:
            raise ValueError("播放器接入和相册/音乐入口需要 --browser")
        if not isinstance(self.portal, str):
            raise ValueError("门户地址须为 IPv4 文本")
        if self.portal:
            address = ipaddress.IPv4Address(self.portal)
            if str(address) != self.portal:
                raise ValueError("门户地址必须是规范的 IPv4 文本")
            if not any(address in ipaddress.ip_network(net) for net in
                       ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.1/32")):
                raise ValueError("仅接受本机回环或本人确认的 NAS 局域网 IPv4")


@dataclass(frozen=True)
class Device:
    uid: int
    gid: int
    display: str
    chrome: str = ""
    sink: str = ""
    drm: str = ""


def hdmi_sink(output):
    rows = (line.split() for line in output.splitlines())
    names = [row[1] for row in rows if len(row) >= 2 and "hdmi" in row[1].lower()]
    if len(names) == 1 and re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", names[0]):
        return names[0]
    return ""


def unit_clear(unit):
    # A dangling enablement link can reactivate a newly installed unit at boot.
    target = "sockets.target" if unit.endswith(".socket") else "multi-user.target"
    for directory in (UNITS, "/run/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system"):
        for relative in (unit, unit + ".d", target + ".wants/" + unit,
                         target + ".requires/" + unit):
            try:
                os.lstat(Path(directory) / relative)
            except FileNotFoundError:
                continue
            except OSError:
                return False
            return False
    instance = unit.replace("@.", "@zliving-check.")
    state = z.probe(["systemctl", "--system", "show", "--property=LoadState",
                     "--value", instance])
    return (state or "").strip() == "not-found"


def connected_drm():
    connected = []
    for path in Path("/sys/class/drm").glob("card*-HDMI-A-*/status"):
        if path.read_text().strip() == "connected":
            connected.append(str(path))
    return connected[0] if len(connected) == 1 else ""


def audit():
    """Read only known directory entries. This is not approval to migrate."""
    if platform.system() != "Linux" or os.geteuid() == 0:
        raise ValueError("请在极空间上使用普通账号盘点")
    print("型号：", z.model_result()[0])
    print("部署：", z.deployment()[0])
    print("仅盘点，不执行迁移，也不读取资料内容。")
    desktop = Path(TV)
    try:
        info = desktop.lstat()
    except FileNotFoundError:
        print("没有发现约定的桌面目录；仍需完整预检。")
        return
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("桌面路径类型或属主异常，停止盘点")
    for name in ("profile", "web-profile", "video-profile", "series-skip.sqlite",
                 "stable", "vendor", z.CALENDAR):
        try:
            mode = (desktop / name).lstat().st_mode
        except FileNotFoundError:
            continue
        expected = stat.S_ISREG if name in ("series-skip.sqlite", z.CALENDAR) else stat.S_ISDIR
        print("保留" if expected(mode) else "异常，勿跟随或覆盖", name)
    print("未列出的文件一律保留。迁移前另行确认备份和恢复方案。")


def inspect(options, *, bundled=False):
    options.validate()
    checks = list(z.environment(PYTHON, bundled=bundled))
    if platform.system() != "Linux" or os.geteuid() == 0:
        return None, checks
    uid, gid = os.geteuid(), os.getegid()
    chrome = sink = drm = ""
    checks.append(("非特权主组", gid > 0))
    checks.append(("系统 Python >= 3.9 且支持 GdkX11", z.probe([
        PYTHON, "-IB", "-c", "import sys,gi; gi.require_version('Gtk','3.0'); "
        "from gi.repository import GdkX11,Pango; raise SystemExit(sys.version_info < (3,9))"
    ]) is not None))
    binaries = ["xrandr", "curl", "systemctl"]
    units = ["hdmi-tv.service"]
    if options.browser:
        binaries.extend(["dbus-run-session", "pactl", "ps"])
        chrome = next((n for n in CHROME if Path(n).is_file() and os.access(n, os.X_OK)), "")
        checks.append(("已有系统 Chrome", bool(chrome)))
        libs = ("libX11.so.6", "libXtst.so.6", "libXext.so.6", "libatspi.so.0")
        checks.append(("X11 / 虚拟键盘 / ICU", z.probe([
            PYTHON, "-IB", "-c", "import ctypes,ctypes.util; "
            f"[ctypes.CDLL(n) for n in {libs!r}]; "
            "raise SystemExit(not ctypes.util.find_library('icui18n'))"
        ]) is not None))
        try:
            grp.getgrnam("pulse-access")
            audio_group = True
        except KeyError:
            audio_group = False
        checks.append(("pulse-access 组", audio_group))
        sink = hdmi_sink(z.probe(["pactl", "-s", SERVER, "list", "short", "sinks"]) or "")
        checks.append(("当前账号可访问系统 Pulse 且只有一个 HDMI 输出", bool(sink)))
    if options.player:
        binaries.extend(["ffprobe", "ffmpeg", "nice"])
        units.extend(["hdmi-player.socket", "hdmi-player@.service"])
        drm = connected_drm()
        checks.append(("唯一已连接的 DRM HDMI 接口", bool(drm)))
        try:
            account = pwd.getpwuid(uid).pw_name
            pulse = pwd.getpwnam("pulse")
            groups = [grp.getgrnam(n).gr_gid for n in ("pulse", "video", "render")]
            valid = account.isdecimal() and pulse.pw_uid not in (0, uid) and min(groups) > 0
        except KeyError:
            valid = False
        checks.append(("个人空间数字账号及独立播放器服务账号和组", valid))
        vlc = Path("/var/appstore/pkg/HDMI/xnasplayer/lib")
        checks.append(("原机 VLC 12 与插件目录", (vlc / "libvlc.so.12").is_file()
                       and (vlc / "vlc/plugins").is_dir()))
        checks.append(("无旧播放器套接字", not os.path.lexists("/run/hdmi-player.sock")))
    for binary in binaries:
        checks.append((binary, any(os.access(d + "/" + binary, os.X_OK)
                                    for d in ("/usr/bin", "/bin", "/usr/local/bin"))))
    for unit in units:
        checks.append(("未发现已有单元或自启冲突 " + unit, unit_clear(unit)))
    return Device(uid, gid, os.getenv("DISPLAY", ""), chrome, sink, drm), checks


def source(name):
    path = z.SOURCE / name
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("源码文件异常：" + name)
    body = path.read_bytes()
    if name.endswith(".py"):
        compile(body, name, "exec")
    return body


def render(options, dev):
    options.validate()
    if (type(dev.uid) is not int or type(dev.gid) is not int or min(dev.uid, dev.gid) < 1
            or not re.fullmatch(r":[0-9]+(?:\.[0-9]+)?", dev.display)):
        raise ValueError("账号或本机显示参数无效")
    names = [*z.FILES, "start.sh"]
    units = ["hdmi-tv.service"]
    enable = []
    env = []
    if options.browser:
        if dev.chrome not in CHROME or hdmi_sink("0 " + dev.sink) != dev.sink or not dev.sink:
            raise ValueError("浏览器或音频参数无效")
        names.extend(BROWSER)
        env = ["SupplementaryGroups=pulse-access", f"Environment=ZL_CHROME={dev.chrome}",
               f"Environment=PULSE_SERVER={SERVER} PULSE_SINK={dev.sink}"]
        if options.isolated_profiles:
            env.append(ISOLATED_PROFILES)
        if options.portal:
            env.append(f"Environment=ZL_PORTAL=http://{options.portal}:5055")
    if options.player:
        if not re.fullmatch(r"/sys/class/drm/card[0-9]+-HDMI-A-[0-9]+/status", dev.drm):
            raise ValueError("HDMI 状态路径无效")
        names.extend(["library.py", "library.js", "play_local.py"])
        env.append("Environment=ZL_PLAYER=1")
        units.extend(["hdmi-player.socket", "hdmi-player@.service"])
        if options.autostart:
            enable.append("hdmi-player.socket")
    if options.autostart:
        enable.append("hdmi-tv.service")
    payload = {f"{TV}/{name}": source(name) for name in names}
    if options.player:
        payload[PLAYER + "/player.py"] = source("player.py")
    values = dict(DESKTOP_UID=str(dev.uid), DESKTOP_GID=str(dev.gid), DISPLAY=dev.display,
                  DRM=dev.drm, SINK=dev.sink, COMPONENT_ENV="\n".join(env))
    for unit in units:
        body = re.sub(r"__([A-Z_]+)__", lambda m: values[m[1]], source(unit + ".in").decode())
        payload[UNITS + "/" + unit] = body.encode()
    return payload, enable


def candidate(options, dev, calendar=None):
    payload, enable = render(options, dev)
    if calendar is not None:
        z.check_calendar(calendar)
        payload[TV + "/" + z.CALENDAR] = calendar
    files = []
    for path, data in payload.items():
        personal = path.startswith(TV + "/")
        files.append(dict(path=path, sha256=z.sha(data), mode="0600" if personal else "0644",
                          uid=dev.uid if personal else 0, gid=dev.gid if personal else 0))
    directories = [dict(path=TV, uid=dev.uid, gid=dev.gid, mode="0700")]
    if options.player:
        directories.append(dict(path=PLAYER, uid=0, gid=0, mode="0755"))
    activate = (["hdmi-player.socket"] if options.player else []) + ["hdmi-tv.service"]
    plan = dict(format="ZLiving.candidate/0.2.2", directories=directories, files=files,
                calendar="system" if calendar is None else z.CALENDAR,
                enable=enable, activate=activate,
                rollback=dict(stop=list(reversed(activate)), disable=list(reversed(enable)),
                              remove_if_unchanged=[f["path"] for f in reversed(files)],
                              remove_if_empty=[d["path"] for d in reversed(directories)],
                              preserve="profiles, preferences, caches and all unknown or modified files"))
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as archive:
        for path, data in payload.items():
            archive.writestr(zipfile.ZipInfo("rootfs" + path), data)
        archive.writestr(zipfile.ZipInfo("plan.json"), json.dumps(plan, indent=2))
    return plan, result.getvalue()


DIRECTORIES = {TV: 0o700, PLAYER: 0o755}
ALLOWED = {TV + "/" + name: 0o600 for name in
           (*z.FILES, *BROWSER, "start.sh", "library.py", "library.js", "play_local.py", z.CALENDAR)}
ALLOWED[PLAYER + "/player.py"] = 0o644
ALLOWED.update({UNITS + "/" + name: 0o644 for name in
                ("hdmi-tv.service", "hdmi-player.socket", "hdmi-player@.service")})


def release(plan, data):
    # In-memory candidate from this process only; do not expose external ZIP imports.
    names = [item["path"] for item in plan["files"]]
    directories = [item["path"] for item in plan["directories"]]
    rollback = plan["rollback"]
    active, enabled = plan["activate"], plan["enable"]
    player = PLAYER + "/player.py" in names
    units = (["hdmi-player.socket"] if player else []) + ["hdmi-tv.service"]
    if (len(set(names)) != len(names) or not set(names) <= ALLOWED.keys()
            or not {TV + "/start.sh", TV + "/desktop.py", UNITS + "/hdmi-tv.service"} <= set(names)
            or directories != ([TV, PLAYER] if player else [TV])
            or any(int(d["mode"], 8) != DIRECTORIES[d["path"]] for d in plan["directories"])
            or rollback["remove_if_unchanged"] != names[::-1]
            or rollback["remove_if_empty"] != directories[::-1]
            or active != units or enabled not in ([], units)
            or rollback["stop"] != active[::-1] or rollback["disable"] != enabled[::-1]):
        raise ValueError("候选清单与撤销范围不一致")
    files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        expected = ["rootfs" + name for name in names] + ["plan.json"]
        if archive.namelist() != expected or json.loads(archive.read("plan.json")) != plan:
            raise ValueError("候选包与清单不一致")
        for item in plan["files"]:
            name = item["path"]
            body = archive.read("rootfs" + name)
            if z.sha(body) != item["sha256"] or int(item["mode"], 8) != ALLOWED[name]:
                raise ValueError("文件摘要或权限不符：" + name)
            files[name] = body
    return snapshot(files, active, enabled)


def rehearse(plan, data):
    target = release(plan, data)
    with Trial(ALLOWED, DIRECTORIES) as trial:
        trial.apply(target)
        if trial.apply(target):
            raise ValueError("重复安装不应写入")
        trial.uninstall()
        trial.restore()
        if trial.current() != target:
            raise ValueError("恢复校验失败")
        trial.uninstall()


def simulated_release(options, calendar=None):
    device = Device(1001, 1002, ":0", CHROME[0], "alsa_output.test.hdmi-stereo",
                    "/sys/class/drm/card1-HDMI-A-1/status")
    return release(*candidate(options, device, calendar))


def configured_portal(lines):
    """Accept only the single directive generated by render()."""
    matches = [line for line in lines if b"ZL_PORTAL" in line]
    if not matches:
        return ""
    match = re.fullmatch(rb"Environment=ZL_PORTAL=http://([0-9.]+):5055", matches[0])
    if len(matches) != 1 or not match:
        raise ValueError("相册和音乐门户配置不明确，停止升级")
    address = match[1].decode("ascii")
    Options(browser=True, portal=address).validate()
    return address


def upgrade_target(lab):
    """Upgrade in place without inferring a component removal from missing flags."""
    if "pending" in lab.check():
        raise ValueError("存在未完成操作，请先执行 --lab recover")
    current = lab.current()
    files = current["files"]
    if not files:
        raise ValueError("尚未安装模拟桌面，不能升级")
    if UNITS + "/hdmi-tv.service" not in files:
        raise ValueError("缺少桌面服务定义，不能升级")
    unit = lab._read(UNITS + "/hdmi-tv.service").splitlines()
    options = Options(browser=TV + "/browser.sh" in files,
                      player=PLAYER + "/player.py" in files,
                      autostart=bool(current["enabled"]),
                      portal=configured_portal(unit),
                      isolated_profiles=bool(current.get("legacy_exec")) or ISOLATED_PROFILES.encode() in unit)
    calendar = lab._read(TV + "/" + z.CALENDAR)
    target = simulated_release(options, calendar)
    if files.keys() != target["files"].keys():
        raise ValueError("组件清单不完整或发生变化，不能自动升级")
    if any(current[key] != target[key] for key in ("active", "enabled")):
        raise ValueError("升级会改变服务或自启状态，已停止")
    changes = lab.differences(current, target)
    return target, changes


def check_upgrade(lab, target):
    """Static acceptance only: never execute a program from the simulated root."""
    for name in target["files"]:
        body = lab._read(name)
        if not body:
            raise ValueError("升级后文件为空：" + name)
        if name.endswith(".py"):
            compile(body, name, "exec")
        if name.startswith(UNITS + "/") and re.search(rb"__[A-Z_]+__", body):
            raise ValueError("服务模板参数未替换：" + name)
    unit = lab._read(UNITS + "/hdmi-tv.service").splitlines()
    if b"ExecStart=/bin/sh /var/lib/hdmi-tv/start.sh" not in unit:
        raise ValueError("桌面启动入口不匹配")
    if TV + "/browser.sh" in target["files"]:
        groups = [line for line in unit if line.startswith(b"SupplementaryGroups=")]
        audio = [line for line in unit if line.startswith(b"Environment=PULSE_SERVER=")]
        if (groups != [b"SupplementaryGroups=pulse-access"] or len(audio) != 1
                or not audio[0].startswith(b"Environment=PULSE_SERVER=unix:/run/pulse/native PULSE_SINK=")
                or not hdmi_sink("0 " + audio[0].split(b"=")[-1].decode())):
            raise ValueError("浏览器音频配置不匹配")
        old = lab.current()
        previous = lab._bytes(old, UNITS + "/hdmi-tv.service") or b""
        portal = configured_portal(unit)
        old_portal = configured_portal(previous.splitlines())
        if old_portal and old_portal != portal:
            raise ValueError("不能静默移除或更换相册和音乐门户")
        layouts = [line for line in unit if line.startswith(b"Environment=ZL_PROFILE_LAYOUT=")]
        if ((old.get("legacy_exec") or ISOLATED_PROFILES.encode() in previous.splitlines())
                and layouts != [ISOLATED_PROFILES.encode()]):
            raise ValueError("升级不能切回旧版登录目录")
    if PLAYER + "/player.py" in target["files"]:
        socket = lab._read(UNITS + "/hdmi-player.socket").splitlines()
        player = lab._read(UNITS + "/hdmi-player@.service").splitlines()
        if (b"Environment=ZL_PLAYER=1" not in unit
                or b"ListenSequentialPacket=/run/hdmi-player.sock" not in socket
                or b"ExecStart=/usr/bin/python3 -I /usr/local/lib/hdmi-player/player.py --socket" not in player):
            raise ValueError("播放器服务或套接字入口不匹配")


def upgrade(lab, *, preview=False):
    target, changes = upgrade_target(lab)
    print("沿用原组件及自启状态，拟更新", len(changes), "项；不新增或移除文件")
    for name in changes:
        print("更新：", name)
    if preview:
        print("只读预览，未写入")
        return False
    if not changes:
        check_upgrade(lab, target)
        print("版本一致，未写入")
        return False
    original = lab.state()
    try:
        lab.apply(target, before_commit=lambda: check_upgrade(lab, target))
    except Exception:
        if lab.check() == original:
            print("升级未完成，已核对原版本仍完整")
        raise
    print("升级静态验收通过，已保留上一版快照")
    return True


def run_lab(action, options):
    print("本地模拟环境 ~/.zliving-lab-v1 · 不操作真实系统或服务")
    target = simulated_release(options) if action == "install" else None
    with Lab(ALLOWED, DIRECTORIES, initialize=action == "install") as lab:
        if "pending" in lab.state() and action not in ("status", "recover", "upgrade-plan"):
            lab.recover()
            lab.check()
            sys.exit("已自动回退中断的操作；本次请求未执行，请核对 --lab status 后重试。")
        if action == "install":
            print("已安装或更新" if lab.apply(target) else "版本一致，未写入")
        elif action in ("upgrade-plan", "upgrade"):
            upgrade(lab, preview=action == "upgrade-plan")
        elif action == "uninstall":
            print("已卸载，保留快照及个人资料" if lab.uninstall() else "没有需要卸载的文件")
        elif action == "recover":
            print("已撤销中断的操作" if lab.recover() else "没有中断的操作")
        elif action == "restore":
            lab.restore()
            print("已恢复上一次变更前的快照")
        state = lab.check()
        if "pending" in state:
            print("存在未完成操作，请运行 --lab recover")
        else:
            print("已核对受管文件：", len(lab.current()["files"]))
        print("最近提交：", state["current"], "上一快照：", state["previous"] or "无")
        if "pending" in state:
            sys.exit(2)


def offline_rehearsal(options):
    target = simulated_release(options)
    # A different simulated display ensures even a desktop-only update changes one file.
    baseline = release(*candidate(Options(), Device(1001, 1002, ":1")))
    print("离线演练 · 模拟设备，服务状态仅用清单表示")
    with Trial(ALLOWED, DIRECTORIES) as trial:
        trial.apply(baseline)
        keep = trial.path(TV) / "profile"
        keep.mkdir()
        marker = keep / "sample"
        marker.write_bytes(b"test-only")
        print("通过：安装基础桌面，建立模拟用户资料")
        try:
            trial.apply(target, interrupt_after=1)
        except InterruptedTrial:
            if not trial.recover() or trial.current() != baseline:
                raise ValueError("未能恢复基础桌面")
        else:
            raise ValueError("未触发模拟中断")
        print("通过：首次文件变更后中断，从磁盘日志恢复")
        trial.apply(target)
        if trial.current() != target or trial.apply(target):
            raise ValueError("升级或重复执行校验失败")
        print("通过：升级与重复执行，共", len(target["files"]), "个受管文件")
        trial.restore()
        if trial.current() != baseline:
            raise ValueError("升级回退失败")
        trial.apply(target)
        trial.uninstall()
        if trial.current() != snapshot({}) or marker.read_bytes() != b"test-only":
            raise ValueError("卸载校验失败")
        trial.restore()
        if trial.current() != target or marker.read_bytes() != b"test-only":
            raise ValueError("卸载后恢复失败")
        print("通过：升级回退、卸载、保留模拟资料、从备份恢复")
    print("演练目录已清理，未操作真实设备。")


def stage(data):
    home = Path.home()
    info = home.lstat()
    if (not home.is_absolute() or not stat.S_ISDIR(info.st_mode) or os.geteuid() == 0
            or info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise ValueError("需要本人独占的普通账号主目录")
    dest = home / (".zliving-candidate-" + z.sha(data) + ".zip")
    if os.path.lexists(dest):
        info = dest.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
                info.st_mode & 0o077 or info.st_size != len(data) or dest.read_bytes() != data):
            raise ValueError("候选包与已有文件冲突")
        return dest.name
    with tempfile.NamedTemporaryFile(dir=home) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        if Path(tmp.name).read_bytes() != data:
            raise ValueError("候选包校验失败")
        os.link(tmp.name, dest)
    return dest.name


def main():
    parser = argparse.ArgumentParser(description="完整模式预演，不安装系统文件，不启动服务",
                                     allow_abbrev=False)
    parser.add_argument("--lab", choices=("install", "upgrade-plan", "upgrade", "status",
                                         "recover", "restore", "uninstall"),
                        help="仅操作当前普通账号的持久模拟目录，不操作 NAS")
    parser.add_argument("--audit", action="store_true", help="只读盘点旧部署和需保留的路径")
    parser.add_argument("--rehearse", action="store_true", help="使用模拟设备在临时目录演练升级与恢复")
    parser.add_argument("--report", action="store_true", help="只输出安装向导使用的预检 JSON")
    parser.add_argument("--calendar-zip", nargs=2, metavar=("ZIP", "SHA256"),
                        help="已审核的离线农历源码包与独立核对的摘要")
    parser.add_argument("--browser", action="store_true", help="浏览器、影院、原厂片库")
    parser.add_argument("--player", action="store_true", help="本地播放器，需要 --browser")
    parser.add_argument("--portal", default="", help="本人确认的 NAS 局域网 IPv4，启用相册和音乐")
    parser.add_argument("--autostart", action="store_true", help="只列入自启计划")
    parser.add_argument("--stage", action="store_true", help="临时目录演练并在主目录生成私有候选 ZIP")
    args = parser.parse_args()
    if args.lab:
        if args.rehearse or args.audit or args.report or args.stage or args.portal or args.calendar_zip:
            parser.error("--lab 不与设备选项或临时演练组合")
        if args.lab != "install" and (args.browser or args.player or args.autostart):
            parser.error("组件选项仅用于 --lab install")
        run_lab(args.lab, Options(args.browser, args.player, args.autostart))
        return
    if args.rehearse:
        if args.audit or args.report or args.stage or args.portal or args.calendar_zip:
            parser.error("--rehearse 仅可搭配 --browser、--player 和 --autostart")
        offline_rehearsal(Options(args.browser, args.player, args.autostart))
        return
    if args.audit:
        if args.browser or args.player or args.portal or args.autostart or args.stage or args.calendar_zip or args.report:
            parser.error("--audit 必须单独使用")
        audit()
        return
    if args.report and (args.stage or args.portal):
        parser.error("--report 不与设备包生成或自定义门户地址组合")
    options = Options(args.browser, args.player, args.autostart, args.portal)
    calendar = z.load_calendar(*args.calendar_zip) if args.calendar_zip else None
    dev, checks = inspect(options, bundled=calendar is not None)
    if args.report:
        # Export check labels and booleans only, never Device fields or the local ZIP path.
        print(json.dumps(dict(format="ZLiving.preflight/1", browser=options.browser,
                              player=options.player, autostart=options.autostart,
                              calendar=z.sha(calendar) if calendar else "", checks=checks),
                         ensure_ascii=False, separators=(",", ":")))
        if not dev or not checks or not all(ok for _, ok in checks):
            sys.exit(1)
        return
    for label, ok in checks:
        print("通过" if ok else "阻止", label)
    if not dev or not all(ok for _, ok in checks):
        sys.exit("环境不满足，未生成候选包。")
    plan, data = candidate(options, dev, calendar)
    for item in plan["directories"] + plan["files"]:
        print("拟新增", item["mode"], item["path"], item.get("sha256", ""))
    print("拟启动：", ", ".join(plan["activate"]))
    print("拟自启：", ", ".join(plan["enable"]) or "无")
    print("回退：仅撤销本轮新增且未改动的文件，保留用户数据和非空目录。")
    print("候选摘要：", z.sha(data))
    if args.stage:
        rehearse(plan, data)
        print("文件演练通过；私有候选包：~/" + stage(data))
    print("未安装、未启用或启动任何服务。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, SyntaxError, KeyError, zipfile.BadZipFile) as error:
        sys.exit("停止：" + str(error))
