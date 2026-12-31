import unittest
from unittest.mock import Mock

import full
from installer import Installer
from lifecycle import InterruptedTrial, Trial, snapshot


class InstallerTests(unittest.TestCase):
    def setUp(self):
        trial = Trial(full.ALLOWED, full.DIRECTORIES)
        self.store = trial.__enter__()
        self.addCleanup(trial.__exit__)
        self.release = full.simulated_release(full.Options(True, True, True))
        self.previous = full.snapshot({n: self.store._bytes(self.release, n) + b"\n"
                                      for n in self.release["files"]},
                                      self.release["active"], self.release["enabled"])
        self.accept = Mock()
        self.engine = Installer(self.store, lambda: self.release, self.accept)

    def apply(self, name):
        return self.engine.execute(name, self.engine.plan(name)["confirmation"])

    def test_review_is_read_only_and_not_transferable(self):
        before = self.store.journal.read_bytes()
        plan = self.engine.plan("install")
        self.assertEqual(len(plan["files"]), 19)
        self.release = self.previous
        with self.assertRaises(ValueError):
            self.engine.execute("install", plan["confirmation"])
        self.assertEqual(self.store.journal.read_bytes(), before)
        self.assertTrue(self.apply("install"))
        with self.assertRaises(ValueError):
            self.engine.execute("uninstall", self.engine.plan("upgrade")["confirmation"])
        self.assertFalse(self.apply("upgrade"))
        self.accept.assert_called_once()

    def test_reject_invalid_transitions_and_component_changes(self):
        for action in ["uninstall", "upgrade", "rollback", "overwrite"]:
            with self.assertRaises(ValueError):
                self.engine.plan(action)
        self.apply("install")
        self.release = full.simulated_release(full.Options())
        for action in ["install", "upgrade", "rollback"]:
            with self.assertRaises(ValueError):
                self.engine.plan(action)

    def test_rollback_and_uninstall_preserve_unknown_files(self):
        self.store.apply(self.previous)
        user = self.store.path(full.TV) / "preferences"
        user.write_bytes(b"unchanged")
        self.assertTrue(self.apply("upgrade"))
        self.assertTrue(self.apply("rollback"))
        self.assertEqual(self.store.current(), self.previous)
        self.apply("uninstall")
        self.assertEqual(self.store.current(), snapshot({}))
        self.assertEqual(user.read_bytes(), b"unchanged")

    def test_external_edit_and_pending_transaction_block_execution(self):
        self.store.apply(self.previous)
        key = self.engine.plan("uninstall")["confirmation"]
        with self.assertRaises(InterruptedTrial):
            self.store.apply(self.release, interrupt_after=1)
        with self.assertRaisesRegex(ValueError, "未完成"):
            self.engine.execute("uninstall", key)
        self.store.recover()
        path = self.store.path(full.TV + "/desktop.py")
        path.write_bytes(b"external")
        with self.assertRaisesRegex(ValueError, "外部修改"):
            self.engine.execute("uninstall", key)
        self.assertEqual(path.read_bytes(), b"external")

    def test_failed_activation_restores_committed_version(self):
        self.store.apply(self.previous)
        before = self.store.check()
        self.accept.side_effect = RuntimeError("rejected")
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            self.apply("upgrade")
        self.assertEqual(self.store.check(), before)


if __name__ == "__main__":
    unittest.main()
