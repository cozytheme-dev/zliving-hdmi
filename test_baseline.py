import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import baseline as b


class BaselineTests(unittest.TestCase):
    def test_no_probes_outside_supported_context(self):
        for system, uid in (("Darwin", 501), ("Linux", 0)):
            with patch("platform.system", return_value=system), patch("os.geteuid", return_value=uid), \
                    patch.object(b, "query", side_effect=AssertionError), self.assertRaises(ValueError):
                b.inventory()

    def test_only_metadata_no_leaf_reads_or_link_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp).resolve()
            (parent / "private").write_text("not a report")
            (parent / "alias").symlink_to(parent)
            with patch("builtins.open", side_effect=AssertionError):
                self.assertEqual(b.metadata(str(parent / "private"))["kind"], "file")
                self.assertEqual(b.metadata(str(parent / "alias"))["kind"], "unexpected")
                self.assertEqual(b.metadata(str(parent / "alias/private"))["kind"], "unknown")
                self.assertEqual(b.metadata(str(parent / "missing"))["kind"], "missing")

    def test_redacted_report_with_active_mode(self):
        def fixture(*args):
            if args[0] == "systemctl":
                self.assertIn("show", args)
                return "Description=private\nActiveState=active\nLoadState=loaded\nUnitFileState=private"
            if args[0] == "pactl":
                return "1 private.HDMI-stereo x\n2 analog x"
            self.assertEqual(args, ("xrandr", "--current"))
            return ("HDMI-private connected primary 1920x1080+0+0\n   1920x1080  60.00 59.94*+\n"
                    "DP-1 connected (normal)\n   800x600   50.00*")
        with patch.dict(os.environ, DISPLAY=":0"), patch.object(b, "query", side_effect=fixture), \
                patch("platform.system", return_value="Linux"), patch("os.geteuid", return_value=501), \
                patch.object(b, "metadata", return_value={"kind": "missing"}):
            result = b.inventory()
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["hdmi_sinks"], 1)
        self.assertEqual(result["active_outputs"], [dict(hdmi=True, size="1920x1080", hz=59.94)])
        self.assertEqual(result["services"]["hdmi-tv.service"]["ActiveState"], "active")
        self.assertEqual(result["services"]["hdmi-player.socket"]["UnitFileState"], "unknown")

    def test_missing_access_is_not_a_clean_machine(self):
        with patch.dict(os.environ, DISPLAY="localhost:10"), patch.object(b, "query", return_value=None) as q, \
                patch("platform.system", return_value="Linux"), patch("os.geteuid", return_value=501), \
                patch.object(b, "metadata", return_value={"kind": "unknown"}):
            report = b.inventory()
        self.assertIsNone(report["active_outputs"])
        self.assertIsNone(report["hdmi_sinks"])
        self.assertNotIn("xrandr", [c.args[0] for c in q.call_args_list])
        self.assertEqual(report["services"]["hdmi-tv.service"]["ActiveState"], "unknown")


if __name__ == "__main__":
    unittest.main()
