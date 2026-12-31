"""Offline packaging and administrator boundaries. No real unit or credential access."""
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import build_manager
import deployment as d
from lifecycle import snapshot
from test_full import DEVICE
from test_migration import fixture
import zmanage as cli


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.site = d.Site(dict(device=vars(DEVICE), portal="127.0.0.1"))
        self.job = d.Deployment(self.site)

    def test_layout_and_early_order(self):
        paths = tuple(self.job.files)
        self.assertEqual(len(paths), 11)
        self.assertEqual(paths[4:], d.plan.ORDER)
        self.assertTrue(paths[0].endswith(self.site.gate))
        self.assertIn(b"DefaultDependencies=no\nAfter=sysinit.target", self.job.files[paths[0]])
        for path in paths[:3]:
            self.assertNotIn(b"/var/lib/hdmi-tv", self.job.files[path])
        self.assertIn(b"OnFailure=zliving-stop.service", self.job.files[paths[2]])
        self.assertEqual(len(self.job.links), 3)
        for unit in self.site.old:
            self.assertNotIn(str(self.site.system / unit), self.job.files)
        self.assertIn(b"ZLiving.health/1", self.job.program["player.py"])

    def test_zipapp_reproducible_offline(self):
        raw = build_manager.build()
        self.assertEqual(raw, build_manager.build())
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertIsNone(z.testzip())
            self.assertNotIn("approval.json", z.namelist())
            self.assertNotIn("lunar150.zip", z.namelist())
            self.assertTrue(all(not n.startswith(("/", "test_")) for n in z.namelist()))
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            path = build_manager.save(dest, raw)
            def invoke(*args):
                return subprocess.run([sys.executable, "-IB", str(path), *args],
                                      capture_output=True, cwd=dest, text=True, timeout=10)
            test = invoke("self-test")
            self.assertEqual(test.returncode, 0, test.stderr)
            self.assertEqual(json.loads(test.stdout), dict(checkpoints=14, host_changes=False, calendar=False))
            for args in (("install",), ("status",), ("gate",), ("post",), ("recover",),
                         ("self-test", "--confirm", "bad"), ("preview", "--confirm", "bad")):
                self.assertNotEqual(invoke(*args).returncode, 0)
            self.assertEqual(len(list(dest.iterdir())), 2)
            path.write_bytes(b"keep")
            with self.assertRaises(ValueError):
                build_manager.save(dest, raw)
            self.assertEqual(path.read_bytes(), b"keep")

    def test_approval_requires_explicit_review(self):
        receipt = dict(legacy=fixture(), portal="", digest="a"*64, zos="fixture", persistence_verified=True,
                       window_verified=True, backup_verified=True)
        with patch.object(cli.p.previous, "release_evidence", return_value=dict(zos="fixture")):
            cli.policy(receipt)
            for name in ("persistence_verified", "window_verified", "backup_verified", "zos", "extra"):
                with self.assertRaises(ValueError):
                    cli.policy(dict(receipt, **{name: 1}))

    def test_retained_review_is_distinct(self):
        report = dict(model="matched", differences={}, status="review", blockers=[])
        with patch.object(cli.p.m, "check_host", return_value="matched"), \
                patch.object(cli.p.m, "review", return_value=report), \
                patch.object(cli.p.previous, "observe", return_value=(DEVICE, {})), \
                patch.object(cli.p, "service_evidence", return_value="fixture"):
            first = cli.p.preview(fixture())["service_digest"]
            with self.assertRaisesRegex(ValueError, "作废"):
                cli.p.preview(fixture(), first, retained=True)

    def test_reject_even_if_only_legacy_group(self):
        request = dict(legacy=fixture(), portal="", action="install", digest="1"*64, retained=False)
        with patch.object(cli.p, "preview", return_value=dict(compared=True, review=dict(status="blocked"))), \
                self.assertRaisesRegex(ValueError, "阻断"):
            cli.observe(request)

    def test_confirmation_requires_live_tty_response(self):
        with patch.object(cli.sys, "stdin") as tty, patch.object(cli.termios, "tcflush"), \
                patch.object(cli.select, "select") as wait, patch.object(cli.os, "read") as read, \
                patch("builtins.print"):
            tty.fileno.return_value = 5
            wait.return_value = ([], [], [])
            self.assertFalse(cli.acceptance())
            read.assert_not_called()
            wait.return_value = ([5], [], [])
            for data in (b"", b"no\n", b"YES\n", b"YES\nYES\n"):
                read.return_value = data
                self.assertEqual(cli.acceptance(), data == b"YES\n")
            old = signal.getsignal(signal.SIGHUP)
            wait.side_effect = lambda *args: signal.getsignal(signal.SIGHUP)(signal.SIGHUP, None)
            with self.assertRaisesRegex(ValueError, "中断"):
                cli.acceptance()
            self.assertEqual(signal.getsignal(signal.SIGHUP), old)

    def test_busy_prevents_all_actions(self):
        with patch.object(self.job, "status", return_value={}), patch.object(self.site, "idle", return_value=False), \
                patch.object(self.job, "units", side_effect=AssertionError):
            for action in cli.ACTIONS:
                with self.assertRaisesRegex(ValueError, "忙"):
                    self.job.perform(action, lambda: True)

    def test_incomplete_config_blocks_new_selector(self):
        with patch.object(self.job, "store") as context, patch.object(self.job, "units") as units, \
                patch.object(self.job, "verify", return_value="valid"), \
                patch.object(d.handoff, "early", side_effect=AssertionError):
            units.return_value.check.return_value = dict(pending={})
            context.return_value.__enter__.return_value.current.return_value = snapshot({"/active": b"1" * 64})
            with self.assertRaisesRegex(ValueError, "不完整"):
                self.job.startup("gate")

    def test_block_inconsistent_status(self):
        with patch.object(self.job, "verify"), patch.object(self.job, "store") as context, \
                patch.object(self.job, "units") as units, patch.object(self.site, "running") as running:
            store = context.return_value.__enter__.return_value
            store.check.return_value = dict(current="current", previous=None)
            units.return_value.check.return_value = {}
            store.current.return_value = snapshot({})
            units.return_value.current.return_value = snapshot({})
            running.return_value = True
            self.assertFalse(self.job.status()["recovery_required"])
            running.return_value = False
            self.assertTrue(self.job.status()["recovery_required"])
            running.return_value = True
            units.return_value.current.return_value = snapshot(self.job.files)
            self.assertTrue(self.job.status()["recovery_required"])

    def test_no_arbitrary_unit_target(self):
        unit = d.LiveUnits.__new__(d.LiveUnits)
        unit.allowed = {"../etc", "/other", "/etc/systemd/system/../escape"}
        unit.directories = {}
        for name in (*unit.allowed, "/etc/systemd/system/foreign.service"):
            with self.assertRaises(ValueError):
                unit.path(name)


if __name__ == "__main__":
    unittest.main()
