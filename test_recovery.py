import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import full
import recovery
from migration_lab import MigrationLab


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        env = patch.dict(os.environ, HOME=str(Path(scratch.name).resolve()))
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, anchor="", success=True):
        result = subprocess.run([sys.executable, "-IB", recovery.__file__, *args],
                                input=anchor + "\n", capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        if success:
            return json.loads(result.stdout)

    def test_independent_console(self):
        anchor = self.cli("demo")["anchor"]
        self.cli("demo", success=False)
        self.cli("status", anchor="0"*64, success=False)
        self.assertTrue(self.cli("status", anchor=anchor)["pending"])
        self.cli("original", anchor=anchor, success=False)
        key = self.cli("recover", anchor=anchor)["confirmation"]
        self.cli("recover", "--confirm", "0"*64, anchor=anchor, success=False)
        self.assertTrue(self.cli("status", anchor=anchor)["pending"])
        result = self.cli("recover", "--confirm", key, anchor=anchor)
        self.assertTrue(result["original"] and result["changed"])
        self.cli("recover", "--confirm", key, anchor=anchor, success=False)
        self.assertFalse(self.cli("recover", anchor=anchor)["changed"])

    def test_rollback_vs_original(self):
        with MigrationLab(seed=recovery.sample(False)) as lab:
            anchor = lab.migration_anchor
            lab.apply(recovery.sample(True))
            third = recovery.sample(True)
            third["files"].update(recovery.snapshot({full.TV + "/desktop.py": b"# new"})["files"])
            lab.apply(third)
        plan = recovery.run("original", anchor)
        back = recovery.run("rollback", anchor)
        self.assertNotEqual(plan["confirmation"], back["confirmation"])
        self.assertFalse(recovery.run("rollback", anchor, back["confirmation"])["original"])
        with self.assertRaises(ValueError):
            recovery.run("original", anchor, plan["confirmation"])
        key = recovery.run("original", anchor)["confirmation"]
        self.assertTrue(recovery.run("original", anchor, key)["original"])

    def test_same_bytes_replacement_during_staging_is_rejected(self):
        with MigrationLab(seed=recovery.sample(False)) as lab:
            path = full.TV + "/start.sh"
            before = lab._expected(lab.current(), path)
            target = lab.path(path)
            replacement = target.with_name("replacement")
            replacement.write_bytes(before[1])
            replacement.chmod(before[0])
            info = replacement.stat()
            sync = os.fsync

            def replace(fd):
                sync(fd)
                if replacement.exists():
                    os.replace(replacement, target)

            with patch("os.fsync", side_effect=replace), self.assertRaisesRegex(ValueError, "替换前"):
                lab._change(path, before, (0o600, b"new"))
            self.assertTrue(os.path.samestat(info, target.stat()))
            self.assertEqual(target.read_bytes(), before[1])
            self.assertFalse(list(target.parent.glob(".zliving-*")))

    def test_symlink_and_hardlink_refused(self):
        with MigrationLab(seed=recovery.sample(False)) as lab:
            file = lab.path(full.TV + "/start.sh")
            saved = file.with_name("save")
            file.rename(saved)
            for link in (os.symlink, os.link):
                link(saved, file)
                with self.assertRaises(ValueError):
                    lab.check()
                file.unlink()
            saved.rename(file)
            self.assertNotIn("pending", lab.check())


if __name__ == "__main__":
    unittest.main()
