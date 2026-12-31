"""Offline, single-writer lifecycle rehearsal. Never accept a system root."""
import base64
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_data(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError("日志或快照类型、属主或权限异常")
    return path.read_bytes()


def atomic_write(path, data, mode=0o600, *, owner=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            if owner is not None:
                os.fchown(out.fileno(), *owner)
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            os.replace(temp, path)
            sync_directory(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def snapshot(files, active=(), enabled=()):
    return {"files": {name: base64.b64encode(data).decode("ascii") for name, data in files.items()},
            "active": list(active), "enabled": list(enabled)}


def private_directory_id(info, uid, gid):
    """Identify an existing 0700 desktop. A legacy root group grants no access."""
    if (min(uid, gid) <= 0 or not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != uid
            or info.st_gid not in (0, gid)):
        raise ValueError("旧版目录类型、权限或归属不符")
    return info.st_dev, info.st_ino, info.st_uid, info.st_gid


class InterruptedTrial(BaseException):
    """Deliberately bypass ordinary exception cleanup to exercise restart recovery."""


class Transaction:
    """All paths belong to a synthetic root. Service state is metadata only."""

    legacy_exec = frozenset()
    migration_anchor = None

    def __init__(self, allowed, directories):
        self.allowed = allowed
        self.directories = directories
        self.preserved = {}

    def _open(self, create):
        self.root = self.work / "rootfs"
        self.journal = self.work / "journal.json"
        if create:
            self.root.mkdir(mode=0o700)
        info = self.root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("模拟根目录异常")
        for name in self.allowed:
            path = self.path(name)
            parent = path.parent.parent if str(Path(name).parent) in self.directories else path.parent
            if create:
                parent.mkdir(parents=True, exist_ok=True)
            if not parent.is_dir():
                raise ValueError("缺少模拟系统目录")
        if create:
            initial = self._save(snapshot({}))
            self._commit({"current": initial, "previous": None, "created": []})
        self.check()
        return self

    def path(self, name):
        if name not in self.allowed and name not in self.directories:
            raise ValueError("未登记路径：" + name)
        relative = Path(name).relative_to("/")
        if ".." in relative.parts or str(Path(name)) != name or name.startswith("//"):
            raise ValueError("目录越界")
        path = self.root / relative
        for parent in path.parents:
            if parent == self.work:
                break
            if parent.is_symlink():
                raise ValueError("拒绝跟随目录链接")
        return path

    def _owner(self, name):
        # Normal Mac trials are single-user. Only the isolated Linux fixture overrides this.
        return None

    def _actual(self, name):
        path = self.path(name)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        mode = stat.S_IMODE(info.st_mode)
        owner = self._owner(name)
        owner_ok = (info.st_uid == os.geteuid() if owner is None
                    else (info.st_uid, info.st_gid) == owner)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not owner_ok
                or (mode != self.allowed[name] and not (mode == 0o700 and name in self.legacy_exec))):
            raise ValueError("文件类型、属主或权限异常：" + name)
        return mode, path.read_bytes()

    def _read(self, name):
        entry = self._actual(name)
        return None if entry is None else entry[1]

    def _save(self, image):
        data = encode(image)
        key = digest(data)
        path = self.work / (key + ".json")
        if not os.path.lexists(path):
            atomic_write(path, data)
        if self._load(key) != image:
            raise ValueError("备份不一致")
        return key

    def _load(self, key):
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("快照编号错误")
        path = self.work / (key + ".json")
        data = private_data(path)
        if digest(data) != key:
            raise ValueError("备份损坏，停止变更")
        image = json.loads(data)
        if (not isinstance(image, dict) or set(image) - {"legacy_exec"} != {"files", "active", "enabled"}
                or not isinstance(image["files"], dict)
                or not image["files"].keys() <= self.allowed.keys()
                or not all(isinstance(v, str) for v in image["files"].values())):
            raise ValueError("清单含非受管文件")
        if "legacy_exec" in image:
            names = image["legacy_exec"]
            if (not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names)
                    or names != sorted(set(names)) or not set(names) <= self.legacy_exec
                    or not set(names) <= image["files"].keys()):
                raise ValueError("旧版权限不在演练白名单")
        for name in image["files"]:
            self._bytes(image, name)
        return image

    def _commit(self, state):
        record = {"format": "ZLiving.lab/1", "state": state, "sha256": digest(encode(state))}
        atomic_write(self.journal, encode(record))

    def state(self):
        record = json.loads(private_data(self.journal))
        if (not isinstance(record, dict) or record.get("format") != "ZLiving.lab/1"
                or not isinstance(record.get("state"), dict)
                or digest(encode(record["state"])) != record.get("sha256")):
            raise ValueError("演练日志损坏或格式不兼容")
        state = record["state"]
        if (set(state) - {"pending"} != {"current", "previous", "created"}
                or not isinstance(state["created"], list)
                or any(n not in self.directories or n in self.preserved for n in state["created"])):
            raise ValueError("演练日志字段错误")
        return state

    def check(self):
        state = self.state()
        self._check_dirs()
        if state["previous"] is not None:
            self._load(state["previous"])
        if "pending" in state:
            self._recovery_plan(state)
        else:
            self._verify(self._load(state["current"]), self.allowed)
        return state

    def current(self):
        return self._load(self.state()["current"])

    @staticmethod
    def _bytes(image, name):
        data = image["files"].get(name)
        return None if data is None else base64.b64decode(data, validate=True)

    def _expected(self, image, name):
        data = self._bytes(image, name)
        if data is None:
            return None
        mode = 0o700 if name in image.get("legacy_exec", ()) else self.allowed[name]
        return mode, data

    def differences(self, old, new):
        names = sorted(old["files"].keys() | new["files"].keys())
        return [n for n in names if self._expected(old, n) != self._expected(new, n)]

    def _verify(self, image, names):
        for name in names:
            if self._actual(name) != self._expected(image, name):
                raise ValueError("发现外部修改或文件冲突：" + name)

    def _check_dirs(self):
        for name, mode in self.directories.items():
            path = self.path(name)
            if name in self.preserved:
                uid, gid, original = self.preserved[name]
                if private_directory_id(path.lstat(), uid, gid) != original:
                    raise ValueError("保留目录发生变化：" + name)
                continue
            if os.path.lexists(path):
                info = path.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != mode):
                    raise ValueError("目录发生变化：" + name)

    def bind_private_dir(self, name, uid, gid, identity):
        """Pin the saved identity before opening a store; never re-learn it during recovery."""
        if (self.directories.get(name) != 0o700 or name in self.preserved
                or not isinstance(identity, (tuple, list)) or len(identity) != 4
                or any(type(n) is not int or n < 0 for n in (*identity, uid, gid))
                or min(uid, gid, identity[1]) == 0 or identity[2] != uid or identity[3] not in (0, gid)):
            raise ValueError("原有目录绑定无效")
        self.preserved[name] = uid, gid, tuple(identity)

    def _prune(self, image, created):
        for name in created:
            if name not in self.directories or name in self.preserved:
                raise ValueError("未登记目录")
            if any(p.startswith(name + "/") for p in image["files"]):
                continue
            try:
                path = self.path(name)
                path.rmdir()
                sync_directory(path.parent)
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY):
                    raise

    def _change(self, name, before, after):
        if self.preserved:
            self._check_dirs()
        actual = self._actual(name)
        if actual != before:
            raise ValueError("操作期间目标变化：" + name)
        path = self.path(name)
        if after is None:
            path.unlink()
            sync_directory(path.parent)
        else:
            if not path.parent.exists():
                if str(Path(name).parent) in self.preserved:
                    raise ValueError("原目录缺失，不能重建")
                mode = self.directories[str(Path(name).parent)]
                path.parent.mkdir(mode=mode)
                path.parent.chmod(mode)
                sync_directory(path.parent.parent)
            mode, data = after
            atomic_write(path, data, mode, owner=self._owner(name))
        if self._actual(name) != after:
            raise ValueError("写入校验失败：" + name)

    def _before_changes(self, old, new, *, reverting, attempted):
        """Optional quiesce point under the store lock, after durable intent."""

    def apply(self, image, *, interrupt_after=None, before_commit=None):
        self.recover()
        state = self.state()
        old = self._load(state["current"])
        names = sorted(old["files"].keys() | image["files"].keys())
        self._check_dirs()
        self._verify(old, names)
        if old == image:
            return False

        # A verified content-addressed copy is retained even after uninstall.
        original = snapshot({n: self._read(n) for n in old["files"]}, old["active"], old["enabled"])
        if "legacy_exec" in old:
            original["legacy_exec"] = old["legacy_exec"]
        if self._save(original) != state["current"]:
            raise ValueError("备份与已安装版本不符")
        added = [name for name in self.directories if not self.path(name).exists()
                 and any(p.startswith(name + "/") for p in image["files"])]
        pending = {"target": self._save(image), "attempted": [], "added": added}
        state["pending"] = pending
        self._commit(state)
        try:
            self._before_changes(old, image, reverting=False, attempted=False)
            for name in self.differences(old, image):
                before, after = self._expected(old, name), self._expected(image, name)
                # Record intent first: interruption can occur on either side of the rename.
                pending["attempted"].append(name)
                self._commit(state)
                self._change(name, before, after)
                if len(pending["attempted"]) == interrupt_after:
                    raise InterruptedTrial()
            self._verify(image, names)
            if before_commit is not None:
                # Keep the old snapshot and journal live until acceptance succeeds.
                before_commit()
                self._check_dirs()
                self._verify(image, self.allowed)
            created = sorted(set(state["created"] + added))
            self._prune(image, created)
            self._commit({"current": pending["target"], "previous": state["current"],
                          "created": [n for n in created if self.path(n).exists()]})
        except Exception:
            self.recover()
            raise
        return True

    def _recovery_plan(self, state):
        pending = state["pending"]
        if (not isinstance(pending, dict) or set(pending) != {"attempted", "added", "target"}
                or not isinstance(pending["attempted"], list)
                or not isinstance(pending["added"], list)
                or any(n not in self.directories or n in state["created"] or n in self.preserved
                       for n in pending["added"])):
            raise ValueError("恢复日志结构异常")
        old, new = self._load(state["current"]), self._load(pending["target"])
        changed = self.differences(old, new)
        attempted = pending["attempted"]
        if attempted != changed[:len(attempted)]:
            raise ValueError("日志与变更清单不一致")
        self._check_dirs()
        # Preflight the entire rollback before reverting even the first file.
        for name in self.allowed:
            actual = self._actual(name)
            if actual != self._expected(old, name) and (
                    name not in attempted or actual != self._expected(new, name)):
                raise ValueError("恢复前发现外部修改：" + name)
        return old, new

    def _before_recovery_commit(self, old):
        """Optional runtime verification; raising leaves the recovery journal intact."""

    def recover(self, *, defer_commit=False):
        state = self.state()
        if "pending" not in state:
            return False
        pending = state["pending"]
        old, new = self._recovery_plan(state)
        self._before_changes(old, new, reverting=True, attempted=bool(pending["attempted"]))
        # Stopping services can take time. Recheck the transaction and every file
        # before undoing even one replacement, including after a previous failed retry.
        if self.state() != state:
            raise ValueError("恢复期间事务日志已变化")
        self._recovery_plan(state)
        for name in reversed(pending["attempted"]):
            before, after = self._expected(old, name), self._expected(new, name)
            if self._actual(name) != before:
                self._change(name, after, before)
        self._verify(old, self.allowed)
        self._prune(old, pending["added"])
        if defer_commit:
            # An early boot guard cannot wait for services queued behind itself.
            # Leave durable intent untouched for a separate post-start verifier.
            self._check_dirs()
            if self.state() != state:
                raise ValueError("恢复期间事务日志已变化")
            return True
        self._before_recovery_commit(old)
        self._check_dirs()
        self._verify(old, self.allowed)
        if self.state() != state:
            raise ValueError("恢复期间事务日志已变化")
        del state["pending"]
        self._commit(state)
        return True

    def restore(self):
        self.recover()
        previous = self.state()["previous"]
        if previous is None:
            raise ValueError("没有上一份快照")
        return self.apply(self._load(previous))

    def validate_target(self, image):
        """Optional adapter policy, checked before displaying a change plan."""

    def uninstall_target(self):
        if self.legacy_exec:
            raise ValueError("旧版演练缺少原始恢复记录，禁止清空卸载")
        return snapshot({})

    def uninstall(self):
        return self.apply(self.uninstall_target())


