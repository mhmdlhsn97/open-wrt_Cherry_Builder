"""Build pipeline — orchestrate configure → feed update → build → artifact collection.

Extracted from app.py — provides the core build orchestration:
  update_feeds, configure_build, build_image, find_artifacts, _run_build, run_build.
"""

import hashlib
import os
import re
import shutil
import subprocess
from collections import deque
from datetime import datetime
from pathlib import Path

from flask_socketio import emit

from extensions import socketio
from app_config import BASE_DIR, BUILD_DIR, REPOS_DIR, REPOS_FINAL_DIR, DOWNLOADS_DIR, FIRMWARE_BLOBS_DIR
from database import get_db, DB_PATH
from build_request import BuildRequest
from build_state import BuildStateMachine, ACTIVE_STATUSES
from build_locks import repository_lock, workspace_lock
from kconfig import KconfigParser, KconfigSymbol, KconfigMenu, KconfigComment, KconfigChoice
from repo.cache import validate_repo_url, is_valid_git_repo, list_repo_branches
from repo.operations import run_command, terminate_process_group, _subprocess_environment
from build.session import BuildSession
from config import build_sessions, build_queue, OPTION_CATEGORIES


def _append_target_profile_config(cfg_lines, target, profile):
    """Append CONFIG_TARGET_* lines for OpenWrt buildroot when target/profile are given."""
    target_clean = re.sub(r'[^a-zA-Z0-9_/\\-]', '', target or '').strip('/')
    profile_clean = re.sub(r'[^a-zA-Z0-9_.\\-]', '', profile or '').strip()

    if not target_clean:
        return

    parts = [p for p in target_clean.split('/') if p]
    if len(parts) == 1:
        arch = parts[0]
        cfg_lines.append(f"CONFIG_TARGET_{arch}=y")
        if profile_clean:
            cfg_lines.append(f"CONFIG_TARGET_{arch}_{profile_clean}=y")
    else:
        arch, subtarget = parts[0], parts[1]
        cfg_lines.append(f"CONFIG_TARGET_{arch}=y")
        cfg_lines.append(f"CONFIG_TARGET_{arch}_{subtarget}=y")
        if profile_clean:
            if profile_clean.startswith('DEVICE_'):
                cfg_lines.append(f"CONFIG_TARGET_{arch}_{subtarget}_{profile_clean}=y")
            else:
                cfg_lines.append(f"CONFIG_TARGET_{arch}_{subtarget}_DEVICE_{profile_clean}=y")


def update_feeds(session):
    """Update and install OpenWrt feeds."""
    session.set_status("updating_feeds")
    session.add_output("Updating feeds...")
    ret = run_command(session, "./scripts/feeds update -a")
    if ret != 0:
        return False

    if session.status == "stopped":
        return False

    session.add_output("Installing feeds...")
    ret = run_command(session, "./scripts/feeds install -a")
    return ret == 0


def configure_build(session, config):
    """Configure the build with provided .config, target/profile, and packages."""
    session.set_status("configuring")

    config_file = (config.get('config_file') or '').strip()
    packages = config.get('packages', [])
    target = (config.get('target') or '').strip()
    subtarget = (config.get('subtarget') or '').strip()
    profile = (config.get('profile') or '').strip()
    dot_config = session.build_path / ".config"

    # Combine target/subtarget into "arch/subtarget" format for _append_target_profile_config
    if target and subtarget and '/' not in target:
        target_combined = f"{target}/{subtarget}"
    else:
        target_combined = target

    if config_file:
        session.add_output(f"Using config file: {config_file}")
        if os.path.exists(config_file):
            shutil.copy(config_file, dot_config)
        else:
            session.add_output(f"ERROR: Config file not found: {config_file}")
            return False
    elif target and dot_config.exists():
        # Start fresh .config if target was explicitly specified without a custom .config file
        dot_config.unlink()

    extra_lines = []
    if target_combined and not config_file:
        session.add_output(f"Applying target/profile to .config: target={target_combined}, profile={profile or '(default)'}")
        _append_target_profile_config(extra_lines, target_combined, profile)

    if packages:
        session.add_output(f"Adding packages: {', '.join(packages)}")
        for pkg in packages:
            pkg_clean = pkg.strip()
            if not pkg_clean:
                continue
            if not re.match(r'^[a-zA-Z0-9_.\\-+]+$', pkg_clean):
                session.add_output(f"Invalid package name skipped: {pkg_clean}")
                continue
            extra_lines.append(f"CONFIG_PACKAGE_{pkg_clean}=y")

    if extra_lines:
        try:
            with open(dot_config, "a") as cfg_file:
                cfg_file.write("\n" + "\n".join(extra_lines) + "\n")
        except Exception as e:
            session.add_output(f"ERROR writing to .config: {e}")
            return False

    session.add_output("Running make defconfig...")
    ret = run_command(session, "make defconfig")
    if ret != 0:
        return False

    # Log resolved target/subtarget/device selections from .config for verification
    if dot_config.exists():
        try:
            active_targets = []
            for line in dot_config.read_text(errors='replace').splitlines():
                if line.startswith('CONFIG_TARGET_') and line.endswith('=y'):
                    if not line.startswith(('CONFIG_TARGET_ROOTFS_', 'CONFIG_TARGET_IMAGES_', 'CONFIG_TARGET_OPTIMIZATION', 'CONFIG_TARGET_BOARD')):
                        active_targets.append(line)
            if active_targets:
                session.add_output(f"Resolved .config target selections ({len(active_targets)}): " + ", ".join(active_targets[:8]))
        except Exception:
            pass
    return True


