"""Reviewed install actions over an exclusively locked transaction store.

This module has no path, archive, credential or shell-command inputs. A trusted
adapter supplies a locally rendered release and verifies runtime activation.
"""
from lifecycle import digest, encode


class Installer:
    def __init__(self, store, release, activate):
        self.store = store
        self.release = release
        self.activate = activate

    def _review(self, action):
        state = self.store.check()
        if "pending" in state:
            raise ValueError("存在未完成事务，请先恢复，再重新核对清单")
        current = self.store.current()
        present = bool(current["files"])
        if action == "install":
            if present:
                raise ValueError("已安装，不能重复新装")
            target = self.release()
        elif action == "upgrade":
            if not present:
                raise ValueError("未安装，不能升级")
            target = self.release()
            if (target["files"].keys() != current["files"].keys()
                    or any(target[k] != current[k] for k in ("active", "enabled"))):
                raise ValueError("升级不能增删组件或改变自启")
        elif action == "rollback":
            if not present or not state["previous"]:
                raise ValueError("没有可回退的已安装版本")
            target = self.store._load(state["previous"])
            if not target["files"]:
                raise ValueError("首次安装前没有旧版，请单独确认卸载")
        elif action == "uninstall":
            if not present:
                raise ValueError("没有需要卸载的版本")
            target = self.store.uninstall_target()
        else:
            raise ValueError("未知操作")

        if action != "uninstall" and not target["files"]:
            raise ValueError("候选版本为空")
        self.store.validate_target(target)
        changes = []
        for name in self.store.differences(current, target):
            if name not in self.store.allowed:
                raise ValueError("未授权路径")
            before = self.store._expected(current, name)
            after = self.store._expected(target, name)
            changes.append(dict(path=name, change="add" if not before else
                                "remove" if not after else "replace",
                                mode_before=before[0] if before else None,
                                mode_after=after[0] if after else None))
        plan = dict(format="ZLiving.review/1", action=action, current=state["current"],
                    previous=state["previous"], target=digest(encode(target)),
                    files=changes, active=target["active"], enabled=target["enabled"])
        if self.store.migration_anchor is not None:
            if any(entry["change"] != "replace" for entry in changes) or not target["files"]:
                raise ValueError("迁移不能删除或新增组件")
            plan["migration"] = self.store.migration_anchor
            plan["restore_original"] = action == "uninstall"
        return plan, target

    def plan(self, action):
        plan, _ = self._review(action)
        return dict(plan, confirmation=digest(encode(plan)))

    def execute(self, action, confirmation):
        # The digest binds consent to state and contents; it is NOT authentication.
        plan, target = self._review(action)
        if confirmation != digest(encode(plan)):
            raise ValueError("变更清单未经确认或已变化，请重新核对")
        return self.store.apply(target, before_commit=lambda: self.activate(target))