class Trial(Transaction):
    def __init__(self, allowed, directories, *, legacy_exec=()):
        super().__init__(allowed, directories)
        # Opt-in only for temporary trials. Persistent Lab snapshots keep fixed modes.
        self.legacy_exec = frozenset(legacy_exec)
        if any(allowed.get(n) != 0o600 for n in self.legacy_exec):
            raise ValueError("只可演练 0700 到 0600 的旧版文件")
        self.temp = tempfile.TemporaryDirectory(prefix="zliving-rehearsal-")
        self.work = Path(self.temp.name)

    def __enter__(self):
        return self._open(True)

    def preserve_private_dir(self, name, uid, gid):
        # Only an existing, non-trial-created directory may be pinned.
        if (self.directories.get(name) != 0o700 or name in self.preserved
                or name in self.state()["created"] or "pending" in self.state()):
            raise ValueError("无法保留该目录")
        key = private_directory_id(self.path(name).lstat(), uid, gid)
        self.bind_private_dir(name, uid, gid, key)

    def __exit__(self, *args):
        self.temp.cleanup()


class Lab(Transaction):
    """Persistent rehearsal only. Never accept a destination or external package."""
    def __init__(self, allowed, directories, *, initialize=False):
        super().__init__(allowed, directories)
        self.initialize = initialize
        self.work = Path.home() / ".zliving-lab-v1"

    def __enter__(self):
        home = self.work.parent
        info = home.lstat()
        if (os.geteuid() == 0 or not home.is_absolute() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise ValueError("仅在普通账号的独占主目录演练")
        create = False
        if self.initialize:
            try:
                self.work.mkdir(mode=0o700)
                create = True
                sync_directory(home)
            except FileExistsError:
                pass
        if not os.path.lexists(self.work):
            raise ValueError("尚未创建模拟环境，请先运行 --lab install")
        self.fd = os.open(self.work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(self.fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError("模拟目录属主或权限异常")
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("另一个演练进程正在运行") from None
            return self._open(create)
        except BaseException:
            os.close(self.fd)
            raise

    def __exit__(self, *args):
        os.close(self.fd)
