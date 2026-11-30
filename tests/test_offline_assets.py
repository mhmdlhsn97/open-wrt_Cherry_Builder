import json
import re
import unittest
from pathlib import Path
from urllib.parse import urlparse

import app

PAGES = ["/", "/menuconfig", "/terminal?path=/tmp", "/menuconfig/editor", "/db", "/files"]
VENDOR = Path(app.BASE_DIR) / "webui" / "static" / "vendor"


class OfflineAssetsTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_pages_do_not_reference_external_assets(self):
        for page in PAGES:
            response = self.client.get(page)
            self.assertEqual(response.status_code, 200, page)
            html = response.get_data(as_text=True)
            refs = re.findall(r'(?:src|href)="([^"]+)"', html)
            external = [ref for ref in refs if ref.startswith(("http://", "https://", "//"))]
            self.assertEqual(external, [], f"{page} still references external assets")

    def test_every_referenced_local_asset_is_served(self):
        seen = set()
        for page in PAGES:
            page_response = self.client.get(page)
            self.assertEqual(page_response.status_code, 200, page)
            html = page_response.get_data(as_text=True)
            page_response.close()
            for ref in re.findall(r'(?:src|href)="([^"]+)"', html):
                if not ref.startswith("/") or ref.startswith("//"):
                    continue
                path = urlparse(ref).path
                if path in seen:
                    continue
                seen.add(path)
                response = self.client.get(path)
                try:
                    self.assertEqual(response.status_code, 200, path)
                    self.assertGreater(len(response.data), 0, path)
                finally:
                    response.close()
        self.assertIn("/static/vendor/bootstrap/5.3.0/bootstrap.min.css", seen)
        self.assertIn("/static/vendor/socket.io/4.7.5/socket.io.min.js", seen)
        self.assertIn("/static/vendor/xterm/5.3.0/xterm.js", seen)

    def test_vendor_manifest_files_exist(self):
        manifest = json.loads((VENDOR / "manifest.json").read_text())
        self.assertTrue(manifest["files"])
        for entry in manifest["files"]:
            path = VENDOR / entry["path"]
            self.assertTrue(path.is_file(), entry["path"])
            self.assertEqual(path.stat().st_size, entry["size"], entry["path"])

    def test_fontawesome_webfonts_resolve_next_to_css(self):
        css_dir = VENDOR / "fontawesome" / "6.4.0" / "css"
        css = (css_dir / "all.min.css").read_text()
        refs = sorted(set(re.findall(r"url\((\.\./webfonts/[^)]+)\)", css)))
        self.assertTrue(refs)
        for ref in refs:
            self.assertTrue((css_dir / ref).resolve().is_file(), ref)

    def test_no_cdn_urls_left_in_webui(self):
        roots = [
            Path(app.BASE_DIR) / "webui" / "templates",
            Path(app.BASE_DIR) / "webui" / "static" / "js",
            Path(app.BASE_DIR) / "webui" / "static" / "css",
        ]
        leftovers = []
        for root in roots:
            for path in root.rglob("*"):
                if not path.is_file() or path.suffix not in (".html", ".js", ".css"):
                    continue
                for match in re.findall(r"https?://[^\s\"'<>]+", path.read_text(errors="replace")):
                    if "github.com" in match or "openwrt.org" in match:
                        continue
                    leftovers.append(f"{path.name}: {match}")
        self.assertEqual(leftovers, [], leftovers)


if __name__ == "__main__":
    unittest.main()
