import tempfile
import unittest
from pathlib import Path

from kconfig import KconfigParser, KconfigMenu, KconfigComment, KconfigChoice
from cli_menuconfig import CursesMenuconfig, run_menuconfig


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class CliMenuconfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _make_tree(self):
        _write(self.root / "target" / "Config.in", 'menu "Target options"\nendmenu\n')
        _write(self.root / "target" / "linux" / "ar71xx" / "Config.in",
               'menu "AR71XX"\nendmenu\n')
        _write(self.root / "target" / "linux" / "ar71xx" / "image" / "Config.in",
               'comment "Devices"\n')
        _write(self.root / "package" / "network" / "firewall" / "Config.in",
               'config PACKAGE_firewall\n\tbool "firewall"\n\tdefault n\nendmenu\n')
        _write(self.root / "package" / "utils" / "vim" / "Config.in",
               'config PACKAGE_vim\n\tbool "vim"\n\tdefault y\nendmenu\n')

    def test_parse_openwrt_builds_tree(self):
        self._make_tree()
        parser = KconfigParser(str(self.root))
        nodes = parser.parse_openwrt(target="ar71xx")
        names = {getattr(n["node"], "name", None) or getattr(n["node"], "text", None) for n in nodes}
        self.assertIn("PACKAGE_firewall", names)
        self.assertIn("PACKAGE_vim", names)
        kinds = {n["node"].__class__.__name__ for n in nodes}
        self.assertIn("KconfigSymbol", kinds)
        self.assertIn("KconfigMenu", kinds)
        self.assertIn("KconfigComment", kinds)

    def test_toggle_bool_symbol(self):
        self._make_tree()
        parser = KconfigParser(str(self.root))
        parser.parse_openwrt(target="ar71xx")
        ui = CursesMenuconfig(parser)
        sym = parser.get_symbol("PACKAGE_firewall")  # default n
        self.assertIsNotNone(sym)
        self.assertFalse(ui._is_y(ui._sym_value(sym)))
        ui._toggle_symbol(sym)
        self.assertTrue(ui._is_y(ui._sym_value(sym)))
        ui._toggle_symbol(sym)
        self.assertFalse(ui._is_y(ui._sym_value(sym)))

    def test_choice_mutual_exclusion(self):
        self._make_tree()
        _write(self.root / "package" / "kernel" / "usb" / "Config.in",
               'choice\n\tprompt "USB mode"\n\tconfig USB_MODE_A\n\t\tbool "mode A"\n\tconfig USB_MODE_B\n\t\tbool "mode B"\n\tdefault USB_MODE_A\nendchoice\n')
        parser = KconfigParser(str(self.root))
        parser.parse_openwrt(target="ar71xx")
        ui = CursesMenuconfig(parser)
        a = parser.get_symbol("USB_MODE_A")
        b = parser.get_symbol("USB_MODE_B")
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        ui._toggle_symbol(b)
        self.assertTrue(ui._is_y(ui._sym_value(b)))
        self.assertFalse(ui._is_y(ui._sym_value(a)))

    def test_save_writes_config(self):
        self._make_tree()
        parser = KconfigParser(str(self.root))
        parser.parse_openwrt(target="ar71xx")
        ui = CursesMenuconfig(parser)
        sym = parser.get_symbol("PACKAGE_firewall")  # default n
        ui._toggle_symbol(sym)  # n -> y
        out = self.root / ".config"
        ui.config_path = out
        path = ui._save()
        self.assertEqual(path, str(out))
        content = out.read_text()
        self.assertIn("CONFIG_PACKAGE_firewall=y", content)

    def test_run_menuconfig_missing_path(self):
        self.assertEqual(run_menuconfig("/nonexistent/path/xyz"), 2)

    def test_visible_entries_honor_collapse(self):
        # A menu that actually contains a symbol so expanding changes the count.
        _write(self.root / "target" / "Config.in",
               'menu "Target options"\n\tconfig FOO_OPTION\n\t\tbool "foo option"\nendmenu\n')
        _write(self.root / "package" / "network" / "firewall" / "Config.in",
               'config PACKAGE_firewall\n\tbool "firewall"\n\tdefault n\nendmenu\n')
        parser = KconfigParser(str(self.root))
        parser.parse_openwrt(target="ar71xx")
        ui = CursesMenuconfig(parser)
        visible = ui._visible_entries()
        self.assertGreaterEqual(len(visible), 1)
        menus = [n for n, _ in visible if isinstance(n, KconfigMenu)]
        self.assertTrue(menus)
        before = len(visible)
        ui.expanded.add(id(menus[0]))
        after = len(ui._visible_entries())
        self.assertGreater(after, before)


if __name__ == "__main__":
    unittest.main()
