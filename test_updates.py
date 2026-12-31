"""Local feed fixtures and the real program-store transaction. No live services."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import build_manager
from installer import Installer
import slots
from test_full import DEVICE
import updates as u


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name).resolve()
        self.body = build_manager.build()
        self.item = dict(version="0.3.0", from_version=u.CURRENT,
                         size=len(self.body), sha256=u.sha(self.body))

    def feed(self, **overrides):
        return json.dumps(dict(product=u.PRODUCT, channel="stable",
                               release=dict(self.item, **overrides))).encode()

    def test_versions(self):
        self.assertGreater(u.version("0.10.0"), u.version("0.9.1"))
        self.assertIsNotNone(u.parse(self.feed(), u.CURRENT)[1])
        for current in ("0.3.0", "0.4.0", "0.1.0"):
            self.assertIsNone(u.parse(self.feed(), current)[1])
        with self.assertRaises(ValueError):
            u.parse(self.feed(version="0.3.0-dev"), u.CURRENT)

    def test_fail_closed(self):
        valid = self.feed()
        for raw in (b"{}","not json".encode(), valid.replace(b"stable", b"beta"),
                    valid.replace(b"Z4ProPlus", b"unknown"), b'{"channel":"x",'+valid[1:],
                    self.feed(size=u.MAX_PACKAGE+1), self.feed(size=True), self.feed(url="bad"),
                    self.feed(sha256="bad"), self.feed(version="0.2.1"), b" "*4097):
            with self.assertRaises(ValueError):
                u.parse(raw, u.CURRENT)

    def test_no_redirect(self):
        with patch.object(u.http.client, "HTTPSConnection") as factory:
            conn = factory.return_value
            conn.getresponse.return_value.status = 302
            with self.assertRaises(ValueError):
                u.check(u.CURRENT)
            conn.request.assert_called_once()
            conn.close.assert_called_once()

    def test_read_only_and_watch(self):
        with patch.object(u, "get", return_value=self.feed()) as get:
            u.check(u.CURRENT)
            get.assert_called_once_with(u.FEED, 4096)
        with patch.object(sys, "argv", ["updates.py", "--watch"]), patch("builtins.print"), \
                patch.object(u, "check", side_effect=[TimeoutError(), "ok"]) as check, \
                patch.object(u.time, "sleep", side_effect=[None, KeyboardInterrupt()]) as wait:
            with self.assertRaises(KeyboardInterrupt):
                u.main()
            self.assertEqual(check.call_count, 2)
            wait.assert_called_with(86400)
            self.assertTrue(all(call.args[1:] == (None, None) for call in check.call_args_list))

    def test_untrusted_and_incomplete(self):
        with patch.object(u, "get", return_value=self.feed()) as get:
            with self.assertRaises(ValueError):
                u.check(u.CURRENT, "0"*64, self.cache)
            self.assertEqual(get.call_count, 1)
        for body in (b"", b"!"*len(self.body), self.body[:-1]):
            with patch.object(u, "get", side_effect=[self.feed(), body]), self.assertRaises(ValueError):
                u.check(u.CURRENT, u.sha(self.feed()), self.cache)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_cache_protection(self):
        with patch.object(u, "get", return_value=self.feed()):
            self.cache.chmod(0o755)
            with self.assertRaises(ValueError):
                u.check(u.CURRENT, u.sha(self.feed()), self.cache)
            self.cache.chmod(0o700)
            existing = self.cache / (u.sha(self.body)+".pyz")
            existing.write_bytes(b"prior")
            with self.assertRaises(ValueError):
                u.check(u.CURRENT, u.sha(self.feed()), self.cache)
            self.assertEqual(existing.read_bytes(), b"prior")

    def test_verified_candidate_failure_success_and_rollback(self):
        with patch.object(u, "get", side_effect=[self.feed(), self.body]) as get:
            u.check(u.CURRENT, u.sha(self.feed()), self.cache)
            name = u.sha(self.body)+".pyz"
            get.assert_called_with("/releases/"+name, len(self.body))
        # Only render data from the synthetic package. No downloaded code is executed.
        with zipfile.ZipFile(self.cache / name) as z, patch.object(
                slots.full, "source", side_effect=lambda n: z.read("hdmi-source/"+n)):
            files, _ = slots.build(DEVICE)
        base = self.cache / "versions"
        base.mkdir(mode=0o755)
        os.chmod(base, 0o755)
        attempts = []
        def activate(image):
            attempts.append(image)
            return len(attempts) != 2
        with slots.locked(base, initialize=True, stop=lambda: True, activate=activate) as lab:
            old = lab.stage(dict(files, **{"desktop.py": files["desktop.py"]+b"\n# old\n"}))
            new = lab.stage(files)
            def run(action, target):
                engine = Installer(lab, lambda: target, lab.confirm)
                return engine.execute(action, engine.plan(action)["confirmation"])
            run("install", old)
            with self.assertRaisesRegex(ValueError, "验收"):
                run("upgrade", new)
            self.assertEqual(attempts, [old, new, old])
            self.assertEqual(lab.current(), old)
            self.assertNotIn("pending", lab.check())
            run("upgrade", new)
            self.assertEqual(lab.current(), new)
            run("rollback", None)
            self.assertEqual(lab.current(), old)


if __name__ == "__main__":
    unittest.main()
