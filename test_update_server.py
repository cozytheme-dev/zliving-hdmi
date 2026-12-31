"""End-to-end TLS tests using an ephemeral certificate, never the real origin."""
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import update_server as s
import updates as u


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.feed = self.base / "stable.json"
        self.body = b"test only, never executed"
        self.package = self.base / (u.sha(self.body) + ".pyz")
        self.package.write_bytes(self.body)
        self.meta = dict(version="0.3.0", from_version=u.CURRENT, sha256=u.sha(self.body), size=len(self.body))
        self.publish(self.meta)

    def publish(self, item):
        self.feed.write_text(json.dumps(dict(product=u.PRODUCT, channel="stable", release=item)))

    @contextmanager
    def live(self, tls):
        with s.server(s.snapshot(self.base), 0, tls) as srv:
            thread = threading.Thread(target=srv.serve_forever, args=(0.05,))
            thread.start()
            try:
                yield srv.server_port
            finally:
                srv.shutdown()
                thread.join()

    def test_https(self):
        cfg = self.base / "test.cnf"
        cfg.write_text("[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=extensions\n"
                       "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=IP:127.0.0.1\n")
        key, cert = self.base / "temp.key", self.base / "temp.crt"
        subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", key, "-out", cert, "-days", "1", "-config", cfg],
                       check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        client = ssl.create_default_context(cafile=str(cert))
        cache = self.base / "cache"
        cache.mkdir(mode=0o700)
        for item in (None, self.meta):
            self.publish(item)
            with self.live(tls) as port, patch.object(u, "HOST", f"127.0.0.1:{port}"):
                with self.assertRaises(ssl.SSLError):
                    u.check(u.CURRENT)
                with patch.object(ssl, "create_default_context", return_value=client):
                    self.assertIn("发现候选" if item else "未开放", u.check(u.CURRENT))
                    self.assertEqual(list(cache.iterdir()), [])
                    if item:
                        u.check(u.CURRENT, u.sha(self.feed.read_bytes()), cache)
                        self.assertEqual((cache / self.package.name).read_bytes(), self.body)
                for verb, path, expected in [
                    ("GET", "/temp.key", 404), ("GET", "/releases/../stable.json", 404),
                    ("GET", u.FEED + "?a=1", 404), ("POST", u.FEED, 501), ("HEAD", u.FEED, 200),
                    ("GET", "/releases/" + self.package.name, 200 if item else 404)
                ]:
                    conn = http.client.HTTPSConnection("127.0.0.1", port, context=client, timeout=4)
                    try:
                        conn.request(verb, path)
                        res = conn.getresponse()
                        self.assertEqual(res.status, expected)
                        if verb == "HEAD":
                            self.assertEqual(res.read(), b"")
                    finally:
                        conn.close()

    def test_allowlist(self):
        self.publish(None)
        out = self.base / "oss.zip"
        self.assertEqual(s.export(s.snapshot(self.base), out), s.export(s.snapshot(self.base), out))
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.namelist(), ["releases/stable.json"])
        self.publish(self.meta)
        with self.assertRaises(ValueError):
            s.export(s.snapshot(self.base), out)
        self.package.write_bytes(b"x" * len(self.body))
        with self.assertRaises(ValueError):
            s.snapshot(self.base)
        self.package.unlink()
        self.package.symlink_to(self.feed)
        with self.assertRaises(ValueError):
            s.snapshot(self.base)
        self.feed.write_text('{"product":0,"product":1}')
        with self.assertRaises(ValueError):
            s.snapshot(self.base)


if __name__ == "__main__":
    unittest.main()
