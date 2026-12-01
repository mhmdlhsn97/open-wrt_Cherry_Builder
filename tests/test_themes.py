"""Theme system tests: palettes, picker wiring and light-theme contrast guard."""

import re
import unittest
from pathlib import Path

import app

BASE = Path(app.BASE_DIR) / "webui" / "static"
THEME_CSS = BASE / "css" / "theme.css"
INDEX_CSS = BASE / "css" / "index.css"
THEME_JS = BASE / "js" / "theme.js"
INDEX_JS = BASE / "js" / "index-core.js"

THEMES = ("system", "light", "dark", "sepia", "midnight")


class ThemeTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_css_defines_every_palette(self):
        css = THEME_CSS.read_text()
        self.assertIn(':root {', css)
        self.assertIn('[data-bs-theme="dark"] {', css)
        for theme in ("sepia", "midnight"):
            self.assertIn(f'[data-owb-theme="{theme}"] {{', css)
            block = css.split(f'[data-owb-theme="{theme}"] {{', 1)[1].split('}', 1)[0]
            for token in ("--owb-bg", "--owb-surface", "--owb-ink", "--owb-border", "--owb-navbar"):
                self.assertIn(token, block, theme)

    def test_js_lists_every_theme(self):
        script = THEME_JS.read_text()
        for theme in THEMES:
            self.assertIn(f"{theme}: {{", script)
        self.assertIn("data-bs-theme", script)
        self.assertIn("data-owb-theme", script)
        self.assertIn("getMode", script)

    def test_light_theme_status_badge_does_not_force_white_text(self):
        css = INDEX_CSS.read_text()
        block = css.split(".status-badge {", 1)[1].split("}", 1)[0]
        self.assertNotIn("color:", block)
        script = INDEX_JS.read_text()
        self.assertIn("text-bg-${color}", script)
        self.assertNotIn("text-white me-1", script)

    def test_cherry_pick_browser_uses_themed_panel(self):
        response = self.client.get("/")
        try:
            html = response.get_data(as_text=True)
        finally:
            response.close()
        self.assertIn("ref-panel", html)
        # No hard-coded light panels (text-bg-light badges are fine).
        self.assertNotRegex(html, r'class="[^"]*(?<!text-)bg-light[^"]*"')

    def test_cherry_pick_rows_put_the_button_next_to_the_text(self):
        script = (BASE / "js" / "index-repos-final.js").read_text()
        self.assertIn("data-commit-sha", script)
        self.assertIn("refreshCommitAddButtons", script)
        self.assertIn("min-w-0", script)
        row = script.split("list-group-item d-flex align-items-center gap-2", 1)[1]
        self.assertLess(row.index("${button}"), row.index("${escapeHtml(c.short_sha)}"))


        for page in ("/", "/menuconfig", "/menuconfig/editor", "/db", "/files"):
            with self.subTest(page=page):
                response = self.client.get(page)
                try:
                    self.assertEqual(response.status_code, 200)
                    html = response.get_data(as_text=True)
                finally:
                    response.close()
                self.assertIn('data-owb-theme="system"', html)
                self.assertIn('id="themeMenu"', html)
                self.assertEqual(html.count('data-theme-option="'), len(THEMES))
                for theme in THEMES:
                    self.assertIn(f'data-theme-option="{theme}"', html)
                self.assertRegex(html, r'owbTheme\.set\(\'[a-z]+\'\)')


if __name__ == "__main__":
    unittest.main()
