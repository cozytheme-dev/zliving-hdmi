"""Read-only proposal for adding a parallel service pair. Never install a unit."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys

if __name__ == "__main__":
    if os.geteuid() == 0 or not sys.flags.isolated:
        sys.exit("仅限普通账号使用 python3 -IB service_plan.py")
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import boot_review as boot
import handoff
from lifecycle import digest, encode
import migration as m
import migration_preview as previous
import slots

SYSTEM = m.f.UNITS
TV, SOCKET, WORKER = "zliving-tv.service", "zliving-player.socket", "zliving-player@.service"
PAIRS = {boot.TV: TV, boot.SOCKET: SOCKET, m.TEMPLATE: WORKER}
RESERVED = (slots.GATE, "zliving-verify.service", "zliving-stop.service")
DROPS = {unit: f"{SYSTEM}/{unit}.d/50-zliving.conf" for unit in boot.LINKS}
LINKS = {f"{SYSTEM}/{target}.wants/{PAIRS[unit]}": "../" + PAIRS[unit]
         for unit, target in boot.LINKS.items()}
ORDER = (*(SYSTEM + "/" + name for name in (WORKER, SOCKET, TV)), *DROPS.values(), *LINKS)
FORMAT = "ZLiving.service-preview/1"


def render(device, portal=""):
    program, entry = slots.build(device, portal)
    if set(entry["units"]) != PAIRS.keys() or sorted(entry["enabled"]) != sorted(boot.LINKS):
        raise ValueError("服务模板清单不符")
    original, candidate, desktop = handoff.routing(Path(slots.BASE), slots.GATE, SOCKET)
    files = {path: original.encode() for path in DROPS.values()}
    for old, new in PAIRS.items():
        text = entry["units"][old].decode()
        # Replace only the dependencies inserted by slots.build, never application paths.
        needs = slots.GATE + (" " + boot.SOCKET if old == boot.TV else "")
        prefix = f"[Unit]\nRequires={needs}\nAfter={needs}\n"
        if not text.startswith(prefix):
            raise ValueError("启动条件已变化")
        text = "[Unit]\n" + (desktop if old == boot.TV else candidate) + text[len(prefix):]
        if boot.SOCKET in text or text.count("ConditionPathExists=") != 1:
            raise ValueError("新旧服务未隔离")
        files[SYSTEM + "/" + new] = text.encode()
    sock = files[SYSTEM + "/" + SOCKET].decode().splitlines()
    if ([line for line in sock if line.startswith("Listen")] != ["ListenSequentialPacket=" + m.SOCKET]
            or not {"Accept=yes", "MaxConnections=1", "SocketMode=0600",
                    f"SocketUser={device.uid}", "RemoveOnStop=yes"} <= set(sock)):
        raise ValueError("候选监听参数不符")
    files.update({path: target.encode() for path, target in LINKS.items()})
    return {path: files[path] for path in ORDER}, dict(
        program=slots.key_for(program), launcher=digest(entry["launcher"]),
        services={name: digest(files[name]) for name in ORDER})


def service_evidence():
    # boot_review.observe already checks the recovery service, original links and parents.
    for name in (*PAIRS.values(), *RESERVED[1:]):
        if not m.f.unit_clear(name):
            raise ValueError("服务名或自启链接冲突：" + name)
    if m.b.metadata("/run/zliving-tv")["kind"] != "missing":
        raise ValueError("桌面运行目录已存在或无法核对")
    for name in (*DROPS.values(), *LINKS):
        if m.b.metadata(name)["kind"] != "missing":
            raise ValueError("接管目标已占用或无法核对：" + name)
    props = m.unit_properties(boot.SOCKET, ["Accept", "Listen", "NConnections"])
    if (props.get("Accept") != "yes" or props.get("NConnections") != "0"
            or props.get("Listen") != m.SOCKET + " (SequentialPacket)"):
        raise ValueError("实际监听与预期不符、仍有连接或信息不完整")
    entries = {}
    for path in (m.SOCKET, *(SYSTEM + "/" + name for name in PAIRS)):
        with m.b.parent_fd(path) as (fd, leaf):
            info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        if path == m.SOCKET:
            ok = stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600
        else:
            ok = (stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                  and stat.S_IMODE(info.st_mode) == m.f.ALLOWED[path])
        if not ok or info.st_nlink != 1:
            raise ValueError("原服务文件或监听身份异常：" + path)
        entries[path] = [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_gid]
    return digest(encode([entries, props]))


def preview(doc, prior=None, *, portal="", retained=False):
    if prior is not None and not re.fullmatch("[a-f0-9]{64}", prior):
        raise ValueError("上次接管摘要格式错误")
    m.f.Options(browser=True, portal=portal).validate()
    model = m.check_host(doc)
    device, evidence = previous.observe(retained=retained)
    report = m.review(doc)
    result = dict(format=FORMAT, review=report, installation_allowed=False,
                  firmware_verified=False, persistence_verified=False, compared=False,
                  bootstrap_ready=False, reserved_services=RESERVED)
    if report["differences"] or report["blockers"] not in ([], [m.PRESERVE_GROUP]):
        if prior:
            raise ValueError("发现新阻断，旧预览作废")
        return result
    stamp = service_evidence()
    files, hashes = render(device, portal)
    if (service_evidence() != stamp or m.review(doc) != report
            or previous.observe(retained=retained) != (device, evidence) or model != report["model"]):
        raise ValueError("核对期间设备、服务或文件发生变化")
    key = digest(encode(dict(format=FORMAT, manifest=doc, review=report, evidence=evidence,
                             device=vars(device), stamp=stamp, target=hashes, reserved=RESERVED,
                             order=ORDER, retained=retained)))
    if prior and prior != key:
        raise ValueError("接管清单变化，旧预览作废")
    result.update(service_digest=key, compared=prior is not None, preserve_original=True,
                  original_units=list(PAIRS),
                  original_links=[f"{SYSTEM}/{t}.wants/{n}" for n, t in boot.LINKS.items()],
                  socket=m.SOCKET, portal_configured=bool(portal), calendar_bundled=False,
                  added_directories=[str(Path(p).parent) for p in DROPS.values()],
                  additions=[dict(path=p, link=LINKS[p]) if p in LINKS else dict(path=p, mode="0644")
                             for p in files])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只读服务接管预览，不能安装", allow_abbrev=False)
    parser.add_argument("prior", nargs="?")
    parser.add_argument("--portal", default="")
    parser.add_argument("--retained", action="store_true", help="仅检查已撤销并保留的版本库")
    args = parser.parse_args()
    if sys.stdin.isatty():
        sys.exit("仅从标准输入读取旧版指纹")
    try:
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise ValueError("清单过大")
        doc = json.loads(raw, object_pairs_hook=previous.unique_keys)
        plan = preview(doc, args.prior, portal=args.portal, retained=args.retained)
    except (ValueError, OSError, RecursionError, KeyError) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "无法核对接管清单")
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    sys.exit(0 if plan["review"]["status"] == "review" else 1)