def build_image(session, config):
    """Build the OpenWrt firmware image for the selected profile only."""
    session.set_status("building")
    session.add_output("Starting OpenWrt build...")

    try:
        jobs = max(1, min(128, int(config.get('jobs', os.cpu_count() or 4))))
    except (TypeError, ValueError):
        jobs = os.cpu_count() or 4

    # Assemble make flags based on debug options from UI
    flags = []
    if config.get('debug_l1'):
        flags.append('V=s')
    if config.get('debug_l2'):
        flags.append('V=sC')
    flag_str = ' ' + ' '.join(flags) if flags else ''

    profile = (config.get('profile') or '').strip()
    profile_flag = f" PROFILE={shlex.quote(profile)}" if profile else ''

    # Build kernel/packages with profile targeted so only that device's image is produced
    cmd = f"make -j{jobs}{flag_str}{profile_flag}"
    session.add_output(f"Build command: {cmd}")
    ret = run_command(session, cmd)
    if ret != 0:
        if session.status == "stopped":
            session.add_output("Build was stopped.")
        else:
            session.set_status("failed")
            session.add_output("Build failed!")
        return False

    session.set_status("completed")
    session.add_output("Build completed successfully!")
    find_artifacts(session)
    return True


def find_artifacts(session):
    """Find built firmware files, copy top artifacts to downloads dir, and log summary."""
    bin_dir = session.build_path / "bin"
    image_exts = {'.img', '.bin', '.gz', '.xz', '.tar', '.zip', '.itb'}
    candidates = []

    if bin_dir.exists():
        for file in bin_dir.rglob("*"):
            if file.is_file() and (
                file.suffix in image_exts
                or file.suffix == '.manifest'
                or file.name.lower() == 'sha256sums'
            ):
                candidates.append(file)

    if candidates:
        def rank(f):
            is_meta = 2 if f.name.lower() == 'sha256sums' else (1 if f.suffix == '.manifest' else 0)
            is_sysupgrade = 0 if 'sysupgrade' in f.name.lower() else (1 if 'factory' in f.name.lower() else 2)
            return (is_meta, is_sysupgrade, -f.stat().st_size)

        candidates.sort(key=rank)
        session_art_dir = DOWNLOADS_DIR / session.session_id[:8]
        session_art_dir.mkdir(parents=True, exist_ok=True)

        copied = []
        for idx, src in enumerate(candidates[:15]):
            dest = session_art_dir / src.name
            if dest.exists():
                dest = session_art_dir / f"{idx}_{src.name}"
            shutil.copy2(src, dest)
            copied.append(dest)
            if idx == 0:
                session.result_file = str(dest)

        session.add_output(f"=== Artifacts Ready ({len(copied)} of {len(candidates)} copied to {session_art_dir.name}/) ===")
        for art in copied[:5]:
            size_mb = art.stat().st_size / (1024 * 1024)
            digest = _sha256_file(art)[:16]
            session.add_output(f"  * {art.name} ({size_mb:.2f} MB, sha256: {digest}...)")
        return

    session.add_output("No build artifacts found in bin/")


