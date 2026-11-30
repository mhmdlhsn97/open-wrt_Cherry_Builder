"""Tests that the Kconfig parser resolves .config values and visibility."""

import tempfile
import unittest
from pathlib import Path

from kconfig import KconfigParser


class KconfigResolveTests(unittest.TestCase):
    def _write_tree(self, root: Path):
        (root / 'Config.in').write_text(
            'config FOO\n'
            '\tbool "Foo support"\n'
            '\tdefault n\n'
            '\n'
            'config BAR\n'
            '\tbool "Bar depends on Foo"\n'
            '\tdepends on FOO\n'
        )
        (root / '.config').write_text('CONFIG_FOO=y\n')

    def test_resolve_uses_config_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_tree(root)
            parser = KconfigParser(str(root))
            parser.parse()
            self.assertEqual(parser.get_symbol('FOO').value, 'n', 'default should apply before .config load')

            parser.load_config(str(root / '.config'))
            parser.resolve()
            self.assertEqual(parser.get_symbol('FOO').value, 'y')
            self.assertTrue(parser.get_symbol('BAR').visible)

    def test_resolve_hides_dependents_of_disabled_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_tree(root)
            (root / '.config').write_text('# CONFIG_FOO is not set\n')
            parser = KconfigParser(str(root))
            parser.parse()
            parser.load_config(str(root / '.config'))
            parser.resolve()
            self.assertFalse(parser.get_symbol('BAR').visible)


if __name__ == '__main__':
    unittest.main()
