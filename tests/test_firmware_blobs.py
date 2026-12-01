import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from build_request import BuildRequest


class RecordingSession:
    def __init__(self):
        self.output = []
        self.status = "pending"

    def add_output(self, message):
        self.output.append(message)

    def set_status(self, status):
        self.status = status


class FirmwareBlobTests(unittest.TestCase):
    def test_package_endpoints_only_scan_selected_repos_final_source(self):
        repo_url = "https://github.com/openwrt/openwrt.git"
        branch = "openwrt-test"

        with tempfile.TemporaryDirectory() as temp_dir:
            repos_final_root = Path(temp_dir) / "repos_final"
            repos_cache = Path(temp_dir) / "repos"
            selected_repo = repos_final_root / "openwrt_selected"
            other_repo = repos_final_root / "openwrt_other"

            for root, package in (
                (selected_repo, "selected-package"),
                (other_repo, "other-package"),
                (repos_cache / "openwrt_cached", "cached-package"),
            ):
                package_dir = root / "package" / "utils" / package
                package_dir.mkdir(parents=True)
                (package_dir / "Makefile").write_text("include $(TOPDIR)/rules.mk\n")

            for root, device in (
                (selected_repo, "selected-device"),
                (other_repo, "other-device"),
            ):
                target_dir = root / "target" / "linux" / "selected-target"
                (target_dir / "image").mkdir(parents=True)
                (target_dir / "Makefile").write_text("SUBTARGETS:= selected-subtarget\n")
                (target_dir / "image" / "selected-subtarget.mk").write_text(
                    f"define Device/{device}\nendef\n"
                )

            with (
                patch.object(app, "REPOS_FINAL_DIR", repos_final_root),
                patch.object(app, "is_valid_git_repo", return_value=True),
            ):
                expected_repo = app.repos_final_path_for_config({
                    "repo_url": repo_url,
                    "branch": branch,
                })
                selected_repo.rename(expected_repo)

                client = app.app.test_client()
                query = {"repo_url": repo_url, "branch": branch}
                count_response = client.get("/api/repos_final/packages", query_string=query)
                self.assertEqual(count_response.status_code, 200)
                self.assertEqual(count_response.json["packages"], ["selected-package"])

                menu_response = client.get("/api/menuconfig/packages", query_string=query)
                self.assertEqual(menu_response.status_code, 200)
                self.assertEqual(
                    [package["name"] for package in menu_response.json["packages"]],
                    ["selected-package"],
                )

                unscoped_targets_response = client.get("/api/repos_final/targets")
                self.assertEqual(unscoped_targets_response.status_code, 400)

                targets_response = client.get(
                    "/api/repos_final/targets",
                    query_string=query,
                )
                self.assertEqual(
                    targets_response.json["targets"],
                    {"selected-target": ["selected-subtarget"]},
                )

                profiles_response = client.get(
                    "/api/repos_final/profiles",
                    query_string={
                        **query,
                        "target": "selected-target",
                        "subtarget": "selected-subtarget",
                    },
                )
                self.assertEqual(profiles_response.json["profiles"], ["selected-device"])

    def test_subprocess_environment_avoids_invalid_parent_lc_all(self):
        with patch.dict(os.environ, {"LC_ALL": "en_US.UTF-8", "LANG": "C"}):
            child_env = app._subprocess_environment()
            result = subprocess.run(
                ["bash", "-c", "locale charmap"],
                env=child_env,
                capture_output=True,
                text=True,
                check=True,
            )

        self.assertNotIn("LC_ALL", child_env)
        self.assertNotIn("setlocale", result.stderr)

    def test_build_request_preserves_selected_blob_paths(self):
        request = BuildRequest.from_payload({
            "repo_url": "https://github.com/openwrt/openwrt.git",
            "firmware_blobs": ["mediatek/radio.bin", "mediatek/radio.bin"],
        })

        self.assertEqual(
            request.to_dict()["firmware_blobs"],
            ["mediatek/radio.bin"],
        )

    def test_build_request_omits_cherry_picks_when_disabled(self):
        request = BuildRequest.from_payload({
            "repo_url": "https://github.com/openwrt/openwrt.git",
            "branch": "openwrt-test",
            "use_cherry_picks": False,
            "cherry_pick_remote": "https://github.com/example/openwrt.git",
            "cherry_pick_branch": "custom",
            "cherry_pick_commits": ["a" * 40],
        })
        request.validate()

        config = request.to_dict()
        self.assertFalse(config["use_cherry_picks"])
        self.assertEqual(config["cherry_pick_remote"], "")
        self.assertEqual(config["cherry_pick_branch"], "")
        self.assertEqual(config["cherry_pick_commits"], [])

        signature = app.repos_final_source_signature({
            **config,
            "cherry_pick_remote": "https://github.com/example/openwrt.git",
            "cherry_pick_branch": "custom",
            "cherry_pick_commits": ["a" * 40],
        })
        self.assertEqual(signature["cherry_pick_remote"], "")
        self.assertEqual(signature["cherry_pick_branch"], "")
        self.assertEqual(signature["cherry_pick_commits"], [])

    def test_git_operations_do_not_cache_second_repo_when_cherry_picks_disabled(self):
        session = RecordingSession()
        config = {
            "repo_url": "https://github.com/openwrt/openwrt.git",
            "branch": "openwrt-test",
            "use_cherry_picks": False,
            "cherry_pick_remote": "https://github.com/example/openwrt.git",
            "cherry_pick_branch": "custom",
            "cherry_pick_commits": ["a" * 40],
        }

        with patch.object(app, "ensure_repo_cached", return_value=Path("/cache/main")) as ensure_cached:
            self.assertTrue(app.git_operations(session, config))

        self.assertEqual(ensure_cached.call_count, 1)

    def test_prepared_repo_is_reused_only_for_matching_source_and_head(self):
        config = {
            "repo_url": "https://github.com/openwrt/openwrt.git",
            "branch": "openwrt-test",
            "cherry_pick_remote": "",
            "cherry_pick_branch": "",
            "cherry_pick_commits": [],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(app, "REPOS_FINAL_DIR", Path(temp_dir)):
                repos_final = app.repos_final_path_for_config(config)
                repos_final.mkdir()
                subprocess.run(
                    ["git", "-C", str(repos_final), "init", "-b", "openwrt-test"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                subprocess.run(
                    [
                        "git", "-C", str(repos_final),
                        "-c", "user.name=Test",
                        "-c", "user.email=test@example.com",
                        "commit", "--allow-empty", "-m", "prepared",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                app.save_repos_final_metadata(config, repos_final)

                self.assertEqual(app.get_prepared_repos_final(config), repos_final)
                changed_source = {**config, "cherry_pick_commits": ["a" * 40]}
                self.assertIsNone(app.get_prepared_repos_final(changed_source))
                self.assertIsNone(app.get_prepared_repos_final({**config, "fresh_build": True}))
                subprocess.run(
                    [
                        "git", "-C", str(repos_final),
                        "-c", "user.name=Test",
                        "-c", "user.email=test@example.com",
                        "commit", "--allow-empty", "-m", "changed",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertIsNone(app.get_prepared_repos_final(config))

    def test_blob_is_staged_in_lib_firmware_and_replaced_on_reuse(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            blob_root = temp_root / "blob-store"
            build_root = temp_root / "build"
            source = blob_root / "mediatek" / "radio.bin"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"first")
            session = RecordingSession()

            with patch.object(app, "FIRMWARE_BLOBS_DIR", blob_root):
                app.copy_firmware_blobs(
                    session,
                    {"firmware_blobs": ["mediatek/radio.bin"]},
                    build_root,
                )
                source.write_bytes(b"updated")
                app.copy_firmware_blobs(
                    session,
                    {"firmware_blobs": ["mediatek/radio.bin"]},
                    build_root,
                )

            staged = build_root / "files" / "lib" / "firmware" / "mediatek" / "radio.bin"
            self.assertEqual(staged.read_bytes(), b"updated")
            self.assertFalse((build_root / "files" / "etc" / "firmware").exists())

    def test_checkbox_unstage_removes_blob_from_repos_final(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            blob_root = temp_root / "blob-store"
            repos_final = temp_root / "repos_final"
            source = blob_root / "mediatek" / "radio.bin"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"firmware")
            session = RecordingSession()

            with patch.object(app, "FIRMWARE_BLOBS_DIR", blob_root):
                staged = app.stage_firmware_blob(session, repos_final, "mediatek/radio.bin")
                self.assertTrue(staged.is_file())
                app.unstage_firmware_blob(session, repos_final, "mediatek/radio.bin")

            self.assertFalse(staged.exists())

    def test_repos_final_endpoint_copies_and_removes_checked_blob(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            blob_root = temp_root / "blob-store"
            repos_final_root = temp_root / "repos_final"
            repo_url = "https://github.com/openwrt/openwrt.git"
            branch = "main"
            repo_hash = hashlib.md5(f"{repo_url}_{branch}".encode()).hexdigest()[:8]
            repos_final = repos_final_root / f"openwrt_{repo_hash}"
            repos_final.mkdir(parents=True)
            source = blob_root / "mediatek" / "radio.bin"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"firmware")

            with (
                patch.object(app, "FIRMWARE_BLOBS_DIR", blob_root),
                patch.object(app, "REPOS_FINAL_DIR", repos_final_root),
                patch.object(app, "is_valid_git_repo", return_value=True),
            ):
                client = app.app.test_client()
                payload = {
                    "repo_url": repo_url,
                    "branch": branch,
                    "rel_path": "mediatek/radio.bin",
                    "selected": True,
                }
                response = client.post("/api/repos_final/firmware_blob", json=payload)
                self.assertEqual(response.status_code, 200)
                staged = repos_final / "files" / "lib" / "firmware" / "mediatek" / "radio.bin"
                self.assertEqual(staged.read_bytes(), b"firmware")

                payload["selected"] = False
                response = client.post("/api/repos_final/firmware_blob", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(staged.exists())

    def test_build_workspace_firmware_overlay_matches_repos_final(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            repos_final = temp_root / "repos_final"
            build_root = temp_root / "build"
            source_dir = repos_final / "files" / "lib" / "firmware" / "mediatek"
            build_dir = build_root / "files" / "lib" / "firmware" / "mediatek"
            source_dir.mkdir(parents=True)
            build_dir.mkdir(parents=True)
            (source_dir / "radio.bin").write_bytes(b"selected")
            (build_dir / "stale.bin").write_bytes(b"old")
            session = RecordingSession()

            app.sync_firmware_overlay(session, repos_final, build_root)

            self.assertEqual((build_dir / "radio.bin").read_bytes(), b"selected")
            self.assertFalse((build_dir / "stale.bin").exists())

    def test_blob_paths_cannot_escape_storage(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            blob_root = temp_root / "blob-store"
            build_root = temp_root / "build"
            session = RecordingSession()

            with patch.object(app, "FIRMWARE_BLOBS_DIR", blob_root):
                app.copy_firmware_blobs(
                    session,
                    {"firmware_blobs": ["../outside.bin"]},
                    build_root,
                )

            self.assertFalse((temp_root / "files" / "lib" / "firmware" / "outside.bin").exists())
            self.assertTrue(any("invalid firmware blob path" in item.lower() for item in session.output))


if __name__ == "__main__":
    unittest.main()
