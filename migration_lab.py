"""Pinned V1.1 migration rehearsal. No external root, archive reader or system commands."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import secrets

import full
from lifecycle import Lab, atomic_write, digest, encode, private_data, private_directory_id

UNITS = ["hdmi-player.socket", "hdmi-tv.service"]


class MigrationLab(Lab):
    """A trusted caller keeps the original binding digest outside the simulation."""

    def __init__(self, *, seed=None, anchor=None):
        if (seed is None) == (anchor is None):
            raise ValueError("首次演练需提供已核对的旧版，重开时只用原始摘要")
        super().__init__(full.ALLOWED, full.DIRECTORIES, initialize=seed is not None)
        self.work = Path.home() / ".zliving-migration-lab-v1"
        self.seed = seed
        self.migration_anchor = anchor
        self.original = None

    def _directory_ids(self):
        result = {}
        for name, mode in self.directories.items():
            info = self.path(name).lstat()
            if name == full.TV:
                identity = private_directory_id(info, os.geteuid(), os.getegid())
            else:
                if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != mode
                        or (info.st_uid, info.st_gid) != (os.geteuid(), os.getegid())):
                    raise ValueError("播放器模拟目录异常")
                identity = info.st_dev, info.st_ino, info.st_uid, info.st_gid
            result[name] = list(identity)
        units = self.path(full.UNITS + "/hdmi-tv.service").parent.lstat()
        if (not stat.S_ISDIR(units.st_mode) or units.st_uid != os.geteuid()
                or units.st_mode & 0o022):
            raise ValueError("模拟服务目录不可信")
        result[full.UNITS] = [units.st_dev, units.st_ino, units.st_uid, units.st_gid,
                              stat.S_IMODE(units.st_mode)]
        return result

    def _check_dirs(self):
        super()._check_dirs()
        if self.original is not None and self._directory_ids() != self.original["directories"]:
            raise ValueError("迁移前的目录已变化")

    def _set_original(self, record):
        if (not isinstance(record, dict) or record.get("format") != "ZLiving.migration-lab/1"
                or digest(encode(record)) != self.migration_anchor):
            raise ValueError("原版绑定记录不匹配")
        self.original = record
        self.legacy_exec = frozenset(record["legacy_exec"])
        if not self.legacy_exec or any(self.allowed.get(p) != 0o600 or
                not p.endswith((".py", ".sh", ".js")) for p in self.legacy_exec):
            raise ValueError("旧版执行权限超出允许范围")

    def validate_target(self, image):
        if (image["files"].keys() != self.allowed.keys()
                or image["active"] != UNITS or image["enabled"] != UNITS):
            raise ValueError("迁移必须保留全组件、服务和自启")
        if digest(encode(image)) == self.original["snapshot"]:
            if image.get("legacy_exec") != self.original["legacy_exec"]:
                raise ValueError("原版权限不符")
            return
        unit = self._bytes(image, full.UNITS + "/hdmi-tv.service").splitlines()
        layouts = [line for line in unit if line.startswith(b"Environment=ZL_PROFILE_LAYOUT=")]
        if "legacy_exec" in image or layouts != [full.ISOLATED_PROFILES.encode()]:
            raise ValueError("迁移候选必须隔离登录目录且不沿用旧版执行权限")

    def _seed_directories(self):
        self.path(full.UNITS + "/hdmi-tv.service").parent.chmod(0o700)
        for path, mode in self.directories.items():
            self.path(path).mkdir(mode=mode)
            self.path(path).chmod(mode)

    def _open(self, create):
        binding = self.work / "original.json"
        if create:
            # Build the fixture once. The existing files are not installer-created
            # components and must never be pruned like a fresh installation.
            super()._open(True)
            self._seed_directories()
            record = dict(format="ZLiving.migration-lab/1", directories=self._directory_ids(),
                          legacy_exec=self.seed.get("legacy_exec", []), snapshot=digest(encode(self.seed)))
            self.migration_anchor = digest(encode(record))
            self._set_original(record)
            self.validate_target(self.seed)
            key = self._save(self.seed)
            for name in self.allowed:
                mode, data = self._expected(self.seed, name)
                atomic_write(self.path(name), data, mode, owner=self._owner(name))
            self._verify(self.seed, self.allowed)
            atomic_write(binding, encode(record))
            self._commit(dict(current=key, previous=None, created=[]))
        elif self.seed is not None:
            raise ValueError("禁止覆盖已有的迁移演练")
        else:
            self._set_original(json.loads(private_data(binding)))
            return super()._open(False)
        self.check()
        return self

    @contextmanager
    def _parent(self, name):
        if name not in self.allowed:
            raise ValueError("未登记文件")
        parent = Path(name).parent
        expected = self.original["directories"][str(parent)]
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.root, flags)
        try:
            for part in parent.parts[1:]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            if [info.st_dev, info.st_ino, info.st_uid, info.st_gid] != expected[:4]:
                raise ValueError("迁移前的目录已变化")
            yield fd, Path(name).name
        finally:
            os.close(fd)

    def _entry(self, fd, leaf, name):
        info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        owner = self._owner(name) or (os.geteuid(), os.getegid())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > full.z.LIMIT
                or (info.st_uid, info.st_gid) != owner):
            raise ValueError("迁移文件类型、链接或归属异常")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(leaf, flags, dir_fd=fd), "rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError("读取前文件已变化")
            data = stream.read(info.st_size + 1)
            for current in (os.fstat(stream.fileno()), os.stat(leaf, dir_fd=fd, follow_symlinks=False)):
                if (not os.path.samestat(info, current) or info.st_ctime_ns != current.st_ctime_ns
                        or info.st_size != len(data) or current.st_size != info.st_size):
                    raise ValueError("读取期间文件已变化")
        return (stat.S_IMODE(info.st_mode), data), (info.st_dev, info.st_ino, info.st_ctime_ns)

    def _actual(self, name):
        if self.original is None:
            return super()._actual(name)
        with self._parent(name) as (fd, leaf):
            return self._entry(fd, leaf, name)[0]

    def _change(self, name, before, after):
        self._check_dirs()
        if before is None or after is None:
            raise ValueError("仅允许替换原有文件")
        # Keep the same parent descriptor through staging, revalidation and rename.
        # This is still a single-writer lab, not a system-wide lock on other writers.
        with self._parent(name) as (fd, leaf):
            original = self._entry(fd, leaf, name)
            if original[0] != before:
                raise ValueError("待替换文件已变化")
            temp = ".zliving-" + secrets.token_hex(16)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            output = os.open(temp, flags, 0o600, dir_fd=fd)
            created = os.fstat(output)
            moved = False
            try:
                with os.fdopen(output, "wb") as stream:
                    stream.write(after[1])
                    stream.flush()
                    owner = self._owner(name)
                    if owner is not None:
                        os.fchown(output, *owner)
                    os.fchmod(output, after[0])
                    os.fsync(output)
                self._check_dirs()
                staged, identity = self._entry(fd, temp, name)
                if (staged != after or identity[:2] != (created.st_dev, created.st_ino)
                        or self._entry(fd, leaf, name) != original):
                    raise ValueError("替换前文件已变化")
                os.replace(temp, leaf, src_dir_fd=fd, dst_dir_fd=fd)
                moved = True
                os.fsync(fd)
                self._check_dirs()
                if self._entry(fd, leaf, name)[0] != after:
                    raise ValueError("替换后校验失败")
            finally:
                if not moved:
                    try:
                        if os.path.samestat(created, os.stat(temp, dir_fd=fd, follow_symlinks=False)):
                            os.unlink(temp, dir_fd=fd)
                    except FileNotFoundError:
                        pass

    def check(self):
        state = super().check()
        if self.original is not None:
            if state["created"] or state.get("pending", {}).get("added"):
                raise ValueError("迁移不能接管已有目录")
            self.uninstall_target()
            for key in (state["current"], state["previous"], state.get("pending", {}).get("target")):
                if key is not None:
                    self.validate_target(self._load(key))
        return state

    def uninstall_target(self):
        # This is deliberately independent of the most recent rollback point.
        if digest(private_data(self.work / "original.json")) != self.migration_anchor:
            raise ValueError("原版绑定记录已变化")
        original = self._load(self.original["snapshot"])
        self.validate_target(original)
        return original

    def verify_release(self, image):
        if image != self.uninstall_target():
            full.check_upgrade(self, image)
        self._check_dirs()
        self._verify(image, self.allowed)

    def _before_recovery_commit(self, old):
        self.verify_release(old)

    def recover(self):
        self.check()
        return super().recover()

    def apply(self, image, *, before_commit=None, **kwargs):
        self.validate_target(image)

        def accept():
            self.verify_release(image)
            if before_commit is not None:
                before_commit()

        return super().apply(image, before_commit=accept, **kwargs)
