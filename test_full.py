"""No X11 session, NAS, browser, system services or audio device needed."""
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import full as f


DEVICE = f.Device(1001, 1002, ":2", f.CHROME[0], "alsa_output.test.hdmi-stereo",
                  "/sys/class/drm/card2-HDMI-A-3/status")
ALL = f.Options(browser=True, player=True, autostart=True, portal="127.0.0.1")


class FullTests(unittest.TestCase):
    def test_report_is_read_only_and_redacted(self):
        for ok in (True, False):
            output = io.StringIO()
            with patch.object(f.sys, "argv", ["full.py", "--report", "--browser"]), \
                    patch.object(f.sys, "stdout", output), \
                    patch.object(f, "inspect", return_value=(DEVICE, [("设备检查", ok)])), \
                    patch.object(f, "candidate", side_effect=AssertionError):
                if ok:
                    f.main()
                else:
                    with self.assertRaises(SystemExit):
                        f.main()
            self.assertEqual(json.loads(output.getvalue()), {
                "format": "ZLiving.preflight/1", "browser": True, "player": False,
                "autostart": False, "calendar": "", "checks": [["设备检查", ok]]})

    def test_report_never_stages(self):
        with patch.object(f.sys, "argv", ["full.py", "--report", "--stage"]), \
                patch.object(f.sys, "stderr", io.StringIO()), self.assertRaises(SystemExit):
            f.main()

    def test_calendar_is_private_candidate_member(self):
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("lunar_python/__init__.py", "class Solar: pass")
            archive.writestr("lunar_python/util/__init__.py", "class HolidayUtil: pass")
        calendar = payload.getvalue()
        plan, data = f.candidate(ALL, DEVICE, calendar)
        self.assertEqual(plan["calendar"], "lunar150.zip")
        entry = next(x for x in plan["files"] if x["path"] == f.TV + "/lunar150.zip")
        self.assertEqual(entry["sha256"], f.z.sha(calendar))
        self.assertEqual(entry["mode"], "0600")
        f.rehearse(plan, data)
        other, _ = f.candidate(ALL, DEVICE)
        self.assertEqual(other["calendar"], "system")
        self.assertNotIn(entry["path"], other["rollback"]["remove_if_unchanged"])

    def test_audit_never_opens_profile_contents(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(f, "TV", tmp), \
                patch.object(f.platform, "system", return_value="Linux"), \
                patch.object(f.z, "model_result", return_value=("待核实", False)), \
                patch.object(f.z, "deployment", return_value=("已有桌面", False)):
            root = Path(tmp)
            (root / "profile").mkdir()
            (root / "series-skip.sqlite").touch()
            (root / "video-profile").symlink_to("missing")
            with patch.object(Path, "open", side_effect=AssertionError), \
                    patch.object(Path, "iterdir", side_effect=AssertionError), \
                    patch.object(f.sys, "argv", ["full.py", "--audit"]), \
                    patch.object(f, "stage", side_effect=AssertionError), patch("builtins.print") as log:
                f.main()
                log.assert_any_call("保留", "profile")
                log.assert_any_call("保留", "series-skip.sqlite")
                log.assert_any_call("异常，勿跟随或覆盖", "video-profile")

    def test_audit_cannot_stage(self):
        with patch.object(f.sys, "argv", ["full.py", "--audit", "--stage"]), \
                patch.object(f.sys, "stderr", io.StringIO()), \
                patch.object(f, "stage", side_effect=AssertionError), self.assertRaises(SystemExit):
            f.main()

    def test_existing_installation_blocks_even_when_hardware_matches(self):
        with patch.object(f.platform, "system", return_value="Linux"), \
                patch.object(f.platform, "machine", return_value="x86_64"), \
                patch.object(f.z, "model_result", return_value=("机型", True)), \
                patch.object(f.z, "deployment", return_value=("已部署", False)), \
                patch.object(f.z, "probe", return_value="HDMI1 connected 1920x1080+0+0"), \
                patch.object(f, "unit_clear", return_value=True), patch.object(os, "access", return_value=True), \
                patch.dict(os.environ, DISPLAY=":0"), patch.object(f.sys, "argv", ["full.py", "--stage"]), \
                patch.object(f, "candidate", side_effect=AssertionError), patch("builtins.print") as log:
            with self.assertRaises(SystemExit):
                f.main()
            log.assert_any_call("阻止", "已部署")

    def test_deterministic_candidate_and_rehearsal(self):
        plan, data = f.candidate(ALL, DEVICE)
        self.assertEqual(f.candidate(ALL, DEVICE)[1], data)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(json.loads(archive.read("plan.json")), plan)
            self.assertEqual(len(archive.namelist()), len(plan["files"]) + 1)
            for item in plan["files"]:
                self.assertEqual(f.z.sha(archive.read("rootfs" + item["path"])), item["sha256"])
        self.assertEqual(plan["rollback"]["stop"], ["hdmi-tv.service", "hdmi-player.socket"])
        self.assertEqual(plan["rollback"]["disable"], plan["enable"][::-1])
        f.rehearse(plan, data)
        plan["files"][0]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            f.rehearse(plan, data)

    def test_service_identity_and_output(self):
        payload, enable = f.render(ALL, DEVICE)
        tv = payload[f.UNITS + "/hdmi-tv.service"].decode()
        player = payload[f.UNITS + "/hdmi-player@.service"].decode()
        sock = payload[f.UNITS + "/hdmi-player.socket"].decode()
        self.assertIn("User=1001\nGroup=1002", tv)
        self.assertIn("SocketUser=1001\nSocketMode=0600", sock)
        self.assertIn("User=pulse\n", player)
        self.assertIn(DEVICE.drm, player)
        self.assertIn("ZL_PORTAL=http://127.0.0.1:5055", tv)
        for text in (tv, player):
            self.assertIn("PULSE_SINK=" + DEVICE.sink, text)
            self.assertIn("DISPLAY=:2", text)
            self.assertNotIn("__", text)
        self.assertEqual(enable, ["hdmi-player.socket", "hdmi-tv.service"])

    def test_minimal_desktop(self):
        payload, enable = f.render(f.Options(), f.Device(102, 103, ":0"))
        self.assertEqual(enable, [])
        self.assertEqual(set(payload), {f.TV + "/" + n for n in (*f.z.FILES, "start.sh")}
                         | {f.UNITS + "/hdmi-tv.service"})
        self.assertNotIn(b"PULSE", payload[f.UNITS + "/hdmi-tv.service"])

    def test_browser_without_player(self):
        payload, enable = f.render(f.Options(browser=True), DEVICE)
        self.assertFalse(enable)
        tv = payload[f.UNITS + "/hdmi-tv.service"]
        self.assertNotIn(b"ZL_PLAYER", tv)
        self.assertNotIn(b"ZL_PORTAL", tv)
        self.assertIn(f.TV + "/keyboard.py", payload)
        for path in payload:
            self.assertNotIn("library.", path)
            self.assertNotIn("player", path)
        plan, data = f.candidate(replace(ALL, autostart=False), DEVICE)
        self.assertFalse(plan["enable"])
        self.assertFalse(plan["rollback"]["disable"])
        f.rehearse(plan, data)

    def test_invalid_options(self):
        for opt in (f.Options(player=True), f.Options(portal="127.0.0.1"),
                    replace(ALL, portal="example.invalid"), replace(ALL, portal="8.8.8.8"),
                    replace(ALL, portal="127.0.0.1:5055\nUser=0")):
            with self.assertRaises(ValueError):
                f.render(opt, DEVICE)

    def test_untrusted_device_values(self):
        for field, value in (("uid", 0), ("gid", 0), ("display", "host:0"),
                             ("chrome", "/tmp/browser"), ("drm", "/tmp/status"),
                             ("sink", "hdmi\nUser=0"), ("sink", "hdmi%i")):
            with self.assertRaises(ValueError):
                f.render(ALL, replace(DEVICE, **{field: value}))

    def test_ambiguous_audio(self):
        row = "1\t" + DEVICE.sink + "\tmodule"
        self.assertEqual(f.hdmi_sink("0\tspeaker\n" + row), DEVICE.sink)
        for output in ("", "0\tspeaker", row + "\n2\thdmi2", "0 hdmi%u", "0 hdmi$bad"):
            self.assertFalse(f.hdmi_sink(output))

    def test_dangling_enablement_link_blocks(self):
        def missing_except_link(path):
            if str(path).endswith("multi-user.target.wants/hdmi-tv.service"):
                return object()
            raise FileNotFoundError
        with patch.object(os, "lstat", side_effect=missing_except_link), \
                patch.object(f.z, "probe", return_value="not-found\n"):
            self.assertFalse(f.unit_clear("hdmi-tv.service"))
            self.assertTrue(f.unit_clear("hdmi-player.socket"))

    def test_unknown_service_state_blocks(self):
        with patch.object(os, "lstat", side_effect=FileNotFoundError), \
                patch.object(f.z, "probe") as probe:
            for state in (None, "loaded", "masked", "error"):
                probe.return_value = state
                self.assertFalse(f.unit_clear("hdmi-player@.service"))
            probe.return_value = "not-found\n"
            self.assertTrue(f.unit_clear("hdmi-player@.service"))
            self.assertEqual(probe.call_args.args[0][-1], "hdmi-player@zliving-check.service")

    def test_private_stage_conflict(self):
        _, data = f.candidate(ALL, DEVICE)
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            dest = Path(tmp) / f.stage(data)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
            self.assertEqual(f.stage(data), dest.name)
            self.assertEqual(dest.read_bytes(), data)
            dest.write_bytes(b"unmanaged")
            with self.assertRaises(ValueError):
                f.stage(data)
            self.assertEqual(dest.read_bytes(), b"unmanaged")

    def test_read_only_and_blocked(self):
        with patch.object(f, "inspect", return_value=(DEVICE, [("ok", True)])) as inspect, \
                patch.object(f, "stage") as stage, patch.object(f, "rehearse") as rehearse, \
                patch("builtins.print"), patch.object(f.sys, "argv", ["full.py", "--browser"]):
            f.main()
            inspect.return_value = (DEVICE, [("blocked", False)])
            with patch.object(f.sys, "argv", ["full.py", "--stage"]), self.assertRaises(SystemExit):
                f.main()
            stage.assert_not_called()
            rehearse.assert_not_called()

    def test_portal_survives_upgrade(self):
        image = f.simulated_release(ALL)
        with f.Trial(f.ALLOWED, f.DIRECTORIES) as lab:
            lab.apply(image)
            self.assertEqual(f.upgrade_target(lab), (image, []))
            removed = f.simulated_release(replace(ALL, portal=""))
            with self.assertRaisesRegex(ValueError, "门户"):
                lab.apply(removed, before_commit=lambda: f.check_upgrade(lab, removed))
            self.assertEqual(lab.current(), image)
        line = b"Environment=ZL_PORTAL=http://127.0.0.1:5055"
        for lines in ([line, line], [line + b"/x"], [line.replace(b"127.0.0.1", b"8.8.8.8")]):
            with self.assertRaises(ValueError):
                f.configured_portal(lines)

    def test_browser_routing_no_real_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "keyboard.py").touch()
            (root / "library.py").write_text("print('video-only')")
            def launch(entry, player="1", layout=""):
                env = dict(HOME=tmp, TV_BUS="1", PULSE_SERVER=f.SERVER, PULSE_SINK=DEVICE.sink,
                           ZL_PROFILE_LAYOUT=layout,
                           ZL_CHROME="/bin/echo", ZL_PLAYER=player, ZL_PORTAL="http://127.0.0.1:5055")
                return subprocess.run(["/bin/sh", str(f.z.SOURCE / "browser.sh"), entry],
                                      cwd=tmp, env=env, capture_output=True, text=True, timeout=5)
            video = "--app=http://127.0.0.1:20123/home/video/index"
            self.assertIn("/web-profile", launch("chrome://newtab/").stdout)
            self.assertIn("/web-profile", launch("").stdout)
            self.assertIn("/profile", launch("http://127.0.0.1:5055/apphome_music/music/home").stdout)
            self.assertIn("/zliving-profile", launch("http://127.0.0.1:5055/apphome_photoAlbum/album/photo",
                                                     layout="isolated-v1").stdout)
            for suffix in ("apphome_other", "apphome_music/music/home/extra", "apphome_photoAlbum/album/photo?x"):
                self.assertNotEqual(launch("http://127.0.0.1:5055/" + suffix).returncode, 0)
            self.assertIn("/video-profile", launch(video, "0").stdout)
            self.assertEqual(launch(video).stdout.strip(), "video-only")
            self.assertNotEqual(launch(video + "x").returncode, 0)
            self.assertNotEqual(launch("--app=https://example.invalid").returncode, 0)
            for entry, dirname in [(video, "video-profile"), ("chrome://newtab/", "web-profile"),
                                   ("http://127.0.0.1:5055/apphome_music/music/home", "profile")]:
                with self.subTest(entry=entry):
                    old = root / dirname
                    old.mkdir()
                    result = launch(entry, "0", "isolated-v1")
                    self.assertEqual(result.returncode, 0)
                    self.assertIn("--user-data-dir=" + tmp + "/zliving-" + dirname, result.stdout)
                    self.assertFalse(list(old.iterdir()))
                    self.assertNotEqual(launch(entry, "0", "unexpected").returncode, 0)
            (root / "zliving-video-profile").symlink_to(root / "profile")
            self.assertNotEqual(launch(video, "0", "isolated-v1").returncode, 0)


if __name__ == "__main__":
    unittest.main()
