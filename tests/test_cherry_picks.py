"""Cherry-pick application tests (conflict logging, skip-empty, state preserve)."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import app


class _Session:
    def __init__(self):
        self.output = []
        self.status = 'preparing_repos_final'

    def add_output(self, line):
        self.output.append(line)


def _git(cwd, *args, check=True):
    return subprocess.run(
        ['git', *args], cwd=str(cwd), capture_output=True, text=True, check=check
    )


class CherryPickTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'config', 'user.email', 'test@example.com')
        _git(self.repo, 'config', 'user.name', 'Test')
        (self.repo / 'a.txt').write_text('line1\nline2\n')
        _git(self.repo, 'add', 'a.txt')
        _git(self.repo, 'commit', '-qm', 'base')
        _git(self.repo, 'checkout', '-qB', 'main')
        _git(self.repo, 'checkout', '-qb', 'feature')
        (self.repo / 'b.txt').write_text('feature file\n')
        _git(self.repo, 'add', 'b.txt')
        _git(self.repo, 'commit', '-qm', 'feature: add b.txt')
        self.clean_sha = _git(self.repo, 'rev-parse', 'HEAD').stdout.strip()
        _git(self.repo, 'checkout', '-q', 'main')

        self.session = _Session()
        self._real_run_command = app.run_command
        app.run_command = self._fake_run_command

    def tearDown(self):
        app.run_command = self._real_run_command
        self._tmp.cleanup()

    @staticmethod
    def _fake_run_command(session, cmd, cwd=None, env=None):
        session.output.append(f'$ {cmd}')
        proc = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True)
        for line in ((proc.stdout or '') + (proc.stderr or '')).splitlines():
            session.output.append(line)
        return proc.returncode

    def test_clean_pick_is_applied(self):
        summary = app._apply_cherry_picks(self.session, self.repo, [self.clean_sha])
        self.assertIsNone(summary['failed'])
        self.assertEqual(summary['applied'], [self.clean_sha])
        self.assertEqual(summary['conflicts'], {})
        self.assertTrue((self.repo / 'b.txt').is_file())

    def test_conflict_is_logged_and_resolved_with_theirs(self):
        _git(self.repo, 'checkout', '-q', 'feature')
        (self.repo / 'a.txt').write_text('line1\nFEATURE\n')
        _git(self.repo, 'commit', '-qam', 'feature: change a.txt')
        conflict_sha = _git(self.repo, 'rev-parse', 'HEAD').stdout.strip()
        _git(self.repo, 'checkout', '-q', 'main')
        (self.repo / 'a.txt').write_text('line1\nMASTER\n')
        _git(self.repo, 'commit', '-qam', 'main: change a.txt')

        summary = app._apply_cherry_picks(self.session, self.repo, [conflict_sha])
        self.assertIsNone(summary['failed'])
        self.assertEqual(summary['applied'], [conflict_sha])
        self.assertEqual(summary['conflicts'][conflict_sha], ['a.txt'])
        self.assertEqual((self.repo / 'a.txt').read_text(), 'line1\nFEATURE\n')
        joined = '\n'.join(self.session.output)
        self.assertIn('CONFLICT in', joined)
        self.assertIn('conflict: a.txt', joined)
        self.assertIn('-X theirs', joined)

    def test_already_applied_commit_is_skipped(self):
        first = app._apply_cherry_picks(self.session, self.repo, [self.clean_sha])
        self.assertEqual(first['applied'], [self.clean_sha])
        second = app._apply_cherry_picks(self.session, self.repo, [self.clean_sha])
        self.assertIsNone(second['failed'])
        self.assertEqual(second['applied'], [])
        self.assertEqual(second['skipped'], [self.clean_sha])
        self.assertIn('produced no changes', '\n'.join(self.session.output))

    def test_unknown_commit_fails(self):
        summary = app._apply_cherry_picks(self.session, self.repo, ['deadbeef' * 5])
        self.assertEqual(summary['failed'], 'deadbeef' * 5)
        self.assertIn('was not found', '\n'.join(self.session.output))


class PreserveTreeStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tree = self.root / 'openwrt_abcd1234'
        self.tree.mkdir()
        (self.tree / '.config').write_text('CONFIG_FOO=y\n')
        (self.tree / 'feeds' / 'luci').mkdir(parents=True)
        (self.tree / 'feeds' / 'luci' / 'marker').write_text('feed')
        (self.tree / 'package' / 'feeds').mkdir(parents=True)
        (self.tree / 'package' / 'feeds' / 'luci').mkdir()
        (self.tree / 'tmp').mkdir()
        (self.tree / 'tmp' / '.config-package.in').write_text('pkg\n')

    def tearDown(self):
        self._tmp.cleanup()

    def test_state_is_preserved_and_restored(self):
        state = app._preserve_tree_state(self.tree)
        self.assertIsNotNone(state)
        self.assertIn('.config', state['moved'])
        self.assertIn('feeds', state['moved'])
        self.assertIn('package/feeds', state['moved'])
        self.assertIn('tmp', state['moved'])
        self.assertFalse((self.tree / '.config').exists())

        shutil.rmtree(self.tree)
        self.tree.mkdir()

        app._restore_tree_state(self.tree, state, _Session())
        self.assertEqual((self.tree / '.config').read_text(), 'CONFIG_FOO=y\n')
        self.assertTrue((self.tree / 'feeds' / 'luci' / 'marker').is_file())
        self.assertTrue((self.tree / 'package' / 'feeds' / 'luci').is_dir())
        self.assertTrue((self.tree / 'tmp' / '.config-package.in').is_file())
        self.assertFalse(Path(state['dir']).exists())

    def test_missing_state_returns_none(self):
        empty = self.root / 'openwrt_empty123'
        empty.mkdir()
        self.assertIsNone(app._preserve_tree_state(empty))


if __name__ == '__main__':
    unittest.main()
