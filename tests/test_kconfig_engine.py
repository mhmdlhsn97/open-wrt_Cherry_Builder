"""Tests for the KconfigLib-backed engine (kconfig_engine.py)."""

import tempfile
import unittest
from pathlib import Path

from kconfig_engine import KconfigEngine

CONFIG_IN = '''\
mainmenu "Engine test"

config MODULES
\tmodules
\tbool
\tdefault y

menu "General"

config FOO
\tbool "Foo support"
\tdefault n

config BAR
\ttristate "Bar (needs Foo)"
\tdepends on FOO

config NAME
\tstring "Name"
\tdefault "hello"

choice
\tprompt "Pick one"
\tdefault PICK_A

config PICK_A
\tbool "A"

config PICK_B
\tbool "B"

endchoice

endmenu

source "sub/Config.in"
source "glob/*.in"
'''

SUB_CONFIG_IN = '''\
menu "Sub"

config SUB_OPT
\tbool "Sub option"
\tdefault y

source "local.in"

endmenu
'''

LOCAL_CONFIG_IN = '''\
config LOCAL_OPT
\tbool "Local option"
\tdefault n
'''

CONFIG_FILE = '''\
# test header
CONFIG_FOO=y
CONFIG_NAME="world"
CONFIG_PICK_B=y
'''


class KconfigEngineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tree = Path(self._tmp.name)
        (self.tree / "Config.in").write_text(CONFIG_IN)
        (self.tree / "sub").mkdir()
        (self.tree / "sub" / "Config.in").write_text(SUB_CONFIG_IN)
        (self.tree / "sub" / "local.in").write_text(LOCAL_CONFIG_IN)
        (self.tree / ".config").write_text(CONFIG_FILE)
        self.engine = KconfigEngine(self.tree)

    def tearDown(self):
        self._tmp.cleanup()

    def _nodes(self):
        return {node.get("name"): node for node in self.engine.tree()["nodes"] if node.get("name")}

    def test_openwrt_dialect_is_tolerated(self):
        extensions = self.engine.extensions
        self.assertGreaterEqual(extensions.get("bare_modules", 0), 1)
        self.assertGreaterEqual(extensions.get("glob_source", 0), 1)
        self.assertGreaterEqual(extensions.get("relative_source", 0), 1)

    def test_config_values_are_loaded(self):
        values = self.engine.values()
        self.assertEqual(values["FOO"], "y")
        self.assertEqual(values["NAME"], "world")
        self.assertEqual(self.engine.kconf.syms["MODULES"].str_value, "y")

    def test_tree_contains_menu_and_symbols(self):
        nodes = self._nodes()
        for name in ("FOO", "BAR", "NAME", "PICK_A", "PICK_B", "SUB_OPT", "LOCAL_OPT"):
            self.assertIn(name, nodes, name)
        self.assertEqual(nodes["FOO"]["sym_type"], "bool")
        self.assertEqual(nodes["BAR"]["sym_type"], "tristate")
        self.assertEqual(nodes["BAR"]["depends_on"], "FOO")
        self.assertTrue(nodes["FOO"]["visible"])
        self.assertEqual(nodes["NAME"]["value"], "world")

    def test_dependency_visibility_follows_values(self):
        self.engine.set_values({"FOO": "n"})
        tree = self.engine.tree(mode="all")
        bar = next(node for node in tree["nodes"] if node.get("name") == "BAR")
        self.assertFalse(bar["visible"])
        self.engine.set_values({"FOO": "y"})
        tree = self.engine.tree(mode="all")
        bar = next(node for node in tree["nodes"] if node.get("name") == "BAR")
        self.assertTrue(bar["visible"])

    def test_save_writes_config_and_backup(self):
        self.engine.set_values({"FOO": "y", "NAME": "quoted", "BAR": "m"})
        path = self.engine.save()
        text = path.read_text()
        self.assertIn("CONFIG_FOO=y", text)
        self.assertIn('CONFIG_NAME="quoted"', text)
        self.assertIn("CONFIG_BAR=m", text)
        self.assertTrue((self.tree / ".config.old").is_file())
        self.assertIn("CONFIG_FOO=y", (self.tree / ".config.old").read_text())

    def test_choice_is_mutually_exclusive(self):
        self.engine.set_values({"PICK_A": "y"})
        text = self.engine.save().read_text()
        self.assertIn("CONFIG_PICK_A=y", text)
        self.assertIn("# CONFIG_PICK_B is not set", text)

    def test_header_is_preserved(self):
        self.engine.set_values({"FOO": "y"})
        text = self.engine.save().read_text()
        self.assertTrue(text.startswith("# test header"))


if __name__ == "__main__":
    unittest.main()
