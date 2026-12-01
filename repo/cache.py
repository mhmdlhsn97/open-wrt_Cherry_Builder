"""Git repository cache utilities.

Pure functions for resolving, validating, and inspecting cached git
repositories. No dependency on repo.operations (avoids circular imports).
"""

import hashlib
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from app_config import REPOS_DIR
from config import get_repo_lock


def validate_repo_url(repo_url):
    """Basic sanity validation to reject empty or option-like git URLs."""
    if not repo_url or not isinstance(repo_url, str):
        return None
    cleaned = repo_url.strip()
    if not cleaned or cleaned.startswith('-'):
        return None
    if any(ch in cleaned for ch in ('\n', '\r', '\0')):
        return None
    return cleaned


def normalize_repo_url(repo_url):
    """Normalize a git URL for matching existing cached repos (ignoring .git suffix, trailing /, host case)."""
    cleaned = (repo_url or '').strip().rstrip('/')
    if not cleaned:
        return ''
    m = re.match(r'^((?:https?|ssh|git)://[^/]+)(/.*)$', cleaned, re.I)
    if m:
        prefix = m.group(1).lower()
        path = m.group(2).rstrip('/')
        if path.endswith('.git'):
            path = path[:-4]
        return prefix + path
    if cleaned.endswith('.git'):
        cleaned = cleaned[:-4]
    return cleaned


def parse_repo_folder_name(repo_url):
    """Derive a deterministic, human-readable folder name in repos/ from repo_url."""
    cleaned = repo_url.strip().rstrip('/')

    owner = ''
    repo_name = ''

    # Handle scp-like git@host:owner/repo.git
    ssh_match = re.match(r'^[^@]+@[^:]+:(.+)$', cleaned)
    if ssh_match:
        path_part = ssh_match.group(1)
    else:
        parsed = urlparse(cleaned)
        path_part = parsed.path if parsed.scheme else cleaned

    parts = [p for p in path_part.strip('/').split('/') if p]
    if parts:
        repo_name = parts[-1]
        if repo_name.endswith('.git'):
            repo_name = repo_name[:-4]
        if len(parts) >= 2:
            owner = parts[-2]

    safe_repo = re.sub(r'[^a-zA-Z0-9._-]+', '_', repo_name).strip('._-') or 'repo'
    safe_owner = re.sub(r'[^a-zA-Z0-9._-]+', '_', owner).strip('._-')

    if safe_owner:
        return f"{safe_repo}__{safe_owner}"
    return safe_repo


def get_repo_cache_dir(repo_url):
    """Find existing matching repo folder in REPOS_DIR by URL, or return deterministic folder path."""
    norm_target = normalize_repo_url(repo_url)

    # First reuse any existing folder in REPOS_DIR whose remote URL matches norm_target
    if norm_target and REPOS_DIR.exists():
        matches = []
        for entry in sorted(REPOS_DIR.iterdir()):
            if not entry.is_dir():
                continue
            meta = read_repo_meta(entry)
            existing_norm = normalize_repo_url(meta.get('repo_url', ''))
            if existing_norm == norm_target:
                matches.append(entry)
        if matches:
            for m in matches:
                if is_valid_git_repo(m):
                    return m
            return matches[0]

    base_name = parse_repo_folder_name(repo_url)
    candidate = REPOS_DIR / base_name
    if candidate.exists():
        meta = read_repo_meta(candidate)
        existing_norm = normalize_repo_url(meta.get('repo_url', ''))
        if not existing_norm or existing_norm == norm_target:
            return candidate
        # Collision with a genuinely different host/URL having the same owner/repo
        short_hash = hashlib.md5(norm_target.encode()).hexdigest()[:6]
        return REPOS_DIR / f"{base_name}_{short_hash}"
    return candidate

