import os
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import app


class FakeSession:
    def __init__(self, build_path, config=None, status="building"):
        self.session_id = "testsession1234"
        self.build_path = Path(build_path)
        self.config = config or {}
        self.status = status
        self.output = []
        self.process = None
        self._proc_lock = threading.Lock()
        self.start_time = datetime.now()
        self.end_time = None
        self.result_file = None

    def add_output(self, line):
        self.output.append(line)

    def set_status(self, status):
        self.status = status
        return True

    def save_to_db(self):
        pass


def git(cwd, *args):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True, env=env,
    ).stdout.strip()


def make_repo(path, filename, content, branch="main"):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch, str(path)], check=True)
    (path / filename).write_text(content)
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return git(path, "rev-parse", "HEAD")


def make_target_tree(root):
    for board, subtargets in {"ramips": ["mt7621"], "x86": ["64"]}.items():
        board_dir = Path(root) / "target" / "linux" / board
        board_dir.mkdir(parents=True, exist_ok=True)
        (board_dir / "Makefile").write_text("SUBTARGETS:=" + " ".join(subtargets) + "\n")
        for sub in subtargets:
            sub_dir = board_dir / sub
            sub_dir.mkdir(exist_ok=True)
            (sub_dir / "Makefile").write_text("include $(TOPDIR)/rules.mk\n")