def _sha256_file(path):
    """Compute SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def get_session_artifacts(session_id):
    """List copied artifacts for a build session (API helper)."""
    art_dir = DOWNLOADS_DIR / session_id[:8]
    if not art_dir.exists() or not art_dir.is_dir():
        return []
    items = []
    for f in sorted(art_dir.iterdir()):
        if f.is_file():
            items.append({
                'name': f.name,
                'size_bytes': f.stat().st_size,
                'url': f"/api/download/{session_id}/{f.name}",
            })
    return items


def _run_build(session_id, config):
    """Main build thread function — orchestrate the 4-step build pipeline.

    Steps:
      1. Prepare repos_final (or sync & prepare from repos/ cache)
      2. Update & install feeds
      3. Configure build (.config / defconfig)
      4. Compile firmware image
    """
    from build import build_sessions
    session = build_sessions[session_id]
    session.start_time = datetime.now()
    config_dict = dict(config) if not isinstance(config, dict) else config

    # Validate config as BuildRequest
    request = BuildRequest.from_payload(config_dict) if isinstance(config_dict, dict) else BuildRequest(config_dict)
    request.validate()
    normalized = request.to_dict()

    # Insert parent builds row immediately so logs FK is satisfied during build
    session.save_to_db()
    session.set_status("starting")

    session.add_output("=== Build Configuration Summary ===")
    session.add_output(f"  Repo: {normalized.get('repo_url', '')} (branch: {normalized.get('branch', 'main')})")
    if normalized.get('target') or normalized.get('profile') or normalized.get('device'):
        session.add_output(f"  Target: {normalized.get('target') or '(from .config)'} | Profile: {normalized.get('profile') or '(default)'} | Device: {normalized.get('device') or '-'}")
    if normalized.get('cherry_pick_remote') or normalized.get('cherry_pick_commits'):
        session.add_output(f"  Cherry-pick: {normalized.get('cherry_pick_remote') or '(local)'} [{normalized.get('cherry_pick_branch') or 'auto'}] ({len(normalized.get('cherry_pick_commits') or [])} commit(s))")

    # Step 1: Prepare repositories
    session.add_output("=== [1/4] Preparing repositories ===")
    repos_final_path = get_prepared_repos_final(normalized)
    if repos_final_path is not None:
        session.add_output("=== [1/4] Reusing prepared repositories ===")
        session.set_status("preparing_repos_final")
        session.add_output(
            "Prepared repo, branch, and cherry-picks match this build; skipping repository sync and cherry-picks."
        )
        from build.pipeline import copy_firmware_blobs
        copy_firmware_blobs(session, normalized, repos_final_path)
    else:
        session.add_output("=== [1/4] Syncing & Preparing Repositories ===")
        if not git_operations(session, normalized):
            if session.status != "stopped":
                session.set_status("failed")
            return

        if session.status == "stopped":
            return

        session.add_output("=== [1.5/4] Preparing repos_final merged workspace ===")
        repos_final_path = prepare_repos_final(session, normalized)
        if repos_final_path is None:
            if session.status != "stopped":
                session.set_status("failed")
            return

    if session.status == "stopped":
        return

    session.add_output("=== [1.6/4] Copying repos_final to build workspace ===")
    build_path = copy_repos_final_to_build(session, normalized)
    if build_path is None:
        if session.status != "stopped":
            session.set_status("failed")
        return
    # session.build_path now points to build_workspace; subsequent steps use it
    session.build_path = build_path

    if session.status == "stopped":
        return

    # Step 2: Update & install feeds
    session.add_output("=== [2/4] Updating & Installing OpenWrt Feeds ===")
    if not update_feeds(session):
        if session.status != "stopped":
            session.set_status("failed")
        return

    if session.status == "stopped":
        return

    # Step 3: Configure build
    session.add_output("=== [3/4] Configuring Build (.config / defconfig) ===")
    if not configure_build(session, normalized):
        if session.status != "stopped":
            session.set_status("failed")
        return

    if session.status == "stopped":
        return

    # Step 4: Compile firmware
    session.add_output("=== [4/4] Compiling OpenWrt Firmware ===")
    if not build_image(session, normalized):
        if session.status != "stopped":
            session.set_status("failed")
    else:
        session.set_status("completed")
        session.add_output("Build completed successfully!")
        find_artifacts(session)


def run_build(session_id, config):
    """Run a build while holding one exclusive workspace lock."""
    from build import build_request as br_module
    request = config if isinstance(config, BuildRequest) else br_module.BuildRequest.from_payload(config)
    request.validate()
    normalized = request.to_dict()
    with workspace_lock(normalized.get('repo_url', ''), normalized.get('branch', '')):
        _run_build(session_id, normalized)
