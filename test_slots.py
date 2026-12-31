"""Offline tests for the program-only switch. No host, display or systemd calls."""
import os
from pathlib import Path
import runpy
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from installer import Installer
from lifecycle import InterruptedTrial, snapshot
import slots
from test_full import DEVICE


class SlotTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve() / "program"
        self.base.mkdir()
        self.base.chmod(0o755)
        self.files, self.boot = slots.build(DEVICE, "127.0.0.1")
        self.second = dict(self.files)
        self.second["desktop.py"] += b"\n# other version\n"
        self.started = []
        self.fail = False

    def activate(self, image):
        self.started.append(image)
        return not self.fail or image == self.old

    def open(self, create=False):
        return slots.locked(self.base, initialize=create, stop=lambda: True, activate=self.activate)

    def setup_release(self, lab):
        self.old = lab.stage(self.files)
        self.new = lab.stage(self.second)
        self.run_action(lab, "install", self.old)

    def run_action(self, lab, action, image):
        engine = Installer(lab, lambda: image, lab.confirm)
        plan = engine.plan(action)
        self.assertEqual([f["path"] for f in plan["files"]], [slots.ACTIVE])
        self.assertTrue(engine.execute(action, plan["confirmation"]))

    def test_gate_and_code_separation(self):
        self.assertEqual(len(self.files), 16)
        for name, unit in self.boot["units"].items():
            self.assertIn(b"Requires=zliving-recover.service", unit)
            self.assertIn(b"After=zliving-recover.service", unit)
            if name.endswith(".service"):
                self.assertIn(b"/usr/local/lib/zliving/launch.py", unit)
                self.assertNotIn(b"ExecStart=/bin/sh /var/lib", unit)
        self.assertIn(b"RuntimeDirectory=zliving-tv", self.boot["units"]["hdmi-tv.service"])
        compile(self.boot["launcher"], "launch.py", "exec")

    def test_reversal_and_uninstall(self):
        with self.open(True) as lab:
            self.setup_release(lab)
            self.run_action(lab, "upgrade", self.new)
            self.run_action(lab, "rollback", None)
            self.assertEqual(lab.current(), self.old)
            self.run_action(lab, "uninstall", None)
            self.assertEqual(lab.current(), snapshot({}))
            self.assertFalse((self.base / "active").exists())
            slots.verify(self.base, slots.key_for(self.files))

    def test_failed_activation_restarts_old(self):
        with self.open(True) as lab:
            self.setup_release(lab)
            self.fail = True
            with self.assertRaisesRegex(ValueError, "验收"):
                self.run_action(lab, "upgrade", self.new)
            self.assertEqual(self.started, [self.old, self.new, self.old])
            self.assertEqual(lab.current(), self.old)
            self.assertNotIn("pending", lab.check())

    def test_restart_before_commit(self):
        with self.open(True) as lab:
            self.setup_release(lab)
            with self.assertRaises(InterruptedTrial):
                lab.apply(self.new, interrupt_after=1)
        with self.open() as lab:
            self.assertTrue(lab.recover())
            self.assertFalse(lab.recover())
            self.assertEqual(lab.current(), self.old)

    def test_immutable_files_and_lock(self):
        with self.open(True) as lab:
            self.setup_release(lab)
            with self.assertRaises(BlockingIOError), self.open():
                pass
            folder = self.base / slots.key_for(self.second)
            (folder / "desktop.py").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "内容"):
                self.run_action(lab, "upgrade", self.new)
            self.assertEqual(lab.current(), self.old)
            with self.assertRaises(ValueError):
                lab.stage(dict(self.files, **{"../preferences": b"text"}))

    def test_symlink_and_untrusted_directory(self):
        with self.open(True) as lab:
            self.setup_release(lab)
            name = self.base / slots.key_for(self.second) / "desktop.py"
            name.unlink()
            name.symlink_to(self.base / "active")
            with self.assertRaisesRegex(ValueError, "不可信"):
                lab.stage(self.second)
        self.base.chmod(0o775)
        with self.assertRaisesRegex(ValueError, "目录"):
            with self.open():
                pass

    def test_data_locations(self):
        home, runtime = self.base.parent / "data", self.base.parent / "runtime"
        home.mkdir()
        runtime.mkdir()
        with self.open(True) as lab:
            self.setup_release(lab)
            version = self.base / slots.key_for(self.files)
            env = dict(HOME=str(home), ZL_DATA_DIR=str(home), ZL_CODE_DIR=str(version),
                       ZL_RUNTIME_DIR=str(runtime), TV_BUS="1", PULSE_SERVER="fixture",
                       PULSE_SINK="fixture", ZL_PROFILE_LAYOUT="isolated-v1", ZL_CHROME="/bin/echo")
            with patch.dict(os.environ, env):
                prefs = runpy.run_path(str(version / "play_local.py"))["preferences"]
                self.assertEqual(prefs("series", [32, 58]), (32, 58))
                self.assertTrue((home / "series-skip.sqlite").is_file())
            args = subprocess.check_output(["/bin/sh", str(version / "browser.sh"), ""], env=env,
                                           text=True, stderr=subprocess.DEVNULL, timeout=6)
            self.assertIn(f"--user-data-dir={home}/zliving-web-profile", args)
            self.assertIn(f"--homepage=file://{runtime}/index.html", args)
            slots.verify(self.base, version.name)


if __name__ == "__main__":
    unittest.main()
