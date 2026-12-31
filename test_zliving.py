"""Installer regression tests. Never launch GTK or change the real home directory."""
from contextlib import redirect_stdout
import fcntl
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import zliving as z


class PreflightTests(unittest.TestCase):
    def test_zos_hint_does_not_authorize_hardware(self):
        with patch.object(Path, "read_text", side_effect=["Default string\n", FileNotFoundError(),
                                                         'NAME="ZOS"\nID="zos"\n']), \
                patch.object(z.platform, "release", return_value="6.8.1-z4pro+-generic"):
            reason, ok = z.model_result()
        self.assertFalse(ok)
        self.assertIn("内核提示", reason)

    def test_conflicting_model_fields(self):
        with patch.object(Path, "read_text", side_effect=["Z4Pro+", "Z4Pro"]):
            self.assertFalse(z.model_result()[1])

    def test_existing_and_partial_deployment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def lookup(name):
                return os.stat(
                    root / Path(name).name, follow_symlinks=False)
            with patch.object(os, "lstat", side_effect=lookup):
                self.assertTrue(z.deployment()[1])
                (root / "hdmi-tv").mkdir()
                self.assertIn("残留", z.deployment()[0])
                (root / "hdmi-tv.service").touch()
                self.assertIn("需单独迁移", z.deployment()[0])
                (root / "hdmi-player").symlink_to("missing")
                self.assertIn("异常", z.deployment()[0])
        with patch.object(os, "lstat", side_effect=PermissionError):
            self.assertFalse(z.deployment()[1])

    def test_offline_check_does_not_probe_system_lunar(self):
        with patch.object(z.platform, "system", return_value="Linux"), \
                patch.object(os, "geteuid", return_value=501), \
                patch.object(z, "model_result", return_value=("机型", True)), \
                patch.object(z, "LEGACY", ()), patch.dict(os.environ, DISPLAY=""), \
                patch.object(z, "probe", return_value=None) as probe:
            self.assertFalse(list(z.environment())[-1][1])
            probe.reset_mock()
            self.assertTrue(list(z.environment(bundled=True))[-1][1])
            probe.assert_not_called()

    def test_exact_model(self):
        for name, expected in [("Z4Pro+", True), ("ZSpace Z4 Pro+\n", True),
                               ("Z4Pro", False), ("Z4Pro+ II", False), ("unknown", False)]:
            with self.subTest(name=name), patch.object(Path, "read_text", return_value=name):
                self.assertEqual(z.model_result()[1], expected)

    def test_hdmi_and_conflicts(self):
        with patch.object(z.platform, "system", return_value="Linux"), \
                patch.object(z.platform, "machine", return_value="x86_64"), \
                patch.object(os, "geteuid", return_value=501), \
                patch.object(z, "model_result", return_value=("机型", True)), \
                patch.dict(os.environ, DISPLAY=":0"), \
                patch.object(z, "LEGACY", ()), patch.object(z, "probe") as probe:
            probe.return_value = "HDMI-2 connected primary 1920x1080+0+0"
            self.assertTrue(all(dict(z.environment()).values()))
            with patch.object(z, "LEGACY", (str(Path(__file__)),)):
                self.assertFalse(all(dict(z.environment()).values()))
            for value in ("HDMI1 disconnected", "DP1 connected 1920x1080+0+0",
                          "HDMI1 connected 1280x720+0+0", None):
                probe.return_value = value
                self.assertFalse(all(dict(z.environment()).values()))
            with patch.dict(os.environ, DISPLAY="localhost:10.0"):
                probe.return_value = "HDMI1 connected 1920x1080+0+0"
                self.assertFalse(all(dict(z.environment()).values()))


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.current = self.home / z.CURRENT
        env = patch.object(z, "environment", return_value=[("模拟环境", True)])
        self.checks = env.start()
        self.addCleanup(env.stop)
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def execute(self, action="install", digest="", apply=True):
        z.transaction(self.home, action, apply=apply, digest=digest)

    def test_dry_run_and_blocked_apply_do_not_write(self):
        self.execute(apply=False)
        self.checks.return_value = [("机型未知", False)]
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(list(self.home.iterdir()), [])

    def test_repeat_is_noop_and_only_preview_files_installed(self):
        self.execute()
        with patch.object(z, "write_atomic", side_effect=AssertionError):
            self.execute()
        self.assertEqual(list(self.home.iterdir()), [self.current])
        self.assertEqual(self.current.stat().st_mode & 0o777, 0o600)
        with zipfile.ZipFile(self.current) as archive:
            self.assertCountEqual(archive.namelist(), ["desktop.py", "weather.py", "monthview.py",
                                                        "lunar.py", "manifest.json"])

    def test_uninstall_offline_and_restore(self):
        self.execute()
        old = self.current.read_bytes()
        self.execute("uninstall", apply=False)
        self.assertEqual(list(self.home.iterdir()), [self.current])
        self.checks.return_value = [("无显示", False)]
        self.execute("uninstall")
        self.execute("uninstall")
        self.assertFalse(self.current.exists())
        self.assertEqual(z.backup_path(self.home, z.sha(old)).read_bytes(), old)
        with self.assertRaises(ValueError):
            self.execute("restore", z.sha(old))
        self.checks.return_value = [("模拟环境", True)]
        self.execute("status")
        self.execute("restore", z.sha(old))
        self.assertEqual(self.current.read_bytes(), old)

    def test_offline_dependency_survives_update_and_restore(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("LICENSE", "Example license notice.\n")
            for name in ("lunar_python/__init__.py", "lunar_python/util/__init__.py"):
                archive.writestr(name, "raise AssertionError('do not import during preflight')")
        data = output.getvalue()
        path = self.home / "input.zip"
        path.write_bytes(data)
        dependency = z.load_calendar(path, z.sha(data))
        with patch.object(z.sys, "argv", ["zliving.py", "check-calendar", str(path), z.sha(data)]), \
                patch.object(Path, "home", side_effect=AssertionError):
            z.main()
        self.assertEqual(list(self.home.iterdir()), [path])
        z.transaction(self.home, "install", apply=True, calendar=dependency)
        first = self.current.read_bytes()
        self.update()
        self.assertEqual(z.verify(self.current.read_bytes())[z.CALENDAR], data)
        self.execute("uninstall")
        self.execute("restore", z.sha(first))
        self.assertEqual(self.current.read_bytes(), first)
        with patch.object(z, "preview") as show:
            self.execute("preview")
            self.assertEqual(show.call_args.args[0][z.CALENDAR], data)
        self.checks.assert_called_with(bundled=True)

    def test_bad_calendar_digest_or_symlink(self):
        path = self.home / "input.zip"
        path.write_bytes(b"untrusted")
        with self.assertRaisesRegex(ValueError, "摘要不匹配"):
            z.load_calendar(path, "f" * 64)
        link = self.home / "link"
        link.symlink_to(path)
        with self.assertRaisesRegex(ValueError, "普通 ZIP"):
            z.load_calendar(link, z.sha(path.read_bytes()))
        self.assertFalse(self.current.exists())

    def test_calendar_rejects_unsafe_notices(self):
        for data, mode in [(b"", 0), (b"text\0more", 0), (b"\xff", 0), (b"x" * 65537, 0),
                           (b"link", 0o120777), (b"dir", 0o040755)]:
            with self.subTest(size=len(data), mode=mode), io.BytesIO() as output:
                entry = zipfile.ZipInfo("LICENSE")
                entry.external_attr = mode << 16
                with zipfile.ZipFile(output, "w") as archive:
                    archive.writestr("lunar_python/__init__.py", "")
                    archive.writestr("lunar_python/util/__init__.py", "")
                    archive.writestr(entry, data)
                with self.assertRaises(ValueError):
                    z.check_calendar(output.getvalue())

    def test_calendar_archive_members(self):
        for extra in ("../escape.py", "other.py", "lunar_python/plugin.pyc", "lunar_python/a/../b.py",
                      "LICENSE.py", "lunar_python/LICENSE", "LICENSE/"):
            with self.subTest(extra=extra), io.BytesIO() as output:
                with zipfile.ZipFile(output, "w") as archive:
                    archive.writestr("lunar_python/__init__.py", "")
                    archive.writestr("lunar_python/util/__init__.py", "")
                    archive.writestr(extra, "")
                with self.assertRaises(ValueError):
                    z.check_calendar(output.getvalue())

    def update(self):
        original = Path.read_bytes

        def modified(path):
            return original(path) + (b"\n# fixture\n" if path == z.SOURCE / "desktop.py" else b"")

        with patch.object(Path, "read_bytes", modified):
            self.execute()

    def test_update_then_restore_preserves_both(self):
        self.execute()
        first = self.current.read_bytes()
        self.update()
        second = self.current.read_bytes()
        self.assertNotEqual(first, second)
        self.execute("restore", z.sha(first))
        self.assertEqual(self.current.read_bytes(), first)
        self.assertEqual(z.backup_path(self.home, z.sha(second)).read_bytes(), second)

    def test_backup_failure_and_replace_failure(self):
        self.execute()
        first = self.current.read_bytes()
        for step in ("link", "replace"):
            with patch.object(os, step, side_effect=OSError("模拟失败")), self.assertRaises(OSError):
                self.update()
            self.assertEqual(self.current.read_bytes(), first)
        self.assertEqual(z.backup_path(self.home, z.sha(first)).read_bytes(), first)
        self.assertEqual(len(list(self.home.iterdir())), 2)

    def test_unknown_and_damaged_files_preserved(self):
        self.current.touch(mode=0o600)
        for data in (b"not managed", z.bundle().replace(b"import os", b"import xy", 1)):
            self.current.write_bytes(data)
            for action in ("install", "uninstall", "preview"):
                with self.assertRaises((ValueError, zipfile.BadZipFile)):
                    self.execute(action)
                self.assertEqual(self.current.read_bytes(), data)

    def test_symlink_and_restore_path_rejected(self):
        self.current.symlink_to(self.home / "absent")
        with self.assertRaises(ValueError):
            self.execute()
        self.assertTrue(self.current.is_symlink())
        with self.assertRaises(ValueError):
            z.backup_path(self.home, "../not-a-backup")

    def test_wrong_backup_digest_rejected(self):
        self.execute()
        bad = z.backup_path(self.home, "0" * 64)
        bad.touch(mode=0o600)
        bad.write_bytes(self.current.read_bytes())
        with self.assertRaises(ValueError):
            self.execute("restore", "0" * 64)

    def test_preview_isolated_and_cleaned_up(self):
        self.execute()
        with patch.object(z.subprocess, "run") as run:
            self.execute("preview")
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["env"]["HDMI_PREVIEW"], "1")
        self.assertFalse(Path(kwargs["cwd"]).exists())

    def test_root_and_concurrent_cli_refused(self):
        with patch.object(Path, "home", return_value=self.home), \
                patch.object(z.sys, "argv", ["zliving.py", "install", "--apply"]):
            with patch.object(os, "geteuid", return_value=0), self.assertRaises(ValueError):
                z.main()
            fd = os.open(self.home, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    z.main()
            finally:
                os.close(fd)
        self.assertEqual(list(self.home.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
