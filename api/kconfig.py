"""Kconfig and repos_final API routes.

Extracted from app.py — provides Flask blueprint routes for:
- menuconfig/kconfig symbol API
- repos_final source configuration management
"""

import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

from flask import request, jsonify
from flask_socketio import emit

from extensions import socketio
from app_config import BASE_DIR, REPOS_DIR, REPOS_FINAL_DIR, FIRMWARE_BLOBS_DIR
from database import get_db, DB_PATH
from build_request import BuildRequest
from build_state import BuildStateMachine, ACTIVE_STATUSES
from build_locks import repository_lock, workspace_lock
from kconfig import KconfigParser, KconfigSymbol, KconfigMenu, KconfigComment, KconfigChoice
from repo.cache import validate_repo_url, is_valid_git_repo, get_repo_cache_dir, list_repo_branches
from repo.operations import run_command, ensure_repo_cached
from config import OPTION_CATEGORIES
from build import BuildSession


def repos_final_source_signature(config):
    """Build a source signature dict from config for repos_final tracking."""
    use_cherry_picks = config.get('use_cherry_picks', True) is not False
    commits = config.get('cherry_pick_commits') or []
    if isinstance(commits, str):
        commits = [commit.strip() for commit in commits.split(',')]
    if not use_cherry_picks:
        commits = []
    return {
        'repo_url': validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git')),
        'branch': (config.get('branch') or 'main').strip() or 'main',
        'cherry_pick_remote': validate_repo_url(config.get('cherry_pick_remote', '')) if use_cherry_picks else '',
        'cherry_pick_branch': (config.get('cherry_pick_branch') or '').strip() if use_cherry_picks else '',
        'cherry_pick_commits': [commit.strip() for commit in commits if isinstance(commit, str) and commit.strip()],
    }


def repos_final_path_for_config(config):
    """Compute the repos_final directory path for a given build config."""
    signature = repos_final_source_signature(config)
    repo_hash = hashlib.md5(f"{signature['repo_url']}_{signature['branch']}".encode()).hexdigest()[:8]
    return REPOS_FINAL_DIR / f"openwrt_{repo_hash}"


def get_requested_repos_final():
    """API endpoint: validate and return repos_final path for given params."""
    repo_url = validate_repo_url(request.args.get('repo_url', ''))
    branch = request.args.get('branch', '').strip()
    if not repo_url or not branch or not BuildRequest._valid_branch(branch):
        return None, "A valid repo_url and branch are required.", 400

    repos_final_path = repos_final_path_for_config({
        'repo_url': repo_url,
        'branch': branch,
    })
    if not repos_final_path.exists() or not is_valid_git_repo(repos_final_path):
        return None, f"Prepared repos_final source not found for branch '{branch}'.", 404
    return repos_final_path, None, None


def repos_final_metadata_path(repos_final_path):
    """Return the .builder_state JSON path next to a repos_final directory."""
    repo_hash = Path(repos_final_path).name.removeprefix('openwrt_')
    return REPOS_FINAL_DIR / ".builder_state" / f"{repo_hash}.json"


def save_repos_final_metadata(config, repos_final_path):
    """Persist builder metadata (version, source sig, head commit, prepared_at) to .builder_state."""
    metadata_path = repos_final_metadata_path(repos_final_path)
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    head = subprocess.run(
        ['git', '-C', str(repos_final_path), 'rev-parse', 'HEAD'],
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    temporary_path = metadata_path.with_suffix('.tmp')
    temporary_path.write_text(json.dumps({
        'version': 1,
        'source': repos_final_source_signature(config),
        'head': head,
        'prepared_at': datetime.now().isoformat(),
    }))
    temporary_path.replace(metadata_path)


def get_prepared_repos_final(config):
    """Return repos_final path if it's valid and metadata matches the source signature."""
    if config.get('fresh_build'):
        return None

    repos_final_path = repos_final_path_for_config(config)
    if not repos_final_path.exists() or not is_valid_git_repo(repos_final_path):
        return None

    try:
        metadata = json.loads(repos_final_metadata_path(repos_final_path).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(metadata, dict) or metadata.get('version') != 1:
        return None
    signature = repos_final_source_signature(config)
    if metadata.get('source') != signature:
        return None

    try:
        current = subprocess.run(
            ['git', '-C', str(repos_final_path), 'rev-parse', '--abbrev-ref', 'HEAD'],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        head = subprocess.run(
            ['git', '-C', str(repos_final_path), 'rev-parse', 'HEAD'],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if current != signature['branch'] or head != metadata.get('head'):
        return None
    return repos_final_path