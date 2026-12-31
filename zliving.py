"""Offline ZLiving desktop preview installer. No privileged or system installation."""
import argparse
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import zipfile

SOURCE = Path(__file__).resolve().parent / "hdmi-source"
FILES = ("desktop.py", "lunar.py", "monthview.py", "weather.py")
CURRENT = ".zliving-preview.zip"
FORMAT = "ZLiving.preview/1"
CALENDAR = "lunar150.zip"
CALENDAR_LIMIT = 4 * 2 ** 20
LIMIT = CALENDAR_LIMIT + 2 ** 20
LEGACY_DIRS = ("/var/lib/hdmi-tv", "/usr/local/lib/hdmi-player")
LEGACY = LEGACY_DIRS + ("/etc/systemd/system/hdmi-tv.service", "/etc/systemd/system/hdmi-player.socket",
                        "/etc/systemd/system/hdmi-player@.service")


def model_evidence():
    matched = False
    for name in ("/sys/class/dmi/id/product_name", "/proc/device-tree/model"):
        try:
            value = Path(name).read_text(errors="replace").strip("\0 \t\r\n")
        except OSError:
            continue
        if value.casefold() in ("", "default string", "to be filled by o.e.m.", "unknown"):
            continue
        if not re.fullmatch(r"(?:(?:极空间|ZSpace)\s*)?Z4\s*Pro\s*\+", value, re.I):
            return "conflict"
        matched = True
    if matched:
        return "matched"
    return "hint" if zos_hint() else "unknown"


def zos_hint():
    try:
        release = Path("/etc/os-release").read_text(errors="replace")
    except OSError:
        release = ""
    return bool(re.search(r"""^ID=(?:zos|"zos"|'zos')$""", release, re.M)
                and re.search(r"(?:^|-)z4pro\+(?:-|$)", platform.release(), re.I))


def model_result():
    status = model_evidence()
    labels = {"conflict": "机型不匹配或硬件信息冲突", "matched": "硬件字段明确匹配 Z4Pro+",
              "hint": "ZOS 内核提示 Z4Pro+，硬件型号未确认，需人工核实",
              "unknown": "硬件型号未知，需要明确匹配 Z4Pro+"}
    return labels[status], status == "matched"


def deployment():
    """Inspect fixed paths only; never open profiles, settings or media."""
    found = set()
    unsafe = False
    for name in LEGACY:
        try:
            mode = os.lstat(name).st_mode
        except FileNotFoundError:
            continue
        except OSError:
            unsafe = True
            continue
        if not (stat.S_ISDIR(mode) if name in LEGACY_DIRS else stat.S_ISREG(mode)):
            unsafe = True
        found.add(name)
    if unsafe:
        return "路径类型异常或权限不足，无法排除已有部署", False
    if not found:
        return "未发现约定路径下的旧部署", True
    if {"/var/lib/hdmi-tv", "/etc/systemd/system/hdmi-tv.service"} <= found:
        return "已有桌面，需单独迁移；保留登录资料、播放设置及本地依赖", False
    return "存在旧组件或残留文件，需核对后再处理", False


