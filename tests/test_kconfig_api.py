"""API tests for the KconfigLib-backed editor endpoints."""

import json
import tempfile
import unittest
from pathlib import Path

import app as app_module
import kconfig_engine

CONFIG_IN = '''\
mainmenu "API test"

config FOO
\tbool "Foo"
\tdefault n

config BAR
\tbool "Bar needs Foo"
\tdepends on FOO
'''


class KconfigApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tree = Path(self._tmp.name)
        (self.tree / "Config.in").write_text(CONFIG_IN)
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

    def test_tree_endpoint_returns_kconfiglib_nodes(self):
        response = self.client.get("/api/kconfig/tree", query_string=self.params)
        try:
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
        finally:
            response.close()
        self.assertEqual(data["engine"], "kconfiglib")
        names = {node.get("name") for node in data["nodes"]}
        self.assertIn("FOO", names)
        self.assertIn("BAR", names)
        self.assertEqual(data["stats"]["kconfiglib"], "14.1.0")
        self.assertIn("tree", data["stats"])

    def test_config_endpoint_uses_engine_values(self):
        response = self.client.get("/api/kconfig/config", query_string=self.params)
        try:
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
        finally:
            response.close()
        self.assertEqual(data["engine"], "kconfiglib")
        self.assertEqual(data["config"]["FOO"], "y")

    def test_save_endpoint_writes_config_and_backup(self):
        response = self.client.post("/api/kconfig/save", json={
            **self.params,
            "selections": {"FOO": "n"},
        })
        try:
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
        finally:
            response.close()
        self.assertEqual(data["engine"], "kconfiglib")
        self.assertEqual(data["saved_count"], 1)
        text = (self.tree / ".config").read_text()
        self.assertIn("# CONFIG_FOO is not set", text)
        self.assertTrue((self.tree / ".config.old").is_file())

    def test_save_rejects_bad_selection_types(self):
        response = self.client.post("/api/kconfig/save", json={
            **self.params,
            "selections": ["FOO"],
        })
        try:
            self.assertEqual(response.status_code, 400)
        finally:
            response.close()

    def test_tree_requires_repo_and_branch(self):
        response = self.client.get("/api/kconfig/tree", query_string={"repo_url": "x"})
        try:
            self.assertEqual(response.status_code, 400)
        finally:
            response.close()


if __name__ == "__main__":
    unittest.main()
