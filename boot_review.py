"""Read-only boot constraints for a household migration. No unit installation."""
from graphlib import CycleError, TopologicalSorter
import os
from pathlib import Path
import stat

import migration as m
from lifecycle import digest, encode


TV, SOCKET = m.b.UNITS
LOCAL, INIT, SOCKETS, BASIC, MULTI = (
    "local-fs.target", "sysinit.target", "sockets.target", "basic.target", "multi-user.target")
RECOVERY = "zliving-recover.service"
CHAIN = (LOCAL, INIT, SOCKET, SOCKETS, BASIC, TV, MULTI)
LINKS = {TV: MULTI, SOCKET: SOCKETS}
ROOTS = ("/var/lib", "/usr/local/lib", m.f.UNITS)
PARENTS = sorted({str(parent) for path in ROOTS for parent in (Path(path), *Path(path).parents)}
                 | {m.f.UNITS + "/" + target + ".wants" for target in LINKS.values()})


def ordering(properties):
    # Restrict this model to the observed boot chain. It is not systemd verification.
    graph = {}
    for name in CHAIN:
        props = properties.get(name, {})
        if props.get("LoadState") != "loaded" or any(
                not isinstance(props.get(k), str) for k in ("After", "Before", "WantedBy")):
            raise ValueError("启动关系缺失：" + name)
        graph[name] = set(props["After"].split()).intersection(CHAIN)
    for name in CHAIN:
        props = properties[name]
        for other in CHAIN:
            if (name in properties[other]["Before"].split()) != (other in graph[name]):
                raise ValueError("启动顺序在读取时不一致")
        if name in LINKS and LINKS[name] not in props["WantedBy"].split():
            raise ValueError("未确认原自启目标：" + name)
    if any(a not in graph[b] for a, b in zip(CHAIN, CHAIN[1:])):
        raise ValueError("启动依赖不符合已核验的宿主布局")

    def acyclic(predecessor):
        candidate = {key: set(values) for key, values in graph.items()}
        candidate[RECOVERY] = {predecessor}
        candidate[SOCKET].add(RECOVERY)
        candidate[TV].update((RECOVERY, SOCKET))
        try:
            tuple(TopologicalSorter(candidate).static_order())
        except CycleError:
            return False
        return True

    if not acyclic(INIT):
        raise ValueError("早期恢复候选存在启动循环")
    return dict(after_basic_cycle=not acyclic(BASIC), after_sysinit_cycle=False)


def storage(raw):
    mounts = []
    for line in raw.splitlines():
        left, sep, right = line.partition(" - ")
        fields, spec = left.split(), right.split()
        if not sep or len(fields) < 6 or len(spec) != 3:
            raise ValueError("挂载记录不完整")
        mounts.append((fields[4], spec[0], fields[5].split(","), spec[2].split(","), fields[:4], spec[1]))

    def writable(row):
        return all("rw" in opts and "ro" not in opts for opts in row[2:4])

    roots = [entry for entry in mounts if entry[0] == "/"]
    if len(roots) != 1 or not writable(roots[0]):
        raise ValueError("无法确认根挂载可写")
    paths = (*PARENTS, *m.f.DIRECTORIES, *m.f.ALLOWED, "/usr/local/lib/zliving", "/var/lib/zliving")
    if any(point != "/" and any(p == point or p.startswith(point + "/") for p in paths)
           for point, *_ in mounts):
        raise ValueError("恢复路径存在独立挂载，须重新评审启动时序")
    root = roots[0]
    upper = None
    if root[1] == "overlay":
        dirs = [x[9:] for x in root[3] if x.startswith("upperdir=")]
        if len(dirs) != 1 or not dirs[0].startswith("/") or "\\" in dirs[0]:
            raise ValueError("无法确认 Overlay 写入层")
        # Do not open the upperdir. Match mount boundaries inside the same namespace.
        candidates = [row for row in mounts if row[0] != "/" and
                      (row[0] == dirs[0] or dirs[0].startswith(row[0] + "/"))]
        if not candidates:
            raise ValueError("找不到 Overlay 写入层的挂载点")
        upper = max(candidates, key=lambda row: len(row[0]))
        if sum(x[0] == upper[0] for x in candidates) != 1 or not writable(upper):
            raise ValueError("Overlay 写入层挂载异常")
    fs = (upper or root)[1]
    if fs not in {"ext4", "xfs", "btrfs"}:
        raise ValueError("写入层类型未经评审")
    return dict(overlay=upper is not None, backing=fs, persistence_verified=False,
                binding=digest(encode([root, upper])))


def identities():
    result = {}
    for path in PARENTS:
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("恢复上级目录不可信：" + path)
        result[path] = [info.st_dev, info.st_ino, info.st_gid, stat.S_IMODE(info.st_mode)]
    for name, target in LINKS.items():
        path = m.f.UNITS + "/" + target + ".wants/" + name
        with m.b.parent_fd(path) as (fd, leaf):
            info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
            if (not stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or os.readlink(leaf, dir_fd=fd) not in (m.f.UNITS + "/" + name, "../" + name)):
                raise ValueError("自启链接异常：" + name)
            result[path] = [info.st_dev, info.st_ino, info.st_ctime_ns]
    return digest(encode(result))


def observe(*, retained=False):
    if not m.f.unit_clear(RECOVERY):
        raise ValueError("恢复服务名已占用或无法核对")
    if retained:
        base = Path("/usr/local/lib/zliving")
        for directory, mode in ((base, 0o755), (base / ".state", 0o700)):
            meta = directory.lstat()
            if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or stat.S_IMODE(meta.st_mode) != mode:
                raise ValueError("保留版本库身份异常")
        if m.b.metadata(str(base / "active"))["kind"] != "missing":
            raise ValueError("版本库尚未撤销")
    for path in ("/var/lib/zliving", *(() if retained else ("/usr/local/lib/zliving",)),
                 *(m.f.UNITS + "/" + unit + ".d" for unit in LINKS)):
        if m.b.metadata(path)["kind"] != "missing":
            raise ValueError("恢复候选路径非空或无法核对：" + path)
    props = {n: m.unit_properties(n, ["LoadState", "After", "Before", "WantedBy"]) for n in CHAIN}
    order = ordering(props)
    disk = storage(Path("/proc/self/mountinfo").read_text())
    # Do not emit unit lists, actual mount paths or filesystem identities in reports.
    stamp = digest(encode({n: {k: sorted(v.split()) for k, v in p.items()} for n, p in props.items()}))
    return dict(order=order, storage=disk, paths=identities(), units=stamp)


def summary(evidence):
    disk = evidence["storage"]
    return dict(**evidence["order"], overlay=disk["overlay"], backing=disk["backing"],
                persistence_verified=False, installation_allowed=False)
