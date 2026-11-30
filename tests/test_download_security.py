"""Regression tests for artifact download path handling."""

import tempfile
import unittest
from pathlib import Path

import app as app_module


class ArtifactPathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.downloads = Path(self._tmp.name)
        self._orig_downloads = app_module.DOWNLOADS_DIR
        app_module.DOWNLOADS_DIR = self.downloads

        self.session = 'aabbccdd'
        (self.downloads / self.session).mkdir()
        (self.downloads / self.session / 'firmware.bin').write_bytes(b'FW')
        # A file just outside DOWNLOADS_DIR that must never be reachable.
        (self.downloads.parent / 'secret.txt').write_text('top secret')

        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module.DOWNLOADS_DIR = self._orig_downloads
        try:
            (self.downloads.parent / 'secret.txt').unlink()
        except OSError:
            pass
        self._tmp.cleanup()

    def test_safe_path_accepts_real_artifact(self):
        path = app_module._safe_artifact_path(self.session, 'firmware.bin')
        self.assertIsNotNone(path)
        self.assertTrue(path.is_file())

    def test_safe_path_accepts_full_uuid(self):
        path = app_module._safe_artifact_path(f'{self.session}-1111-2222-3333-444455556666', 'firmware.bin')
        self.assertIsNotNone(path)

    def test_safe_path_rejects_traversal(self):
        for session_id, filename in [
            ('../../etc', 'passwd'),
            ('..', 'secret.txt'),
            (self.session, '../../secret.txt'),
            (self.session, '..'),
            ('zzzzzzzz', 'firmware.bin'),
            ('', 'firmware.bin'),
        ]:
            with self.subTest(session_id=session_id, filename=filename):
                self.assertIsNone(app_module._safe_artifact_path(session_id, filename))

    def test_download_route_serves_attachment(self):
        response = self.client.get(f'/api/download/{self.session}/firmware.bin')
        try:
            self.assertEqual(response.status_code, 200)
            self.assertIn('attachment', response.headers.get('Content-Disposition', ''))
            self.assertEqual(response.data, b'FW')
        finally:
            response.close()

    def test_download_route_rejects_bad_requests(self):
        urls = [
            f'/api/download/{self.session}/missing.bin',
            f'/api/download/{self.session}/..%2f..%2fsecret.txt',
            '/api/download/..%2f..%2fetc/passwd',
            '/api/download/zzzzzzzz/firmware.bin',
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                try:
                    self.assertEqual(response.status_code, 404)
                finally:
                    response.close()


if __name__ == '__main__':
    unittest.main()