def is_valid_git_repo(repo_dir):
    """Verify repo_dir has a working .git directory and at least one branch/HEAD ref."""
    if not (repo_dir / '.git').exists():
        return False
    try:
        chk = subprocess.run(
            ['git', '-C', str(repo_dir), 'rev-parse', '--is-inside-work-tree'],
            capture_output=True, text=True, timeout=5
        )
        if chk.returncode != 0:
            return False
        refs = subprocess.run(
            ['git', '-C', str(repo_dir), 'for-each-ref', '--count=1', 'refs/remotes/origin', 'refs/heads'],
            capture_output=True, text=True, timeout=5
        )
        return refs.returncode == 0 and bool(refs.stdout.strip())
    except Exception:
        return False

def read_repo_meta(cache_dir):
    meta_file = cache_dir / '.repo_meta.json'
    if meta_file.exists():
        try:
            return json.loads(meta_file.read_text())
        except Exception:
            pass
    # Fallback to git remote origin url
    try:
        res = subprocess.run(
            ['git', '-C', str(cache_dir), 'remote', 'get-url', 'origin'],
            capture_output=True, text=True, timeout=5
        )
        if res.returncode == 0:
            return {'repo_url': res.stdout.strip(), 'folder': cache_dir.name, 'last_synced': None}
    except Exception:
        pass
    return {'repo_url': '', 'folder': cache_dir.name, 'last_synced': None}


def write_repo_meta(cache_dir, repo_url):
    meta_file = cache_dir / '.repo_meta.json'
    meta = {
        'repo_url': repo_url,
        'folder': cache_dir.name,
        'last_synced': datetime.now().isoformat(),
    }
    try:
        meta_file.write_text(json.dumps(meta, indent=2))
    except Exception:
        pass
    return meta

def list_repo_branches(cache_dir):
    """Read branches locally from a cached git repo without hitting the network."""
    if not (cache_dir / '.git').exists():
        return []

    res = subprocess.run(
        ['git', '-C', str(cache_dir), 'for-each-ref', '--format=%(refname:short)', 'refs/remotes/origin', 'refs/heads'],
        capture_output=True, text=True, timeout=15
    )
    if res.returncode != 0:
        return []

    branches = set()
    for raw in res.stdout.splitlines():
        name = raw.strip()
        if not name or name in ('origin', 'origin/HEAD', 'HEAD'):
            continue
        if name.startswith('origin/'):
            name = name[len('origin/'):]
        if name == 'HEAD':
            continue
        branches.add(name)

    def sort_key(b):
        if b == 'main':
            return (0, '')
        if b == 'master':
            return (1, '')
        return (2, b)

    sorted_branches = sorted(branches, key=sort_key)
    # Keep OpenWrt release branches in descending order while keeping main/master first
    top = [b for b in sorted_branches if b in ('main', 'master')]
    rest = sorted([b for b in sorted_branches if b not in ('main', 'master')], reverse=True)
    return top + rest


def list_repo_commits(cache_dir, branch, limit=30):
    """Read recent commits from a cached repo branch."""
    if not (cache_dir / '.git').exists():
        return []

    ref_candidates = []
    if branch:
        ref_candidates.extend([f'origin/{branch}', branch])
    ref_candidates.extend(['origin/HEAD', 'HEAD'])

    target_ref = None
    for ref in ref_candidates:
        chk = subprocess.run(
            ['git', '-C', str(cache_dir), 'rev-parse', '--verify', '--quiet', ref],
            capture_output=True, text=True, timeout=5
        )
        if chk.returncode == 0:
            target_ref = ref
            break

    if not target_ref:
        return []

    res = subprocess.run(
        ['git', '-C', str(cache_dir), 'log', f'-n{int(limit)}', '--format=%H\\t%ad\\t%an\\t%s', '--date=short', target_ref],
        capture_output=True, text=True, timeout=15
    )
    if res.returncode != 0:
        return []

    commits = []
    for line in res.stdout.splitlines():
        parts = line.split('\\t', 3)
        if len(parts) == 4:
            sha, date_str, author, subject = parts
            commits.append({
                'sha': sha,
                'short_sha': sha[:10],
                'date': date_str,
                'author': author,
                'subject': subject,
            })
    return commits