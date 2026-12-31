"""Original-version retention across multiple isolated upgrades and restarts."""
from copy import deepcopy
import os
import tempfile
import unittest
from unittest.mock import patch

import full
from installer import Installer
from lifecycle import InterruptedTrial, Trial, snapshot
from migration_lab import MigrationLab


class MigrationLabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = full.simulated_release(full.Options(True, True, True))
        cls.script = full.TV + "/start.sh"
        cls.calendar = full.TV + "/" + full.z.CALENDAR
        cls.seed["legacy_exec"] = [cls.script]
        cls.v2 = full.simulated_release(full.Options(True, True, True, isolated_profiles=True))
        for image in (cls.seed, cls.v2):
            image["files"].update(snapshot({cls.calendar: b"fixture only"})["files"])
        cls.v3 = deepcopy(cls.v2)
        cls.v3["files"].update(snapshot({cls.script: b"#!/bin/sh\n# fixture three\n"})["files"])

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, HOME=home.name)
        env.start()
        self.addCleanup(env.stop)
        with MigrationLab(seed=self.seed) as lab:
            self.anchor = lab.migration_anchor
            self.work = lab.work
            self.original = lab.state()["current"]
            self.desktop = lab.path(full.TV)
            self.marker = self.desktop / "profile" / "marker"
            self.marker.parent.mkdir()
            self.marker.write_bytes(b"private")

    def open(self):
        return MigrationLab(anchor=self.anchor)

    def act(self, action, target=None):
        with self.open() as lab:
            engine = Installer(lab, lambda: target, lambda image: None)
            plan = engine.plan(action)
            self.assertEqual(plan["migration"], self.anchor)
            self.assertEqual(plan["restore_original"], action == "uninstall")
            self.assertTrue(all(row["change"] == "replace" for row in plan["files"]))
            return engine.execute(action, plan["confirmation"])

    def test_uninstall_returns_to_original_not_previous(self):
        self.assertTrue(self.act("upgrade", self.v2))
        self.assertTrue(self.act("upgrade", self.v3))
        with self.open() as lab:
            engine = Installer(lab, lambda: None, lambda image: None)
            self.assertEqual(engine.plan("rollback")["target"], lab.state()["previous"])
            self.assertNotEqual(engine.plan("rollback")["target"], self.original)
            self.assertEqual(engine.plan("uninstall")["target"], self.original)
        self.assertTrue(self.act("uninstall"))
        self.assertFalse(self.act("uninstall"))
        with self.open() as lab:
            self.assertEqual(lab.current(), self.seed)
            self.assertEqual(lab._actual(self.script)[0], 0o700)
        self.assertEqual(self.marker.read_bytes(), b"private")

    def test_rollback_still_returns_to_previous(self):
        self.act("upgrade", self.v2)
        self.act("upgrade", self.v3)
        self.act("rollback")
        with self.open() as lab:
            self.assertEqual(lab.current(), self.v2)
            self.assertTrue(lab.uninstall())
            self.assertEqual(lab.current(), self.seed)

    def test_no_empty_uninstall_fallback_without_origin(self):
        with Trial(full.ALLOWED, full.DIRECTORIES, legacy_exec=[self.script]) as lab:
            lab.apply(self.seed)
            lab.apply(self.v2)
            engine = Installer(lab, lambda: self.v3, lambda image: None)
            with self.assertRaisesRegex(ValueError, "原始恢复记录"):
                engine.plan("uninstall")
            self.assertEqual(lab.current(), self.v2)

    def test_service_directory_replacement_is_not_accepted(self):
        with self.open() as lab:
            directory = lab.path(full.UNITS + "/hdmi-tv.service").parent
        saved = directory.with_name("saved")
        directory.rename(saved)
        directory.mkdir(mode=0o700)
        for child in saved.iterdir():
            child.rename(directory / child.name)
        with self.assertRaisesRegex(ValueError, "目录已变化"), self.open():
            pass

    def test_anchor_and_original_snapshot_must_survive(self):
        self.act("upgrade", self.v2)
        self.act("upgrade", self.v3)
        with self.assertRaises(ValueError), MigrationLab(anchor="0"*64):
            pass
        with self.assertRaises(ValueError), MigrationLab(seed=self.seed):
            pass
        (self.work / (self.original + ".json")).write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "备份损坏"), self.open():
            pass
        self.assertEqual(self.marker.read_bytes(), b"private")

    def test_no_migration_to_empty_or_unisolated_layout(self):
        with self.open() as lab:
            invalid = deepcopy(self.seed)
            invalid.pop("legacy_exec")
            engine = Installer(lab, lambda: invalid, lambda image: None)
            with self.assertRaisesRegex(ValueError, "隔离"):
                engine.plan("upgrade")
            with self.assertRaises(ValueError):
                lab.apply(snapshot({}))
            self.assertEqual(lab.current(), self.seed)
            self.assertNotIn("pending", lab.check())

    def test_replaced_directory_blocks_recovery_even_with_identical_files(self):
        with self.open() as lab:
            with self.assertRaises(InterruptedTrial):
                lab.apply(self.v2, interrupt_after=1)
        saved = self.desktop.with_name("original")
        self.desktop.rename(saved)
        self.desktop.mkdir(mode=0o700)
        for child in saved.iterdir():
            child.rename(self.desktop / child.name)
        journal = self.work / "journal.json"
        before = journal.read_bytes()
        with self.assertRaisesRegex(ValueError, "目录已变化"), self.open():
            pass
        self.assertEqual(journal.read_bytes(), before)
        for child in self.desktop.iterdir():
            child.rename(saved / child.name)
        self.desktop.rmdir()
        saved.rename(self.desktop)
        with self.open() as lab:
            self.assertTrue(lab.recover())
            self.assertEqual(lab.current(), self.seed)

    def test_binding_tampering_and_concurrent_access_block_before_execution(self):
        with self.open() as lab:
            with self.assertRaisesRegex(ValueError, "另一个"), self.open():
                pass
            engine = Installer(lab, lambda: self.v2, lambda image: None)
            plan = engine.plan("upgrade")
            (self.work / "original.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "绑定记录"):
                engine.execute("upgrade", plan["confirmation"])
            self.assertEqual(lab.current(), self.seed)

    def test_failed_uninstall_rolls_back_to_new_version(self):
        self.act("upgrade", self.v2)
        with self.open() as lab:
            def reject(_):
                raise RuntimeError("rejected")

            engine = Installer(lab, lambda: None, reject)
            with self.assertRaisesRegex(RuntimeError, "rejected"):
                engine.execute("uninstall", engine.plan("uninstall")["confirmation"])
        with self.open() as lab:
            self.assertNotIn("pending", lab.check())
            self.assertEqual(lab.current(), self.v2)


if __name__ == "__main__":
    unittest.main()
