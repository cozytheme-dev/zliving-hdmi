"""Service models only; real file transactions, locks, IPC and process death."""
import os
import base64
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from lifecycle import digest, encode, InterruptedTrial
from recovery import sample
from switch_lab import Probes, SwitchLab


class SwitchTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, HOME=home.name)
        env.start()
        self.addCleanup(env.stop)
        self.old, self.new = sample(False), sample(True)
        self.baseline = digest(encode(self.old))
        self.target = digest(encode(self.new))
        self.probes = Probes(self.baseline)
        with SwitchLab(self.probes, seed=self.old) as lab:
            self.anchor = lab.migration_anchor
            self.original = lab.check()
            self.marker = lab.path("/var/lib/hdmi-tv") / "private-data"
            self.marker.write_bytes(b"untouched")
            self.inode = self.marker.stat().st_ino

    def tearDown(self):
        self.assertEqual(self.marker.read_bytes(), b"untouched")
        self.assertEqual(self.marker.stat().st_ino, self.inode)

    def open(self):
        return SwitchLab(self.probes, anchor=self.anchor)

    def run_switch(self, lab, answer=b"Y", action="upgrade", approval=None, during=None):
        release = lambda: self.new
        if approval is None:
            approval = lab.review(action, release)["approval"]
        left, right = socket.socketpair()
        with left, right:
            def respond():
                if right.recv(1) == b"?" and answer is not None:
                    if during:
                        during()
                    right.sendall(answer)

            worker = threading.Thread(target=respond)
            worker.start()
            try:
                return lab.switch(action, release, approval, left, 2 if answer else 0.03)
            finally:
                left.close()
                worker.join(3)
                self.assertFalse(worker.is_alive())

    def restored(self, lab):
        self.assertEqual(lab.check(), self.original)
        self.probes.check(self.baseline, idle=False)

    def test_upgrade_noop_uninstall(self):
        with self.open() as lab:
            self.assertTrue(self.run_switch(lab))
            self.probes.check(self.target)
            events = ["desktop-", "socket-", "socket+", "desktop+"]
            self.assertEqual(self.probes.events, events)
            self.assertFalse(self.run_switch(lab))
            self.assertEqual(self.probes.events, events)
            self.assertTrue(self.run_switch(lab, action="uninstall"))
            self.assertEqual(self.probes.events, events * 2)
            self.assertEqual(lab.check()["current"], self.baseline)
            self.probes.check(self.baseline)

    def test_two_upgrades_failed_uninstall_rollback_then_restore(self):
        with self.open() as lab:
            self.assertTrue(self.run_switch(lab))
            key = "/var/lib/hdmi-tv/desktop.py"
            self.new["files"][key] = base64.b64encode(lab._bytes(self.new, key) + b"\n").decode()
            latest = digest(encode(self.new))
            self.assertTrue(self.run_switch(lab))
            with self.assertRaises(TimeoutError):
                self.run_switch(lab, None, "uninstall")
            self.probes.check(latest)
            self.assertEqual(lab.check()["previous"], self.target)
            self.assertTrue(self.run_switch(lab, action="rollback"))
            self.probes.check(self.target)
            self.assertTrue(self.run_switch(lab, action="uninstall"))
            self.probes.check(self.baseline)

    def test_reject_busy_unknown_or_stale_review(self):
        with self.open() as lab:
            approval = lab.review("upgrade", lambda: self.new)["approval"]
            self.probes.accepted += 1
            with self.assertRaisesRegex(ValueError, "需复核"):
                self.run_switch(lab, approval=approval)
            for count in [1, None, False, -1]:
                self.probes.connections = count
                with self.assertRaises(ValueError):
                    self.run_switch(lab)
            self.assertEqual(self.probes.events, [])
            self.assertEqual(lab.check(), self.original)

    def test_late_player_preserved_before_any_file_write(self):
        p = self.probes
        stop = p.stop_desktop
        with self.open() as lab:
            def join():
                self.assertEqual(lab.check()["pending"]["attempted"], [])
                stop()
                p.connections = p.accepted = 1
            with patch.object(p, "stop_desktop", join), self.assertRaisesRegex(ValueError, "新连接"):
                self.run_switch(lab)
            self.restored(lab)
            self.assertEqual(p.events, ["desktop-", "desktop+"])
            self.assertEqual(p.connections, 1)

    def test_timeout_rejection_and_early_answer(self):
        with self.open() as lab:
            for answer, error in [(None, TimeoutError), (b"N", ValueError)]:
                with self.assertRaises(error):
                    self.run_switch(lab, answer)
                self.restored(lab)
            approval = lab.review("upgrade", lambda: self.new)["approval"]
            left, right = socket.socketpair()
            with left, right, self.assertRaisesRegex(ValueError, "过早"):
                right.sendall(b"Y")
                lab.switch("upgrade", lambda: self.new, approval, left, 1)
            self.restored(lab)

    def test_service_changed_during_acceptance(self):
        with self.open() as lab:
            with self.assertRaisesRegex(ValueError, "验收期间"):
                self.run_switch(lab, during=lambda: setattr(self.probes, "epoch", 91))
            self.restored(lab)

    def test_busy_candidate_defers_recovery(self):
        with self.open() as lab:
            def join():
                self.probes.accepted = self.probes.connections = 1
            with self.assertRaisesRegex(ValueError, "保留恢复日志"):
                self.run_switch(lab, answer=b"N", during=join)
            self.assertIn("pending", lab.check())
            self.probes.check(self.target, idle=False)
            self.assertEqual(self.probes.connections, 1)
        self.probes.connections = 0
        with self.open() as lab:
            self.assertTrue(lab.recover())
            self.restored(lab)

    def test_interrupted_before_first_write(self):
        with self.open() as lab:
            with patch.object(self.probes, "stop_listener", side_effect=InterruptedTrial), \
                    self.assertRaises(InterruptedTrial):
                self.run_switch(lab)
            self.assertEqual(lab.check()["pending"]["attempted"], [])
        with self.open() as lab:
            self.assertTrue(lab.recover())
            self.restored(lab)

    def test_failed_restart_retains_journal_across_reopen(self):
        with self.open() as lab:
            with patch.object(self.probes, "start_desktop", side_effect=RuntimeError("offline")), \
                    self.assertRaisesRegex(RuntimeError, "offline"):
                self.run_switch(lab)
            self.assertIn("pending", lab.check())
        with self.open() as lab:
            self.assertTrue(lab.recover())
            self.restored(lab)

    def test_death_while_waiting_for_acceptance(self):
        child = """import socket,sys
from recovery import sample
from switch_lab import Probes,SwitchLab
channel=socket.socket(fileno=int(sys.argv[1]))
with SwitchLab(Probes(sys.argv[2]),anchor=sys.argv[3]) as lab:
    release=lambda:sample(True)
    approval=lab.review('upgrade',release)['approval']
    lab.switch('upgrade',release,approval,channel,15)
"""
        left, right = socket.socketpair()
        with left, right, subprocess.Popen(
                [sys.executable, "-B", "-c", child, str(right.fileno()), self.baseline, self.anchor],
                cwd=Path(__file__).parent, pass_fds=(right.fileno(),)) as process:
            right.close()
            left.settimeout(8)
            try:
                self.assertEqual(left.recv(1), b"?")
                with self.assertRaisesRegex(ValueError, "另一个演练进程"):
                    with self.open():
                        self.fail("lock not exclusive")
            finally:
                if process.poll() is None:
                    process.kill()
                self.assertEqual(process.wait(timeout=5), -signal.SIGKILL)
        self.probes = Probes(None)
        with self.open() as lab:
            self.assertEqual(lab.check()["pending"]["target"], self.target)
            self.assertTrue(lab.recover())
            self.assertFalse(lab.recover())
            self.restored(lab)


if __name__ == "__main__":
    unittest.main()
