"""No live host access. Review synthetic observations and temporary service files."""
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lifecycle import InterruptedTrial, snapshot
import service_plan as p
from service_trial import ServiceTrial, rehearse
from test_full import DEVICE
from test_migration import fixture


class ServicePlanTests(unittest.TestCase):
    def test_route_and_names(self):
        files, hashes = p.render(DEVICE)
        self.assertEqual(tuple(files), p.ORDER)
        self.assertEqual(set(hashes["services"]), set(files))
        self.assertEqual(len(files), 7)
        for old, new in p.PAIRS.items():
            unit = files[p.SYSTEM + "/" + new].decode()
            self.assertNotIn(p.SYSTEM + "/" + old, files)
            self.assertNotIn(p.boot.SOCKET, unit)
            self.assertIn("ConditionPathExists=" + p.slots.BASE + "/active\n", unit)
            if new == p.TV:
                self.assertIn("Requires=" + p.SOCKET + "\nAfter=" + p.SOCKET, unit)
            if old in p.DROPS:
                self.assertIn("ConditionPathExists=!" + p.slots.BASE + "/active",
                              files[p.DROPS[old]].decode())
        self.assertEqual(p.WORKER, p.SOCKET.removesuffix(".socket") + "@.service")

    def test_reject_template_drift(self):
        files, entry = p.slots.build(DEVICE)
        entry["units"][p.boot.SOCKET] += b"ListenStream=1234\n"
        with patch.object(p.slots, "build", return_value=(files, entry)), self.assertRaises(ValueError):
            p.render(DEVICE)

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.doc = fixture()
        self.report = dict(model="matched", blockers=[], differences=[], status="review")
        stack.enter_context(patch.object(p.m, "check_host", return_value="matched"))
        self.observe = stack.enter_context(patch.object(p.previous, "observe",
                                                        return_value=(DEVICE, {"boot": "sensitive"})))
        self.review = stack.enter_context(patch.object(p.m, "review", return_value=self.report))
        self.stamp = stack.enter_context(patch.object(p, "service_evidence", return_value="a"))

    def test_review_cannot_authorize_or_leak(self):
        first = p.preview(self.doc)
        self.assertFalse(first["compared"])
        second = p.preview(self.doc, first["service_digest"])
        self.assertTrue(second["compared"])
        self.assertFalse(second["installation_allowed"])
        self.assertFalse(second["bootstrap_ready"])
        self.assertEqual(len(second["additions"]), 7)
        for needle in ("sensitive", DEVICE.sink, DEVICE.drm, "private fixture", "ExecStart"):
            self.assertNotIn(needle, json.dumps(second))

    def test_digest_bound_to_source_portal_and_host(self):
        key = p.preview(self.doc)["service_digest"]
        with self.assertRaisesRegex(ValueError, "作废"):
            p.preview(self.doc, key, portal="127.0.0.1")
        self.stamp.return_value = "b"
        with self.assertRaisesRegex(ValueError, "作废"):
            p.preview(self.doc, key)
        self.stamp.return_value = "a"
        self.doc["files"][p.SYSTEM + "/" + p.boot.TV][0] = "a" * 64
        with self.assertRaisesRegex(ValueError, "作废"):
            p.preview(self.doc, key)

    def test_do_not_accept_changed_evidence(self):
        self.stamp.side_effect = ["a", "b"]
        with self.assertRaisesRegex(ValueError, "发生变化"):
            p.preview(self.doc)

    def test_blocked_legacy_group_is_not_cleared(self):
        self.report.update(status="blocked", blockers=[p.m.PRESERVE_GROUP])
        result = p.preview(self.doc)
        self.assertEqual(result["review"]["status"], "blocked")
        self.assertFalse(result["installation_allowed"])
        self.report["blockers"].append("another")
        self.assertNotIn("service_digest", p.preview(self.doc))
        with self.assertRaisesRegex(ValueError, "阻断"):
            p.preview(self.doc, result["service_digest"])


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.clear = stack.enter_context(patch.object(p.m.f, "unit_clear", return_value=True))
        self.meta = stack.enter_context(patch.object(p.m.b, "metadata", return_value={"kind": "missing"}))
        self.props = dict(Accept="yes", Listen=p.m.SOCKET + " (SequentialPacket)", NConnections="0")
        stack.enter_context(patch.object(p.m, "unit_properties", return_value=self.props))

    def test_conflicts(self):
        self.clear.return_value = False
        with self.assertRaisesRegex(ValueError, "冲突"):
            p.service_evidence()
        self.clear.return_value = True
        self.meta.return_value = {"kind": "unknown"}
        with self.assertRaisesRegex(ValueError, "目录"):
            p.service_evidence()

    def test_wrong_or_busy_listener(self):
        for key, value in (("Accept", "no"), ("Listen", "/other (SequentialPacket)"),
                           ("NConnections", "1"), ("NConnections", None)):
            with patch.dict(self.props, {key: value}), self.assertRaisesRegex(ValueError, "监听"):
                p.service_evidence()

    def test_socket_and_original_metadata(self):
        @contextmanager
        def parent(path):
            yield 12, path

        def lookup(name, dir_fd, follow_symlinks):
            self.assertEqual(dir_fd, 12)
            self.assertFalse(follow_symlinks)
            sock = name == p.m.SOCKET
            mode = stat.S_IFSOCK | 0o600 if sock else stat.S_IFREG | 0o644
            return os.stat_result((mode, 1, 2, 1, os.geteuid() if sock else 0, 0, 0, 0, 0, 0))

        with patch.object(p.m.b, "parent_fd", parent), patch.object(p.os, "stat", side_effect=lookup):
            self.assertEqual(len(p.service_evidence()), 64)
            self.assertEqual(self.clear.call_count, 5)


class ServiceFileTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.trial = ServiceTrial(self.work, DEVICE, True)

    def test_every_checkpoint(self):
        self.assertEqual(rehearse(), 14)

    def test_foreign_link_prevents_partial_restore(self):
        with self.assertRaises(InterruptedTrial):
            self.trial.switch(True, 7)
        path = self.trial.path(p.ORDER[-2])
        path.unlink()
        path.symlink_to("../foreign.service")
        with self.assertRaisesRegex(ValueError, "链接冲突"):
            self.trial.recover()
        self.assertTrue(self.trial.path(p.ORDER[-1]).is_symlink())
        self.assertEqual(os.readlink(path), "../foreign.service")
        self.assertIn("pending", self.trial.state())

    def test_active_candidate_prevents_cleanup(self):
        self.trial.switch(True)
        selector = self.trial.root / p.slots.BASE.lstrip("/") / "active"
        selector.parent.mkdir(parents=True)
        selector.touch()
        with self.assertRaisesRegex(ValueError, "恢复原版"):
            self.trial.switch(False)
        self.assertTrue(self.trial.path(p.ORDER[-1]).is_symlink())

    def test_empty_or_foreign_drop_directory(self):
        directory = self.trial.path(next(iter(self.trial.directories)))
        directory.mkdir(mode=0o755)
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.trial.switch(True)
        other = directory / "foreign.conf"
        other.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "未知"):
            self.trial.switch(True)
        self.assertEqual(other.read_bytes(), b"keep")

    def test_recovery_itself_interrupted(self):
        for install in (True, False):
            with self.assertRaises(InterruptedTrial):
                self.trial.switch(install, 7)
            change = self.trial._change

            def interrupted(*args):
                change(*args)
                raise InterruptedTrial()

            with patch.object(self.trial, "_change", interrupted), self.assertRaises(InterruptedTrial):
                self.trial.recover()
            self.trial = ServiceTrial(self.work, DEVICE)
            self.assertTrue(self.trial.recover())
            self.assertEqual(self.trial.current(), snapshot({}) if install else self.trial.target)
            self.assertTrue(self.trial.switch(install))

    def test_unexpected_file_is_not_overwritten(self):
        path = self.trial.path(p.ORDER[0])
        path.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            self.trial.switch(True)
        self.assertEqual(path.read_bytes(), b"unrelated")
        self.assertNotIn("pending", self.trial.state())


if __name__ == "__main__":
    unittest.main()
