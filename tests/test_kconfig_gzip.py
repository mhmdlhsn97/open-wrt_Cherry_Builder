"""gzip transport tests for the read-only Kconfig endpoints."""

import gzip
import json
import tempfile
import unittest
from pathlib import Path

import app as app_module
import kconfig_engine


def _make_config_in(count=120):
    blocks = ["mainmenu \"gzip test\"", "", "config FOO", "\tbool \"Foo\"", "\tdefault y", ""]
    for index in range(count):
        blocks += [
            f"config OPT_{index:03d}",
            f"\tbool \"Option number {index} with a reasonably long prompt\"",
            "\tdefault n",
            "",
        ]
    return "\n".join(blocks)


class KconfigGzipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tree = Path(self._tmp.name)
        (self.tree / "Config.in").write_text(_make_config_in())
        (self.tree / ".config").write_text("CONFIG_FOO=y\n")
        self._original_resolver = app_module.repos_final_path_for_config
        app_module.repos_final_path_for_config = lambda config: self.tree
        kconfig_engine.clear_engine_cache()
        self.client = app_module.app.test_client()
        self.params = {
            "repo_url": "https://github.com/openwrt/openwrt.git",
            "branch": "main",
        }

    def tearDown(self):
        app_module.repos_final_path_for_config = self._original_resolver
        kconfig_engine.clear_engine_cache()
        self._tmp.cleanup()

    def test_tree_is_gzipped_when_accepted(self):
        response = self.client.get(
            "/api/kconfig/tree", query_string=self.params,
            headers={"Accept-Encoding": "gzip"},
        )
        try:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers.get("Content-Encoding"), "gzip")
            self.assertIn("Accept-Encoding", response.headers.get("Vary", ""))
            raw = gzip.decompress(response.data)
            payload = json.loads(raw)
        finally:
            response.close()
        self.assertEqual(payload["engine"], "kconfiglib")
        names = {node.get("name") for node in payload["nodes"]}
        self.assertIn("FOO", names)
        self.assertIn("OPT_000", names)

    def test_tree_is_plain_json_without_gzip(self):
        response = self.client.get("/api/kconfig/tree", query_string=self.params)
        try:
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.headers.get("Content-Encoding"))
            payload = json.loads(response.data)
        finally:
            response.close()
        self.assertIn("nodes", payload)

    def test_gzip_is_smaller_than_identity(self):
        plain = self.client.get("/api/kconfig/tree", query_string=self.params)
        packed = self.client.get(
            "/api/kconfig/tree", query_string=self.params,
            headers={"Accept-Encoding": "gzip"},
        )
        try:
            self.assertLess(len(packed.data), len(plain.data))
        finally:
            plain.close()
            packed.close()

    def test_config_endpoint_supports_gzip_header(self):
        response = self.client.get(
            "/api/kconfig/config", query_string=self.params,
            headers={"Accept-Encoding": "gzip"},
        )
        try:
            self.assertEqual(response.status_code, 200)
            if response.headers.get("Content-Encoding") == "gzip":
                payload = json.loads(gzip.decompress(response.data))
            else:  # small payloads stay uncompressed
                payload = json.loads(response.data)
        finally:
            response.close()
        self.assertEqual(payload["engine"], "kconfiglib")

    def test_read_only_endpoints_do_not_touch_dot_config(self):
        config_path = self.tree / ".config"
        before = (config_path.read_bytes(), config_path.stat().st_mtime_ns)
        for headers in ({}, {"Accept-Encoding": "gzip"}):
            for path in ("/api/kconfig/tree", "/api/kconfig/config"):
                response = self.client.get(path, query_string=self.params, headers=headers)
                response.close()
        after = (config_path.read_bytes(), config_path.stat().st_mtime_ns)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
