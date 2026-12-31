"""Read-only V1.1 migration review. No stage, install, stop or enable operations."""
import base64
import json
import os
from pathlib import Path
import platform
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import baseline as b
import full as f
import zliving as z
from lifecycle import private_directory_id

FORMAT = "ZLiving.legacy-files/1"
SOCKET = "/run/hdmi-player.sock"
TEMPLATE = "hdmi-player@.service"
LEGACY_CHROME = f.TV + "/stable/opt/google/chrome/chrome"
PRESERVE_GROUP = f.TV + " 旧版 root 属组，须原位保留并复核"


def manifest(image):
    """Convert a separately verified private snapshot to fingerprints only."""
    return {"format": FORMAT, "files": {
        path: [z.sha(base64.b64decode(data, validate=True)),
               "0700" if path in image["legacy_exec"] else format(f.ALLOWED[path], "04o")]
        for path, data in image["files"].items()}}


def validate(doc):
    if (type(doc) is not dict or set(doc) != {"format", "files"} or doc["format"] != FORMAT
            or type(doc["files"]) is not dict or doc["files"].keys() != f.ALLOWED.keys()):
        raise ValueError("仅接受完整的旧版受管清单")
    for path, mode in f.ALLOWED.items():
        item = doc["files"][path]
        modes = {format(mode, "04o")}
        if mode == 0o600 and path.endswith((".py", ".sh", ".js")):
            modes.add("0700")
        if (type(item) is not list or len(item) != 2 or not all(type(v) is str for v in item)
                or not re.fullmatch("[a-f0-9]{64}", item[0]) or item[1] not in modes):
            raise ValueError("旧版摘要或权限格式异常")
    return doc["files"]


def fingerprint(path, uid, gid):
    with b.parent_fd(path) as (parent, leaf):
        info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > z.LIMIT
                or (info.st_uid, info.st_gid) != (uid, gid)):
            raise ValueError("文件类型、大小或归属异常")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(leaf, flags, dir_fd=parent), "rb") as stream:
            def unchanged(now):
                return (os.path.samestat(info, now) and info.st_ctime_ns == now.st_ctime_ns
                        and info.st_size == now.st_size and now.st_nlink == 1)

            if not unchanged(os.fstat(stream.fileno())):
                raise ValueError("文件在打开前发生变化")
            data = stream.read(z.LIMIT + 1)
            if (len(data) != info.st_size or not unchanged(os.fstat(stream.fileno()))
                    or not unchanged(os.stat(leaf, dir_fd=parent, follow_symlinks=False))):
                raise ValueError("文件在核对中发生变化")
    return [z.sha(data), format(stat.S_IMODE(info.st_mode), "04o")]


def compare(doc):
    expected = validate(doc)
    differences = {}
    for path in sorted(f.ALLOWED):
        owner = (os.geteuid(), os.getegid()) if path.startswith(f.TV + "/") else (0, 0)
        try:
            actual = fingerprint(path, *owner)
        except (OSError, ValueError):
            differences[path] = "缺失、不可读、归属异常或读取不稳定"
            continue
        changed = [label for i, label in enumerate(("内容", "权限")) if actual[i] != expected[path][i]]
        if changed:
            differences[path] = "、".join(changed)
    return differences


def unit_properties(unit, fields):
    # --all distinguishes an empty DropInPaths from an unavailable property.
    raw = b.query("systemctl", "--system", "--no-pager", "show", "--all", "--property=" + ",".join(fields),
                  unit.replace("@.", "@zliving-check."))
    values = {}
    for row in (raw or "").splitlines():
        key, sep, value = row.partition("=")
        if sep and key in fields:
            values[key] = value if key not in values else None
    return values


def unit_checks(unit):
    expected = dict(LoadState="loaded", FragmentPath=f.UNITS + "/" + unit,
                    DropInPaths="", NeedDaemonReload="no")
    if unit != TEMPLATE:
        expected.update(ActiveState="active", UnitFileState="enabled")
    fields = list(expected)
    if unit.endswith(".socket"):
        fields.append("NConnections")
    values = unit_properties(unit, fields)
    yield unit, all(values.get(k) == v for k, v in expected.items())
    if "NConnections" in fields:
        count = values.get("NConnections")
        if count == "0":
            yield "播放器套接字空闲", True
        elif re.fullmatch(r"[1-9][0-9]*", count or ""):
            yield "播放器仍有活动连接，需退出播放后复核", False
        else:
            yield "播放器连接数未知，无法确认空闲", False