class TargetResetTests(unittest.TestCase):
    def test_only_board_selections_are_reset(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            make_target_tree(temp_dir)
            lines = [
                "CONFIG_TARGET_ramips=y",
                "CONFIG_TARGET_ramips_mt7621=y",
                "CONFIG_TARGET_ramips_mt7621_DEVICE_netis_n6R=y",
                "CONFIG_TARGET_x86=y",
                "CONFIG_TARGET_x86_64=y",
                "CONFIG_TARGET_ROOTFS_SQUASHFS=y",
                "CONFIG_TARGET_ROOTFS_INITRAMFS=y",
                "CONFIG_TARGET_INITRAMFS_COMPRESSION_LZMA=y",
                "CONFIG_TARGET_UBIFS_FREE_SPACE_FIXUP=y",
                "CONFIG_TARGET_PREINIT_SUPPRESS_STDERR=y",
                "CONFIG_TARGET_INIT_SUPPRESS_STDERR=y",
                "CONFIG_TARGET_PER_DEVICE_ROOTFS=y",
                'CONFIG_TARGET_DEVICE_PACKAGES_ramips_mt7621_DEVICE_netis_n6R=""',
            ]
            kept, removed = app._strip_target_selection_lines(
                lines, "ramips/mt7621", "mt7621", temp_dir
            )
            kept_set = set(kept)
            self.assertEqual(removed, 5)
            for selection in (
                "CONFIG_TARGET_ramips=y",
                "CONFIG_TARGET_ramips_mt7621=y",
                "CONFIG_TARGET_x86=y",
                "CONFIG_TARGET_x86_64=y",
            ):
                self.assertNotIn(selection, kept_set)
            for option in (
                "CONFIG_TARGET_ROOTFS_SQUASHFS=y",
                "CONFIG_TARGET_ROOTFS_INITRAMFS=y",
                "CONFIG_TARGET_INITRAMFS_COMPRESSION_LZMA=y",
                "CONFIG_TARGET_UBIFS_FREE_SPACE_FIXUP=y",
                "CONFIG_TARGET_PREINIT_SUPPRESS_STDERR=y",
                "CONFIG_TARGET_INIT_SUPPRESS_STDERR=y",
                "CONFIG_TARGET_PER_DEVICE_ROOTFS=y",
                'CONFIG_TARGET_DEVICE_PACKAGES_ramips_mt7621_DEVICE_netis_n6R=""',
            ):
                self.assertIn(option, kept_set)

    def test_builder_package_block_is_replaced(self):
        lines = [
            "CONFIG_TARGET_x86=y",
            app.BUILDER_PACKAGES_BEGIN,
            "CONFIG_PACKAGE_luci=y",
            "CONFIG_PACKAGE_old=y",
            app.BUILDER_PACKAGES_END,
            "CONFIG_PACKAGE_manual=y",
        ]
        stripped = app._strip_builder_package_block(lines)
        self.assertEqual(stripped, ["CONFIG_TARGET_x86=y", "CONFIG_PACKAGE_manual=y"])

    def test_missing_target_tree_uses_option_whitelist_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            lines = [
                "CONFIG_TARGET_ramips=y",
                "CONFIG_TARGET_ramips_mt7621=y",
                "CONFIG_TARGET_ramips_mt7621_DEVICE_netis_n6R=y",
                "CONFIG_TARGET_ROOTFS_EXT4FS=y",
                "CONFIG_TARGET_UBIFS_FREE_SPACE_FIXUP=y",
                "CONFIG_TARGET_PER_DEVICE_ROOTFS=y",
            ]
            kept, removed = app._strip_target_selection_lines(
                lines, "mediatek/filogic", "filogic", temp_dir
            )
            self.assertEqual(removed, 3)
            self.assertEqual(kept, [
                "CONFIG_TARGET_ROOTFS_EXT4FS=y",
                "CONFIG_TARGET_UBIFS_FREE_SPACE_FIXUP=y",
                "CONFIG_TARGET_PER_DEVICE_ROOTFS=y",
            ])


class ConfigureBuildTests(unittest.TestCase):
    def test_target_options_survive_and_deselected_packages_disappear(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            make_target_tree(root)
            (root / ".config").write_text(
                "\n".join([
                    "CONFIG_TARGET_ramips=y",
                    "CONFIG_TARGET_ramips_mt7621=y",
                    "CONFIG_TARGET_ramips_mt7621_DEVICE_netis_n6R=y",
                    "CONFIG_TARGET_ROOTFS_SQUASHFS=y",
                    "CONFIG_TARGET_ROOTFS_INITRAMFS=y",
                    "CONFIG_PACKAGE_manual=y",
                    app.BUILDER_PACKAGES_BEGIN,
                    "CONFIG_PACKAGE_luci=y",
                    app.BUILDER_PACKAGES_END,
                ]) + "\n"
            )
            session = FakeSession(
                root, {"target": "ramips", "subtarget": "mt7621", "profile": "netis_n6R"}
            )

            with patch.object(app, "run_command", return_value=0):
                self.assertTrue(app.configure_build(
                    session,
                    {"target": "ramips", "subtarget": "mt7621", "profile": "netis_n6R",
                     "packages": ["luci", "luci"]},
                ))
                content = (root / ".config").read_text()
                self.assertIn("CONFIG_TARGET_ROOTFS_SQUASHFS=y", content)
                self.assertIn("CONFIG_TARGET_ROOTFS_INITRAMFS=y", content)
                self.assertIn("CONFIG_TARGET_ramips_mt7621_DEVICE_netis_n6R=y", content)
                self.assertIn("CONFIG_PACKAGE_manual=y", content)
                self.assertEqual(content.count("CONFIG_PACKAGE_luci=y"), 1)
                self.assertEqual(content.count(app.BUILDER_PACKAGES_BEGIN), 1)

                self.assertTrue(app.configure_build(
                    session,
                    {"target": "ramips", "subtarget": "mt7621", "profile": "netis_n6R",
                     "packages": []},
                ))
                content = (root / ".config").read_text()
                self.assertNotIn("CONFIG_PACKAGE_luci=y", content)
                self.assertNotIn(app.BUILDER_PACKAGES_BEGIN, content)
                self.assertIn("CONFIG_PACKAGE_manual=y", content)
                self.assertIn("CONFIG_TARGET_ROOTFS_SQUASHFS=y", content)

    def test_legacy_package_lines_removed_when_deselected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            make_target_tree(root)
            (root / ".config").write_text(
                "\n".join([
                    "CONFIG_TARGET_ramips=y",
                    "CONFIG_TARGET_ramips_mt7621=y",
                    "CONFIG_TARGET_ROOTFS_SQUASHFS=y",
                    "CONFIG_PACKAGE_oldpkg=y",
                    "CONFIG_PACKAGE_manual=y",
                ]) + "\n"
            )
            session = FakeSession(root)
            with (
                patch.object(app, "run_command", return_value=0),
                patch.object(app, "_previous_build_packages", return_value={"oldpkg"}),
            ):
                self.assertTrue(app.configure_build(
                    session,
                    {"repo_url": "https://github.com/openwrt/openwrt.git", "branch": "main",
                     "target": "ramips", "subtarget": "mt7621", "packages": []},
                ))
            content = (root / ".config").read_text()
            self.assertNotIn("CONFIG_PACKAGE_oldpkg=y", content)
            self.assertIn("CONFIG_PACKAGE_manual=y", content)
            self.assertIn("CONFIG_TARGET_ROOTFS_SQUASHFS=y", content)


class ArtifactTests(unittest.TestCase):
    def test_package_indexes_and_other_targets_are_not_artifacts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            build = root / "build"
            downloads = root / "downloads"
            target_dir = build / "bin" / "targets" / "ramips" / "mt7621"
            target_dir.mkdir(parents=True)
            (target_dir / "openwrt-ramips-mt7621-sysupgrade.bin").write_bytes(b"x" * 2048)
            (target_dir / "openwrt-ramips-mt7621-factory.bin").write_bytes(b"x" * 1024)
            (target_dir / "openwrt-ramips-mt7621.manifest").write_text("manifest\n")
            (target_dir / "sha256sums").write_text("sums\n")
            packages_dir = target_dir / "packages"
            packages_dir.mkdir()
            (packages_dir / "kmod.ipa").write_bytes(b"pkg")

            old_target = build / "bin" / "targets" / "x86" / "64"
            old_target.mkdir(parents=True)
            old_image = old_target / "openwrt-x86-64-sysupgrade.img.gz"
            old_image.write_bytes(b"old")

            package_index = build / "bin" / "packages" / "mipsel_24kc" / "sha256sums"
            package_index.parent.mkdir(parents=True)
            package_index.write_text("pkg sums\n")

            start = datetime.now()
            old = (start - timedelta(days=1)).timestamp()
            os.utime(old_image, (old, old))

            session = FakeSession(build, {"target": "ramips", "subtarget": "mt7621"})
            session.start_time = start

            with patch.object(app, "DOWNLOADS_DIR", downloads):
                app.find_artifacts(session)

            copied_dir = downloads / session.session_id[:8]
            copied = {p.name for p in copied_dir.iterdir()}
            self.assertIn("openwrt-ramips-mt7621-sysupgrade.bin", copied)
            self.assertIn("openwrt-ramips-mt7621-factory.bin", copied)
            self.assertIn("openwrt-ramips-mt7621.manifest", copied)
            # bin/packages/.../sha256sums is a package index, not firmware.
            self.assertFalse(any(
                p.name == "sha256sums" and p.read_text() == "pkg sums\n"
                for p in copied_dir.iterdir()
            ))
            self.assertNotIn("openwrt-x86-64-sysupgrade.img.gz", copied)
            self.assertTrue(Path(session.result_file).name.endswith("sysupgrade.bin"))


class ConfigSyncTests(unittest.TestCase):
    repo_url = "https://github.com/example/demo.git"

    def test_menuconfig_config_is_copied_into_reused_workspace(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            repos_root = root / "repos_final"
            build_root = root / "build"
            repos_root.mkdir()
            build_root.mkdir()
            with (
                patch.object(app, "REPOS_FINAL_DIR", repos_root),
                patch.object(app, "BUILD_DIR", build_root),
            ):
                prepared = app.repos_final_path_for_config(
                    {"repo_url": self.repo_url, "branch": "main"}
                )
                make_repo(prepared, "README", "v1\n")
                (prepared / ".config").write_text("CONFIG_PACKAGE_first=y\n")
                config = {"repo_url": self.repo_url, "branch": "main"}
                session = FakeSession(root)

                build_path = app.copy_repos_final_to_build(session, config)
                self.assertIsNotNone(build_path)
                self.assertEqual(
                    (build_path / ".config").read_text(), "CONFIG_PACKAGE_first=y\n"
                )

                # Simulate menuconfig saving a new .config in repos_final after
                # the build workspace already exists.
                (prepared / ".config").write_text("CONFIG_PACKAGE_second=y\n")
                reused = app.copy_repos_final_to_build(session, config)
                self.assertEqual(reused, build_path)
                self.assertEqual(
                    (build_path / ".config").read_text(), "CONFIG_PACKAGE_second=y\n"
                )
                self.assertTrue(any("Synced .config" in line for line in session.output))


class FeedReuseTests(unittest.TestCase):
    def test_feeds_sync_from_prepared_and_install_without_network(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            prepared = root / "prepared"
            build = root / "build"
            make_repo(prepared / "feeds" / "base", "index", "prepared\n")
            make_repo(build / "feeds" / "base", "index", "workspace\n")
            make_repo(build / "feeds" / "stale", "index", "stale\n")
            feeds_conf = "src-git base https://example.invalid/base.git\n"
            (prepared / "feeds.conf").write_text(feeds_conf)

            prepared_heads = app._feed_heads(prepared)
            session = FakeSession(build)
            synced = app._sync_feeds_from_prepared(session, prepared, build)

            self.assertEqual(synced, prepared_heads)
            self.assertEqual(app._feed_heads(build), prepared_heads)
            self.assertFalse((build / "feeds" / "stale").exists())
            self.assertEqual((build / "feeds.conf").read_text(), feeds_conf)

            # A feed install must run from the local checkouts, not `feeds update`.
            script_dir = build / "scripts"
            script_dir.mkdir()
            script = script_dir / "feeds"
            script.write_text(
                '#!/bin/sh\n'
                'echo "$@" >> "$(dirname "$0")/../feeds_calls.log"\n'
                'exit 0\n'
            )
            script.chmod(0o755)

            session = FakeSession(build)
            self.assertTrue(app.update_feeds(session, prepared))
            calls = (build / "feeds_calls.log").read_text()
            self.assertIn("update -i -a", calls)
            self.assertIn("install -a", calls)
            self.assertNotIn("update -a", calls)
            self.assertFalse(any("Updating feeds..." in line for line in session.output))



class BuildSlotTests(unittest.TestCase):
    def test_only_one_build_owns_the_slot_and_queue_promotes(self):
        with app._build_queue_guard:
            previous_slot = app._active_build_slot
            previous_queue = list(app.build_queue)
            app._active_build_slot = None
            app.build_queue.clear()

        first_id = "slot-test-first"
        second_id = "slot-test-second"
        app.build_sessions[first_id] = FakeSession("/tmp", status="queued")
        app.build_sessions[second_id] = FakeSession("/tmp", status="queued")
        try:
            app.build_queue.extend([first_id, second_id])

            claimed = app._claim_next_queued_build()
            self.assertEqual(claimed[0], first_id)
            self.assertEqual(app._active_build_slot, first_id)
            self.assertEqual(app.build_sessions[first_id].status, "starting")

            # A second build must not start while the slot is owned.
            self.assertIsNone(app._claim_next_queued_build())
            self.assertTrue(app.has_build_work_pending())

            app._release_build_slot(first_id)
            claimed = app._claim_next_queued_build()
            self.assertEqual(claimed[0], second_id)
            app._release_build_slot(second_id)
        finally:
            app.build_sessions.pop(first_id, None)
            app.build_sessions.pop(second_id, None)
            with app._build_queue_guard:
                app._active_build_slot = previous_slot
                app.build_queue[:] = previous_queue


class DatabaseRecoveryTests(unittest.TestCase):
    def test_interrupted_and_queued_builds_are_marked_stopped(self):
        import database

        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "builds.db"
            with patch.object(database, "DB_PATH", db_path):
                database.init_db({"building"})
                conn = database.get_db()
                conn.execute("INSERT INTO builds (id, session_id, status) VALUES ('a', 'a', 'building')")
                conn.execute("INSERT INTO builds (id, session_id, status) VALUES ('b', 'b', 'queued')")
                conn.execute("INSERT INTO builds (id, session_id, status) VALUES ('c', 'c', 'completed')")
                conn.commit()
                conn.close()

                database.init_db({"building"})

                conn = database.get_db()
                statuses = dict(conn.execute("SELECT session_id, status FROM builds"))
                conn.close()

            self.assertEqual(statuses["a"], "stopped")
            self.assertEqual(statuses["b"], "stopped")
            self.assertEqual(statuses["c"], "completed")


if __name__ == "__main__":
    unittest.main()



class StartEndpointTests(unittest.TestCase):
    def test_second_start_is_queued_and_blocks_destructive_actions(self):
        client = app.app.test_client()
        payload = {"repo_url": "https://github.com/openwrt/openwrt.git", "branch": "main"}
        launched = []

        with app._build_queue_guard:
            previous_slot = app._active_build_slot
            previous_queue = list(app.build_queue)
            app._active_build_slot = None
            app.build_queue.clear()

        created = []
        try:
            with patch.object(
                app, "_launch_build_thread",
                side_effect=lambda session_id, session: launched.append(session_id),
            ):
                first = client.post("/api/start_build", json=payload)
                second = client.post("/api/start_build", json=payload)
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first.get_json()["status"], "started")
                self.assertEqual(second.status_code, 200)
                self.assertEqual(second.get_json()["status"], "queued")
                self.assertEqual(len(launched), 1)

                queued_id = second.get_json()["session_id"]
                created.append(first.get_json()["session_id"])
                created.append(queued_id)

                blocked = client.post(
                    "/api/repos_final/clear",
                    json={"repo_url": payload["repo_url"], "branch": payload["branch"]},
                )
                self.assertEqual(blocked.status_code, 409)

                stopped = client.post(f"/api/stop_build/{queued_id}")
                self.assertEqual(stopped.status_code, 200)
                self.assertEqual(stopped.get_json()["status"], "stopped")
                self.assertEqual(app.build_queue, [])
        finally:
            for session_id in created:
                app.build_sessions.pop(session_id, None)
            with app._build_queue_guard:
                app._active_build_slot = previous_slot
                app.build_queue[:] = previous_queue
            try:
                conn = app.get_db()
                for session_id in created:
                    conn.execute("DELETE FROM logs WHERE session_id = ?", (session_id,))
                    conn.execute("DELETE FROM builds WHERE session_id = ?", (session_id,))
                conn.commit()
                conn.close()
            except Exception:
                pass



class FirmwareOverlayTests(unittest.TestCase):
    def test_missing_selected_blob_aborts_instead_of_warning(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            blobs = root / "blobs"
            tree = root / "tree"
            blobs.mkdir()
            tree.mkdir()
            session = FakeSession(tree)
            with patch.object(app, "FIRMWARE_BLOBS_DIR", blobs):
                staged = app.copy_firmware_blobs(
                    session, {"firmware_blobs": ["mediatek/missing.bin"]}, tree
                )
            self.assertFalse(staged)
            self.assertTrue(any(line.startswith("ERROR") for line in session.output))



class FirmwarePruneTests(unittest.TestCase):
    def test_deselecting_blob_removes_it_from_overlay(self):
        from unittest.mock import patch as _patch

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            blobs = root / "blobs"
            tree = root / "tree"
            (blobs / "mediatek").mkdir(parents=True)
            (blobs / "mediatek" / "radio.bin").write_bytes(b"radio")
            tree.mkdir()
            session = FakeSession(tree)

            with _patch.object(app, "FIRMWARE_BLOBS_DIR", blobs):
                self.assertTrue(app.copy_firmware_blobs(
                    session, {"firmware_blobs": ["mediatek/radio.bin"]}, tree
                ))
                staged = tree / "files" / "lib" / "firmware" / "mediatek" / "radio.bin"
                self.assertTrue(staged.is_file())

                self.assertTrue(app.copy_firmware_blobs(session, {"firmware_blobs": []}, tree))
                self.assertFalse(staged.exists())
                self.assertFalse((tree / app.FIRMWARE_MANIFEST_NAME).exists())

                # A payload that omits the key must not silently wipe the overlay.
                self.assertTrue(app.copy_firmware_blobs(
                    session, {"firmware_blobs": ["mediatek/radio.bin"]}, tree
                ))
                self.assertTrue(app.copy_firmware_blobs(session, {}, tree))
                self.assertTrue(staged.is_file())


class BuildRequestValidationTests(unittest.TestCase):
    repo_url = "https://github.com/openwrt/openwrt.git"

    def test_rejects_option_like_cherry_pick_ref(self):
        from build_request import BuildRequest

        request = BuildRequest.from_payload({
            "repo_url": self.repo_url,
            "branch": "main",
            "cherry_pick_remote": "https://github.com/example/patches.git",
            "cherry_pick_commits": ["--upload-pack=/bin/sh"],
        })
        with self.assertRaises(ValueError):
            request.validate()

    def test_accepts_sha_commit(self):
        from build_request import BuildRequest

        request = BuildRequest.from_payload({
            "repo_url": self.repo_url,
            "branch": "main",
            "cherry_pick_remote": "https://github.com/example/patches.git",
            "cherry_pick_commits": ["e149cc51760986a1670d2f33334bd52efc153c46"],
        })
        request.validate()



class KconfigMergeTests(unittest.TestCase):
    class _Symbol:
        def __init__(self, symbol_type):
            self.type = symbol_type

    class _Parser:
        types = {"PACKAGE_a": "bool", "PACKAGE_b": "string", "PACKAGE_c": "bool",
                 "PACKAGE_d": "bool", "KEEP": "string"}

        def get_symbol(self, name):
            return KconfigMergeTests._Symbol(self.types.get(name, ""))

    def test_merge_updates_only_requested_symbols(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = Path(temp_dir) / ".config"
            config.write_text(
                "CONFIG_TARGET_x86=y\n"
                "CONFIG_PACKAGE_a=y\n"
                'CONFIG_PACKAGE_b="old"\n'
                "# CONFIG_PACKAGE_c is not set\n"
                'CONFIG_KEEP="keep"\n'
            )
            saved = app._merge_config_selections(
                config,
                {"PACKAGE_a": "n", "PACKAGE_b": "new", "PACKAGE_c": "y", "PACKAGE_d": "m"},
                self._Parser(),
            )
            content = config.read_text()
            self.assertEqual(saved, 4)
            self.assertIn("CONFIG_TARGET_x86=y", content)
            self.assertIn("# CONFIG_PACKAGE_a is not set", content)
            self.assertIn('CONFIG_PACKAGE_b="new"', content)
            self.assertIn("CONFIG_PACKAGE_c=y", content)
            self.assertIn("CONFIG_PACKAGE_d=m", content)
            self.assertIn('CONFIG_KEEP="keep"', content)