def probe(command):
    try:
        return subprocess.check_output(command, stderr=subprocess.DEVNULL,
                                       timeout=6, text=True, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None


def environment(python=sys.executable, *, bundled=False):
    linux = platform.system() == "Linux"
    yield "Linux", linux
    yield "普通账号", os.geteuid() != 0
    yield "Python >= 3.9", sys.version_info >= (3, 9)
    yield "x86_64", platform.machine() == "x86_64"
    if not linux or os.geteuid() == 0:
        return
    yield model_result()
    yield deployment()
    local = re.fullmatch(r":\d+(\.\d+)?", os.getenv("DISPLAY", ""))
    yield "本机 X11 DISPLAY", bool(local)
    if local:
        outputs = probe(["xrandr", "--current"]) or ""
        active = re.findall(r"^(\S+) connected (?:primary )?(\d+x\d+)[+-]", outputs, re.M)
        if not outputs:
            yield "无法查询 X11 输出，检查 xrandr 和当前会话权限", False
        elif not active:
            yield "未检测到活动输出，请开机并确认 HDMI 后复测", False
        else:
            yield "唯一活动输出为 HDMI 1920x1080", (
                len(active) == 1 and active[0][0].startswith("HDMI") and active[0][1] == "1920x1080")
        gtk = ("import gi; gi.require_version('Gtk','3.0'); "
               "from gi.repository import Gtk,Gdk,GdkPixbuf; "
               "d=Gdk.Display.get_default(); "
               "raise SystemExit(d is None or 'X11' not in type(d).__name__)")
        yield "GTK 3 / GdkPixbuf 可访问 X11", probe([python, "-IB", "-c", gtk]) is not None
    if bundled:
        yield "随包离线农历库（仅静态校验，功能待试开）", True
        return
    lunar = ("from lunar_python import Solar; from lunar_python.util import HolidayUtil; "
             "Solar.fromYmd(2026,1,1).getLunar().getFestivals()")
    if probe([python, "-IB", "-c", lunar]) is not None:
        yield "系统 Python 可用 lunar_python", True
    else:
        yield "系统农历库不可用，可在安装预演时指定 --calendar-zip 路径 SHA256", False


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check_calendar(data):
    """Inspect, but never import or extract, a separately trusted dependency."""
    if not data or len(data) > CALENDAR_LIMIT:
        raise ValueError("离线农历包为空或大于 4 MiB")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        names = set(archive.namelist())
        required = {"lunar_python/__init__.py", "lunar_python/util/__init__.py"}
        if (len(names) != len(members) or not required <= names or len(names) > 1024
                or sum(m.file_size for m in members) > 16 * 2 ** 20):
            raise ValueError("农历包不完整、重复或超限")
        for member in members:
            name = member.filename
            if ((name != "LICENSE" and not re.fullmatch(
                    r"lunar_python/(?:[A-Za-z0-9_]+/)*(?:[A-Za-z0-9_]+\.py)?", name))
                    or member.flag_bits & 1 or stat.S_ISLNK(member.external_attr >> 16)
                    or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise ValueError("离线包仅接受 lunar_python 源码目录与根目录 LICENSE")
            if name == "LICENSE":
                # Keep the original ZIP intact; the notice is data, never Python code.
                if (stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
                        or member.external_attr & 0x10 or member.file_size > 65536):
                    raise ValueError("LICENSE 必须是 64 KiB 以内的普通文件")
                notice = archive.read(member).decode("utf-8-sig")
                if not notice.strip() or any(not c.isprintable() and c not in "\r\n\t" for c in notice):
                    raise ValueError("LICENSE 必须是非空 UTF-8 文本")
            elif not member.is_dir():
                compile(archive.read(member), name, "exec")


def load_calendar(path, digest):
    path = Path(path)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size > CALENDAR_LIMIT
            or not re.fullmatch("[0-9a-fA-F]{64}", digest)):
        raise ValueError("需要普通 ZIP 文件及可信的完整 SHA-256")
    with path.open("rb") as source:
        data = source.read(CALENDAR_LIMIT + 1)
    if sha(data) != digest.lower():
        raise ValueError("离线农历包摘要不匹配")
    check_calendar(data)
    return data


def bundle(calendar=None):
    contents = {}
    for name in FILES:
        path = SOURCE / name
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("非普通源码文件：" + name)
        contents[name] = path.read_bytes()
    if calendar is not None:
        contents[CALENDAR] = calendar
    out = io.BytesIO()
    manifest = {"format": FORMAT, "version": "0.2.2",
                "sha256": {n: sha(data) for n, data in contents.items()}}
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in contents.items():
            archive.writestr(zipfile.ZipInfo(name), data)
        archive.writestr(zipfile.ZipInfo("manifest.json"), json.dumps(manifest, sort_keys=True))
    return out.getvalue()


def verify(data):
    if len(data) > LIMIT:
        raise ValueError("文件过大")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = (*FILES, CALENDAR) if CALENDAR in archive.namelist() else FILES
        if sorted(archive.namelist()) != sorted((*members, "manifest.json")) or any(
                i.compress_type != zipfile.ZIP_STORED or i.file_size > LIMIT for i in archive.infolist()):
            raise ValueError("不是受管预览包")
        files = {n: archive.read(n) for n in members}
        manifest = json.loads(archive.read("manifest.json"))
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT or (
            manifest.get("sha256") != {n: sha(b) for n, b in files.items()}):
        raise ValueError("清单或文件摘要不匹配")
    if CALENDAR in files:
        check_calendar(files[CALENDAR])
    for name in FILES:
        compile(files[name], name, "exec")
    return files


def read_managed(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or
            info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > LIMIT):
        raise ValueError("非受管文件或权限异常：" + path.name)
    data = path.read_bytes()
    verify(data)
    return data


def backup_path(home, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("恢复需要完整的 64 位备份摘要")
    return home / (".zliving-backup-" + digest + ".zip")


def write_atomic(path, data, *, replace=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".zliving-", delete=False) as tmp:
        stage = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            if read_managed(stage) != data:
                raise ValueError("写入后校验失败")
            if replace:
                os.replace(stage, path)
            else:
                os.link(stage, path)
        finally:
            stage.unlink(missing_ok=True)


def preview(files):
    with tempfile.TemporaryDirectory(prefix="zliving-") as folder:
        for name, data in files.items():
            (Path(folder) / name).write_bytes(data)
        launch = "import os,runpy,sys; sys.path.insert(0,os.getcwd()); runpy.run_path('desktop.py')"
        subprocess.run([sys.executable, "-IB", "-c", launch], cwd=folder,
                       env=dict(os.environ, HDMI_PREVIEW="1", GDK_BACKEND="x11"), check=True)


def preflight(bundled):
    checks = list(environment(bundled=bundled))
    for label, ok in checks:
        print("通过" if ok else "阻止", label)
    print("不检查或更改音频、网络、自启及原厂服务。")
    return all(ok for _, ok in checks)


def transaction(home, action, apply=False, digest="", calendar=None):
    target = home / CURRENT
    old = read_managed(target)
    print("当前：" + (sha(old) if old else "未安装"))
    if action == "status":
        for path in sorted(home.glob(".zliving-backup-*.zip")):
            key = path.name[len(".zliving-backup-"):-4]
            if path != backup_path(home, key) or sha(read_managed(path) or b"") != key:
                raise ValueError("备份损坏：" + path.name)
            print("可恢复：" + key)
        return
    if action == "preview":
        if old is None:
            raise ValueError("请先安装桌面预览版")
        files = verify(old)
        if not preflight(CALENDAR in files):
            raise ValueError("未通过环境预检")
        preview(files)
        return
    if action == "install":
        if calendar is None and old is not None:
            calendar = verify(old).get(CALENDAR)
        new = bundle(calendar)
    elif action == "restore":
        new = read_managed(backup_path(home, digest))
        if new is None or sha(new) != digest:
            raise ValueError("找不到匹配的备份")
    elif action == "uninstall":
        new = None
    else:
        raise ValueError("未知操作")
    files = verify(new) if new is not None else {}
    ready = action == "uninstall" or preflight(CALENDAR in files)
    for name, code in files.items():
        print(name, sha(code))
    print("目标：~/" + CURRENT, "拟移除" if new is None else sha(new))
    backup = None
    if old != new and old is not None:
        backup = backup_path(home, sha(old))
        saved = read_managed(backup)
        if saved is not None and saved != old:
            raise ValueError("已有备份与原件不符")
        print("复用备份" if saved else "拟备份", "~/" + backup.name)
        if saved is not None:
            backup = None
    if not ready:
        raise ValueError("未通过环境预检")
    if old == new:
        print("无需变更")
        return
    if not apply:
        print("仅预演，未写入。核对后加 --apply 才会执行。")
        return
    if backup is not None:
        write_atomic(backup, old)
        if read_managed(backup) != old:
            raise ValueError("备份复核失败")
    if read_managed(target) != old:
        raise ValueError("目标已变化，请重新预演")
    if new is None:
        target.unlink()
    else:
        write_atomic(target, new, replace=old is not None)
    print("已完成：" + action)


def main():
    parser = argparse.ArgumentParser(description="ZLiving 0.2.2 非特权桌面预览版")
    sub = parser.add_subparsers(dest="action")
    check = sub.add_parser("check-calendar", help="仅检查离线农历源码包，不执行或安装")
    check.add_argument("archive", metavar="ZIP")
    check.add_argument("digest", metavar="SHA256")
    for action in ("install", "uninstall", "restore"):
        command = sub.add_parser(action)
        if action == "install":
            command.add_argument("--calendar-zip", nargs=2, metavar=("ZIP", "SHA256"))
        if action == "restore":
            command.add_argument("digest")
        command.add_argument("--apply", action="store_true", help="确认写入；默认仅预演")
    sub.add_parser("status")
    sub.add_parser("preview")
    args = parser.parse_args()
    if args.action == "check-calendar":
        data = load_calendar(args.archive, args.digest)
        print("农历包摘要、结构和语法检查通过；未导入或安装。", sha(data))
        return
    home = Path.home()
    info = home.lstat()
    if (not home.is_absolute() or not stat.S_ISDIR(info.st_mode) or
            info.st_uid != os.geteuid() or info.st_mode & 0o022 or os.geteuid() == 0):
        raise ValueError("需要本人拥有、其他账号不可写的普通用户主目录，禁止 sudo")
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        dependency = getattr(args, "calendar_zip", None)
        transaction(home, args.action or "install", getattr(args, "apply", False),
                    getattr(args, "digest", ""), load_calendar(*dependency) if dependency else None)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("目录忙，请等当前预览或安装结束")
    except (OSError, ValueError, SyntaxError, RuntimeError, zipfile.BadZipFile,
            subprocess.SubprocessError) as error:
        sys.exit("停止：" + str(error))
