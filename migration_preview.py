"""Read-only preview of the household upgrade. Never produce an installable archive."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import migration as m
import boot_review
import full as f
from lifecycle import digest, encode


def service_epoch():
    # NConnections alone misses a playback session that started and finished mid-review.
    result = {}
    for unit in m.b.UNITS:
        socket = unit.endswith(".socket")
        fields = ["InvocationID", "SubState"]
        if socket:
            fields.extend(["NConnections", "NAccepted"])
        props = m.unit_properties(unit, fields)
        invocation = props.get("InvocationID")
        if (not re.fullmatch("[a-f0-9]{32}", invocation or "") or invocation == "0" * 32
                or props.get("SubState") != ("listening" if socket else "running")):
            raise ValueError("无法确认原服务稳定运行：" + unit)
        if socket and (props.get("NConnections") != "0" or
                       not re.fullmatch(r"0|[1-9][0-9]*", props.get("NAccepted") or "")):
            raise ValueError("播放器仍有连接或计数未知")
        result[unit] = props
    return result


def release_evidence():
    # This identifies the OS record, not a verified appliance firmware revision.
    with Path("/etc/os-release").open("rb") as stream:
        data = stream.read(16385)
    if not data or len(data) > 16384 or b"\0" in data:
        raise ValueError("系统版本记录不完整")
    rows = data.decode("utf-8").splitlines()
    ids = [row.split("=", 1)[1] for row in rows if row.startswith("ID=")]
    if len(ids) != 1 or ids[0] not in ("zos", '"zos"', "'zos'"):
        raise ValueError("系统标识缺失或冲突")

    def hint(field, pattern):
        values = [row.partition("=")[2] for row in rows if row.startswith(field + "=")]
        if len(values) > 1:
            raise ValueError("系统版本字段重复：" + field)
        match = re.fullmatch(r"""(['"]?)(""" + pattern + r""")\1""", values[0] if values else "")
        return match[2] if match else None

    # Some devices put the literal "zos" in VERSION_ID. Keep vendor build zeros.
    return dict(record=digest(data), version=hint("VERSION_ID", r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,4}"),
                zos=hint("ZOS_VERSION", r"[Vv]?[0-9]{1,4}(?:\.[0-9]{1,10}){2,4}"))


def observe(*, retained=False):
    dirs = {}
    for path in (*f.DIRECTORIES, f.UNITS):
        with m.b.parent_fd(path) as (parent, leaf):
            info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("受管目录类型异常")
        if path == f.UNITS and (info.st_uid != 0 or info.st_mode & 0o022):
            raise ValueError("系统单元目录不可信")
        dirs[path] = [info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)]
    chrome = next((p for p in f.CHROME if Path(p).is_file() and os.access(p, os.X_OK)), "")
    sink = f.hdmi_sink(m.b.query("pactl", "-s", f.SERVER, "list", "short", "sinks") or "")
    device = f.Device(os.geteuid(), os.getegid(), os.getenv("DISPLAY", ""), chrome, sink, f.connected_drm())
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", boot):
        raise ValueError("无法核对本次开机标识")
    return device, dict(boot=boot, kernel=platform.release(), release=release_evidence(),
                        directories=dirs, services=service_epoch(), boot_layout=boot_review.observe(retained=retained))


def changes(doc, device, *, portal=""):
    old = m.validate(doc)
    payload, enabled = f.render(f.Options(True, True, True, portal=portal, isolated_profiles=True), device)
    calendar = f.TV + "/" + f.z.CALENDAR
    if set(payload) != set(old) - {calendar} or sorted(enabled) != sorted(m.b.UNITS):
        raise ValueError("候选必须原位替换，不能增删组件或变更启用清单")
    target = {calendar: old[calendar]}
    rows = []
    for path in sorted(payload):
        mode = format(f.ALLOWED[path], "04o")
        target[path] = [digest(payload[path]), mode]
        if target[path] != old[path]:
            rows.append(dict(path=path, content_changed=target[path][0] != old[path][0],
                             mode_before=old[path][1], mode_after=mode))
    return rows, target


def preview(doc, previous=None, *, portal=""):
    f.Options(browser=True, portal=portal).validate()
    if previous is not None and not re.fullmatch("[0-9a-f]{64}", previous):
        raise ValueError("上次预览摘要格式不正确")
    model = m.check_host(doc)
    start = observe()
    report = m.review(doc)
    result = dict(format="ZLiving.migration-preview/1", review=report, installation_allowed=False,
                  boot_layout=boot_review.summary(start[1]["boot_layout"]),
                  os_version_hint=start[1]["release"]["version"],
                  zos_version_hint=start[1]["release"]["zos"], firmware_verified=False)
    # One historical directory group may be described, never cleared or normalized.
    if report["differences"] or report["blockers"] not in ([], [m.PRESERVE_GROUP]):
        return result
    device, evidence = start
    rows, target = changes(doc, device, portal=portal)
    if m.review(doc) != report or observe() != start or model != report["model"]:
        raise ValueError("核对期间设备、文件或服务变化，请重新检查")
    binding = dict(format=result["format"], original=doc, target=target, model=model,
                   device=vars(device), evidence=evidence, blockers=report["blockers"])
    key = digest(encode(binding))
    if previous is not None and key != previous:
        raise ValueError("与上次预览不一致，旧预览作废")
    result.update(replacements=rows, unchanged=len(target)-len(rows), preview_digest=key,
                  compared=previous is not None, preserve_desktop_group=True,
                  isolated_profiles=True, portal_configured=bool(portal))
    return result


def unique_keys(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("清单字段重复")
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只读迁移预览", allow_abbrev=False)
    parser.add_argument("previous", nargs="?", help="上次预览摘要")
    parser.add_argument("--portal", default="", help="本人确认的 NAS 本机或局域网 IPv4，不主动连接")
    args = parser.parse_args()
    if sys.stdin.isatty():
        sys.exit("仅从标准输入接收旧版指纹，可附上一次预览摘要")
    try:
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise ValueError("清单过大")
        report = preview(json.loads(raw, object_pairs_hook=unique_keys), args.previous, portal=args.portal)
    except (ValueError, OSError, RecursionError, KeyError) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "清单或环境无法核对，停止预览")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["review"]["status"] == "review" else 1)
