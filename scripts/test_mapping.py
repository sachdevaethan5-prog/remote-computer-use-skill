"""Unit tests for the pure parts of fastcall act/snap. Stdlib only, injects nothing.
Run: .venv\\Scripts\\python.exe next\\test_mapping.py
"""
import ctypes, json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastcall as fc

# left monitor at negative x, primary at 0,0, a 4K monitor on the right
MONS = [(-1920, 0, 1920, 1080, False), (0, 0, 2560, 1440, True), (2560, -200, 3840, 2160, False)]
VIRT = (-1920, -200, 1920 + 2560 + 3840, 2160)


class Mapping(unittest.TestCase):
    def test_default_mapping_is_primary_1280(self):
        m = fc.default_mapping(MONS)
        self.assertEqual((m["left"], m["top"], m["out_w"], m["out_h"]), (0, 0, 1280, 720))
        self.assertEqual(m["scale"], 2.0)
        self.assertEqual(fc.map_point(640, 360, m), (1280, 720))

    def test_negative_origin_monitor(self):
        m = fc.make_mapping(MONS[0][:4], *fc.scaled_size(1920, 1080, 1280))
        self.assertEqual(fc.map_point(0, 0, m), (-1920, 0))
        self.assertEqual(fc.map_point(1280, 720, m), (0, 1080))
        self.assertEqual(fc.map_point(640, 360, m), (-960, 540))

    def test_fractional_scale(self):
        m = fc.make_mapping((0, 0, 1920, 1080), 1280, 720)
        self.assertEqual(m["scale"], 1.5)
        self.assertEqual(fc.map_point(101, 33, m), (152, 50))  # 151.5 -> 152, 49.5 -> 50 (round half even)
        m = fc.make_mapping((2560, -200, 3840, 2160), *fc.scaled_size(3840, 2160, 1366))
        self.assertEqual((m["out_w"], m["out_h"]), (1366, 768))
        x, y = fc.map_point(683, 384, m)
        self.assertEqual((x, y), (2560 + 1920, -200 + 1080))

    def test_all_monitors_mapping(self):
        m = fc.make_mapping(VIRT, *fc.scaled_size(VIRT[2], VIRT[3], 1280))
        self.assertEqual(fc.map_point(0, 0, m), (-1920, -200))

    def test_window_crop(self):
        win = (-300, 100, 800, 600)  # straddles the left monitor and the primary
        r = fc.clip_rect(win, VIRT)
        self.assertEqual(r, win)
        m = fc.make_mapping(r, *fc.scaled_size(800, 600, 1280))  # never upscales
        self.assertEqual((m["out_w"], m["out_h"], m["scale"]), (800, 600, 1.0))
        self.assertEqual(fc.map_point(10, 20, m), (-290, 120))
        self.assertEqual(fc.clip_rect((-2500, -500, 1000, 1000), VIRT), (-1920, -200, 420, 700))
        self.assertIsNone(fc.clip_rect((99999, 0, 10, 10), VIRT))

    def test_clamp(self):
        self.assertEqual(fc.clamp_point((-5000, 5000), VIRT), (-1920, 1959))
        self.assertEqual(fc.clamp_point((10, 10), VIRT), (10, 10))
        m = fc.default_mapping(MONS)
        plan = fc.build_plan([("click", "99999,-99999")], m, VIRT)
        self.assertEqual(plan[0]["pt"], (VIRT[0] + VIRT[2] - 1, -200))

    def test_abs(self):
        plan = fc.build_plan([("click", "-100,5"), ("drag", "-10,0,20,30")], None, VIRT, absolute=True)
        self.assertEqual(plan[0]["pt"], (-100, 5))
        self.assertEqual((plan[1]["pt"], plan[1]["pt2"]), ((-10, 0), (20, 30)))

    def test_monitor_rect(self):
        self.assertEqual(fc.monitor_rect("primary", MONS, VIRT)[0], (0, 0, 2560, 1440))
        self.assertEqual(fc.monitor_rect("0", MONS, VIRT)[0], (-1920, 0, 1920, 1080))
        self.assertEqual(fc.monitor_rect("all", MONS, VIRT)[0], VIRT)
        with self.assertRaises(ValueError):
            fc.monitor_rect("7", MONS, VIRT)


class Keys(unittest.TestCase):
    def test_combos(self):
        self.assertEqual(fc.parse_keys("enter"), [([], 0x0D)])
        self.assertEqual(fc.parse_keys("ctrl+s"), [([0x11], 0x53)])
        self.assertEqual(fc.parse_keys("Ctrl+Shift+T"), [([0x11, 0x10], 0x54)])
        self.assertEqual(fc.parse_keys("alt+tab win+d"), [([0x12], 0x09), ([0x5B], 0x44)])
        self.assertEqual(fc.parse_keys("f5 F24 pagedown"), [([], 0x74), ([], 0x87), ([], 0x22)])
        self.assertEqual(fc.parse_keys("ctrl+a ctrl+1 esc"), [([0x11], 0x41), ([0x11], 0x31), ([], 0x1B)])
        self.assertEqual(fc.parse_keys("ctrl++"), [([0x11], 0xBB)])
        self.assertEqual(fc.parse_keys("win"), [([], 0x5B)])
        self.assertEqual(fc.parse_keys("left up insert delete home end"),
                         [([], v) for v in (0x25, 0x26, 0x2D, 0x2E, 0x24, 0x23)])

    def test_bad_keys(self):
        for bad in ("", "ctrl+", "foo", "a+b", "f25"):
            with self.assertRaises(ValueError, msg=bad):
                fc.parse_keys(bad)


