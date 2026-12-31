"""Exercise player logic without starting GTK or opening a film."""
import ast
import errno
import os
import tempfile
from pathlib import Path
import re
import unittest
from unittest.mock import Mock, patch


def player():
    path = Path(__file__).with_name("player.py")
    tree = ast.parse(path.read_text())
    compile(tree, str(path), "exec")
    names = {"chapter_ranges", "skip_target", "auto_skip", "jump", "probe_chapters", "episode_fd"}
    names.update({"natural_end","finish_episode","check_audio","hdmi_tick","resume_tv"})
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ctx = dict(os=os, re=re, fds=[1, 2], index=0, skip_seconds=dict(head=None, tail=None),
               skipped=set(), markers={}, dragging=False, paused=False, pending=None,
               menu=None, switch=Mock(), quit_player=Mock(), sync_seek=Mock(return_value=True),
               time=Mock(), duration=lambda: 1800000)
    ctx.update(PLAYING=3,STOPPED=5,STOPPING=6,generation=0,closing=False,end_ticket=None,speed=1)
    ctx.update(tv_hold=False,resume_requested=False,tv_ready_since=None,tv_server=None,
               audio_server=1,main=Mock(),Gtk=Mock(),report_position=Mock(),pause=Mock(),
               playback_state=lambda:3,position=lambda:42000,load_episode=Mock(),toggle=Mock())
    exec(compile(tree, str(path), "exec"), ctx)
    return ctx


