"""Offline tests with synthetic host evidence only."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import migration as m
from lifecycle import snapshot


def fixture():
    image = snapshot({path: b"private fixture" for path in m.f.ALLOWED})
    image["legacy_exec"] = [m.f.TV + "/browser.sh"]
    return m.manifest(image)


class MigrationTests(unittest.TestCase):
    def test_manifest_is_closed_and_has_no_file_contents(self):
        doc = fixture()
        self.assertNotIn("private fixture", json.dumps(doc))
        self.assertEqual(m.validate(doc)[m.f.TV + "/browser.sh"][1], "0700")
        for key, value in [("/tmp/extra", ["a"*64, "0600"]),
                           (m.f.TV + "/profile", ["a"*64, "0600"]),
                           (m.f.TV + "/desktop.py", ["?", "0600"]),
                           (m.f.TV + "/lunar150.zip", ["a"*64, "0700"]),
                           (m.f.UNITS + "/hdmi-tv.service", ["a"*64, "0700"])]:
            bad = fixture()
            bad["files"][key] = value
            with patch.object(m, "fingerprint", side_effect=AssertionError), self.assertRaises(ValueError):
                m.compare(bad)
        doc["files"].popitem()
        with self.assertRaises(ValueError):
            m.compare(doc)

    def test_regular_single_owner_file_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            file = root / "entry"
            file.write_bytes(b"known")
            file.chmod(0o600)
            uid, gid = os.geteuid(), os.getegid()
            self.assertEqual(m.fingerprint(str(file), uid, gid), [m.z.sha(b"known"), "0600"])
            for user, group in [(uid+1, gid), (uid, gid+1)]:
                with self.assertRaises(ValueError):
                    m.fingerprint(str(file), user, group)
            (root / "parent").symlink_to(root)
            (root / "link").symlink_to(file)
            os.mkfifo(root / "pipe")
            for name in ("parent/entry", "link", "pipe"):
                with self.assertRaises((OSError, ValueError)):
                    m.fingerprint(str(root / name), uid, gid)
            os.link(file, root / "other")
            with self.assertRaises(ValueError):
                m.fingerprint(str(file), uid, gid)

    def test_compare_uses_fixed_paths_and_distinct_owners(self):
        doc = fixture()
        seen = set()

        def inspect(path, uid, gid):
            self.assertIn(path, m.f.ALLOWED)
            self.assertEqual((uid, gid), (101, 102) if path.startswith(m.f.TV + "/") else (0, 0))
            seen.add(path)
            if path.endswith("desktop.py"):
                return ["b"*64, "0700"]
            if path.endswith("player.py"):
                raise PermissionError("private")
            return doc["files"][path]

        with patch.object(m, "fingerprint", side_effect=inspect), patch("os.geteuid", return_value=101), \
                patch("os.getegid", return_value=102):
            diff = m.compare(doc)
        self.assertEqual(seen, set(m.f.ALLOWED))
        self.assertEqual(len(diff), 2)
        self.assertEqual(diff[m.f.TV + "/desktop.py"], "内容、权限")
        self.assertNotIn("private", json.dumps(diff))

    def test_unit_overrides_stale_config_and_live_playback_block(self):
        unit = "hdmi-player.socket"
        good = ("ActiveState=active\nLoadState=loaded\nUnitFileState=enabled\n"
                "FragmentPath=/etc/systemd/system/hdmi-player.socket\n"
                "DropInPaths=\nNeedDaemonReload=no\nNConnections=0\n")
        with patch.object(m.b, "query", return_value=good) as query:
            self.assertTrue(all(ok for _, ok in m.unit_checks(unit)))
            self.assertEqual(query.call_args.args[3], "show")
        for raw in [None, good.replace("=0", "=1"), good.replace("NConnections=0", ""),
                    good.replace("enabled", "disabled"), good.replace("=no", "=yes"),
                    good.replace("DropInPaths=", "DropInPaths=/private/override"),
                    good.replace("/etc/", "/run/"), good + "NConnections=0\n"]:
            with patch.object(m.b, "query", return_value=raw):
                self.assertFalse(all(ok for _, ok in m.unit_checks(unit)))
        for count, reason in [("1", "仍有活动连接"), ("", "连接数未知"), ("invalid", "连接数未知")]:
            with patch.object(m.b, "query", return_value=good.replace("=0", "=" + count)):
                failures = [name for name, ok in m.unit_checks(unit) if not ok]
                self.assertEqual(len(failures), 1)
                self.assertIn(reason, failures[0])

    def test_reject_before_file_access(self):
        for system, uid, arch, model, hint in [("Darwin", 501, "x86_64", "matched", True),
                                              ("Linux", 0, "x86_64", "matched", True),
                                              ("Linux", 501, "arm64", "matched", True),
                                              ("Linux", 501, "x86_64", "conflict", True),
                                              ("Linux", 501, "x86_64", "unknown", False),
                                              ("Linux", 501, "x86_64", "matched", False)]:
            with patch("platform.system", return_value=system), patch("os.geteuid", return_value=uid), \
                    patch("platform.machine", return_value=arch), patch.object(m.z, "zos_hint", return_value=hint), \
                    patch.object(m.z, "model_evidence", return_value=model), \
                    patch.object(m, "host_checks", side_effect=AssertionError), \
                    patch.object(m, "compare", side_effect=AssertionError), self.assertRaises(ValueError):
                m.review(fixture())

    def test_household_checks_and_unknowns(self):
        @contextmanager
        def parent(path):
            self.assertIn(path, m.f.DIRECTORIES)
            yield 42, path

        tv_gid = 102

        def directory(path, **kwargs):
            self.assertEqual(kwargs, {"dir_fd": 42, "follow_symlinks": False})
            uid, gid = (101, tv_gid) if path == m.f.TV else (0, 0)
            return os.stat_result((0o40000 | m.f.DIRECTORIES[path], 0, 0, 1, uid, gid, 0, 0, 0, 0))

        entries = {m.SOCKET: dict(kind="socket", owner="self", mode="0600"),
                   m.LEGACY_CHROME: dict(kind="file", mode="0755"),
                   m.f.TV + "/profile": dict(kind="directory", owner="self")}
        outputs = [dict(size="1920x1080", hz=59.94, hdmi=True)]
        with patch("os.geteuid", return_value=101), patch("os.getegid", return_value=102), \
                patch.object(m.b, "parent_fd", side_effect=parent), patch("os.stat", side_effect=directory), \
                patch.object(m.b, "metadata", side_effect=lambda p: entries.get(p, dict(kind="missing"))), \
                patch.object(m, "unit_checks", return_value=[("unit", True)]) as units, \
                patch.object(Path, "is_file", return_value=True), patch("os.access", return_value=True), \
                patch.object(m.b, "display", return_value=outputs), \
                patch.object(m.b, "query", return_value="1 HDMI-test") as probe:
            self.assertTrue(all(dict(m.host_checks()).values()))
            self.assertEqual([call.args[0] for call in units.call_args_list], [*m.b.UNITS, m.TEMPLATE])
            tv_gid = 0
            self.assertEqual([name for name, ok in m.host_checks() if not ok],
                             [m.f.TV + " 旧版 root 属组，须原位保留并复核"])
            tv_gid = 103
            self.assertEqual([name for name, ok in m.host_checks() if not ok], [m.f.TV + " 属组不符"])
            tv_gid = 102
            entries[m.f.TV + "/zliving-profile"] = dict(kind="directory", owner="self")
            self.assertFalse(dict(m.host_checks())["新版资料位置已占用或不可核对 zliving-profile"])
            del entries[m.f.TV + "/zliving-profile"]
            outputs[0]["hz"] = None
            entries[m.f.TV + "/profile"] = dict(kind="unexpected")
            probe.return_value = None
            blocked = {label for label, ok in m.host_checks() if not ok}
            self.assertEqual(blocked, {"原位保留 profile", "单路 HDMI 1080p 60 Hz", "单路 HDMI 音频"})

    def test_review_never_allows_install(self):
        for model, idle, diff, expected in [
            ("hint", True, {}, "confirm-model"), ("matched", True, {}, "review"),
            ("matched", False, {}, "blocked"), ("hint", True, {"desktop.py": "权限"}, "blocked")
        ]:
            with patch("platform.system", return_value="Linux"), patch("os.geteuid", return_value=501), \
                    patch("platform.machine", return_value="x86_64"), patch.object(m.z, "zos_hint", return_value=True), \
                    patch.object(m.z, "model_evidence", return_value=model), \
                    patch.object(m, "host_checks", return_value=[("idle", idle)]), \
                    patch.object(m.b, "metadata", return_value=dict(kind="missing")), \
                    patch.object(m, "compare", return_value=diff):
                result = m.review(fixture())
            self.assertEqual(result["status"], expected)
            self.assertFalse(result["installation_allowed"])
            self.assertIn("重新登录", result["manual_review"][-1])
            self.assertNotIn("private", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