class Args(unittest.TestCase):
    def test_order_and_options(self):
        acts, opts = fc.parse_act_args(["--click", "640,360", "--width", "1000", "--type", "hi there",
                                        "--key=ctrl+s", "--dry-run", "--scroll", "1,2,down"])
        self.assertEqual(acts, [("click", "640,360"), ("type", "hi there"), ("key", "ctrl+s"),
                                ("scroll", "1,2,down")])
        self.assertEqual(opts, {"width": "1000", "dry-run": True})

    def test_values_starting_with_dash(self):
        acts, _ = fc.parse_act_args(["--click", "-100,5", "--type", "-x"])
        self.assertEqual(acts, [("click", "-100,5"), ("type", "-x")])

    def test_powershell_split_array(self):
        acts, _ = fc.parse_act_args(["--click", "640", "360", "--scroll", "1", "2", "down", "5"])
        self.assertEqual(acts, [("click", "640,360"), ("scroll", "1,2,down,5")])
        acts, _ = fc.parse_act_args(["--click", "640 360"])
        self.assertEqual(fc.build_plan(acts, None, VIRT, absolute=True)[0]["pt"], (640, 360))

    def test_errors(self):
        for argv in (["--bogus", "1"], ["--click"], ["stray"], ["--type", "a", "5"]):
            with self.assertRaises(ValueError, msg=argv):
                fc.parse_act_args(argv)
        for acts in ([("click", "1")], [("scroll", "1,2,sideways")], [("drag", "1,2,3")]):
            with self.assertRaises(ValueError, msg=acts):
                fc.build_plan(acts, None, VIRT, absolute=True)

    def test_json_file(self):
        spec = {"actions": [{"click": [640, 360]}, {"type": "say \"hi\""}, {"key": "enter"}],
                "settle": 0.2, "no_shot": True, "keep": False}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(spec, f)
        try:
            acts, opts = fc.parse_act_args(["@" + f.name, "--width", "800"])
        finally:
            os.unlink(f.name)
        self.assertEqual(acts, [("click", "640,360"), ("type", 'say "hi"'), ("key", "enter")])
        self.assertEqual(opts, {"settle": "0.2", "no-shot": True, "width": "800"})

    def test_type_text(self):
        self.assertEqual(fc.read_text(r"a\nb\tc"), "a\nb\tc")
        with tempfile.NamedTemporaryFile("wb", suffix=".txt", delete=False) as f:
            f.write(b'He said "yes"\r\nline2 \\n stays')
        try:
            self.assertEqual(fc.read_text("@" + f.name), 'He said "yes"\nline2 \\n stays')
        finally:
            os.unlink(f.name)
        self.assertEqual(fc.read_text("@not-a-file"), "@not-a-file")


class Snap(unittest.TestCase):
    # same shape the server sends (indented by 4); T--, L--, | stand for the box characters
    TEXT = ("\n    Cursor Position: (1, 2)\n    Visible Displays: 0:A (0,0,10,10) primary\n\n    Active Desktop:\n"
            "    Name\n\n    Opened Windows:\n    x\n\n\n    UI Tree:\n    desktop\n"
            "    T-- window \"Notepad\"\n"
            "    |   T-- pane \"Body\"\n"
            "    |   L-- (10,20) button \"Save\"  [action: click]\n"
            "    L-- window \"Calculator\"\n"
            "        L-- (30,40) button \"7\"  [action: click]\n"
            ).replace("T--", fc._TEE + fc._BAR * 2).replace("L--", fc._ELBOW + fc._BAR * 2).replace("|", chr(0x2502))

    def test_window_filter(self):
        out = fc.filter_snapshot(self.TEXT, window="note")
        self.assertIn("Save", out)
        self.assertNotIn("Calculator", out)
        self.assertIn("Cursor Position", out)

    def test_interactive_and_limit(self):
        out = fc.filter_snapshot(self.TEXT, interactive_only=True)
        self.assertNotIn("Body", out)
        self.assertIn('"7"', out)
        out = fc.filter_snapshot(self.TEXT, max_lines=2)
        self.assertIn("3 more lines cut", out)
        self.assertIn("no window section", fc.filter_snapshot(self.TEXT, window="zzz"))


class Structs(unittest.TestCase):
    def test_input_size(self):
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(fc.INPUT), 40)
            self.assertEqual(ctypes.sizeof(fc.MOUSEINPUT), 32)
            self.assertEqual(ctypes.sizeof(fc.KEYBDINPUT), 24)
        else:
            self.assertEqual(ctypes.sizeof(fc.INPUT), 28)


if __name__ == "__main__":
    unittest.main(verbosity=1)
