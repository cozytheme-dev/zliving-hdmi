"""Offline migration recovery console. No network, archive import or system service actions."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import full
from installer import Installer
from lifecycle import InterruptedTrial, digest, encode, snapshot
from migration_lab import MigrationLab


def sample(isolated):
    image = full.simulated_release(full.Options(True, True, True, "127.0.0.1", isolated))
    calendar = full.TV + "/" + full.z.CALENDAR
    image["files"].update(snapshot({calendar: b"offline placeholder"})["files"])
    if not isolated:
        image["legacy_exec"] = [full.TV + "/start.sh"]
    return image


def simulate():
    # Deliberately leave an incomplete update for a separate recovery process.
    with MigrationLab(seed=sample(False)) as lab:
        try:
            lab.apply(sample(True), interrupt_after=1)
        except InterruptedTrial:
            if "pending" in lab.check():
                return dict(anchor=lab.migration_anchor, pending=True)
        raise ValueError("没有产生演练中断")


def run(action, anchor, confirmation=None):
    if not re.fullmatch("[a-f0-9]{64}", anchor or ""):
        raise ValueError("需要独立保存的原版绑定摘要")
    with MigrationLab(anchor=anchor) as lab:
        state = lab.check()
        pending = "pending" in state
        if action == "status":
            if confirmation is not None:
                raise ValueError("只读状态不接受确认参数")
            return dict(pending=pending, original=lab.original["snapshot"] == state["current"] and not pending,
                        previous=state["previous"] is not None, managed=len(lab.allowed))
        if action == "recover":
            if not pending:
                if confirmation:
                    raise ValueError("恢复计划已失效")
                return dict(pending=False, changed=False)
            plan = dict(action=action, migration=anchor, state=state)
            key = digest(encode(plan))
            if confirmation is None:
                return dict(action=action, attempted=state["pending"]["attempted"], confirmation=key)
            if confirmation != key or lab.check() != state:
                raise ValueError("事务已变化或恢复确认不匹配")
            changed = lab.recover()
        elif action in ("rollback", "original"):
            engine = Installer(lab, lambda: None, lab.verify_release)
            op = "uninstall" if action == "original" else action
            plan = engine.plan(op)
            if confirmation is None:
                return dict(action=action, replacements=plan["files"], confirmation=plan["confirmation"])
            changed = engine.execute(op, confirmation)
        else:
            raise ValueError("未知恢复动作")
        after = lab.check()
        if "pending" in after:
            raise ValueError("恢复尚未完成，保留日志")
        return dict(changed=changed, pending=False, original=lab.original["snapshot"] == after["current"])


def self_test():
    from switch_lab import rehearse_switch

    home = os.environ.get("HOME")
    try:
        with tempfile.TemporaryDirectory(prefix="zliving-recovery-") as temp:
            os.environ["HOME"] = temp
            anchor = simulate()["anchor"]
            plan = run("recover", anchor)
            result = run("recover", anchor, plan["confirmation"])
            if not result["original"] or not result["changed"] or run("status", anchor)["pending"]:
                raise ValueError("未恢复原版")
            with MigrationLab(anchor=anchor) as lab:
                lab.apply(sample(True))
            key = run("original", anchor)["confirmation"]
            if not run("original", anchor, key)["original"]:
                raise ValueError("卸载未还原原版")
            rehearse_switch(sample(False), sample(True))
    finally:
        if home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = home


def main():
    parser = argparse.ArgumentParser(description="极客厅离线恢复演练，仅操作当前用户的模拟目录",
                                     allow_abbrev=False)
    parser.add_argument("action", choices=("self-test", "demo", "status", "recover", "original", "rollback"))
    parser.add_argument("--confirm", help="执行前一次预览的确认摘要；省略则只读")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("不接受管理员身份")
    if args.action in ("demo", "self-test"):
        if args.confirm is not None:
            parser.error("演练初始化不接受确认参数")
        if args.action == "self-test":
            self_test()
            print("离线自测通过：升级中断恢复、模拟服务切换、验收超时撤销、卸载还原原版。临时目录已清理。")
            return
        result = simulate()
    else:
        if sys.stdin.isatty():
            print("请提供此前独立保存的原版绑定摘要：", file=sys.stderr)
        result = run(args.action, sys.stdin.readline(66).strip(), args.confirm)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, SyntaxError, RuntimeError) as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "恢复核对未通过，请保留现场并核对独立备份")
