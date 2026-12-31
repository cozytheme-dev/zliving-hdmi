"""Use real journal, unit files and program slots under a disposable directory."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import deployment as d
import factory
import slots
import zmanage as cli
from test_full import DEVICE


class FirstInstall(unittest.TestCase):
    def setUp(self):
        self.site = cli.site_for(dict(mode="factory", portal="", device=vars(DEVICE)))

    def test_isolated(self):
        job = d.Deployment(self.site)
        self.assertEqual(len(job.files), 9)
        self.assertEqual(self.site.pair, self.site.new[:2])
        self.assertFalse(set(job.files).intersection(d.plan.DROPS.values()))
        text = b"".join(job.files.values())
        self.assertNotIn(b"/var/lib/hdmi-tv", text)
        self.assertIn(b"StateDirectory=zliving-profile\nStateDirectoryMode=0700", text)
        self.assertIn(b"ZL_DATA_DIR=/var/lib/zliving-profile", text)
        self.assertIsInstance(cli.site_for(dict(portal="", device=vars(DEVICE))), cli.ZOSSite)

    def test_approval(self):
        receipt = dict(mode="factory", uid=DEVICE.uid, zos="1.2.3", portal="", calendar_sha256="a"*64,
                       vendor_verified=True, backup_verified=True, persistence_verified=True, window_verified=True)
        with patch.object(cli.p.previous, "release_evidence", return_value={"zos":"1.2.3"}):
            cli.policy(receipt, True)
            with self.assertRaises(ValueError):
                cli.policy(receipt)
            for key, bad in (("uid", 0), ("uid", True), ("mode", "upgrade"), ("backup_verified", 1),
                             ("vendor_verified", False), ("zos", "1.2.4"), ("portal", "example.org")):
                with self.assertRaises(ValueError):
                    cli.policy(dict(receipt, **{key:bad}), True)

    def test_blocked(self):
        with patch.object(factory.f.z, "deployment", return_value=("old", False)):
            with self.assertRaises(ValueError):
                self.site.original()
        with patch.object(d, "prop", return_value="1"), patch.object(d, "ctl") as ctl:
            with self.assertRaises(ValueError):
                self.site.stop()
            ctl.assert_not_called()

    def test_clean_device(self):
        with patch.object(factory.f, "inspect", return_value=(DEVICE, [("ok", True)])), \
             patch.object(d.plan.m.b, "display", return_value=[dict(hdmi=True,size="1920x1080",hz=60)]), \
             patch.object(factory.f.z, "zos_hint", return_value=True), \
             patch.object(d.plan.previous, "release_evidence", return_value={"zos":"1.2.3"}), \
             patch.object(factory, "profile", return_value=True), \
             patch.object(d.plan.m.b, "metadata", return_value={"kind":"missing"}), \
             patch.object(factory.f, "unit_clear", return_value=True) as clear:
            device = factory.f.Device(**dict(vars(DEVICE), display=":0"))
            with patch.object(factory.f, "inspect", return_value=(device, [("ok", True)])):
                self.assertTrue(all(ok for _, ok in factory.checks(True)))
                clear.return_value = False
                self.assertFalse(all(ok for _, ok in factory.checks(True)))

    def test_lifecycle(self):
        site = self.site
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            site.base = root / "store"
            site.state = site.base / ".state"
            job = d.Deployment(site)
            units = root / "units"
            units.mkdir()
            for name in job.files:
                (units / name.lstrip("/")).parent.mkdir(exist_ok=True, parents=True)
            def mapped(_, name):
                return units / name.lstrip("/")
            @contextmanager
            def store(early=False):
                yield slots.ProgramStore(site.base, False, site.stop, site.activate)
            with patch.object(d.LiveUnits, "path", mapped), patch.object(d, "trusted"), \
                 patch.object(d.LiveUnits, "_actual", d.UnitFiles._actual), \
                 patch.object(d, "ctl"), patch.object(d, "prop", return_value="not-found"), \
                 patch.object(site, "original", return_value={"mode":"factory"}), \
                 patch.object(site, "running", return_value=True), patch.object(site, "probe", return_value=True), \
                 patch.object(job, "store", store), patch.object(job, "reload"), patch.object(job, "verify"):
                job.initialize(b"fixture")
                with self.assertRaisesRegex(ValueError, "确认"):
                    job.perform("install", lambda:False)
                self.assertFalse(job.status()["configured"])
                self.assertFalse(job.status()["installed"])
                for _ in range(2):
                    job.perform("install", lambda:True)
                    self.assertTrue(job.status()["installed"])
                    self.assertTrue(job.status()["configured"])
                    job.perform("uninstall", lambda:True)
                    self.assertFalse(job.status()["installed"])
                    self.assertFalse(job.status()["configured"])
                    self.assertFalse(any(p.is_file() or p.is_symlink() for p in units.rglob("*")))
