"""Synthetic boot graphs, mounts and directory entries; never touch systemd."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import boot_review as b


MOUNTS = """1 2 0:40 / / rw,nodev - overlay overlay rw,upperdir=/overlay/upper
3 1 8:1 / /overlay rw - ext4 /dev/fixture rw
"""


def chain():
    data = {n: dict(LoadState="loaded", Before="", After="", WantedBy=b.LINKS.get(n, ""))
            for n in b.CHAIN}
    for x, y in zip(b.CHAIN, b.CHAIN[1:]):
        data[x]["Before"] = y
        data[y]["After"] = x
    return data


class BootTests(unittest.TestCase):
    def test_candidates(self):
        self.assertEqual(b.ordering(chain()), dict(after_basic_cycle=True, after_sysinit_cycle=False))

    def test_incomplete_or_inconsistent(self):
        for field, unit, value in [("Before", b.TV, None), ("After", b.TV, ""),
                                   ("LoadState", b.MULTI, "missing"), ("WantedBy", b.SOCKET, "")]:
            data = chain()
            data[unit][field] = value
            with self.assertRaises(ValueError):
                b.ordering(data)
        data = chain()
        data[b.SOCKET]["Before"] = data[b.SOCKETS]["After"] = ""
        with self.assertRaises(ValueError):
            b.ordering(data)

    def test_real_cycle(self):
        data = chain()
        data[b.MULTI]["Before"] = b.LOCAL
        data[b.LOCAL]["After"] = b.MULTI
        with self.assertRaisesRegex(ValueError, "循环"):
            b.ordering(data)

    def test_mounts_do_not_prove_persistence(self):
        disk = b.storage(MOUNTS)
        self.assertTrue(disk["overlay"])
        self.assertEqual(disk["backing"], "ext4")
        self.assertFalse(disk["persistence_verified"])
        self.assertNotEqual(disk["binding"], b.storage(MOUNTS.replace("8:1", "8:2"))["binding"])
        self.assertFalse(b.storage("3 1 8:1 / / rw - ext4 /dev/fixture rw")["overlay"])

    def test_ambiguous_storage(self):
        for raw in ["", "bad", MOUNTS * 2, MOUNTS.replace("upperdir=", "lowerdir="),
                    MOUNTS.replace("overlay/upper", "overlay-other/upper"),
                    MOUNTS.replace("ext4", "tmpfs"), MOUNTS.replace("fixture rw", "fixture ro"),
                    MOUNTS.replace("/ rw,nodev", "/ ro,nodev"),
                    MOUNTS + "4 1 8:2 / /overlay/upper rw - tmpfs tmpfs rw",
                    MOUNTS + "4 1 8:2 / /var rw - ext4 /dev/test rw",
                    MOUNTS + "4 1 8:2 / /etc/systemd/system/sockets.target.wants rw - ext4 /dev/test rw"]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                b.storage(raw)

    def test_trusted_links(self):
        folder = SimpleNamespace(st_uid=0, st_gid=0, st_dev=1, st_ino=2, st_mode=0o40755)
        link = SimpleNamespace(st_uid=0, st_nlink=1, st_dev=1, st_ino=3, st_mode=0o120777, st_ctime_ns=1)
        with patch.object(b.os, "lstat", return_value=folder), \
                patch.object(b.m.b, "parent_fd", side_effect=lambda p: nullcontext((1, p.split("/")[-1]))), \
                patch.object(b.os, "stat", return_value=link), \
                patch.object(b.os, "readlink", side_effect=lambda name, **kw: "../" + name) as read:
            self.assertEqual(len(b.identities()), 64)
            for obj, key, value in [(folder, "st_uid", 1), (folder, "st_mode", 0o40775),
                                    (link, "st_uid", 1), (link, "st_nlink", 2)]:
                with patch.object(obj, key, value), self.assertRaises(ValueError):
                    b.identities()
            read.side_effect = None
            read.return_value = "../other"
            with self.assertRaises(ValueError):
                b.identities()

    def test_reserved_names(self):
        with patch.object(b.m.f, "unit_clear", return_value=False) as free, \
                patch.object(b.m.b, "metadata", return_value=dict(kind="directory")):
            with self.assertRaisesRegex(ValueError, "服务名"):
                b.observe()
            free.return_value = True
            with self.assertRaisesRegex(ValueError, "路径"):
                b.observe()
