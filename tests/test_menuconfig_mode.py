"""Tests for the 'use .config from menuconfig' build mode."""

import tempfile
import unittest
from pathlib import Path

import app
from build_request import BuildRequest


class _Session:
    def __init__(self, build_path):
        self.build_path = Path(build_path)
        self.output = []
        self.status = 'starting'

    def add_output(self, line):
        self.output.append(line)

    def set_status(self, status):
        self.status = status
        return True


class MenuconfigModeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.build_path = Path(self._tmp.name)
        self.config_path = self.build_path / '.config'
        self.config_path.write_text('CONFIG_TARGET_ramips=y\n# CONFIG_PACKAGE_keepme is not set\n')
        self.commands = []
        self._real_run_command = app.run_command

        def fake_run_command(session, cmd, cwd=None, env=None):
            session.output.append(f'$ {cmd}')
            self.commands.append(cmd)
            return 0

        app.run_command = fake_run_command
        self.session = _Session(self.build_path)

    def tearDown(self):
        app.run_command = self._real_run_command
        self._tmp.cleanup()

    def test_build_request_round_trips_the_flag(self):
        request = BuildRequest.from_payload({
            'repo_url': 'https://github.com/openwrt/openwrt.git',
            'branch': 'main',
            'use_menuconfig_config': True,
        })
        self.assertTrue(request.use_menuconfig_config)
        self.assertTrue(request.to_dict()['use_menuconfig_config'])
        self.assertFalse(BuildRequest.from_payload({}).use_menuconfig_config)

    def test_form_fields_are_ignored_and_config_is_kept(self):
        before = self.config_path.read_text()
        result = app.configure_build(self.session, {
            'repo_url': 'https://github.com/openwrt/openwrt.git',
            'branch': 'main',
            'use_menuconfig_config': True,
            'target': 'ramips',
            'subtarget': 'mt7621',
            'profile': 'netis_n6r',
            'packages': ['luci'],
            'config_file': '/nonexistent/custom.config',
        })
        self.assertTrue(result)
        self.assertEqual(self.config_path.read_text(), before)
        self.assertNotIn('CONFIG_PACKAGE_luci=y', self.config_path.read_text())
        self.assertIn('make defconfig', self.commands)
        joined = '\n'.join(self.session.output)
        self.assertIn('Using the .config saved by menuconfig', joined)
        self.assertIn('Ignoring the custom config file', joined)

    def test_missing_config_fails_with_clear_message(self):
        self.config_path.unlink()
        result = app.configure_build(self.session, {
            'repo_url': 'https://github.com/openwrt/openwrt.git',
            'branch': 'main',
            'use_menuconfig_config': True,
        })
        self.assertFalse(result)
        self.assertIn('has no .config', '\n'.join(self.session.output))

    def test_disabled_mode_still_applies_the_form_target(self):
        result = app.configure_build(self.session, {
            'repo_url': 'https://github.com/openwrt/openwrt.git',
            'branch': 'main',
            'target': 'ramips',
            'subtarget': 'mt7621',
            'use_menuconfig_config': False,
        })
        self.assertTrue(result)
        self.assertIn('CONFIG_TARGET_ramips', self.config_path.read_text())


if __name__ == '__main__':
    unittest.main()
