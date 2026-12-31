"""Synthetic host evidence only. Do not contact a live NAS."""
import json
from io import BytesIO
import os
from contextlib import contextmanager
import unittest
from unittest.mock import patch

import migration_preview as p
from test_migration import fixture


class ObservationTests(unittest.TestCase):
    def test_os_metadata_is_data_not_a_firmware_decision(self):
        for value, hint in [('VERSION_ID="2.3.4"', "2.3.4"), ("", None),
                            ("VERSION_ID=local-build", None), ("VERSION_ID='2.3", None)]:
            raw = ("ID=zos\n" + value + "\nNAME=fixture").encode()
            with patch.object(p.Path, "open", return_value=BytesIO(raw)):
                self.assertEqual(p.release_evidence(), dict(record=p.digest(raw), version=hint, zos=None))
        for raw in [b"", b"ID=zos\nID=other", b"ID=other", b"ID=zos\nVERSION_ID=1\nVERSION_ID=2",
                    b"ID=zos\n" + b"x" * 16384, b"ID=zos\n\0"]:
            with patch.object(p.Path, "open", return_value=BytesIO(raw)), self.assertRaises(ValueError):
                p.release_evidence()

    def test_zos_build_is_distinct_and_preserves_leading_zeros(self):
        for value, expected in [('"V1.0.0440048"', "V1.0.0440048"), ("1.2.003", "1.2.003"),
                                ("'V1.2.3\"", None), ("$(echo 1.2.3)", None), ("V2.1.3-private", None)]:
            raw = ('ID="zos"\nVERSION_ID="zos"\nZOS_VERSION=' + value + '\n').encode()
            with patch.object(p.Path, "open", return_value=BytesIO(raw)):
                self.assertEqual(p.release_evidence(), dict(record=p.digest(raw), version=None, zos=expected))
        raw = b"ID=zos\nZOS_VERSION=1.2.3\nZOS_VERSION=1.2.3"
        with patch.object(p.Path, "open", return_value=BytesIO(raw)), self.assertRaises(ValueError):
            p.release_evidence()

    def test_identity_without_reading_profiles(self):
        @contextmanager
        def parent(path):
            self.assertIn(path, (*p.f.DIRECTORIES, p.f.UNITS))
            yield 42, path

        def inspect(path, *, dir_fd, follow_symlinks):
            self.assertEqual(dir_fd, 42)
            self.assertFalse(follow_symlinks)
            uid = 101 if path == p.f.TV else 0
            mode = p.f.DIRECTORIES.get(path, unit_mode)
            return os.stat_result((0o40000 | mode, 12, 13, 1, uid, 0, 0, 0, 0, 0))

        unit_mode = 0o755
        with patch.object(p, "release_evidence", return_value={}), \
                patch.object(p.boot_review, "observe", return_value={}), \
                patch.object(p.m.b, "parent_fd", side_effect=parent), patch("os.stat", side_effect=inspect), \
                patch.object(p.Path, "is_file", return_value=True), patch("os.access", return_value=True), \
                patch.object(p.m.b, "query", return_value="1 hdmi-fixture"), \
                patch.object(p.f, "connected_drm", return_value="/sys/class/drm/card1-HDMI-A-1/status"), \
                patch.object(p.Path, "read_text", return_value="11111111-1111-1111-1111-111111111111"), \
                patch.object(p.platform, "release", return_value="fixture"), patch.object(p, "service_epoch", return_value={}):
            dev, evidence = p.observe()
            self.assertEqual(dev.sink, "hdmi-fixture")
            self.assertEqual(evidence["directories"][p.f.TV], [13, 12, 101, 0, 0o700])
            unit_mode = 0o775
            with self.assertRaisesRegex(ValueError, "目录不可信"):
                p.observe()


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.doc = fixture()
        self.device = p.f.Device(101, 102, ":0", p.f.CHROME[0], "hdmi-private", "/sys/class/drm/card1-HDMI-A-1/status")
        self.evidence = dict(boot="private-boot", directories={"tv": [1, 2]}, services={"accepted": "0"},
                             boot_layout=dict(order=dict(after_basic_cycle=True, after_sysinit_cycle=False),
                                              storage=dict(overlay=True, backing="ext4", binding="private-storage"),
                                              paths="private-paths", units="private-units"),
                             release=dict(version="2.3", zos="V1.0.0440048", record="private-record"))
        self.report = dict(status="blocked", model="hint", differences={}, blockers=[p.m.PRESERVE_GROUP],
                           installation_allowed=False)
        for obj, name, value in [(p.m, "check_host", "hint"), (p.m, "review", self.report),
                                 (p, "observe", (self.device, self.evidence))]:
            mock = patch.object(obj, name, return_value=value)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def test_boot_layout_is_bound_but_not_disclosed(self):
        result = p.preview(self.doc)
        self.assertFalse(result["boot_layout"]["installation_allowed"])
        self.assertNotIn("private-", json.dumps(result))
        layout = self.evidence["boot_layout"]
        for change in [dict(paths="new"), dict(units="new"),
                       dict(storage=dict(layout["storage"], binding="new"))]:
            self.observe.return_value = self.device, dict(self.evidence, boot_layout=dict(layout, **change))
            with self.assertRaisesRegex(ValueError, "作废"):
                p.preview(self.doc, result["preview_digest"])

    def test_same_displayed_version_changed_build_voids_preview(self):
        result = p.preview(self.doc)
        self.assertEqual(result["os_version_hint"], "2.3")
        self.assertEqual(result["zos_version_hint"], "V1.0.0440048")
        self.assertFalse(result["firmware_verified"])
        self.assertNotIn("private-record", json.dumps(result))
        self.evidence["release"]["record"] = "changed"
        with self.assertRaisesRegex(ValueError, "作废"):
            p.preview(self.doc, result["preview_digest"])

    def test_historical_group_is_only_described_never_cleared(self):
        result = p.preview(self.doc)
        self.assertFalse(result["installation_allowed"])
        self.assertEqual(result["review"]["status"], "blocked")
        self.assertEqual(result["review"]["blockers"], [p.m.PRESERVE_GROUP])
        self.assertTrue(result["preserve_desktop_group"])
        self.assertEqual(result["unchanged"], 1)
        self.assertEqual(len(result["replacements"]), 19)
        self.assertFalse(any(r["path"].endswith(".zip") for r in result["replacements"]))
        self.assertNotIn("private", json.dumps(result))
        self.assertTrue(p.preview(self.doc, result["preview_digest"])["compared"])

    def test_reject_wrong_host_before_observing(self):
        self.check_host.side_effect = ValueError("wrong platform")
        with self.assertRaises(ValueError):
            p.preview(self.doc)
        self.observe.assert_not_called()

    def test_no_digest_on_other_blockers(self):
        for diff, reasons in [({"file": "changed"}, []), ({}, [p.m.PRESERVE_GROUP, "busy"])]:
            self.report.update(differences=diff, blockers=reasons)
            with patch.object(p.f, "render", side_effect=AssertionError):
                self.assertNotIn("preview_digest", p.preview(self.doc, "a"*64))

    def test_recheck_changed_file_or_accepted_session(self):
        self.review.side_effect = [self.report, dict(self.report, differences={"file": "changed"})]
        with self.assertRaisesRegex(ValueError, "核对期间"):
            p.preview(self.doc)
        self.review.side_effect = None
        self.observe.side_effect = [(self.device, self.evidence),
                                    (self.device, dict(self.evidence, services={"accepted": "1"}))]
        with self.assertRaisesRegex(ValueError, "核对期间"):
            p.preview(self.doc)

    def test_digest_binds_inputs_without_exposing_them(self):
        key = p.preview(self.doc)["preview_digest"]
        for change in [dict(boot="next"), dict(directories={"tv": [1, 3]}), dict(services={"accepted": "1"})]:
            self.observe.return_value = self.device, dict(self.evidence, **change)
            with self.assertRaisesRegex(ValueError, "作废"):
                p.preview(self.doc, key)
        self.observe.return_value = self.device, self.evidence
        original = p.f.source
        with patch.object(p.f, "source") as read:
            read.side_effect = lambda name: original(name) + (b"\n" if name == "desktop.py" else b"")
            with self.assertRaisesRegex(ValueError, "作废"):
                p.preview(self.doc, key)
        self.doc["files"][p.f.TV + "/lunar150.zip"][0] = "f"*64
        with self.assertRaisesRegex(ValueError, "作废"):
            p.preview(self.doc, key)

    def test_no_new_files_or_unit_removal(self):
        for payload, enabled in [({}, list(p.m.b.UNITS)), ({"/tmp/other": b"bad"}, [])]:
            with patch.object(p.f, "render", return_value=(payload, enabled)), self.assertRaises(ValueError):
                p.preview(self.doc)

    def test_service_epoch_requires_unambiguous_live_values(self):
        live = "InvocationID=" + "a"*32 + "\nSubState="
        socket = live + "listening\nNConnections=0\nNAccepted=21\n"
        for raw in [socket, None, socket + "NAccepted=21\n", socket.replace("=0", "=1"),
                    socket.replace("21", "?"), socket.replace("listening", "failed")]:
            with patch.object(p.m.b, "query", side_effect=[live + "running\n", raw]):
                if raw == socket:
                    self.assertEqual(p.service_epoch()["hdmi-player.socket"]["NAccepted"], "21")
                else:
                    with self.assertRaises(ValueError):
                        p.service_epoch()

    def test_portal_is_explicit_and_bound(self):
        first = p.preview(self.doc)
        second = p.preview(self.doc, portal="127.0.0.1")
        self.assertFalse(first["portal_configured"])
        self.assertTrue(second["portal_configured"])
        self.assertNotIn("127.0.0.1", json.dumps(second))
        with self.assertRaisesRegex(ValueError, "作废"):
            p.preview(self.doc, first["preview_digest"], portal="127.0.0.1")
        with self.assertRaises(ValueError):
            p.preview(self.doc, portal="8.8.8.8")

    def test_invalid_confirmation_and_duplicate_keys(self):
        with self.assertRaises(ValueError):
            p.preview(self.doc, "invalid")
        self.observe.assert_not_called()
        with self.assertRaises(ValueError):
            json.loads('{"files": {}, "files": {}}', object_pairs_hook=p.unique_keys)
