"""Ordered additive unit changes and their inverse, under an exclusive lock."""
import os
from pathlib import Path
import stat

from lifecycle import Transaction, snapshot, sync_directory


class UnitFiles(Transaction):
    def __init__(self, work, files, links, drops, selector, create=False):
        self.work = work
        self.target = snapshot(files)
        self.links = links
        self.drops = tuple(drops)
        self.selector = selector
        self.order = tuple(files)
        super().__init__({p: 0o777 if p in links else 0o644 for p in files},
                         {str(Path(p).parent): 0o755 for p in self.drops})
        self._open(create)

    def _load(self, key):
        image = super()._load(key)
        if image not in (snapshot({}), self.target):
            raise ValueError("接管文件快照与固定版本不符")
        return image

    def differences(self, old, new):
        if (old, new) == (snapshot({}), self.target):
            return list(self.order)
        if (old, new) == (self.target, snapshot({})):
            return list(reversed(self.order))
        raise ValueError("仅允许完整增加或撤销候选")

    def _check_dirs(self):
        super()._check_dirs()
        for name in self.drops:
            path = self.path(name)
            if path.parent.exists() and any(p != path for p in path.parent.iterdir()):
                raise ValueError("发现未知附加配置")

    def _inactive(self):
        if os.path.lexists(self.selector):
            raise ValueError("必须先恢复原版，才能调整接管配置")

    def _actual(self, name):
        if name not in self.links:
            return super()._actual(name)
        path = self.path(name)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISLNK(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or os.readlink(path) != self.links[name]):
            raise ValueError("自启链接冲突")
        return self.allowed[name], self.links[name].encode()

    def _change(self, name, before, after):
        self._inactive()
        self._check_dirs()
        if name not in self.links:
            return super()._change(name, before, after)
        if self._actual(name) != before:
            raise ValueError("自启链接已变化")
        path = self.path(name)
        if after is None:
            path.unlink()
        elif after == (self.allowed[name], self.links[name].encode()):
            path.symlink_to(self.links[name])
        else:
            raise ValueError("非预期自启目标")
        sync_directory(path.parent)
        if self._actual(name) != after:
            raise ValueError("自启链接核对失败")

    def switch(self, install, interrupt_after=None):
        self._inactive()
        state = self.check()
        if "pending" in state:
            raise ValueError("先恢复未完成的接管事务")
        if install and any(self.path(p).exists() for p in self.directories):
            raise ValueError("附加配置目录已存在")
        return self.apply(self.target if install else snapshot({}), interrupt_after=interrupt_after)
