"""Exercise the adoption protocol without a service manager or elevated rights."""
from contextlib import ExitStack
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

import handoff
from installer import Installer
from lifecycle import InterruptedTrial, snapshot
import slots
from test_full import DEVICE


class HandoffTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(TemporaryDirectory())).resolve() / "program"
        self.base.mkdir(mode=0o755)
        self.store = stack.enter_context(slots.locked(
            self.base, initialize=True, stop=lambda: True, activate=lambda image: True))
        self.image = self.store.stage(slots.build(DEVICE)[0])
        self.server, self.client = socket.socketpair()
        stack.callback(self.server.close)
        stack.callback(self.client.close)
        self.client.settimeout(2)
        self.release = lambda: self.image
        self.approval = Installer(self.store, self.release, None).plan("install")["confirmation"]

    def interrupt(self):
        with self.assertRaises(InterruptedTrial):
            self.store.apply(self.image, interrupt_after=1)

    def early(self, inactive=True, boot="a"):
        return handoff.early(self.store, boot, "original", lambda: inactive)

    def change(self, idle=lambda: True, timeout=2):
        return handoff.change(self.store, "install", self.release, self.approval,
                              self.server, idle, timeout)

    def test_exclusive_routes(self):
        old, listener, service = handoff.routing(self.base, "gate.service", "new.socket")
        for unit in (old, listener, service):
            self.assertIn("Requires=gate.service\nAfter=gate.service\n", unit)
        self.assertIn(f"ConditionPathExists=!{self.base}/active\n", old)
        self.assertIn(f"ConditionPathExists={self.base}/active\n", listener)
        self.assertEqual(service, listener + "Requires=new.socket\nAfter=new.socket\n")

    def test_no_recovery_while_running(self):
        self.interrupt()
        before = self.store.journal.read_bytes()
        with self.assertRaises(ValueError):
            self.early(False)
        self.assertEqual(before, self.store.journal.read_bytes())
        self.assertTrue((self.base / "active").is_file())

    def test_deferred_commit_and_restart(self):
        self.interrupt()
        first = self.early()
        self.assertFalse((self.base / "active").exists())
        for boot, baseline, ok in (("b", "original", True), ("a", "changed", True),
                                   ("a", "original", False)):
            with self.assertRaises(ValueError):
                handoff.complete(self.store, boot, baseline, first, lambda image: ok)
            self.assertIn("pending", self.store.check())
        retry = self.early(boot="b")
        probe = lambda image: image == snapshot({})
        self.assertTrue(handoff.complete(self.store, "b", "original", retry, probe))
        self.assertNotIn("pending", self.store.check())
        self.assertFalse(handoff.complete(self.store, "a", "original", self.early(), probe))

    def test_selector_change_during_probe(self):
        self.interrupt()
        ready = self.early()

        def drift(image):
            (self.base / "active").write_bytes(b"unexpected")
            return True

        with self.assertRaises(ValueError):
            handoff.complete(self.store, "a", "original", ready, drift)
        self.assertIn("pending", self.store.state())

    def test_journal_change_during_probe(self):
        self.interrupt()
        ready = self.early()

        def drift(image):
            with self.store.journal.open("ab") as journal:
                journal.write(b" ")
            return True

        with self.assertRaises(ValueError):
            handoff.complete(self.store, "a", "original", ready, drift)
        self.assertIn("pending", self.store.state())

    def test_busy_and_invalid_deadline_do_not_write(self):
        saved = self.store.journal.read_bytes()
        for timeout in (float("nan"), 0, -1, 121, float("inf")):
            with self.assertRaises(ValueError):
                self.change(timeout=timeout)
        with self.assertRaises(ValueError):
            self.change(idle=lambda: False)
        self.assertEqual(saved, self.store.journal.read_bytes())

    def test_early_response_is_not_consent(self):
        self.client.sendall(b"Y")
        with self.assertRaisesRegex(ValueError, "过早"):
            self.change()
        self.assertEqual(self.store.current(), snapshot({}))
        self.assertNotIn("pending", self.store.check())

    def test_timeout_restores_original(self):
        with self.assertRaises(TimeoutError):
            self.change(timeout=0.03)
        self.assertEqual(self.client.recv(1), b"?")
        self.assertNotIn("pending", self.store.check())
        self.assertEqual(self.store.current(), snapshot({}))

    def reply(self, value):
        def respond():
            if self.client.recv(1) == b"?":
                self.client.sendall(value)
        thread = Thread(target=respond)
        thread.start()
        self.addCleanup(thread.join)

    def test_busy_after_confirmation(self):
        idle = iter([True, False])
        self.reply(b"Y")
        with self.assertRaisesRegex(ValueError, "状态变化"):
            self.change(idle=lambda: next(idle))
        self.assertNotIn("pending", self.store.check())
        self.assertEqual(self.store.current(), snapshot({}))

    def test_negative_response(self):
        self.reply(b"N")
        with self.assertRaisesRegex(ValueError, "未确认"):
            self.change()
        self.assertNotIn("pending", self.store.check())
        self.assertEqual(self.store.current(), snapshot({}))

    def test_confirm_candidate(self):
        self.reply(b"Y")
        self.assertTrue(self.change())
        self.assertEqual(self.store.current(), self.image)
        self.assertNotIn("pending", self.store.check())


if __name__ == "__main__":
    unittest.main()
