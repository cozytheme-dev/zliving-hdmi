"""Exercise real process boundaries with a disposable HOME."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import full as f
from lifecycle import Lab


class LabTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.work = self.home / ".zliving-lab-v1"
        env = patch.dict(os.environ, HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)

    def lab(self):
        return Lab(f.ALLOWED, f.DIRECTORIES)

    def call(self, *args, code=0, script=None):
        command = [sys.executable, "-IB"]
        if script:
            command += ["-c", "import sys; sys.path.insert(0, '.'); " + script]
        else:
            command += ["full.py", "--lab", *args]
        result = subprocess.run(command, cwd=Path(f.__file__).parent, capture_output=True,
                                text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stdout + result.stderr

    def kill(self, action):
        self.call(code=-signal.SIGKILL, script=f"""
import os, signal, full as f
from lifecycle import Lab
with Lab(f.ALLOWED, f.DIRECTORIES) as lab:
    change = lab._change
    def stop(*args):
        change(*args)
        os.kill(os.getpid(), signal.SIGKILL)
    lab._change = stop
    {action}
""")

    def test_upgrade_uninstall_restore_between_runs(self):
        self.call("install")
        with self.lab() as lab:
            first = lab.state()
            profile = lab.path(f.TV) / "profile"
            profile.mkdir()
            (profile / "sample").write_bytes(b"local")
        self.call("install", "--browser", "--player", "--autostart")
        with self.lab() as lab:
            second = lab.state()
            self.assertEqual(second["previous"], first["current"])
            self.assertEqual(len(lab.current()["enabled"]), 2)
        self.assertIn("未写入", self.call("install", "--browser", "--player", "--autostart"))
        self.call("restore")
        with self.lab() as lab:
            self.assertEqual(lab.state()["current"], first["current"])
        self.call("uninstall")
        self.assertIn("没有需要", self.call("uninstall"))
        self.call("restore")
        self.assertIn(first["current"], self.call("status"))
        self.assertEqual((profile / "sample").read_bytes(), b"local")

    def test_kill_in_upgrade_and_again_in_recovery(self):
        before = self.call("install")
        self.kill("lab.apply(f.simulated_release(f.Options(True, True)))")
        journal = self.work / "journal.json"
        pending = journal.read_bytes()
        self.assertIn("--lab recover", self.call("status", code=2))
        self.assertEqual(journal.read_bytes(), pending)
        self.kill("lab.recover()")
        self.call("recover")
        self.assertEqual(before.splitlines()[-1], self.call("status").splitlines()[-1])
        self.assertIn("没有中断", self.call("recover"))

    def test_upgrade_keeps_components_data_and_rollback_point(self):
        old = f.simulated_release(f.Options(True, True, False))
        name = f.TV + "/desktop.py"
        old["files"].update(f.snapshot({name: b"# previous\n"})["files"])
        with Lab(f.ALLOWED, f.DIRECTORIES, initialize=True) as lab:
            lab.apply(old)
            before = lab.check()
            journal = lab.journal.read_bytes()
            markers = [lab.path(f.TV) / p for p in
                       ("profile/sample", "web-profile/sample", "series-skip.sqlite", "custom")]
            for p in markers:
                p.parent.mkdir(exist_ok=True)
                p.write_bytes(b"private")
        self.assertIn(name, self.call("upgrade-plan"))
        with self.lab() as lab:
            self.assertEqual(journal, lab.journal.read_bytes())
            self.assertEqual(old, lab.current())
        self.assertIn("静态验收通过", self.call("upgrade"))
        with self.lab() as lab:
            self.assertEqual(lab.current(), f.simulated_release(f.Options(True, True, False)))
            self.assertEqual(before["current"], lab.check()["previous"])
        self.assertIn("未写入", self.call("upgrade"))
        self.call("restore")
        with self.lab() as lab:
            self.assertEqual(lab.current(), old)
            self.assertTrue(all(p.read_bytes() == b"private" for p in markers))

    def test_upgrade_plan_never_recovers_incomplete_operation(self):
        self.call("install")
        self.kill("lab.apply(f.simulated_release(f.Options(True, True)))")
        journal = self.work / "journal.json"
        before = journal.read_bytes()
        self.assertIn("未完成", self.call("upgrade-plan", code=1))
        self.assertEqual(before, journal.read_bytes())
        self.assertIn("自动回退", self.call("upgrade", code=1))
        with self.lab() as lab:
            self.assertEqual(lab.current(), f.simulated_release(f.Options()))

    def test_upgrade_rejects_uninstalled_or_explicit_component_changes(self):
        self.call("upgrade", code=1)
        self.assertFalse(self.work.exists())
        self.call("install")
        self.call("upgrade", "--browser", code=2)
        self.call("uninstall")
        self.assertIn("不能升级", self.call("upgrade", code=1))

    def test_auto_recover_does_not_continue_uninstall(self):
        self.call("install", "--browser")
        before = self.call("status")
        self.kill("lab.uninstall()")
        self.assertIn("已自动回退", self.call("uninstall", code=1))
        self.assertEqual(before, self.call("status"))

    def test_lock_excludes_second_process(self):
        self.call("install")
        with self.lab():
            self.assertIn("正在运行", self.call("uninstall", code=1))
        self.call("status")

    def test_beginner_menu_never_creates_persistent_lab(self):
        menu = Path(f.__file__).with_name("lab.command")
        result = subprocess.run(["/bin/sh", str(menu), "--text"], cwd=self.home, capture_output=True,
                                input="A\n0\n", text=True, timeout=15, check=True)
        self.assertIn("升级回退、卸载、保留模拟资料、从备份恢复", result.stdout)
        self.assertIn("演练完成", result.stdout)
        self.assertFalse(self.work.exists())

    def test_menu_handles_spaces_and_runs_only_simulations(self):
        menu = Path(f.__file__).with_name("lab.command")
        result = subprocess.run(["/bin/sh", str(menu)], cwd=self.home, capture_output=True,
                                input="--stage\n1\n2\n7\n8\n3\n5\n6\n4\n9\n0\n", text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn("请输入 0 到 9", result.stdout)
        self.assertIn("离线自测通过", result.stdout)
        self.assertIn("验收超时撤销", result.stdout)
        self.assertIn("离线版本切换自测通过", result.stdout)
        self.assertIn("接管配置离线演练通过：14 个中断点", result.stdout)
        self.assertIn("只读预览", result.stdout)
        self.assertIn("版本一致，未写入", result.stdout)
        self.assertIn("已核对受管文件： 19", result.stdout)
        self.assertIn("已恢复上一次变更前的快照", result.stdout)
        self.assertIn("已卸载", result.stdout)
        with self.lab() as lab:
            self.assertEqual(lab.current(), f.snapshot({}))

    def test_conflict_prevents_even_partial_recovery(self):
        self.call("install", "--browser")
        with self.lab() as lab:
            with self.assertRaises(f.InterruptedTrial):
                lab.apply(f.snapshot({}), interrupt_after=3)
            names = lab.state()["pending"]["attempted"]
            lab.path(names[0]).write_bytes(b"edited")
            lab.path(names[0]).chmod(f.ALLOWED[names[0]])
        self.call("recover", code=1)
        self.assertFalse(lab.path(names[-1]).exists())
        self.assertEqual(lab.path(names[0]).read_bytes(), b"edited")

    def test_invalid_state_not_reinitialized(self):
        self.call("install")
        log = self.work / "journal.json"
        record = json.loads(log.read_bytes())
        record["state"]["current"] = "0" * 64
        log.write_text(json.dumps(record))
        before = log.read_bytes()
        self.assertIn("日志损坏", self.call("install", code=1))
        self.assertEqual(log.read_bytes(), before)

    def test_reject_links_and_unsafe_permissions(self):
        self.work.symlink_to(self.home)
        self.call("install", code=1)
        self.assertFalse((self.home / "rootfs").exists())
        self.work.unlink()
        self.call("install")
        self.work.chmod(0o755)
        self.call("uninstall", code=1)
        self.work.chmod(0o700)
        journal = self.work / "journal.json"
        journal.rename(self.work / "saved")
        journal.symlink_to(self.work / "saved")
        self.call("install", code=1)
        self.assertTrue(journal.is_symlink())

    def test_only_install_creates_and_no_mixed_modes(self):
        self.call("status", code=1)
        for args in (("install", "--audit"), ("install", "--stage"), ("install", "--report"),
                     ("install", "--portal", "127.0.0.1"), ("restore", "--browser"),
                     ("install", "--rehearse"), ("install", "--calendar-zip", "x", "y")):
            self.call(*args, code=2)
        self.call("install", "--player", code=1)
        with patch("os.geteuid", return_value=0), self.assertRaises(ValueError):
            with Lab(f.ALLOWED, f.DIRECTORIES, initialize=True):
                self.fail()
        self.assertFalse(self.work.exists())


if __name__ == "__main__":
    unittest.main()
