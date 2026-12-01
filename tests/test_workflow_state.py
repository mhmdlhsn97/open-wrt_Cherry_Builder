import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app


class WorkflowStateTests(unittest.TestCase):
    repo_url = "https://github.com/example/demo.git"
    branch = "main"

    def setUp(self):
        self.client = app.app.test_client()

    def test_missing_parameters_are_rejected(self):
        response = self.client.get("/api/workflow_state")
        self.assertEqual(response.status_code, 400)

    def test_invalid_url_is_rejected(self):
        response = self.client.get(
            "/api/workflow_state",
            query_string={"repo_url": "not-a-url", "branch": "main"},
        )
        self.assertEqual(response.status_code, 400)

    def test_state_reports_unprepared_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with (
                patch.object(app, "REPOS_FINAL_DIR", root / "repos_final"),
                patch.object(app, "REPOS_DIR", root / "repos"),
                patch.object(app, "BUILD_DIR", root / "build"),
            ):
                (root / "repos_final").mkdir()
                (root / "repos").mkdir()
                (root / "build").mkdir()

                response = self.client.get(
                    "/api/workflow_state",
                    query_string={"repo_url": self.repo_url, "branch": self.branch},
                )
                self.assertEqual(response.status_code, 200)
                data = response.get_json()
                self.assertFalse(data["source"]["cached"])
                self.assertFalse(data["repos_final"]["exists"])
                self.assertEqual(data["repos_final"]["target_count"], 0)

    def test_clear_removes_prepared_tree_and_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with patch.object(app, "REPOS_FINAL_DIR", root):
                prepared = app.repos_final_path_for_config(
                    {"repo_url": self.repo_url, "branch": self.branch}
                )
                prepared.mkdir(parents=True)
                (prepared / ".config").write_text("CONFIG_TARGET_x=y\n")
                metadata = app.repos_final_metadata_path(prepared)
                metadata.parent.mkdir(parents=True, exist_ok=True)
                metadata.write_text('{"version": 1}')

                response = self.client.post(
                    "/api/repos_final/clear",
                    json={"repo_url": self.repo_url, "branch": self.branch},
                )
                body = response.get_json()
                self.assertEqual(response.status_code, 200)
                self.assertTrue(body["existed"])
                self.assertFalse(prepared.exists())
                self.assertFalse(metadata.exists())

    def test_clear_rejects_invalid_url(self):
        response = self.client.post(
            "/api/repos_final/clear",
            json={"repo_url": "not-a-url", "branch": "main"},
        )
        self.assertEqual(response.status_code, 400)

    def test_build_request_keeps_subtarget(self):
        request = app.BuildRequest.from_payload({
            "repo_url": self.repo_url,
            "branch": self.branch,
            "target": "ramips",
            "subtarget": "mt7621",
            "profile": "netis_n6",
        })
        request.validate()
        config = request.to_dict()
        self.assertEqual(config["subtarget"], "mt7621")

    def test_prepare_reuses_matching_prepared_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            prepared = Path(temp_dir) / "openwrt_test"
            prepared.mkdir()
            with patch.object(app, "get_prepared_repos_final", return_value=prepared):
                response = self.client.post(
                    "/api/repos_final/build",
                    json={"repo_url": self.repo_url, "branch": self.branch},
                )
                body = response.get_json()
                self.assertEqual(response.status_code, 200)
                self.assertTrue(body["skipped"])
                self.assertEqual(body["repos_final_path"], str(prepared))

    def test_fresh_prepare_runs_preparation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            prepared = Path(temp_dir) / "openwrt_test"
            prepared.mkdir()
            with patch.object(app, "prepare_repos_final", return_value=prepared) as prepare:
                response = self.client.post(
                    "/api/repos_final/build",
                    json={
                        "repo_url": self.repo_url,
                        "branch": self.branch,
                        "fresh_build": True,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(prepare.called)
                self.assertFalse((response.get_json() or {}).get("skipped", False))


if __name__ == "__main__":
    unittest.main()