def host_checks():
    yield "非特权主组", os.getegid() > 0
    for path, mode in f.DIRECTORIES.items():
        owner = (os.geteuid(), os.getegid()) if path == f.TV else (0, 0)
        try:
            with b.parent_fd(path) as (parent, leaf):
                info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        except OSError:
            yield path + " 缺失或无法读取", False
            continue
        if not stat.S_ISDIR(info.st_mode):
            yield path + " 不是普通目录", False
            continue
        yield path + " 权限位不符", stat.S_IMODE(info.st_mode) == mode
        yield path + " 属主不符", info.st_uid == owner[0]
        if path == f.TV and info.st_gid == 0:
            try:
                private_directory_id(info, *owner)
            except ValueError:
                yield path + " 属组不符", False
            else:
                yield PRESERVE_GROUP, False
        else:
            yield path + " 属组不符", info.st_gid == owner[1]

    for name in ("profile", "web-profile", "video-profile", "series-skip.sqlite", "vendor"):
        item = b.metadata(f.TV + "/" + name)
        kind = "file" if name.endswith(".sqlite") else "directory"
        yield "原位保留 " + name, (item["kind"] == "missing" or
                                    (item["kind"] == kind and item.get("owner") == "self"))
    for name in ("zliving-profile", "zliving-web-profile", "zliving-video-profile"):
        yield "新版资料位置已占用或不可核对 " + name, b.metadata(f.TV + "/" + name)["kind"] == "missing"
    chrome = b.metadata(LEGACY_CHROME)
    yield "旧版 Chrome 主程序保留（仅元数据）", chrome.get("mode") == "0755" and chrome["kind"] == "file"
    yield "新版所需系统 Chrome", any(Path(n).is_file() and os.access(n, os.X_OK) for n in f.CHROME)
    yield "旧版播放器套接字", b.metadata(SOCKET) == dict(kind="socket", owner="self", mode="0600")
    for unit in (*b.UNITS, TEMPLATE):
        yield from unit_checks(unit)
    outputs = b.display() or []
    yield "单路 HDMI 1080p 60 Hz", (len(outputs) == 1 and outputs[0]["hdmi"]
          and outputs[0]["size"] == "1920x1080" and 59.9 <= (outputs[0]["hz"] or 0) <= 60.1)
    raw = b.query("pactl", "-s", f.SERVER, "list", "short", "sinks")
    yield "单路 HDMI 音频", bool(f.hdmi_sink(raw or ""))


def check_host(doc):
    if platform.system() != "Linux" or os.geteuid() == 0:
        raise ValueError("仅供已授权的极空间宿主机普通账号使用")
    validate(doc)
    model = z.model_evidence()
    if model not in ("matched", "hint") or platform.machine() != "x86_64" or not z.zos_hint():
        raise ValueError("机型未知、冲突或系统不匹配，未读取旧版文件")
    return model


def review(doc):
    model = check_host(doc)
    checks = list(host_checks())
    differences = compare(doc)
    blocked = [name for name, ok in checks if not ok]
    status = "blocked" if blocked or differences else ("confirm-model" if model == "hint" else "review")
    notes = ["旧版私有 Chrome 与新版系统 Chrome 需另核对版本和资料兼容性",
             "保留旧版网络配置不代表新版自动沿用；相册和音乐入口需另确认"]
    notes.append("迁移演练将网页、极影视和门户分别隔离，需重新登录；不复制旧登录资料")
    return dict(format="ZLiving.migration-review/1", status=status, model=model,
                matched_files=len(f.ALLOWED) - len(differences), differences=differences,
                blockers=blocked, manual_review=notes, installation_allowed=False)


if __name__ == "__main__":
    if len(sys.argv) != 1 or sys.stdin.isatty():
        sys.exit("仅从标准输入接受旧版指纹清单，不支持安装参数")
    try:
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            sys.exit("清单过大")
        report = review(json.loads(raw))
    except (ValueError, OSError, RecursionError) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "清单或宿主环境检查失败")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["status"] == "review" else 1)
