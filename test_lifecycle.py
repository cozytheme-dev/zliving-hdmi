"""Fault injection against synthetic candidates and temporary files only."""
import copy
import os
import unittest
from unittest.mock import patch

import full as f
from lifecycle import InterruptedTrial, Trial, private_directory_id, snapshot


class LifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = f.Device(1101, 1102, ":0", f.CHROME[0], "fake.hdmi-stereo",
                              "/sys/class/drm/card1-HDMI-A-2/status")
        cls.basic = f.release(*f.candidate(f.Options(), cls.device))
        cls.all = f.release(*f.candidate(f.Options(True, True, True), cls.device))
        cls.desktop = f.TV + "/desktop.py"
        cls.unit = f.UNITS + "/hdmi-tv.service"

    def start(self):
        trial = Trial(f.ALLOWED, f.DIRECTORIES)
        trial.__enter__()
        self.addCleanup(trial.__exit__)
        return trial

    def assert_files(self, trial, expected):
        self.assertEqual(trial.current(), expected)
        for name in f.ALLOWED:
            self.assertEqual(trial._read(name), trial._bytes(expected, name), name)

    def test_every_interruption_boundary(self):
        # Cover creations, replacements and removals. A fresh state read must suffice.
        for old, new in ((snapshot({}), self.all), (self.basic, self.all),
                         (self.all, self.basic), (self.all, snapshot({}))):
            changes = [n for n in f.ALLOWED if old["files"].get(n) != new["files"].get(n)]
            with Trial(f.ALLOWED, f.DIRECTORIES) as trial:
                trial.apply(old)
                before = trial.state()
                for index in range(1, len(changes) + 1):
                    with self.subTest(index=index, size=len(new["files"])):
                        with self.assertRaises(InterruptedTrial):
                            trial.apply(new, interrupt_after=index)
                        self.assertEqual(len(trial.state()["pending"]["attempted"]), index)
                        self.assertTrue(trial.recover())
                        self.assertFalse(trial.recover())
                        self.assertEqual(before, trial.state())
                        self.assert_files(trial, old)

    def test_only_owner_private_directories_can_keep_legacy_group(self):
        def entry(mode=0o40700, uid=101, gid=0):
            return os.stat_result((mode, 41, 42, 1, uid, gid, 0, 0, 0, 0))
        self.assertEqual(private_directory_id(entry(), 101, 102), (42, 41, 101, 0))
        self.assertEqual(private_directory_id(entry(gid=102), 101, 102), (42, 41, 101, 102))
        for info in (entry(0o40750), entry(0o42700), entry(0o120700), entry(uid=0), entry(gid=103)):
            with self.assertRaises(ValueError):
                private_directory_id(info, 101, 102)

    def test_pinned_identity_cannot_be_relearned_or_marked_created(self):
        trial = self.start()
        desktop = trial.path(f.TV)
        desktop.mkdir(mode=0o700)
        uid, gid = os.geteuid(), os.getegid()
        key = list(private_directory_id(desktop.stat(), uid, gid))
        for bad in [key[:-1], [True, *key[1:]], [*key[:2], 0, gid], [*key[:3], gid + 1]]:
            with self.assertRaises(ValueError):
                trial.bind_private_dir(f.TV, uid, gid, bad)
        trial.bind_private_dir(f.TV, uid, gid, key)
        key[1] += 1
        trial.check()
        with self.assertRaises(ValueError):
            trial.bind_private_dir(f.TV, uid, gid, key)
        trial._commit(dict(trial.state(), created=[f.TV]))
        with self.assertRaises(ValueError):
            trial.check()

    def test_drift_during_quiesce_blocks_first_recovery_write(self):
        trial = self.start()
        with self.assertRaises(InterruptedTrial):
            trial.apply(self.basic, interrupt_after=2)
        state = trial.state()
        first, last = state["pending"]["attempted"]
        prior = trial.path(last).read_bytes()
        with patch.object(trial, "_before_changes",
                          side_effect=lambda *a, **kw: trial.path(first).write_bytes(b"foreign")):
            with self.assertRaisesRegex(ValueError, "外部修改"):
                trial.recover()
        self.assertEqual(trial.state(), state)
        self.assertEqual(trial.path(last).read_bytes(), prior)

    def test_changed_journal_survives_recovery_hooks(self):
        for hook in ("_before_changes", "_before_recovery_commit"):
            trial = self.start()
            with self.assertRaises(InterruptedTrial):
                trial.apply(self.basic, interrupt_after=1)
            changed = dict(trial.state(), previous=trial.state()["current"])
            with patch.object(trial, hook, side_effect=lambda *a, **kw: trial._commit(changed)):
                with self.assertRaisesRegex(ValueError, "事务日志已变化"):
                    trial.recover()
            self.assertEqual(trial.state(), changed)

    def test_preserved_directory_survives_uninstall_and_rejects_replacement(self):
        trial = self.start()
        desktop = trial.path(f.TV)
        desktop.mkdir(mode=0o700)
        original = desktop.stat()
        trial.preserve_private_dir(f.TV, os.geteuid(), os.getegid())
        trial.apply(self.basic)
        trial.uninstall()
        self.assertTrue(os.path.samestat(original, desktop.stat()))
        desktop.rename(desktop.with_name("saved"))
        desktop.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "保留目录"):
            trial.apply(self.basic)
        self.assertFalse(list(desktop.iterdir()))
        self.assertNotIn("pending", trial.state())

    def test_pending_recovery_waits_for_private_directory(self):
        trial = self.start()
        desktop = trial.path(f.TV)
        desktop.mkdir(mode=0o700)
        trial.preserve_private_dir(f.TV, os.geteuid(), os.getegid())
        trial.apply(self.basic)
        with self.assertRaises(InterruptedTrial):
            trial.apply(self.all, interrupt_after=2)
        desktop.chmod(0o750)
        with self.assertRaises(ValueError):
            trial.recover()
        self.assertIn("pending", trial.state())
        desktop.chmod(0o700)
        self.assertTrue(trial.recover())
        self.assert_files(trial, self.basic)

    def test_migration_rejects_profile_switch_and_lost_audio_group(self):
        trial = self.start()
        isolated = f.simulated_release(f.Options(True, True, True, isolated_profiles=True))
        trial.apply(isolated)
        self.assertEqual(f.upgrade_target(trial), (isolated, []))
        for token, error in [(f.ISOLATED_PROFILES, "登录目录"), ("SupplementaryGroups=pulse-access", "音频")]:
            files = {name: trial._bytes(isolated, name) for name in isolated["files"]}
            files[self.unit] = files[self.unit].replace(token.encode(), b"")
            bad = snapshot(files, isolated["active"], isolated["enabled"])
            with self.assertRaisesRegex(ValueError, error):
                trial.apply(bad, before_commit=lambda: f.check_upgrade(trial, bad))
            self.assert_files(trial, isolated)

    def test_ordinary_failure_automatically_recovers(self):
        trial = self.start()
        trial.apply(self.basic)
        original = trial._change
        def fail_write(name, before, after):
            if name == self.unit and after == trial._expected(self.all, name):
                raise OSError("disk full")
            original(name, before, after)
        with patch.object(trial, "_change", side_effect=fail_write), self.assertRaises(OSError):
            trial.apply(self.all)
        self.assertNotIn("pending", trial.state())
        self.assert_files(trial, self.basic)

    def test_noop_does_not_replace_backup(self):
        trial = self.start()
        trial.apply(self.basic)
        trial.apply(self.all)
        with patch.object(trial, "_commit", side_effect=AssertionError):
            self.assertFalse(trial.apply(self.all))
        trial.restore()
        self.assert_files(trial, self.basic)
        trial.restore()
        self.assert_files(trial, self.all)

    def test_uninstall_preserves_unknown_data_and_unrelated_units(self):
        trial = self.start()
        trial.apply(self.all)
        protected = [trial.path(f.TV) / name for name in
                     ("profile/sample", "web-profile/sample", "series-skip.sqlite", "local.ini")]
        protected.append(trial.path(self.unit).parent / "unrelated.service")
        for path in protected:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"private-fixture")
        trial.uninstall()
        self.assertFalse(trial.uninstall())
        self.assert_files(trial, snapshot({}))
        self.assertTrue(trial.path(f.TV).exists())
        self.assertFalse(trial.path(f.PLAYER).exists())
        trial.restore()
        self.assert_files(trial, self.all)
        for path in protected:
            self.assertEqual(path.read_bytes(), b"private-fixture")

    def test_preexisting_empty_directory_kept(self):
        trial = self.start()
        trial.path(f.TV).mkdir(mode=0o700)
        trial.apply(self.basic)
        trial.uninstall()
        self.assertTrue(trial.path(f.TV).is_dir())

    def test_modified_file_blocks_upgrade_and_uninstall(self):
        trial = self.start()
        trial.apply(self.basic)
        path = trial.path(self.desktop)
        path.write_bytes(b"edited locally")
        before = trial.state()
        for action in (lambda: trial.apply(self.all), trial.uninstall):
            with self.assertRaises(ValueError):
                action()
            self.assertEqual(trial.state(), before)
            self.assertEqual(path.read_bytes(), b"edited locally")

    def test_mode_change_and_symlinks_block_write(self):
        trial = self.start()
        trial.apply(self.basic)
        path = trial.path(self.desktop)
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            trial.uninstall()
        path.chmod(0o600)
        alias = trial.path(f.TV + "/browser.sh")
        alias.symlink_to(path)
        with self.assertRaises(ValueError):
            trial.apply(self.all)
        self.assertTrue(alias.is_symlink())
        alias.unlink()
        trial.path(f.PLAYER).symlink_to(trial.path(f.TV))
        with self.assertRaises(ValueError):
            trial.apply(self.all)
        self.assertFalse((path.parent / "player.py").exists())

    def test_damaged_backup_never_restored(self):
        trial = self.start()
        trial.apply(self.basic)
        trial.apply(self.all)
        previous = trial.state()["previous"]
        (trial.work / (previous + ".json")).write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            trial.restore()
        self.assert_files(trial, self.all)

    def test_recovery_never_overwrites_intervening_edit(self):
        trial = self.start()
        trial.apply(self.basic)
        with self.assertRaises(InterruptedTrial):
            trial.apply(self.all, interrupt_after=1)
        path = trial.path(trial.state()["pending"]["attempted"][0])
        path.write_bytes(b"manual change")
        with self.assertRaises(ValueError):
            trial.recover()
        self.assertIn("pending", trial.state())
        self.assertEqual(path.read_bytes(), b"manual change")

    def test_recovery_can_be_retried_if_it_is_interrupted(self):
        trial = self.start()
        trial.apply(self.basic)
        with self.assertRaises(InterruptedTrial):
            trial.apply(self.all, interrupt_after=3)
        change = trial._change
        def interrupt(*args):
            change(*args)
            raise InterruptedTrial()
        with patch.object(trial, "_change", side_effect=interrupt), self.assertRaises(InterruptedTrial):
            trial.recover()
        trial.recover()
        self.assert_files(trial, self.basic)

    def test_mode_only_change_and_rollback_require_temporary_opt_in(self):
        old = dict(self.basic, legacy_exec=[self.desktop])
        with Trial(f.ALLOWED, f.DIRECTORIES) as trial:
            with self.assertRaisesRegex(ValueError, "权限不在"):
                trial.apply(old)
            self.assertEqual(trial.current(), snapshot({}))
        with Trial(f.ALLOWED, f.DIRECTORIES, legacy_exec=[self.desktop]) as trial:
            trial.apply(old)
            initial = trial.check()["current"]
            self.assertEqual(trial.differences(old, self.basic), [self.desktop])
            with self.assertRaises(InterruptedTrial):
                trial.apply(self.basic, interrupt_after=1)
            self.assertEqual(trial.path(self.desktop).stat().st_mode & 0o777, 0o600)
            trial.recover()
            self.assertEqual(trial.path(self.desktop).stat().st_mode & 0o777, 0o700)
            trial.apply(self.basic)
            trial.restore()
            self.assertEqual(trial.check()["current"], initial)
            self.assertEqual(trial.current(), old)
            trial.path(self.desktop).chmod(0o600)
            with self.assertRaisesRegex(ValueError, "外部修改"):
                trial.check()

    def test_upgrade_acceptance_failure_restores_previous_files_and_journal(self):
        trial = self.start()
        trial.apply(self.all)
        before = trial.check()
        broken = f.simulated_release(f.Options(True, True, True))
        broken["files"].update(snapshot({self.unit: b"[Service]\nExecStart=/wrong\n"})["files"])
        with patch.object(f, "simulated_release", return_value=broken), patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "启动入口"):
                f.upgrade(trial)
        self.assertEqual(before, trial.check())
        self.assert_files(trial, self.all)

    def test_upgrade_cannot_remove_files_or_change_enablement(self):
        trial = self.start()
        trial.apply(self.all)
        before = trial.check()
        for proposal in (self.basic, f.simulated_release(f.Options(True, True, False))):
            with patch.object(f, "simulated_release", return_value=proposal):
                with self.assertRaises(ValueError):
                    f.upgrade(trial)
            self.assertEqual(before, trial.check())
        trial.path(self.desktop).write_bytes(b"manual change")
        with self.assertRaisesRegex(ValueError, "外部修改"):
            f.upgrade(trial)
        self.assertEqual(trial.path(self.desktop).read_bytes(), b"manual change")

    def test_failed_runtime_recovery_keeps_journal_for_retry(self):
        trial = self.start()
        trial.apply(self.basic)
        with self.assertRaises(InterruptedTrial):
            trial.apply(self.all, interrupt_after=1)
        pending = trial.state()
        with patch.object(trial, "_before_recovery_commit", side_effect=OSError("offline")):
            with self.assertRaisesRegex(OSError, "offline"):
                trial.recover()
        self.assertEqual(trial.check(), pending)
        self.assertTrue(trial.recover())
        self.assertNotIn("pending", trial.check())
        self.assert_files(trial, self.basic)

    def test_tampered_plan_rejected(self):
        plan, data = f.candidate(f.Options(), self.device)
        for key, value in (("path", "/../other"), ("mode", "0777"), ("sha256", "0" * 64)):
            changed = copy.deepcopy(plan)
            changed["files"][0][key] = value
            with self.assertRaises(ValueError):
                f.release(changed, data)
        plan["rollback"]["remove_if_unchanged"].append("/other")
        with self.assertRaises(ValueError):
            f.release(plan, data)

    def test_cli_never_probes_or_stages(self):
        with patch.object(f, "stage", side_effect=AssertionError), \
                patch.object(f, "inspect", side_effect=AssertionError), patch("builtins.print"), \
                patch.object(f.sys, "argv", ["full.py", "--rehearse"]):
            f.main()
        with patch.object(f.sys, "argv", ["full.py", "--rehearse", "--stage"]), \
                patch.object(f.sys, "stderr"), self.assertRaises(SystemExit):
            f.main()


if __name__ == "__main__":
    unittest.main()
