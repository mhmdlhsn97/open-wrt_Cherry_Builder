"""Checks that every page shares one navbar and one theme system."""

import unittest

import app

PAGES = ['/', '/menuconfig', '/terminal?path=/tmp', '/menuconfig/editor', '/db', '/files']


class UiConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def _html(self, page):
        response = self.client.get(page)
        try:
            self.assertEqual(response.status_code, 200, page)
            return response.get_data(as_text=True)
        finally:
            response.close()

    def test_pages_share_navbar_and_theme_picker(self):
        for page in PAGES:
            with self.subTest(page=page):
                html = self._html(page)
                self.assertIn('class="navbar navbar-expand-lg navbar-dark app-navbar', html)
                self.assertEqual(html.count('id="themeToggle"'), 1)
                self.assertEqual(html.count('data-theme-option="'), 5, page)
                for theme in ('system', 'light', 'dark', 'sepia', 'midnight'):
                    self.assertIn(f'data-theme-option="{theme}"', html)
                self.assertIn('owbTheme.set(', html)
                self.assertIn('/static/js/theme.js', html)
                self.assertIn('/static/css/theme.css', html)
                self.assertIn('id="mainNav"', html)
                self.assertIn('data-bs-toggle="collapse"', html)

    def test_no_legacy_theme_markup(self):
        for page in PAGES:
            with self.subTest(page=page):
                html = self._html(page)
                self.assertNotIn('data-theme="dark"', html)
                self.assertNotIn('id="btnTheme"', html)
                self.assertNotIn('OpenWrt Custom Builder', html)

    def test_no_inline_body_background(self):
        for page in PAGES:
            with self.subTest(page=page):
                html = self._html(page)
                self.assertNotIn('<style>body { background', html)
                self.assertNotIn('style="background: #f3f6fb"', html)


if __name__ == '__main__':
    unittest.main()