class SkipTests(unittest.TestCase):
    def test_series_preferences(self):
        import play_local
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with patch.object(play_local,"__file__",str(root/"play_local.py")):
                a=play_local.series_key(root/"A"/"Season 1"/"Drama.S01E01.mp4")
                b=play_local.series_key(root/"A"/"Season 1"/"Drama.S01E12.mp4")
                other=play_local.series_key(root/"B"/"Drama.S01E01.mp4")
                play_local.preferences(a,[90,120])
                self.assertEqual(play_local.preferences(b),(90,120))
                self.assertIsNone(play_local.preferences(other))
                play_local.preferences(b,[None,0])
                self.assertEqual(play_local.preferences(a),(None,0))
                self.assertIsNone(play_local.series_key(root/"Movie.mp4"))

    def setUp(self):
        self.p = player()
        self.tick = self.p["auto_skip"]

    def test_tv_power_cycle(self):
        p=self.p
        tick=p["hdmi_tick"]
        tick(False,1,0)
        tick(False,1,1)
        p["pause"].assert_called_once_with(1)
        self.assertEqual(p["pending"],42000)
        p["report_position"].assert_called_once()
        tick(True,2,30)
        tick(False,2,31)
        tick(True,3,40)
        tick(True,3,80)
        self.assertTrue(p["paused"])
        p["load_episode"].assert_not_called()
        p["pulse_id"]=lambda:3
        p["time"].monotonic.return_value=81
        p["resume_tv"]()
        p["load_episode"].assert_called_once_with(0,recover_at=42000)

    def test_tv_short_disconnect(self):
        p=self.p
        p["pulse_id"]=lambda:1
        p["hdmi_tick"](False,1,0)
        p["hdmi_tick"](True,1,1)
        p["time"].monotonic.return_value=2
        p["resume_tv"]()
        p["toggle"].assert_not_called()
        p["time"].monotonic.return_value=4
        p["hdmi_tick"](True,1,4)
        p["toggle"].assert_called_once()
        p["load_episode"].assert_not_called()

    def test_audio_recovery(self):
        p=self.p
        p.update(audio_probe=False,audio_server=1,pulse_id=lambda:2,threading=Mock(),
                 current=lambda:42000,playback_state=lambda:3,load_episode=Mock(),
                 GLib=Mock(),subprocess=Mock(),paused=True)
        p["check_audio"]()
        p["threading"].Thread.assert_not_called()
        p["paused"]=False
        def probe(stream):
            p["check_audio"]()
            p["subprocess"].check_output.side_effect=[b"hdmi",stream]
            with patch.dict(os.environ,PULSE_SINK="hdmi"):
                p["threading"].Thread.call_args[1]["target"]()
            callback,missing=p["GLib"].idle_add.call_args[0]
            return lambda:callback(missing)
        stale=probe(b"")
        p["generation"]+=1
        stale()
        probe(f'application.process.id = "{os.getpid()}"'.encode())()
        p["load_episode"].assert_not_called()
        p["audio_server"]=1
        probe(b"")()
        p["check_audio"]()
        p["load_episode"].assert_called_once_with(0,recover_at=42000)

    def test_natural_end(self):
        tick=self.p["natural_end"]
        self.assertFalse(tick(5,0,0))
        self.assertFalse(tick(3,9800,10000))
        self.assertFalse(tick(6,0,0))
        self.assertTrue(tick(5,0,0))
        self.assertFalse(tick(5,0,0))
        self.p["switch"].assert_called_once_with(1)
        self.p.update(index=1,generation=1,speed=2)
        tick(3,8500,10000)
        self.assertTrue(tick(5,0,0))
        self.p["quit_player"].assert_called_once()

    def test_not_finished(self):
        tick=self.p["natural_end"]
        tick(3,5000,10000)
        self.assertFalse(tick(5,0,0))
        for key in ("closing","dragging","paused","pending","generation"):
            tick(3,9800,10000)
            old=self.p[key]
            self.p[key]=1
            self.assertFalse(tick(5,0,0))
            self.p[key]=old
        self.p["switch"].assert_not_called()

    def test_default_and_manual(self):
        self.assertFalse(self.tick(500, 1800000))
        self.p["skip_seconds"].update(head=90, tail=120)
        self.assertTrue(self.tick(500, 1800000))
        self.p["sync_seek"].assert_called_once_with(90000)
        self.p["jump"](1000)
        self.p["pending"] = None
        self.assertFalse(self.tick(1100, 1800000))
        self.assertTrue(self.tick(1680000, 1800000))
        self.p["switch"].assert_called_once_with(1)

    def test_virtual_mount_revisit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "episode"
            path.write_bytes(b"start")
            with path.open("rb", buffering=0) as source:
                source.read(3)
                with patch.object(os, "open", side_effect=OSError(errno.ENOTCONN, "mount")):
                    for _ in range(2):
                        with os.fdopen(self.p["episode_fd"](source.fileno()), "rb") as handle:
                            self.assertEqual(handle.read(), b"start")
                self.assertEqual(os.fstat(source.fileno()).st_size, 5)

    def test_cold_open_and_postcredits(self):
        self.p["markers"] = self.p["chapter_ranges"]([
            dict(tags={"title":"片头曲"}, start_time="60", end_time="145"),
            dict(tags={"title":"End Credits"}, start_time="1680", end_time="1780")])
        self.assertFalse(self.tick(100, 1800000))
        self.assertTrue(self.tick(60100, 1800000))
        self.p["sync_seek"].assert_called_with(145000)
        self.p["pending"] = None
        self.assertTrue(self.tick(1680100, 1800000))
        self.p["sync_seek"].assert_called_with(1780000)
        self.p["switch"].assert_not_called()

    def test_stale_probe(self):
        import json, subprocess
        runner=Mock(wraps=subprocess)
        runner.check_output.return_value=b'{"chapters":[{"tags":{"title":"OP"},"start_time":0,"end_time":50}]}'
        self.p.update(json=json, subprocess=runner, GLib=Mock(), generation=2, closing=False)
        self.p["probe_chapters"](1, 1)
        self.p["GLib"].idle_add.call_args[0][0]()
        self.assertEqual(self.p["markers"], {})

    def test_guards(self):
        self.p["skip_seconds"].update(tail=90)
        for key,value in (("paused",True),("dragging",True),("pending",123),("fds",[1])):
            old=self.p[key]
            self.p[key]=value
            self.assertFalse(self.tick(1750000, 1800000))
            self.p[key]=old
        self.assertFalse(self.tick(40000, 60000))
        self.p["index"]=1
        self.assertTrue(self.tick(1750000, 1800000))
        self.p["quit_player"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
