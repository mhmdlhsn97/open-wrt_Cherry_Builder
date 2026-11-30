"""Tests for the Server files page: artifact listing and safe downloads."""

import io
import tempfile
import unittest
import zipfile
from pathlib import Path

import app as app_module


class FilesPageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.downloads = root / 'builds'
        self.prepared = root / 'repos_final'
        self.downloads.mkdir()
        self.prepared.mkdir()

        self._orig_downloads = app_module.DOWNLOADS_DIR
        self._orig_prepared = app_module.REPOS_FINAL_DIR
        app_module.DOWNLOADS_DIR = self.downloads
        app_module.REPOS_FINAL_DIR = self.prepared

        self.session = 'aabbccdd'
        (self.downloads / self.session).mkdir()
        (self.downloads / self.session / 'firmware.bin').write_bytes(b'FW')
        (self.downloads / 'loose.txt').write_text('loose file')

        self.tree = self.prepared / 'openwrt_1234abcd'
        self.tree.mkdir()
        (self.tree / '.config').write_text('CONFIG_TARGET_x=y\n')

        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module.DOWNLOADS_DIR = self._orig_downloads
        app_module.REPOS_FINAL_DIR = self._orig_prepared
        self._tmp.cleanup()

    def test_files_page_lists_artifacts_with_links(self):
        response = self.client.get('/files')
        try:
            self.assertEqual(response.status_code, 200)
            html = response.get_data(as_text=True)
        finally:
            response.close()
        self.assertIn(f'/files/download/{self.session}/firmware.bin', html)
        self.assertIn('/files/download-all', html)
        self.assertIn('/files/raw/loose.txt', html)
        self.assertIn('/files/config/openwrt_1234abcd', html)

    def test_artifacts_are_grouped_into_collapsed_folders(self):
        response = self.client.get('/files')
        try:
            html = response.get_data(as_text=True)
        finally:
            response.close()
        self.assertEqual(html.count('<details class="artifact-folder">'), 2)
        self.assertNotIn('<details class="artifact-folder" open', html)
        self.assertIn(f'builds/{self.session}/', html)
        self.assertIn('builds/ (loose files)', html)
        self.assertIn(f'/files/download-session/{self.session}.zip', html)

    def test_per_session_zip_contains_only_that_folder(self):
        response = self.client.get(f'/files/download-session/{self.session}.zip')
        try:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, 'application/zip')
            self.assertIn(f'openwrt-{self.session}.zip', response.headers.get('Content-Disposition', ''))
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                names = archive.namelist()
        finally:
            response.close()
        self.assertEqual(names, ['firmware.bin'])

    def test_per_session_zip_rejects_bad_requests(self):
        for url in (
            '/files/download-session/zzzzzzzz.zip',
            '/files/download-session/deadbeef.zip',
            '/files/download-session/..%2f..%2fetc.zip',
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                try:
                    self.assertEqual(response.status_code, 404)
                finally:
                    response.close()

    def test_artifact_download(self):
        response = self.client.get(f'/files/download/{self.session}/firmware.bin')
        try:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b'FW')
            self.assertIn('attachment', response.headers.get('Content-Disposition', ''))
        finally:
            response.close()

    def test_loose_file_download(self):
        response = self.client.get('/files/raw/loose.txt')
        try:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b'loose file')
        finally:
            response.close()

    def test_config_download(self):
        response = self.client.get('/files/config/openwrt_1234abcd')
        try:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'CONFIG_TARGET_x=y', response.data)
            self.assertIn('openwrt_1234abcd.config', response.headers.get('Content-Disposition', ''))
        finally:
            response.close()

    def test_download_all_is_a_zip(self):
        response = self.client.get('/files/download-all')
        try:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, 'application/zip')
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                names = archive.namelist()
        finally:
            response.close()
        self.assertIn(f'{self.session}/firmware.bin', names)

    def test_downloads_reject_unsafe_paths(self):
        urls = [
            '/files/download/../../etc/passwd',
            f'/files/download/{self.session}/..%2f..%2fsecret.txt',
            '/files/download/zzzzzzzz/firmware.bin',
            '/files/raw/..%2fapp.py',
            '/files/config/../../app',
            '/files/config/openwrt_00000000',
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                try:
                    self.assertEqual(response.status_code, 404)
                finally:
                    response.close()

    def test_download_all_without_artifacts_returns_404(self):
        for child in (self.downloads / self.session).iterdir():
            child.unlink()
        (self.downloads / self.session).rmdir()
        response = self.client.get('/files/download-all')
        try:
            self.assertEqual(response.status_code, 404)
        finally:
            response.close()


if __name__ == '__main__':
    unittest.main()
