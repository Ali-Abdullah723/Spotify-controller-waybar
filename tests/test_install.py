"""Run with: python3 -m unittest discover tests"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import install  # noqa: E402


class InstallTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="with space ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.waybar = self.home / ".config/waybar"
        self.proc = self.root / "proc"
        self.system = self.root / "etc"
        for d in (self.waybar, self.proc, self.system):
            d.mkdir(parents=True)
        # Nothing here may see the real home folder or the real running bar.
        for patch in (mock.patch.dict(os.environ, {"HOME": str(self.home)}),
                      mock.patch.object(install, "PROC", self.proc),
                      mock.patch.object(install, "SYSTEM_DIR", self.system),
                      mock.patch.object(install, "check_dependencies")):
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("XDG_CONFIG_HOME", "WAYBAR_CONFIG_DIR"):
            os.environ.pop(name, None)

    def file(self, path, text=""):
        path = self.waybar / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            install.main([str(a) for a in args])
        return out.getvalue()

    def fails(self, *args):
        with self.assertRaises(SystemExit) as e:
            self.run_main(*args)
        return str(e.exception)

    def bars(self, path):
        return install.parse_bars(install.read(path), path)

    def fake_waybar(self, pid, *argv):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "comm").write_text("waybar\n")
        (d / "cmdline").write_bytes("\0".join(["waybar", *map(str, argv), ""]).encode())
        (d / "cwd").symlink_to(self.waybar)

    def round_trip(self, text, *args, key="modules-left", bar=0, name="config"):
        """Install, check, install again, uninstall; return the installed list."""
        config, style = self.file(name, text), self.file("style.css", "* { color: red; }")
        self.run_main(*args)
        installed = self.bars(config)[bar]
        self.assertIn("custom/spotify-play", installed)
        self.assertIn("#custom-spotify-play", style.read_text())
        before = config.read_bytes(), style.read_bytes()
        self.assertIn("Nothing to change", self.run_main(*args))
        self.assertEqual(before, (config.read_bytes(), style.read_bytes()))
        self.run_main("--uninstall")
        self.assertEqual(config.read_bytes(), text.encode())
        self.assertEqual(style.read_text(), "* { color: red; }")
        return installed[key]

    def test_config_shapes(self):
        g = install.GROUP
        for text, expected in (
            ('{"modules-left": []}', [g]),
            ('{}', [g]),
            ('{"modules-right": ["clock"]}', [g]),
            ('{"modules-left": ["a", "wlr/taskbar", "b"]}', ["a", "wlr/taskbar", g, "b"]),
            ('{ // "group/spotify"\n"modules-left": ["a", /* "x" */ "b",],'
             ' "clock": {"format": "http://x // {:%H}"},}', ["a", "b", g]),
            ('{\r\n"modules-left": ["a"],\r\n"cpu": {"format": "\\xf0 \\\\x"}\r\n}\r\n', ["a", g]),
            ('{"group/x": {"modules-left": ["no"]}, "modules-left": ["a"]}', ["a", g]),
        ):
            with self.subTest(text):
                self.assertEqual(self.round_trip(text), expected)

    def test_config_jsonc_and_side(self):
        self.assertEqual(self.round_trip('{"modules-right": ["clock"]}', "--side", "right",
                                         key="modules-right", name="config.jsonc"),
                         ["clock", install.GROUP])

    def test_several_bars(self):
        text = '[{"modules-right": ["x"]}, {"modules-left": ["a"]}, {"modules-left": ["b"]}]'
        self.assertEqual(self.round_trip(text, bar=1), ["a", install.GROUP])
        self.assertEqual(self.round_trip(text, "--bar", 3, bar=2), ["b", install.GROUP])
        self.assertEqual(self.round_trip(text, "--bar", 1), [install.GROUP])
        self.assertIn("between 1 and 3", self.fails("--bar", 4))

    def test_one_pill_per_bar(self):
        text = '[{"modules-left": ["a"]}, {"modules-left": ["b"]}]'
        config = self.file("config", text)
        self.file("style.css")
        self.run_main()
        self.run_main("--bar", 2)
        self.assertEqual([b["modules-left"] for b in self.bars(config)],
                         [["a", install.GROUP], ["b", install.GROUP]])
        self.assertIn("Nothing to change", self.run_main("--bar", 2))
        self.run_main("--uninstall")
        self.assertEqual(config.read_text(), text)

    def test_list_in_included_file(self):
        for include in ('"~/.config/waybar/parts/*.jsonc"', '["missing", "parts/a.jsonc"]',
                        '["$HOME/.config/waybar/parts/a.jsonc"]'):
            with self.subTest(include):
                main = self.file("config", '{"include": %s}' % include)
                part = self.file("parts/a.jsonc", '{"modules-left": ["a"], "include": "config"}')
                self.file("style.css")
                old = main.read_text(), part.read_text()
                self.run_main()
                self.assertEqual(main.read_text(), old[0])
                self.assertEqual(self.bars(part)[0]["modules-left"], ["a", install.GROUP])
                self.assertIn("Nothing to change", self.run_main())
                self.run_main("--uninstall")
                self.assertEqual((main.read_text(), part.read_text()), old)

    def test_running_bar_wins(self):
        self.file("config", '{"modules-left": []}')
        self.file("style.css")
        for pid, args in ((1, ("-c", "t/cfg", "-s", "t/s.css")),
                          (2, ("--config=t/cfg", "--style=t/s.css"))):
            with self.subTest(args):
                config, style = self.file("t/cfg", '{"modules-left": ["a"]}'), self.file("t/s.css")
                self.fake_waybar(pid, *args)
                self.run_main()
                self.assertIn(install.GROUP, self.bars(config)[0]["modules-left"])
                self.assertIn("spotify", style.read_text())
                (self.proc / str(pid) / "comm").write_text("gone")
        self.assertEqual((self.waybar / "config").read_text(), '{"modules-left": []}')

    def test_several_running_bars(self):
        a, b = self.file("a", "{}"), self.file("b", "{}")
        style = self.file("s.css")
        self.fake_waybar(1, "-c", a, "-s", style)
        self.fake_waybar(2, "-c", b, "-s", style)
        self.assertIn("several Waybars", self.fails())
        self.run_main("--config", b)
        self.assertEqual(a.read_text(), "{}")
        self.assertIn("spotify", b.read_text())

    def test_config_folders(self):
        for var, folder in (("XDG_CONFIG_HOME", "xdg/waybar"), ("WAYBAR_CONFIG_DIR", "own")):
            with self.subTest(var):
                d = self.root / folder
                config = self.file(d / "config", '{"modules-left": []}')
                self.file(d / "style.css")
                value = d.parent if var == "XDG_CONFIG_HOME" else d
                with mock.patch.dict(os.environ, {var: str(value)}):
                    self.run_main()
                self.assertIn("spotify", config.read_text())

    def test_system_defaults_are_copied(self):
        config = self.file(self.system / "config.jsonc", '{"modules-left": ["a"]}')
        style = self.file(self.system / "style.css", "* {}")
        self.run_main()
        self.assertEqual((config.read_text(), style.read_text()), ('{"modules-left": ["a"]}', "* {}"))
        self.assertIn(install.GROUP, self.bars(self.waybar / "config.jsonc")[0]["modules-left"])
        self.assertTrue((self.waybar / "style.css").read_text().startswith("* {}"))

    def test_light_and_dark_styles(self):
        self.file("config", "{}")
        styles = [self.file(f"style{v}.css") for v in ("", "-light", "-dark")]
        self.run_main()
        self.assertTrue(all("spotify" in s.read_text() for s in styles))
        self.run_main("--uninstall")
        self.assertFalse(any(s.read_text() for s in styles))

    def test_restores_missing_style(self):
        self.file("config", "{}")
        style = self.file("style.css")
        self.run_main()
        style.write_text("")
        self.run_main()
        self.assertIn("spotify", style.read_text())

    def test_hand_install_is_left_alone(self):
        text = '{"modules-left": ["group/spotify"]}'
        config, style = self.file("config", text), self.file("style.css")
        self.assertIn("by hand", self.run_main())
        self.run_main("--uninstall")
        self.assertEqual((config.read_text(), style.read_text()), (text, ""))

    def test_refuses_without_changing_anything(self):
        style = self.file("style.css")
        for text in ('{"modules-left": [', '[]', '["a"]', '{"modules-left": "a"}',
                     '{"custom/spotify-play": {"exec": "mine"}, "modules-left": []}'):
            with self.subTest(text):
                config = self.file("config", text)
                self.fails()
                self.assertEqual((config.read_text(), style.read_text()), (text, ""))
        config = self.file("config", "{}")
        style.chmod(0o444)
        self.assertIn("read-only", self.fails())
        self.assertEqual(config.read_text(), "{}")

    def test_symlinks_are_kept(self):
        real = self.file("dots/config", "{}")
        link = self.waybar / "config"
        link.symlink_to(real)
        self.file("style.css")
        self.run_main()
        self.assertTrue(link.is_symlink())
        self.assertIn("spotify", real.read_text())

    def test_nothing_found(self):
        self.assertIn("no Waybar config", self.fails())


if __name__ == "__main__":
    unittest.main()
