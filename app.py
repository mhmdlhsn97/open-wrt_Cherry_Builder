#!/usr/bin/env python3
"""
OpenWrt Build Web Interface - Backend Server
Handles git repo caching, OpenWrt build process, SQLite persistence, and real-time streaming
"""

import os
import json
import subprocess
import threading
import uuid
import shutil
import time
import sqlite3
import re
import signal
import shlex
import hashlib
from collections import deque
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse
from flask import Flask, request, jsonify, send_file, render_template
from flask_socketio import SocketIO, emit
from flask_cors import CORS
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).parent.absolute()
BUILD_DIR = BASE_DIR / "build_workspace"
REPOS_DIR = BASE_DIR / "repos"
REPOS_FINAL_DIR = BASE_DIR / "repos_final"
DOWNLOADS_DIR = BASE_DIR / "builds"
CONFIGS_DIR = BASE_DIR / "configs"
FIRMWARE_BLOBS_DIR = BASE_DIR / "firmware_blobs"

for d in (BUILD_DIR, REPOS_DIR, REPOS_FINAL_DIR, DOWNLOADS_DIR, CONFIGS_DIR, FIRMWARE_BLOBS_DIR):
    d.mkdir(exist_ok=True)

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "webui" / "templates"),
    static_folder=str(BASE_DIR / "webui" / "static"),
)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'openwrt-build-secret-key')
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

DB_PATH = BASE_DIR / "builds.db"
ACTIVE_STATUSES = {'starting', 'cloning', 'cherry_picking', 'updating_feeds', 'configuring', 'building'}
ALLOWED_DB_TABLES = {'builds': 'id', 'logs': 'id', 'cherry_picks': 'id', 'saved_options': 'id'}
OPTION_CATEGORIES = ('repo_url', 'branch', 'cherry_pick_remote', 'cherry_pick_branch', 'target', 'subtarget', 'profile', 'device', 'packages')

build_sessions = {}
build_queue = []  # queued builds waiting for an active build to finish
_repo_locks = {}
_repo_locks_guard = threading.Lock()
_active_syncs = {}
_active_syncs_guard = threading.Lock()


def get_repo_lock(key):
    with _repo_locks_guard:
        if key not in _repo_locks:
            _repo_locks[key] = threading.Lock()
        return _repo_locks[key]


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def init_db():
    conn = get_db()
    c = conn.cursor()

    c.execute('''CREATE TABLE IF NOT EXISTS builds (
        id TEXT PRIMARY KEY,
        session_id TEXT UNIQUE NOT NULL,
        status TEXT,
        repo_url TEXT,
        branch TEXT,
        jobs INTEGER,
        cherry_pick_commits TEXT,
        cherry_pick_remote TEXT,
        cherry_pick_branch TEXT,
        config_file TEXT,
        packages TEXT,
        target TEXT,
        profile TEXT,
        device TEXT,
        fresh_build INTEGER,
        start_time TEXT,
        end_time TEXT,
        result_file TEXT,
        output TEXT
    )''')

    # Check if existing builds/logs need schema migration for ON DELETE CASCADE
    c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='builds'")
    builds_sql_row = c.fetchone()
    c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='logs'")
    logs_sql_row = c.fetchone()

    needs_migration = False
    if logs_sql_row and logs_sql_row[0]:
        logs_sql = logs_sql_row[0].upper()
        if 'ON DELETE CASCADE' not in logs_sql or 'CREATED_AT' not in logs_sql:
            needs_migration = True
    if builds_sql_row and builds_sql_row[0]:
        if 'UNIQUE' not in builds_sql_row[0].upper():
            needs_migration = True

    if needs_migration:
        c.execute('PRAGMA foreign_keys=OFF')
        c.execute('''CREATE TABLE IF NOT EXISTS builds_new (
            id TEXT PRIMARY KEY,
            session_id TEXT UNIQUE NOT NULL,
            status TEXT,
            repo_url TEXT,
            branch TEXT,
            jobs INTEGER,
            cherry_pick_commits TEXT,
            cherry_pick_remote TEXT,
            cherry_pick_branch TEXT,
            config_file TEXT,
            packages TEXT,
            target TEXT,
            profile TEXT,
            device TEXT,
            fresh_build INTEGER,
            start_time TEXT,
            end_time TEXT,
            result_file TEXT,
            output TEXT
        )''')
        c.execute('''INSERT OR IGNORE INTO builds_new
            (id, session_id, status, repo_url, branch, jobs, cherry_pick_commits,
             cherry_pick_remote, cherry_pick_branch, config_file, packages,
             target, profile, device, fresh_build, start_time, end_time, result_file, output)
            SELECT id, COALESCE(session_id, id), status, repo_url, branch, jobs, cherry_pick_commits,
                   cherry_pick_remote, cherry_pick_branch, config_file, packages,
                   target, profile, device, fresh_build, start_time, end_time, result_file, output
            FROM builds''')
        c.execute('DROP TABLE builds')
        c.execute('ALTER TABLE builds_new RENAME TO builds')

        c.execute('''CREATE TABLE IF NOT EXISTS logs_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            line TEXT,
            timestamp TEXT,
            created_at TEXT,
            FOREIGN KEY (session_id) REFERENCES builds(session_id) ON DELETE CASCADE
        )''')
        if logs_sql_row:
            c.execute('''INSERT INTO logs_new (id, session_id, line, timestamp, created_at)
                SELECT l.id, l.session_id, l.line, l.timestamp, l.timestamp
                FROM logs l
                WHERE EXISTS (SELECT 1 FROM builds b WHERE b.session_id = l.session_id)''')
            c.execute('DROP TABLE logs')
        c.execute('ALTER TABLE logs_new RENAME TO logs')
        c.execute('PRAGMA foreign_keys=ON')
    else:
        c.execute('''CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            line TEXT,
            timestamp TEXT,
            created_at TEXT,
            FOREIGN KEY (session_id) REFERENCES builds(session_id) ON DELETE CASCADE
        )''')

    c.execute('CREATE INDEX IF NOT EXISTS idx_logs_session_id ON logs(session_id)')

    c.execute('''CREATE TABLE IF NOT EXISTS cherry_picks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sha TEXT UNIQUE NOT NULL,
        added_at TEXT
    )''')

    c.execute('''CREATE TABLE IF NOT EXISTS saved_options (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        category TEXT NOT NULL,
        value TEXT NOT NULL,
        target_hint TEXT DEFAULT '',
        created_at TEXT,
        UNIQUE(category, value)
    )''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_saved_options_cat ON saved_options(category)')

    # Backfill saved_options from existing builds so historical targets/profiles/devices/branches appear in combo boxes
    now_iso = datetime.now().isoformat()
    for col in ('repo_url', 'branch', 'cherry_pick_remote', 'cherry_pick_branch', 'target', 'profile', 'device', 'packages'):
        c.execute(f'''INSERT OR IGNORE INTO saved_options (category, value, target_hint, created_at)
            SELECT ?, TRIM({col}), COALESCE(TRIM(target), ''), COALESCE(start_time, ?)
            FROM builds
            WHERE {col} IS NOT NULL AND TRIM({col}) != '' ''', (col, now_iso))

    # Mark any builds left in an active state from a previous server crash/restart as stopped
    placeholders = ','.join('?' for _ in ACTIVE_STATUSES)
    c.execute(
        f"UPDATE builds SET status = 'stopped', end_time = COALESCE(end_time, ?) WHERE status IN ({placeholders})",
        (now_iso, *ACTIVE_STATUSES),
    )

    conn.commit()
    conn.close()


init_db()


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
        ['git', '-C', str(cache_dir), 'log', f'-n{int(limit)}', '--format=%H\t%ad\t%an\t%s', '--date=short', target_ref],
        capture_output=True, text=True, timeout=15
    )
    if res.returncode != 0:
        return []

    commits = []
    for line in res.stdout.splitlines():
        parts = line.split('\t', 3)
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


def _run_git_with_progress(cmd, cwd, repo_url, folder):
    """Run a git command with --progress and emit Socket.IO progress updates."""
    env = os.environ.copy()
    env['GIT_TERMINAL_PROMPT'] = '0'
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors='replace',
        bufsize=1,
        env=env,
    )
    last_lines = deque(maxlen=20)
    buf = ''
    while True:
        ch = proc.stdout.read(1)
        if not ch:
            if buf.strip():
                line = buf.strip()
                last_lines.append(line)
                socketio.emit('repo_sync_progress', {'repo_url': repo_url, 'folder': folder, 'line': line})
            break
        if ch in ('\r', '\n'):
            line = buf.strip()
            buf = ''
            if line:
                last_lines.append(line)
                socketio.emit('repo_sync_progress', {'repo_url': repo_url, 'folder': folder, 'line': line})
        else:
            buf += ch
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError('\n'.join(last_lines) or f"git exited with code {proc.returncode}")


def ensure_repo_cached(repo_url, sync=False, session=None):
    """Ensure repo_url is cloned in REPOS_DIR; optionally fetch updates."""
    cleaned_url = validate_repo_url(repo_url)
    if not cleaned_url:
        raise ValueError("Invalid repository URL")

    cache_dir = get_repo_cache_dir(cleaned_url)
    lock = get_repo_lock(cache_dir.name)

    with lock:
        url_q = shlex.quote(cleaned_url)
        dir_q = shlex.quote(str(cache_dir))

        if not is_valid_git_repo(cache_dir):
            if cache_dir.exists():
                shutil.rmtree(cache_dir, ignore_errors=True)
            msg = f"Cloning {cleaned_url} into repo cache (repos/{cache_dir.name})..."
            if session:
                session.add_output(msg)
                ret = run_command(session, f"git clone --progress --no-single-branch {url_q} {dir_q}", cwd=REPOS_DIR)
                if ret != 0:
                    raise RuntimeError(f"Failed to clone {cleaned_url} into cache")
            else:
                socketio.emit('repo_sync_progress', {'repo_url': cleaned_url, 'folder': cache_dir.name, 'line': msg})
                _run_git_with_progress(
                    ['git', 'clone', '--progress', '--no-single-branch', cleaned_url, str(cache_dir)],
                    REPOS_DIR, cleaned_url, cache_dir.name
                )
            write_repo_meta(cache_dir, cleaned_url)
        elif sync:
            msg = f"Fetching latest branches/commits in repos/{cache_dir.name}..."
            if session:
                session.add_output(msg)
                run_command(session, f"git remote set-url origin {url_q}", cwd=cache_dir)
                ret = run_command(session, "git fetch --progress --all --prune", cwd=cache_dir)
                if ret != 0:
                    raise RuntimeError(f"Failed to fetch {cleaned_url}")
            else:
                socketio.emit('repo_sync_progress', {'repo_url': cleaned_url, 'folder': cache_dir.name, 'line': msg})
                subprocess.run(['git', '-C', str(cache_dir), 'remote', 'set-url', 'origin', cleaned_url],
                               capture_output=True, text=True, timeout=15)
                _run_git_with_progress(
                    ['git', '-C', str(cache_dir), 'fetch', '--progress', '--all', '--prune'],
                    cache_dir, cleaned_url, cache_dir.name
                )
            write_repo_meta(cache_dir, cleaned_url)

    return cache_dir


class BuildSession:
    def __init__(self, session_id, config):
        self.session_id = session_id
        self.config = config
        self.status = "pending"
        self.output = deque(maxlen=5000)
        self.log_buffer = []
        self.process = None
        self.build_path = None
        self.result_file = None
        self.start_time = None
        self.end_time = None
        self.device = config.get('device', '')
        self._lock = threading.Lock()
        self._proc_lock = threading.Lock()

    def add_output(self, line):
        now = datetime.now()
        timestamp = now.strftime("%H:%M:%S")
        created_at = now.isoformat()
        entry = f"[{timestamp}] {line}"
        with self._lock:
            self.output.append(entry)
            self.log_buffer.append((self.session_id, line, timestamp, created_at))
            should_flush = len(self.log_buffer) >= 20
        socketio.emit('build_output', {'session_id': self.session_id, 'line': entry})
        if should_flush:
            self.flush_logs_to_db()

    def flush_logs_to_db(self):
        with self._lock:
            if not self.log_buffer:
                return
            to_flush = self.log_buffer[:]
            self.log_buffer.clear()

        try:
            conn = get_db()
            c = conn.cursor()
            c.executemany(
                'INSERT INTO logs (session_id, line, timestamp, created_at) VALUES (?, ?, ?, ?)',
                to_flush
            )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"Log flush error: {e}")

    def set_status(self, status):
        self.status = status
        socketio.emit('build_status', {'session_id': self.session_id, 'status': status})
        try:
            conn = get_db()
            conn.execute('UPDATE builds SET status = ? WHERE session_id = ?', (status, self.session_id))
            conn.commit()
            conn.close()
        except Exception:
            pass

    def save_to_db(self):
        # Ensure parent builds row exists before flushing logs (upsert avoids triggering ON DELETE CASCADE)
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('''INSERT INTO builds
                (id, session_id, status, repo_url, branch, jobs, cherry_pick_commits,
                 cherry_pick_remote, cherry_pick_branch, config_file, packages,
                 target, profile, device, fresh_build, start_time, end_time, result_file, output)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    repo_url = excluded.repo_url,
                    branch = excluded.branch,
                    jobs = excluded.jobs,
                    cherry_pick_commits = excluded.cherry_pick_commits,
                    cherry_pick_remote = excluded.cherry_pick_remote,
                    cherry_pick_branch = excluded.cherry_pick_branch,
                    config_file = excluded.config_file,
                    packages = excluded.packages,
                    target = excluded.target,
                    profile = excluded.profile,
                    device = excluded.device,
                    fresh_build = excluded.fresh_build,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    result_file = excluded.result_file,
                    output = excluded.output''',
                (self.session_id, self.session_id, self.status,
                 self.config.get('repo_url', ''), self.config.get('branch', ''),
                 self.config.get('jobs', 4), ','.join(self.config.get('cherry_pick_commits', [])),
                 self.config.get('cherry_pick_remote', ''), self.config.get('cherry_pick_branch', ''),
                 self.config.get('config_file', ''), ','.join(self.config.get('packages', [])),
                 self.config.get('target', ''), self.config.get('profile', ''),
                 self.device, 1 if self.config.get('fresh_build') else 0,
                 self.start_time.isoformat() if self.start_time else None,
                 self.end_time.isoformat() if self.end_time else None,
                 self.result_file, '\n'.join(self.output)))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"DB save error: {e}")
        self.flush_logs_to_db()


def run_command(session, cmd, cwd=None, env=None):
    """Run a command and stream output in real-time with process group support."""
    if session.status == "stopped":
        return -1

    session.add_output(f"$ {cmd}")
    if cwd is None:
        cwd = session.build_path

    build_env = os.environ.copy()
    build_env.setdefault('GIT_TERMINAL_PROMPT', '0')
    if env:
        build_env.update(env)

    try:
        proc = subprocess.Popen(
            cmd,
            shell=True,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors='replace',
            bufsize=1,
            env=build_env,
            start_new_session=True
        )
        with session._proc_lock:
            session.process = proc

        # If stopped just as process launched, terminate immediately
        if session.status == "stopped":
            terminate_process_group(proc)

        for line in iter(proc.stdout.readline, ''):
            if line:
                session.add_output(line.rstrip())

        proc.wait()
        ret = proc.returncode
        with session._proc_lock:
            session.process = None
        return ret
    except Exception as e:
        with session._proc_lock:
            session.process = None
        session.add_output(f"ERROR: {str(e)}")
        return -1


def terminate_process_group(proc):
    if not proc or proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
        for _ in range(10):
            if proc.poll() is not None:
                return
            time.sleep(0.1)
        if proc.poll() is None:
            os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def copy_and_pull_repo(session, repo_url, branch, target_dir, fresh=False, label="repository"):
    """
    Copy cached repo from repos/ into target_dir (to save internet), then checkout branch and git pull.
    If target_dir already exists and fresh=False, reset cleanly and git pull to preserve build cache.
    """
    cache_dir = ensure_repo_cached(repo_url, sync=False, session=session)
    if session.status == "stopped":
        return False

    repo_url_q = shlex.quote(repo_url)
    branch_q = shlex.quote(branch)

    if fresh and target_dir.exists():
        session.add_output(f"Fresh copy requested for {label} - removing {target_dir.name}...")
        shutil.rmtree(target_dir, ignore_errors=True)

    if not is_valid_git_repo(target_dir):
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        target_dir.mkdir(parents=True, exist_ok=True)
        session.add_output(f"Copying cached {label} from repos/{cache_dir.name} to {target_dir.name} (saving bandwidth)...")
        cache_src_q = shlex.quote(f"{cache_dir}/.")
        dest_q = shlex.quote(str(target_dir))
        ret = run_command(session, f"cp -a {cache_src_q} {dest_q}", cwd=BUILD_DIR)
        if ret != 0:
            return False
    else:
        session.add_output(f"Reusing existing workspace {target_dir.name} for {label}...")

    if session.status == "stopped":
        return False

    # Clean any partial cherry-pick or local tracked modifications before pulling
    run_command(session, "git cherry-pick --abort 2>/dev/null || true", cwd=target_dir)
    run_command(session, "git reset --hard HEAD", cwd=target_dir)
    run_command(session, f"git remote set-url origin {repo_url_q}", cwd=target_dir)

    # Check if origin/<branch> exists in the copied/existing repo
    chk = subprocess.run(
        ['git', '-C', str(target_dir), 'rev-parse', '--verify', '--quiet', f'origin/{branch}'],
        capture_output=True, text=True
    )
    if chk.returncode == 0:
        ret = run_command(session, f"git checkout -B {branch_q} origin/{branch_q}", cwd=target_dir)
        if ret != 0:
            return False
    else:
        session.add_output(f"Branch '{branch}' not yet in local refs, fetching from origin...")
        ret = run_command(session, f"git fetch origin {branch_q}", cwd=target_dir)
        if ret != 0:
            return False
        ret = run_command(session, f"git checkout -B {branch_q} FETCH_HEAD", cwd=target_dir)
        if ret != 0:
            return False

    session.add_output(f"Pulling latest changes for {label} (branch: {branch})...")
    ret = run_command(session, f"git pull --ff-only origin {branch_q}", cwd=target_dir)
    if ret != 0:
        if session.status == "stopped":
            return False
        session.add_output(f"Fast-forward pull unavailable for '{branch}', fetching and resetting to origin/{branch}...")
        ret = run_command(session, f"git fetch origin {branch_q} && git reset --hard FETCH_HEAD", cwd=target_dir)
        if ret != 0:
            return False

    return True


def git_operations(session, config):
    """Sync repos/ cache (clone/fetch only) — no copy to build_workspace. Copying happens in prepare_repos_final + copy_repos_final_to_build."""
    session.set_status("cloning")
    repo_url = validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git'))
    if not repo_url:
        session.add_output("ERROR: Invalid main repository URL.")
        return False

    branch = (config.get('branch') or 'main').strip() or 'main'
    cherry_pick_remote = validate_repo_url(config.get('cherry_pick_remote', ''))
    cherry_pick_branch = (config.get('cherry_pick_branch') or '').strip()
    fresh_build = bool(config.get('fresh_build', False))

    # Ensure main repo is cached in repos/ (clone or fetch)
    cache_dir = ensure_repo_cached(repo_url, sync=not fresh_build, session=session)
    if session.status == "stopped":
        return False
    session.add_output(f"Main repo cached at repos/{cache_dir.name}")

    # Ensure cherry-pick repo is cached in repos/ if configured
    if cherry_pick_remote:
        session.set_status("cherry_picking")
        cp_cache_dir = ensure_repo_cached(cherry_pick_remote, sync=not fresh_build, session=session)
        if session.status == "stopped":
            return False
        session.add_output(f"Cherry-pick repo cached at repos/{cp_cache_dir.name}")
        if not cherry_pick_branch:
            branches = list_repo_branches(cp_cache_dir)
            cherry_pick_branch = branches[0] if branches else 'main'
            session.add_output(f"No cherry-pick branch specified, using '{cherry_pick_branch}'.")

    return True


def prepare_repos_final(session, config):
    """
    Step between git sync and feeds update:
    Copy main repo source from repos/ cache into repos_final/<hash>/ (lightweight, no build artifacts),
    then apply cherry-picks there. repos_final stays small (source only); build_workspace is used for actual building.
    """
    session.set_status("preparing_repos_final")
    session.add_output("=== [prep] Building repos_final merged workspace ===")

    repo_url = validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git'))
    branch = (config.get('branch') or 'main').strip() or 'main'
    fresh_build = bool(config.get('fresh_build', False))

    repo_hash = hashlib.md5(f"{repo_url}_{branch}".encode()).hexdigest()[:8]
    repos_final_path = REPOS_FINAL_DIR / f"openwrt_{repo_hash}"

    if fresh_build and repos_final_path.exists():
        session.add_output(f"Fresh repos_final requested - removing {repos_final_path.name}...")
        shutil.rmtree(repos_final_path, ignore_errors=True)

    # Source is the repos/ cache (lightweight source-only git clone), NOT build_workspace
    cache_dir = ensure_repo_cached(repo_url, sync=False, session=session)
    if session.status == "stopped":
        return None

    if not repos_final_path.exists():
        repos_final_path.mkdir(parents=True, exist_ok=True)
        session.add_output(f"Copying source from repos/{cache_dir.name} into repos_final/{repos_final_path.name} ...")
        cache_src_q = shlex.quote(f"{cache_dir}/.")
        dest_q = shlex.quote(str(repos_final_path))
        ret = run_command(session, f"cp -a {cache_src_q} {dest_q}", cwd=REPOS_FINAL_DIR)
        if ret != 0:
            return None
    else:
        # Refresh: pull latest into repos_final from the cache
        session.add_output(f"Refreshing repos_final/{repos_final_path.name} from repos/{cache_dir.name} ...")
        shutil.rmtree(repos_final_path, ignore_errors=True)
        repos_final_path.mkdir(parents=True, exist_ok=True)
        cache_src_q = shlex.quote(f"{cache_dir}/.")
        dest_q = shlex.quote(str(repos_final_path))
        ret = run_command(session, f"cp -a {cache_src_q} {dest_q}", cwd=REPOS_FINAL_DIR)
        if ret != 0:
            return None

    if session.status == "stopped":
        return None

    # Apply cherry-picks into repos_final workspace if configured
    cherry_pick_remote = validate_repo_url(config.get('cherry_pick_remote', ''))
    cherry_pick_branch = (config.get('cherry_pick_branch') or '').strip()
    cherry_pick_commits = [c.strip() for c in config.get('cherry_pick_commits', []) if c and c.strip()]

    if cherry_pick_remote and cherry_pick_commits:
        cp_cache_dir = ensure_repo_cached(cherry_pick_remote, sync=False, session=session)
        if session.status == "stopped":
            return None

        if not cherry_pick_branch:
            branches = list_repo_branches(cp_cache_dir)
            cherry_pick_branch = branches[0] if branches else 'main'

        cp_work_dir = BUILD_DIR / f"_cherrypick_final_{hashlib.md5(f'{cherry_pick_remote}_{cherry_pick_branch}'.encode()).hexdigest()[:8]}"
        if not copy_and_pull_repo(session, cherry_pick_remote, cherry_pick_branch, cp_work_dir, fresh=fresh_build, label="cherry-pick repo"):
            return None
        if session.status == "stopped":
            return None

        session.add_output(f"Adding cherry-pick remote from {cp_work_dir.name} ...")
        run_command(session, "git remote remove cherrypick_final 2>/dev/null || true", cwd=repos_final_path)
        ret = run_command(session, f"git remote add cherrypick_final {shlex.quote(str(cp_work_dir))}", cwd=repos_final_path)
        if ret != 0:
            return None
        ret = run_command(session, "git fetch cherrypick_final", cwd=repos_final_path)
        if ret != 0:
            return None

        for commit_clean in cherry_pick_commits:
            if session.status == "stopped":
                return None
            session.add_output(f"Cherry-picking {commit_clean} into repos_final ...")
            ret_cp = run_command(session, f"git cherry-pick -X theirs {shlex.quote(commit_clean)}", cwd=repos_final_path)
            if ret_cp != 0:
                session.add_output(f"Cherry-pick failed for {commit_clean}, aborting ...")
                run_command(session, "git cherry-pick --abort 2>/dev/null || true", cwd=repos_final_path)
                return None

    # Copy firmware .bin blobs into repos_final/files/etc/firmware/<subfolder>/
    fw_blobs = config.get('firmware_blobs', [])
    if fw_blobs:
        fw_dest_base = repos_final_path / "files" / "etc" / "firmware"
        fw_dest_base.mkdir(parents=True, exist_ok=True)
        for blob_rel_path in fw_blobs:
            src = FIRMWARE_BLOBS_DIR / blob_rel_path
            if src.exists() and src.is_file():
                dest = fw_dest_base / blob_rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                session.add_output(f"Firmware blob copied: {blob_rel_path} -> files/etc/firmware/{blob_rel_path}")
            else:
                session.add_output(f"WARNING: firmware blob not found: {blob_rel_path}")

    session.add_output(f"repos_final ready: {repos_final_path}")
    return repos_final_path


def copy_repos_final_to_build(session, config):
    """
    Copy repos_final source into build_workspace/openwrt_<hash>/ for actual building.
    This keeps build_workspace separate from repos_final so build artifacts (14-15GB) don't pollute repos_final.
    """
    session.set_status("preparing_build_workspace")
    session.add_output("=== [prep] Copying repos_final to build workspace ===")

    repo_url = validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git'))
    branch = (config.get('branch') or 'main').strip() or 'main'
    fresh_build = bool(config.get('fresh_build', False))

    repo_hash = hashlib.md5(f"{repo_url}_{branch}".encode()).hexdigest()[:8]
    repos_final_path = REPOS_FINAL_DIR / f"openwrt_{repo_hash}"
    build_path = BUILD_DIR / f"openwrt_{repo_hash}"

    if not repos_final_path.exists() or not is_valid_git_repo(repos_final_path):
        session.add_output("ERROR: repos_final not found. Build repos_final first.")
        return None

    if fresh_build and build_path.exists():
        session.add_output(f"Fresh build - removing existing {build_path.name}...")
        shutil.rmtree(build_path, ignore_errors=True)

    if not build_path.exists():
        build_path.mkdir(parents=True, exist_ok=True)
        session.add_output(f"Copying repos_final/{repos_final_path.name} to build workspace {build_path.name} ...")
        src_q = shlex.quote(f"{repos_final_path}/.")
        dest_q = shlex.quote(str(build_path))
        ret = run_command(session, f"cp -a {src_q} {dest_q}", cwd=BUILD_DIR)
        if ret != 0:
            return None
    else:
        session.add_output(f"Reusing existing build workspace {build_path.name} ...")

    if session.status == "stopped":
        return None

    session.build_path = build_path
    session.add_output(f"Build workspace ready: {build_path}")
    return build_path


def list_openwrt_targets(build_path=None):
    """Discover targets/subtargets by parsing OpenWrt target Makefiles."""
    import re as _re
    scan_dirs = []
    if REPOS_FINAL_DIR.exists():
        scan_dirs.append(REPOS_FINAL_DIR)
    if REPOS_DIR.exists() and REPOS_DIR not in scan_dirs:
        scan_dirs.append(REPOS_DIR)
    if build_path:
        scan_dirs.append(Path(build_path))

    targets = {}
    NON_SUBTARGET_DIRS = {'dts', 'image', 'files', 'base-files', 'include', 'config', 'patches', 'modules.mk'}

    for base_dir in scan_dirs:
        # Each base_dir contains repo subdirectories (e.g. repos/openwrt__openwrt/)
        for repo_entry in sorted(base_dir.iterdir()):
            if not repo_entry.is_dir():
                continue
            linux_dir = repo_entry / "target" / "linux"
            if not linux_dir.exists():
                continue
            for target_entry in sorted(linux_dir.iterdir()):
                if not target_entry.is_dir():
                    continue
                tname = target_entry.name
                subtargets = []
                makefile = target_entry / "Makefile"
                if makefile.exists():
                    try:
                        content = makefile.read_text(errors='replace')
                        m = _re.search(r'SUBTARGETS\s*:?=\s*(.+)', content)
                        if m:
                            subtargets = m.group(1).split()
                    except Exception:
                        pass
                # Fallback: subdirectories with Makefiles (excluding non-subtarget dirs)
                if not subtargets:
                    for st_entry in sorted(target_entry.iterdir()):
                        if st_entry.is_dir() and (st_entry / "Makefile").exists():
                            if st_entry.name not in NON_SUBTARGET_DIRS:
                                subtargets.append(st_entry.name)
                # Merge subtargets from multiple sources
                if tname not in targets:
                    targets[tname] = subtargets
                else:
                    existing = set(targets[tname])
                    for st in subtargets:
                        if st not in existing:
                            targets[tname].append(st)
    return targets


def list_openwrt_profiles(build_path, target, subtarget=None):
    """Discover device profiles by parsing .mk files in target/linux/<target>/image/."""
    import re as _re
    # Profiles live at target/linux/<target>/image/<subtarget>.mk (target-level image dir)
    device_pattern = _re.compile(r'define\s+Device/([A-Za-z0-9_.\-]+)')
    target_device_pattern = _re.compile(r'TARGET_DEVICES\s*\+\=\s*([A-Za-z0-9_.\-]+)')

    profiles = []
    seen = set()

    # build_path may be a base dir containing repo subdirs (repos/openwrt__xxx/) or a single repo dir
    scan_entries = []
    bp = Path(build_path)
    if bp.exists() and bp.is_dir():
        # Check if this is a single repo dir (has target/linux/) or a base dir with repo subdirs
        if (bp / "target" / "linux").exists():
            scan_entries.append(bp)
        else:
            for entry in sorted(bp.iterdir()):
                if entry.is_dir() and (entry / "target" / "linux").exists():
                    scan_entries.append(entry)

    for repo_entry in scan_entries:
        base = repo_entry / "target" / "linux" / target / "image"
        if not base.exists():
            continue

        # Determine which .mk files to scan
        mk_files = []
        if subtarget:
            subtarget_mk = base / f"{subtarget}.mk"
            if subtarget_mk.exists():
                mk_files.append(subtarget_mk)
        else:
            mk_files = sorted(base.glob("*.mk"))

        for mk_file in mk_files:
            try:
                content = mk_file.read_text(errors='replace')
            except Exception:
                continue

            # Extract device names from define Device/ blocks
            for m in device_pattern.finditer(content):
                name = m.group(1)
                if name not in seen:
                    seen.add(name)
                    profiles.append(name)

            # Also extract from TARGET_DEVICES += lines
            for m in target_device_pattern.finditer(content):
                name = m.group(1)
                if name not in seen:
                    seen.add(name)
                    profiles.append(name)

    return sorted(profiles)


def list_openwrt_packages(build_path=None):
    """Scan package/ and feeds/ directories for available package names across repo subdirs."""
    scan_entries = []
    if REPOS_FINAL_DIR.exists():
        scan_entries.append(REPOS_FINAL_DIR)
    if REPOS_DIR.exists() and REPOS_DIR not in scan_entries:
        scan_entries.append(REPOS_DIR)
    if build_path:
        bp = Path(build_path)
        if bp.exists():
            scan_entries.append(bp)

    packages = set()
    for base in scan_entries:
        for entry in sorted(base.iterdir()):
            if not entry.is_dir():
                continue
            for pkg_dir_name in ("package", "feeds"):
                pkg_root = entry / pkg_dir_name
                if pkg_root.exists():
                    for d in pkg_root.rglob("Makefile"):
                        try:
                            rel = d.parent.relative_to(pkg_root)
                            parts = rel.parts
                            # The actual package is the deepest directory name
                            if len(parts) >= 1:
                                pkg_name = parts[-1]
                                # Skip top-level category-only dirs and non-package files
                                if pkg_name not in ('patches', 'files', 'config', 'modules.mk', 'include', 'Makefile'):
                                    # Skip if it's a top-level category dir (has subdirs but no actual packages)
                                    if len(parts) == 1:
                                        # Check if this dir has subdirectories (it's a category, not a package)
                                        cat_dir = pkg_root / parts[0]
                                        has_subdirs = any(c.is_dir() for c in cat_dir.iterdir()) if cat_dir.exists() else False
                                        if has_subdirs:
                                            continue  # skip category-only dirs
                                    packages.add(pkg_name)
                        except ValueError:
                            pass
    return sorted(packages)


def upload_firmware_blob(file_storage, subfolder=''):
    """Save an uploaded .bin firmware blob to firmware_blobs/<subfolder>/."""
    if not file_storage or file_storage.filename == '':
        return None, "No file provided"
    filename = secure_filename(file_storage.filename)
    if not filename.lower().endswith(('.bin', '.fw', '.image')):
        filename = filename + '.bin' if not filename.lower().endswith('.bin') else filename
    # Sanitize subfolder to prevent path traversal
    subfolder = (subfolder or '').strip().strip('/').replace('\\', '/')
    if subfolder:
        # Reject path traversal attempts
        if '..' in subfolder.split('/') or subfolder.startswith('/'):
            return None, "Invalid subfolder path"
        save_dir = FIRMWARE_BLOBS_DIR / subfolder
        save_dir.mkdir(parents=True, exist_ok=True)
        save_path = save_dir / filename
    else:
        save_path = FIRMWARE_BLOBS_DIR / filename
    file_storage.save(save_path)
    # Return relative path from FIRMWARE_BLOBS_DIR
    rel_path = str(save_path.relative_to(FIRMWARE_BLOBS_DIR))
    return str(save_path), rel_path


def list_firmware_blobs():
    """List available firmware .bin blobs, walking subdirectories."""
    blobs = []
    if FIRMWARE_BLOBS_DIR.exists():
        for f in sorted(FIRMWARE_BLOBS_DIR.rglob("*")):
            if f.is_file() and f.suffix.lower() in ('.bin', '.fw', '.image'):
                try:
                    rel_path = str(f.relative_to(FIRMWARE_BLOBS_DIR))
                except ValueError:
                    rel_path = f.name
                blobs.append({
                    'name': f.name,
                    'subfolder': str(f.parent.relative_to(FIRMWARE_BLOBS_DIR)) if f.parent != FIRMWARE_BLOBS_DIR else '',
                    'rel_path': rel_path,
                    'size_bytes': f.stat().st_size,
                    'path': str(f),
                })
    return blobs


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


def _append_target_profile_config(cfg_lines, target, profile):
    """Append CONFIG_TARGET_* lines for OpenWrt buildroot when target/profile are given."""
    target_clean = re.sub(r'[^a-zA-Z0-9_/\-]', '', target or '').strip('/')
    profile_clean = re.sub(r'[^a-zA-Z0-9_.\-]', '', profile or '').strip()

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
            if not re.match(r'^[a-zA-Z0-9_.\-+]+$', pkg_clean):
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


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def get_session_artifacts(session_id):
    """List copied artifacts for a build session."""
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


def find_artifacts(session):
    """Find built firmware files, copy top artifacts to builds/<sid8>/, and log summary."""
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


def run_build(session_id, config):
    """Main build thread function."""
    session = build_sessions[session_id]
    session.start_time = datetime.now()
    session.status = "starting"
    save_config_options(config)
    # Insert parent build row immediately so logs FK is satisfied during build
    session.save_to_db()
    session.set_status("starting")

    session.add_output("=== Build Configuration Summary ===")
    session.add_output(f"  Repo: {config.get('repo_url', '')} (branch: {config.get('branch', 'main')})")
    if config.get('target') or config.get('profile') or config.get('device'):
        session.add_output(f"  Target: {config.get('target') or '(from .config)'} | Profile: {config.get('profile') or '(default)'} | Device: {config.get('device') or '-'}")
    if config.get('cherry_pick_remote') or config.get('cherry_pick_commits'):
        session.add_output(f"  Cherry-pick: {config.get('cherry_pick_remote') or '(local)'} [{config.get('cherry_pick_branch') or 'auto'}] ({len(config.get('cherry_pick_commits') or [])} commit(s))")

    try:
        session.add_output("=== [1/4] Syncing & Preparing Repositories ===")
        if not git_operations(session, config):
            if session.status != "stopped":
                session.set_status("failed")
            return

        if session.status == "stopped":
            return

        session.add_output("=== [1.5/4] Preparing repos_final merged workspace ===")
        repos_final_path = prepare_repos_final(session, config)
        if repos_final_path is None:
            if session.status != "stopped":
                session.set_status("failed")
            return

        if session.status == "stopped":
            return

        session.add_output("=== [1.6/4] Copying repos_final to build workspace ===")
        build_path = copy_repos_final_to_build(session, config)
        if build_path is None:
            if session.status != "stopped":
                session.set_status("failed")
            return
        # session.build_path now points to build_workspace; subsequent steps use it
        session.build_path = build_path

        if session.status == "stopped":
            return

        session.add_output("=== [2/4] Updating & Installing OpenWrt Feeds ===")
        if not update_feeds(session):
            if session.status != "stopped":
                session.set_status("failed")
            return

        if session.status == "stopped":
            return

        session.add_output("=== [3/4] Configuring Build (.config / defconfig) ===")
        if not configure_build(session, config):
            if session.status != "stopped":
                session.set_status("failed")
            return

        if session.status == "stopped":
            return

        session.add_output("=== [4/4] Compiling OpenWrt Firmware ===")
        if not build_image(session, config):
            if session.status != "stopped":
                session.set_status("failed")
            return

    except Exception as e:
        session.add_output(f"Exception: {str(e)}")
        if session.status != "stopped":
            session.set_status("failed")
    finally:
        session.end_time = datetime.now()
        duration = session.end_time - session.start_time
        session.add_output(f"=== Build Finished ({session.status.upper()}) in {duration} ===")
        session.save_to_db()
        socketio.emit('build_complete', {
            'session_id': session_id,
            'status': session.status,
            'result_file': session.result_file,
            'artifacts': get_session_artifacts(session_id),
        })
        # Start next queued build if any
        if build_queue:
            next_id = build_queue.pop(0)
            next_session = build_sessions.get(next_id)
            if next_session:
                next_config = next_session.config
                thread = threading.Thread(target=run_build, args=(next_id, next_config))
                thread.daemon = True
                thread.start()


def get_active_session():
    for s in build_sessions.values():
        if s.status in ACTIVE_STATUSES:
            return s
    return None


def has_active_build():
    return get_active_session() is not None


# --- Pages ---

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/db')
def db_page():
    return render_template('db.html')


@app.route('/menuconfig')
def menuconfig_page():
    return render_template('menuconfig.html')


# --- Menuconfig package picker APIs ---

@app.route('/api/menuconfig/packages', methods=['GET'])
def menuconfig_packages():
    """List packages from repos_final/ with current selection state from last build config, grouped by category."""
    try:
        target = request.args.get('target', '').strip()
        subtarget = request.args.get('subtarget', '').strip() or None
        profile = request.args.get('profile', '').strip() or None

        packages = []
        selected = set()
        seen_keys = set()

        # Get last build config to know which packages were selected
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('SELECT packages FROM builds ORDER BY start_time DESC LIMIT 1')
            row = c.fetchone()
            if row and row[0]:
                selected = {p.strip() for p in row[0].split(',') if p.strip()}
            conn.close()
        except Exception:
            pass

        scan_dirs = []
        if REPOS_FINAL_DIR.exists():
            scan_dirs.append(REPOS_FINAL_DIR)
        # Only read from repos_final; do not fall back to repos/ cache

        for d in scan_dirs:
            for repo_entry in sorted(d.iterdir()):
                if not repo_entry.is_dir():
                    continue
                # Filter by target/subtarget if specified
                if target:
                    linux_dir = repo_entry / "target" / "linux" / target
                    if subtarget:
                        linux_dir = linux_dir / subtarget
                    if not linux_dir.exists():
                        continue

                pkgs = list_openwrt_packages_with_category(repo_entry)
                for p in pkgs:
                    key = f"{p['category']}/{p['name']}"
                    if key not in seen_keys:
                        seen_keys.add(key)
                        packages.append({
                            'name': p['name'],
                            'selected': p['name'] in selected,
                            'category': p['category'],
                        })
        packages.sort(key=lambda x: (x['category'], x['name']))
        return jsonify({'packages': packages, 'target': target, 'subtarget': subtarget, 'profile': profile})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def list_openwrt_packages_with_category(build_path):
    """Scan package/ and feeds/ directories returning {name, category} dicts."""
    packages = []
    seen = set()
    base = Path(build_path)
    if not base.exists():
        return packages

    for pkg_dir_name in ("package", "feeds"):
        pkg_root = base / pkg_dir_name
        if not pkg_root.exists():
            continue
        for d in pkg_root.rglob("Makefile"):
            try:
                rel = d.parent.relative_to(pkg_root)
                parts = rel.parts
                if len(parts) >= 1:
                    pkg_name = parts[-1]
                    if pkg_name in ('patches', 'files', 'config', 'modules.mk', 'include', 'Makefile'):
                        continue
                    cat_dir = pkg_root / parts[0]
                    has_subdirs = any(c.is_dir() for c in cat_dir.iterdir()) if cat_dir.exists() else False
                    if len(parts) == 1 and has_subdirs:
                        continue  # skip category-only dirs
                    # Determine category: for feeds/<feed>/<pkg>, use feed name; for package/<cat>/<pkg>, use cat
                    if pkg_dir_name == 'feeds' and len(parts) >= 2:
                        category = parts[0]  # e.g. 'luci', 'routing'
                    elif len(parts) >= 2:
                        category = parts[0]  # e.g. 'network', 'libs', 'utils'
                    else:
                        category = pkg_dir_name  # 'package' or 'feeds'
                    key = f"{category}/{pkg_name}"
                    if key not in seen:
                        seen.add(key)
                        packages.append({'name': pkg_name, 'category': category})
            except ValueError:
                pass
    return packages


# --- Repo Cache & Branch Discovery APIs ---

@app.route('/api/repos')
def list_cached_repos():
    """List all repositories currently cloned in REPOS_DIR with their branches."""
    repos = []
    if REPOS_DIR.exists():
        for entry in sorted(REPOS_DIR.iterdir()):
            if entry.is_dir() and is_valid_git_repo(entry):
                meta = read_repo_meta(entry)
                branches = list_repo_branches(entry)
                repos.append({
                    'folder': entry.name,
                    'repo_url': meta.get('repo_url', ''),
                    'last_synced': meta.get('last_synced'),
                    'branches': branches,
                    'branch_count': len(branches),
                })
    return jsonify({'repos': repos, 'repos_dir': str(REPOS_DIR)})


def _async_repo_sync_worker(repo_url, folder, sync):
    try:
        cache_dir = ensure_repo_cached(repo_url, sync=sync)
        branches = list_repo_branches(cache_dir)
        meta = read_repo_meta(cache_dir)
        socketio.emit('repo_sync_complete', {
            'repo_url': repo_url,
            'folder': cache_dir.name,
            'cached': True,
            'branches': branches,
            'last_synced': meta.get('last_synced'),
        })
    except Exception as e:
        socketio.emit('repo_sync_complete', {
            'repo_url': repo_url,
            'folder': folder,
            'cached': is_valid_git_repo(REPOS_DIR / folder),
            'error': str(e),
        })
    finally:
        with _active_syncs_guard:
            _active_syncs.pop(folder, None)


@app.route('/api/repos/sync_status')
def repo_sync_status():
    with _active_syncs_guard:
        syncing = list(_active_syncs.keys())
        urls = list(_active_syncs.values())
    return jsonify({'syncing': syncing, 'urls': urls})


@app.route('/api/repos/branches', methods=['POST'])
def repo_branches():
    """Clone (if missing) or optionally sync a repo into repos/ and return its branches."""
    data = request.json or {}
    repo_url = validate_repo_url(data.get('repo_url', ''))
    sync = bool(data.get('sync', False))
    auto_clone = bool(data.get('auto_clone', True))
    run_async = bool(data.get('async', False))

    if not repo_url:
        return jsonify({'error': 'Invalid or empty repository URL'}), 400

    cache_dir = get_repo_cache_dir(repo_url)
    exists = is_valid_git_repo(cache_dir)

    if not exists and not auto_clone and not sync:
        return jsonify({
            'repo_url': repo_url,
            'folder': cache_dir.name,
            'cached': False,
            'branches': [],
            'last_synced': None,
        })

    if run_async and (sync or not exists):
        with _active_syncs_guard:
            if cache_dir.name not in _active_syncs:
                _active_syncs[cache_dir.name] = repo_url
                t = threading.Thread(
                    target=_async_repo_sync_worker,
                    args=(repo_url, cache_dir.name, sync),
                    daemon=True,
                )
                t.start()
        return jsonify({
            'syncing': True,
            'repo_url': repo_url,
            'folder': cache_dir.name,
            'cached': exists,
            'branches': list_repo_branches(cache_dir) if exists else [],
        }), 202

    try:
        cache_dir = ensure_repo_cached(repo_url, sync=sync)
        branches = list_repo_branches(cache_dir)
        meta = read_repo_meta(cache_dir)
        return jsonify({
            'repo_url': repo_url,
            'folder': cache_dir.name,
            'cached': True,
            'branches': branches,
            'last_synced': meta.get('last_synced'),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/repos/commits', methods=['POST'])
def repo_commits():
    """Read recent commits from a branch of a cached repository."""
    data = request.json or {}
    repo_url = validate_repo_url(data.get('repo_url', ''))
    branch = (data.get('branch') or '').strip()
    limit = min(50, max(1, int(data.get('limit', 25))))

    if not repo_url:
        return jsonify({'error': 'Invalid repository URL'}), 400

    cache_dir = get_repo_cache_dir(repo_url)
    if not (cache_dir / '.git').exists():
        return jsonify({'error': 'Repository not cached yet. Sync the repo first.', 'commits': []}), 404

    commits = list_repo_commits(cache_dir, branch, limit=limit)
    return jsonify({'repo_url': repo_url, 'branch': branch, 'commits': commits})


@app.route('/api/repos/<folder>', methods=['DELETE'])
def delete_cached_repo(folder):
    safe_folder = os.path.basename(folder)
    target = REPOS_DIR / safe_folder
    if not target.exists() or not target.is_dir():
        return jsonify({'error': 'Cached repo not found'}), 404
    shutil.rmtree(target, ignore_errors=True)
    return jsonify({'status': 'deleted', 'folder': safe_folder})


# --- System & Build APIs ---

@app.route('/api/sys_check')
def sys_check():
    """Check host system prerequisites for OpenWrt building."""
    tools = ['git', 'make', 'gcc', 'g++', 'python3', 'unzip', 'rsync', 'wget', 'awk', 'perl', 'tar']
    missing = [t for t in tools if shutil.which(t) is None]
    disk = shutil.disk_usage(BUILD_DIR)
    free_gb = round(disk.free / (1024 ** 3), 2)
    active = get_active_session()
    return jsonify({
        'ok': len(missing) == 0 and free_gb >= 5.0,
        'missing_tools': missing,
        'free_disk_gb': free_gb,
        'cpu_count': os.cpu_count() or 4,
        'active_build': active is not None,
        'active_session_id': active.session_id if active else None,
        'active_status': active.status if active else None,
    })


@app.route('/api/active_build')
def active_build():
    """Return currently active build state & recent logs so page refresh restores full UI state."""
    active = get_active_session()
    if not active:
        return jsonify({'active': False})
    return jsonify({
        'active': True,
        'session_id': active.session_id,
        'status': active.status,
        'start_time': active.start_time.isoformat() if active.start_time else None,
        'config': active.config,
        'output': list(active.output)[-500:],
        'result_file': active.result_file,
        'artifacts': get_session_artifacts(active.session_id),
    })


@app.route('/api/start_build', methods=['POST'])
def start_build():
    config = request.json or {}
    session_id = str(uuid.uuid4())
    session = BuildSession(session_id, config)
    build_sessions[session_id] = session

    if has_active_build():
        # Queue the build; it will start when the active one finishes
        build_queue.append(session_id)
        session.set_status("queued")
        return jsonify({
            'session_id': session_id,
            'status': 'queued',
            'queue_position': len(build_queue),
        })

    thread = threading.Thread(target=run_build, args=(session_id, config))
    thread.daemon = True
    thread.start()

    return jsonify({'session_id': session_id, 'status': 'started'})


@app.route('/api/build_status/<session_id>')
def build_status(session_id):
    session = build_sessions.get(session_id)
    if session:
        return jsonify({
            'session_id': session_id,
            'status': session.status,
            'output': list(session.output)[-200:],
            'result_file': session.result_file,
            'start_time': session.start_time.isoformat() if session.start_time else None,
            'end_time': session.end_time.isoformat() if session.end_time else None,
        })
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('SELECT status, result_file, start_time, end_time FROM builds WHERE session_id = ?', (session_id,))
        row = c.fetchone()
        if row:
            c.execute('SELECT line, timestamp FROM logs WHERE session_id = ? ORDER BY id ASC LIMIT 500', (session_id,))
            log_rows = c.fetchall()
            conn.close()
            return jsonify({
                'session_id': session_id,
                'status': row[0],
                'result_file': row[1],
                'start_time': row[2],
                'end_time': row[3],
                'output': [f"[{r[1]}] {r[0]}" if r[1] else r[0] for r in log_rows],
            })
        conn.close()
    except Exception:
        pass
    return jsonify({'error': 'Session not found'}), 404


@app.route('/api/artifacts/<session_id>')
def list_session_artifacts(session_id):
    return jsonify({'session_id': session_id, 'artifacts': get_session_artifacts(session_id)})


@app.route('/api/download/<session_id>')
@app.route('/api/download/<session_id>/<path:filename>')
def download_build(session_id, filename=None):
    if filename:
        safe_name = os.path.basename(filename)
        target_path = DOWNLOADS_DIR / session_id[:8] / safe_name
        if target_path.exists() and target_path.is_file():
            return send_file(target_path, as_attachment=True)
        return jsonify({'error': 'Artifact file not found'}), 404

    result_file = None
    session = build_sessions.get(session_id)
    if session:
        result_file = session.result_file
    else:
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('SELECT result_file FROM builds WHERE session_id = ?', (session_id,))
            row = c.fetchone()
            conn.close()
            if row:
                result_file = row[0]
        except Exception:
            pass

    if not result_file or not os.path.exists(result_file):
        return jsonify({'error': 'Build artifact not found'}), 404
    return send_file(result_file, as_attachment=True)


@app.route('/api/upload_config', methods=['POST'])
def upload_config():
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400
    filename = secure_filename(file.filename) or f"config_{uuid.uuid4().hex[:8]}.config"
    save_path = CONFIGS_DIR / filename
    file.save(save_path)
    return jsonify({'path': str(save_path), 'filename': filename})


def _stop_session(session):
    session.set_status("stopped")
    with session._proc_lock:
        proc = session.process
    if proc and proc.poll() is None:
        try:
            terminate_process_group(proc)
        except Exception as e:
            session.add_output(f"Error terminating process group: {e}")
        session.add_output("Build process stopped by user.")
        return jsonify({'status': 'stopped', 'session_id': session.session_id})
    session.add_output("Build stopped by user.")
    return jsonify({'status': 'stopped', 'session_id': session.session_id, 'message': 'Stop requested'})


@app.route('/api/stop_build', methods=['POST'])
def stop_active_build():
    active = get_active_session()
    if not active:
        return jsonify({'error': 'No active build running'}), 404
    return _stop_session(active)


@app.route('/api/stop_build/<session_id>', methods=['POST'])
def stop_build(session_id):
    session = build_sessions.get(session_id)
    if not session:
        active = get_active_session()
        if active:
            return _stop_session(active)
        # Ensure stale DB row isn't stuck in active state
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute("UPDATE builds SET status = 'stopped', end_time = COALESCE(end_time, ?) WHERE session_id = ?",
                      (datetime.now().isoformat(), session_id))
            updated = c.rowcount
            conn.commit()
            conn.close()
            if updated:
                return jsonify({'status': 'stopped', 'session_id': session_id})
        except Exception:
            pass
    return jsonify({'error': 'Session not found'}), 404


@app.route('/api/build_queue', methods=['GET'])
def build_queue_status():
    """Return current queue: active build id and queued session ids."""
    active = get_active_session()
    queued = []
    for sid in build_queue:
        s = build_sessions.get(sid)
        if s:
            queued.append({
                'session_id': sid,
                'status': s.status,
                'config': s.config,
                'start_time': s.start_time.isoformat() if s.start_time else None,
            })
    return jsonify({
        'active': {
            'session_id': active.session_id,
            'status': active.status,
        } if active else None,
        'queued': queued,
        'queue_length': len(queued),
    })
    return _stop_session(session)


@app.route('/api/clear_cache', methods=['POST'])
def clear_cache():
    if has_active_build():
        return jsonify({'error': 'Cannot clear cache while a build is running.'}), 409
    data = request.json or {}
    session_id = data.get('session_id')

    if session_id and session_id in build_sessions:
        session = build_sessions[session_id]
        if session.build_path and session.build_path.exists():
            for d in ('build_dir', 'staging_dir', 'tmp', 'bin'):
                path = session.build_path / d
                if path.exists():
                    shutil.rmtree(path, ignore_errors=True)
            return jsonify({'status': 'cache_cleared'})

    for item in BUILD_DIR.iterdir():
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
    return jsonify({'status': 'all_caches_cleared'})


@app.route('/api/fresh_build', methods=['POST'])
def fresh_build():
    if has_active_build():
        return jsonify({'error': 'A build is already running. Stop it before starting a new one.'}), 409
    data = request.json or {}
    config = data.get('config', {})
    config['fresh_build'] = True

    session_id = str(uuid.uuid4())
    session = BuildSession(session_id, config)
    build_sessions[session_id] = session

    thread = threading.Thread(target=run_build, args=(session_id, config))
    thread.daemon = True
    thread.start()

    return jsonify({'session_id': session_id, 'status': 'started'})


@app.route('/api/history')
def build_history():
    history = []
    seen = set()
    for sid, session in reversed(list(build_sessions.items())):
        seen.add(sid)
        history.append({
            'session_id': sid,
            'status': session.status,
            'repo_url': session.config.get('repo_url', ''),
            'branch': session.config.get('branch', ''),
            'device': session.device,
            'target': session.config.get('target', ''),
            'profile': session.config.get('profile', ''),
            'cherry_pick_remote': session.config.get('cherry_pick_remote', ''),
            'cherry_pick_branch': session.config.get('cherry_pick_branch', ''),
            'start_time': session.start_time.isoformat() if session.start_time else None,
            'end_time': session.end_time.isoformat() if session.end_time else None,
            'config': session.config,
            'result_file': session.result_file,
            'artifacts': get_session_artifacts(sid),
        })
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('''SELECT session_id, status, repo_url, branch, device, target, profile,
                            cherry_pick_remote, cherry_pick_branch, cherry_pick_commits,
                            config_file, packages, jobs, fresh_build, start_time, end_time, result_file
                     FROM builds ORDER BY start_time DESC''')
        rows = c.fetchall()
        conn.close()
        for row in rows:
            if row[0] not in seen:
                history.append({
                    'session_id': row[0],
                    'status': row[1],
                    'repo_url': row[2],
                    'branch': row[3],
                    'device': row[4],
                    'target': row[5],
                    'profile': row[6],
                    'cherry_pick_remote': row[7],
                    'cherry_pick_branch': row[8],
                    'config': {
                        'repo_url': row[2] or '',
                        'branch': row[3] or '',
                        'device': row[4] or '',
                        'target': row[5] or '',
                        'profile': row[6] or '',
                        'cherry_pick_remote': row[7] or '',
                        'cherry_pick_branch': row[8] or '',
                        'cherry_pick_commits': [x for x in (row[9] or '').split(',') if x],
                        'config_file': row[10] or '',
                        'packages': [x for x in (row[11] or '').split(',') if x],
                        'jobs': row[12] or 4,
                        'fresh_build': bool(row[13]),
                    },
                    'start_time': row[14],
                    'end_time': row[15],
                    'result_file': row[16],
                    'artifacts': get_session_artifacts(row[0]),
                    'from_db': True,
                })
    except Exception:
        pass
    return jsonify(history)


@app.route('/api/builds')
def get_builds():
    builds = []
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('''SELECT id, session_id, status, repo_url, branch, device, target, profile,
                            cherry_pick_branch, packages, config_file, start_time, end_time, result_file
                     FROM builds ORDER BY start_time DESC''')
        rows = c.fetchall()
        conn.close()
        for row in rows:
            builds.append({
                'id': row[0],
                'session_id': row[1],
                'status': row[2],
                'repo_url': row[3],
                'branch': row[4],
                'device': row[5],
                'target': row[6],
                'profile': row[7],
                'cherry_pick_branch': row[8],
                'packages': row[9],
                'config_file': row[10],
                'start_time': row[11],
                'end_time': row[12],
                'result_file': row[13],
            })
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return jsonify(builds)


@app.route('/api/logs/<session_id>')
def get_logs(session_id):
    session = build_sessions.get(session_id)
    if session and session.status in ACTIVE_STATUSES:
        return jsonify([{'line': line, 'timestamp': ''} for line in list(session.output)])
    logs = []
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('SELECT line, timestamp, created_at FROM logs WHERE session_id = ? ORDER BY id ASC', (session_id,))
        rows = c.fetchall()
        conn.close()
        for row in rows:
            logs.append({'line': row[0], 'timestamp': row[1], 'created_at': row[2]})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return jsonify(logs)


def _delete_build_by_session(conn, session_id):
    """Delete a build and automatically cascade-delete its logs + artifact file."""
    c = conn.cursor()
    c.execute('SELECT result_file FROM builds WHERE session_id = ?', (session_id,))
    row = c.fetchone()
    if not row:
        return 0, 0
    result_file = row[0]

    c.execute('SELECT COUNT(*) FROM logs WHERE session_id = ?', (session_id,))
    log_count = c.fetchone()[0]

    # Deleting from builds automatically deletes linked logs via ON DELETE CASCADE
    c.execute('DELETE FROM builds WHERE session_id = ?', (session_id,))
    deleted = c.rowcount

    session = build_sessions.pop(session_id, None)
    if session and session.result_file:
        result_file = session.result_file
    if result_file and os.path.exists(result_file):
        try:
            os.remove(result_file)
        except OSError:
            pass
    art_dir = DOWNLOADS_DIR / session_id[:8]
    if art_dir.exists() and art_dir.is_dir():
        shutil.rmtree(art_dir, ignore_errors=True)
    return deleted, log_count


@app.route('/api/delete_old_logs', methods=['POST'])
def delete_old_logs():
    data = request.json or {}
    # Prefer keep-by-count when provided; fallback to days-based pruning
    keep = data.get('keep')
    if keep is not None:
        try:
            keep = int(keep)
        except ValueError:
            return jsonify({'error': 'Invalid keep value'}), 400
    days = int(data.get('days', 7))
    try:
        conn = get_db()
        c = conn.cursor()
        # Determine which builds to delete
        c.execute('SELECT session_id, result_file FROM builds ORDER BY start_time DESC')
        all_builds = c.fetchall()
        if keep is not None and keep > 0:
            # Keep the newest `keep` builds, delete the rest
            to_delete = all_builds[keep:]
        else:
            # Days‑based cutoff as before
            cutoff = datetime.now().timestamp() - (days * 86400)
            cutoff_str = datetime.fromtimestamp(cutoff).isoformat()
            to_delete = [row for row in all_builds if row[2] < cutoff_str] if len(all_builds)>0 else []
            # SQLite rows only contain session_id and result_file; we need start_time for comparison
            # Re‑query with start_time when using days mode
            if not keep:
                c.execute('SELECT session_id, result_file FROM builds WHERE start_time < ?', (cutoff_str,))
                to_delete = c.fetchall()
        # Delete builds (cascades logs)
        deleted_builds = 0
        deleted_logs = 0
        for sid, rf in to_delete:
            # Delete each build individually to trigger file cleanup
            c2 = conn.cursor()
            c2.execute('SELECT COUNT(*) FROM logs WHERE session_id = ?', (sid,))
            log_cnt = c2.fetchone()[0]
            c2.execute('DELETE FROM builds WHERE session_id = ?', (sid,))
            deleted_builds += c2.rowcount
            deleted_logs += log_cnt
            # Remove artifact file and session entry
            build_sessions.pop(sid, None)
            if rf and os.path.exists(rf):
                try:
                    os.remove(rf)
                except OSError:
                    pass
        conn.commit()
        conn.close()
        return jsonify({
            'status': 'deleted',
            'logs_deleted': deleted_logs,
            'builds_deleted': deleted_builds
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/files')
def list_files():
    """Render a simple page listing repository clones, build workspaces, and downloaded artifacts."""
    # Collect directory listings (only first‑level entries)
    repos = [p.name for p in REPOS_DIR.iterdir() if p.is_dir()]
    builds = [p.name for p in BUILD_DIR.iterdir() if p.is_dir()]
    downloads = [p.name for p in DOWNLOADS_DIR.iterdir() if p.is_file()]
    return render_template('files.html', repos=repos, builds=builds, downloads=downloads)

def delete_build(session_id):
    active = get_active_session()
    if active and active.session_id == session_id:
        return jsonify({'error': 'Cannot delete an actively running build. Stop it first.'}), 409
    try:
        conn = get_db()
        deleted, logs_deleted = _delete_build_by_session(conn, session_id)
        conn.commit()
        conn.close()
        return jsonify({'status': 'deleted', 'builds_deleted': deleted, 'logs_deleted': logs_deleted})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/last_config')
def last_config():
    """Get the last build config to restore form state."""
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('''SELECT repo_url, branch, jobs, device, cherry_pick_commits, cherry_pick_remote,
                            cherry_pick_branch, config_file, packages, target, profile, fresh_build
                     FROM builds ORDER BY start_time DESC LIMIT 1''')
        row = c.fetchone()
        conn.close()
        if row:
            return jsonify({
                'repo_url': row[0],
                'branch': row[1],
                'jobs': row[2],
                'device': row[3],
                'cherry_pick_commits': [x for x in (row[4] or '').split(',') if x],
                'cherry_pick_remote': row[5],
                'cherry_pick_branch': row[6],
                'config_file': row[7],
                'packages': [x for x in (row[8] or '').split(',') if x],
                'target': row[9],
                'profile': row[10],
                'fresh_build': bool(row[11]),
            })
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return jsonify({})


@app.route('/api/cherry_picks', methods=['GET', 'POST'])
def cherry_picks():
    if request.method == 'POST':
        data = request.json or {}
        sha = data.get('sha', '').strip()
        if not sha:
            return jsonify({'error': 'No SHA provided'}), 400
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('INSERT OR IGNORE INTO cherry_picks (sha, added_at) VALUES (?, ?)',
                      (sha, datetime.now().isoformat()))
            conn.commit()
            conn.close()
            return jsonify({'status': 'saved', 'sha': sha})
        except Exception as e:
            return jsonify({'error': str(e)}), 500
    else:
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('SELECT sha FROM cherry_picks ORDER BY added_at DESC')
            rows = c.fetchall()
            conn.close()
            return jsonify({'cherry_picks': [row[0] for row in rows]})
        except Exception as e:
            return jsonify({'error': str(e)}), 500


@app.route('/api/cherry_picks/<sha>', methods=['DELETE'])
def delete_cherry_pick(sha):
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('DELETE FROM cherry_picks WHERE sha = ?', (sha,))
        conn.commit()
        conn.close()
        return jsonify({'status': 'deleted'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def save_config_options(config):
    """Persist repo URLs, branches, target, profile, and device label to saved_options."""
    if not isinstance(config, dict):
        return
    now_iso = datetime.now().isoformat()
    target_hint = (config.get('target') or '').strip()
    pairs = []
    for cat in OPTION_CATEGORIES:
        raw = config.get(cat)
        if isinstance(raw, list):
            val = ', '.join(str(x).strip() for x in raw if str(x).strip())
        else:
            val = (raw or '').strip()
        if val:
            pairs.append((cat, val, target_hint, now_iso))
    if not pairs:
        return
    try:
        conn = get_db()
        conn.executemany(
            'INSERT OR IGNORE INTO saved_options (category, value, target_hint, created_at) VALUES (?, ?, ?, ?)',
            pairs
        )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"Option save error: {e}")


@app.route('/api/options', methods=['GET', 'POST'])
def saved_options_api():
    """List or save DB-backed combo box options (targets, profiles, devices, branches, repos)."""
    if request.method == 'POST':
        data = request.json or {}
        category = (data.get('category') or '').strip()
        value = (data.get('value') or '').strip()
        target_hint = (data.get('target_hint') or '').strip()
        if category not in OPTION_CATEGORIES:
            return jsonify({'error': f'Invalid category. Must be one of: {", ".join(OPTION_CATEGORIES)}'}), 400
        if not value:
            return jsonify({'error': 'Value cannot be empty'}), 400
        try:
            conn = get_db()
            conn.execute(
                'INSERT OR IGNORE INTO saved_options (category, value, target_hint, created_at) VALUES (?, ?, ?, ?)',
                (category, value, target_hint, datetime.now().isoformat())
            )
            conn.commit()
            conn.close()
            return jsonify({'status': 'saved', 'category': category, 'value': value})
        except Exception as e:
            return jsonify({'error': str(e)}), 500

    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('SELECT id, category, value, target_hint, created_at FROM saved_options ORDER BY id DESC')
        rows = c.fetchall()
        conn.close()

        grouped = {cat: [] for cat in OPTION_CATEGORIES}
        seen = {cat: set() for cat in OPTION_CATEGORIES}
        items = []
        for row_id, cat, val, hint, created_at in rows:
            items.append({
                'id': row_id,
                'category': cat,
                'value': val,
                'target_hint': hint or '',
                'created_at': created_at,
            })
            if cat in grouped and val not in seen[cat]:
                seen[cat].add(val)
                grouped[cat].append(val)

        return jsonify({'options': grouped, 'items': items})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/options/<int:option_id>', methods=['DELETE'])
def delete_saved_option(option_id):
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute('DELETE FROM saved_options WHERE id = ?', (option_id,))
        deleted = c.rowcount
        conn.commit()
        conn.close()
        return jsonify({'status': 'deleted', 'deleted': deleted})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# --- repos_final / OpenWrt discovery APIs ---

@app.route('/api/repos_final/targets', methods=['GET'])
def repos_final_targets():
    """Discover targets/subtargets from repos_final/ and repos/ OpenWrt trees."""
    try:
        targets = list_openwrt_targets()
        return jsonify({'targets': targets})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/repos_final/profiles', methods=['GET'])
def repos_final_profiles():
    """Discover profiles for a target/subtarget by parsing image .mk files."""
    try:
        target = request.args.get('target', '').strip()
        subtarget = request.args.get('subtarget', '').strip() or None
        if not target:
            return jsonify({'error': 'target parameter required'}), 400
        profiles = []
        seen = set()
        scan_dirs = []
        if REPOS_FINAL_DIR.exists():
            scan_dirs.append(REPOS_FINAL_DIR)
        if REPOS_DIR.exists():
            scan_dirs.append(REPOS_DIR)
        for base_dir in scan_dirs:
            for entry in sorted(base_dir.iterdir()):
                if not entry.is_dir():
                    continue
                profs = list_openwrt_profiles(entry, target, subtarget)
                for p in profs:
                    if p not in seen:
                        seen.add(p)
                        profiles.append(p)
        return jsonify({'target': target, 'subtarget': subtarget, 'profiles': sorted(profiles)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/repos_final/packages', methods=['GET'])
def repos_final_packages():
    """List available packages from repos_final/ and repos/ package/ and feeds/ dirs."""
    try:
        packages = []
        scan_dirs = []
        if REPOS_FINAL_DIR.exists():
            scan_dirs.append(REPOS_FINAL_DIR)
        if REPOS_DIR.exists():
            scan_dirs.append(REPOS_DIR)
        seen = set()
        for d in scan_dirs:
            for entry in sorted(d.iterdir()):
                if not entry.is_dir():
                    continue
                pkgs = list_openwrt_packages(entry)
                for p in pkgs:
                    if p not in seen:
                        seen.add(p)
                        packages.append(p)
        packages.sort()
        return jsonify({'packages': packages})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


class _TempSession:
    """Lightweight session-like object for standalone repos_final build API."""
    def __init__(self, session_id):
        self.session_id = session_id
        self.status = "pending"
        self.output = []
        self._lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self.process = None

    def add_output(self, line):
        timestamp = datetime.now().strftime("%H:%M:%S")
        entry = f"[{timestamp}] {line}"
        with self._lock:
            self.output.append(entry)
        print(entry)

    def set_status(self, status):
        self.status = status


@app.route('/api/repos_final/build', methods=['POST'])
def repos_final_build():
    """Standalone endpoint to build/prepare repos_final from a config without running a full build."""
    if has_active_build():
        return jsonify({'error': 'A build is already running. Stop it before building repos_final.'}), 409
    config = request.json or {}
    repo_url = validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git'))
    if not repo_url:
        return jsonify({'error': 'Invalid repository URL'}), 400
    branch = (config.get('branch') or 'main').strip() or 'main'
    fresh_build = bool(config.get('fresh_build', False))

    temp_session = _TempSession(f"repos_final_{uuid.uuid4().hex[:8]}")
    try:
        result = prepare_repos_final(temp_session, config)
        if result is None:
            return jsonify({'error': 'Failed to prepare repos_final', 'output': temp_session.output}), 500
        return jsonify({
            'status': 'ok',
            'repos_final_path': str(result),
            'output': temp_session.output,
        })
    except Exception as e:
        return jsonify({'error': str(e), 'output': temp_session.output}), 500


@app.route('/api/repos_final/feeds', methods=['POST'])
def repos_final_feeds():
    """Run ./scripts/feeds update -a and ./scripts/feeds install -a on repos_final."""
    if has_active_build():
        return jsonify({'error': 'A build is already running.'}), 409
    config = request.json or {}
    repo_url = validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git'))
    if not repo_url:
        return jsonify({'error': 'Invalid repository URL'}), 400
    branch = (config.get('branch') or 'main').strip() or 'main'

    repo_hash = hashlib.md5(f"{repo_url}_{branch}".encode()).hexdigest()[:8]
    repos_final_path = REPOS_FINAL_DIR / f"openwrt_{repo_hash}"

    if not repos_final_path.exists() or not is_valid_git_repo(repos_final_path):
        return jsonify({'error': 'repos_final not found. Copy main repo + apply cherry-picks first.'}), 404

    temp_session = _TempSession(f"repos_final_feeds_{uuid.uuid4().hex[:8]}")
    try:
        session = temp_session
        session.build_path = repos_final_path

        session.set_status("updating_feeds")
        session.add_output("=== Feeds Update on repos_final ===")
        ret = run_command(session, "./scripts/feeds update -a", cwd=repos_final_path)
        if ret != 0:
            return jsonify({'error': 'feeds update failed', 'output': session.output}), 500

        if session.status == "stopped":
            return jsonify({'error': 'stopped', 'output': session.output}), 500

        session.add_output("=== Feeds Install on repos_final ===")
        ret = run_command(session, "./scripts/feeds install -a", cwd=repos_final_path)
        if ret != 0:
            return jsonify({'error': 'feeds install failed', 'output': session.output}), 500

        return jsonify({
            'status': 'ok',
            'repos_final_path': str(repos_final_path),
            'output': session.output,
        })
    except Exception as e:
        return jsonify({'error': str(e), 'output': temp_session.output}), 500


# --- Firmware .bin blobs APIs ---

@app.route('/api/firmware_blobs', methods=['GET'])
def firmware_blobs():
    """List uploaded firmware .bin blobs."""
    try:
        return jsonify({'blobs': list_firmware_blobs()})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/firmware_blobs', methods=['POST'])
def upload_firmware_blob_api():
    """Upload a firmware .bin blob with optional subfolder (e.g. mediatek)."""
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400
    subfolder = request.form.get('subfolder', '').strip()
    try:
        path, rel_path = upload_firmware_blob(file, subfolder)
        return jsonify({
            'status': 'uploaded',
            'filename': file.filename,
            'rel_path': rel_path,
            'subfolder': subfolder,
            'path': path,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/firmware_blobs/<path:name>', methods=['DELETE'])
def delete_firmware_blob(name):
    """Delete a firmware blob (supports subfolder path)."""
    # Prevent path traversal
    if '..' in name or name.startswith('/'):
        return jsonify({'error': 'Invalid path'}), 400
    target = FIRMWARE_BLOBS_DIR / name
    if not target.exists() or not target.is_file():
        return jsonify({'error': 'Firmware blob not found'}), 404
    try:
        target.unlink()
        return jsonify({'status': 'deleted', 'filename': name})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# --- SQLite Database Management APIs ---

@app.route('/api/db/info')
def db_info():
    """Return SQLite DB file metadata, FK enforcement status, and table counts."""
    try:
        conn = get_db()
        c = conn.cursor()
        fk_on = bool(c.execute('PRAGMA foreign_keys').fetchone()[0])
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        names = [row[0] for row in c.fetchall()]
        tables = []
        total_rows = 0
        for name in names:
            count = c.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            total_rows += count
            tables.append({'name': name, 'count': count})
        conn.close()
        size_bytes = DB_PATH.stat().st_size if DB_PATH.exists() else 0
        return jsonify({
            'db_path': str(DB_PATH),
            'db_name': DB_PATH.name,
            'size_bytes': size_bytes,
            'foreign_keys_enabled': fk_on,
            'total_rows': total_rows,
            'tables': tables,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/db/tables')
def db_tables():
    """List all user tables with row counts."""
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
        names = [row[0] for row in c.fetchall()]
        tables = []
        for name in names:
            count = c.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            tables.append({'name': name, 'count': count})
        conn.close()
        return jsonify({'tables': tables})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/db/table/<table>')
def db_table(table):
    """Return rows (and columns) for a single table with filtering and pagination."""
    if table not in ALLOWED_DB_TABLES:
        return jsonify({'error': 'Invalid or unsupported table'}), 404
    try:
        conn = get_db()
        c = conn.cursor()

        limit = min(1000, max(1, request.args.get('limit', default=100, type=int)))
        offset = max(0, request.args.get('offset', default=0, type=int))
        order = 'ASC' if request.args.get('order', 'desc').lower() == 'asc' else 'DESC'
        session_filter = (request.args.get('session_id') or '').strip()
        search = (request.args.get('search') or '').strip()

        where_clauses = []
        params = []

        if session_filter and table in ('builds', 'logs'):
            where_clauses.append('session_id = ?')
            params.append(session_filter)

        if search:
            like = f'%{search}%'
            if table == 'builds':
                where_clauses.append('(session_id LIKE ? OR repo_url LIKE ? OR branch LIKE ? OR device LIKE ? OR target LIKE ? OR status LIKE ?)')
                params.extend([like] * 6)
            elif table == 'logs':
                where_clauses.append('(session_id LIKE ? OR line LIKE ?)')
                params.extend([like, like])
            elif table == 'cherry_picks':
                where_clauses.append('sha LIKE ?')
                params.append(like)
            elif table == 'saved_options':
                where_clauses.append('(category LIKE ? OR value LIKE ? OR target_hint LIKE ?)')
                params.extend([like, like, like])

        where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        total_count = c.execute(f'SELECT COUNT(*) FROM "{table}"{where_sql}', params).fetchone()[0]

        order_col = 'start_time' if table == 'builds' else 'id'
        query = f'SELECT * FROM "{table}"{where_sql} ORDER BY {order_col} {order} LIMIT ? OFFSET ?'
        c.execute(query, (*params, limit, offset))
        columns = [d[0] for d in c.description]
        rows = [dict(zip(columns, row)) for row in c.fetchall()]
        conn.close()

        return jsonify({
            'table': table,
            'primary_key': ALLOWED_DB_TABLES[table],
            'columns': columns,
            'rows': rows,
            'total_count': total_count,
            'limit': limit,
            'offset': offset,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/db/row/<table>/<row_id>', methods=['DELETE'])
def db_delete_row(table, row_id):
    """Delete a single row from a table (builds cascade-delete linked logs)."""
    if table not in ALLOWED_DB_TABLES:
        return jsonify({'error': 'Invalid or unsupported table'}), 404
    try:
        conn = get_db()
        if table == 'builds':
            active = get_active_session()
            if active and active.session_id == row_id:
                conn.close()
                return jsonify({'error': 'Cannot delete an actively running build. Stop it first.'}), 409
            deleted, logs_deleted = _delete_build_by_session(conn, row_id)
            conn.commit()
            conn.close()
            if not deleted:
                return jsonify({'error': 'Build row not found'}), 404
            return jsonify({'status': 'deleted', 'deleted': deleted, 'cascade_logs_deleted': logs_deleted})

        pk = ALLOWED_DB_TABLES[table]
        c = conn.cursor()
        c.execute(f'DELETE FROM "{table}" WHERE "{pk}" = ?', (row_id,))
        deleted = c.rowcount
        conn.commit()
        conn.close()
        if not deleted:
            return jsonify({'error': 'Row not found'}), 404
        return jsonify({'status': 'deleted', 'deleted': deleted})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/db/delete_rows/<table>', methods=['POST'])
def db_delete_rows(table):
    """Bulk delete rows by primary key list (builds cascade-delete linked logs)."""
    if table not in ALLOWED_DB_TABLES:
        return jsonify({'error': 'Invalid or unsupported table'}), 404
    data = request.json or {}
    ids = data.get('ids', [])
    if not isinstance(ids, list) or not ids:
        return jsonify({'error': 'No row IDs provided'}), 400

    try:
        conn = get_db()
        total_deleted = 0
        total_logs_cascaded = 0

        if table == 'builds':
            active = get_active_session()
            for sid in ids:
                if active and active.session_id == sid:
                    continue
                d, l = _delete_build_by_session(conn, str(sid))
                total_deleted += d
                total_logs_cascaded += l
        else:
            pk = ALLOWED_DB_TABLES[table]
            c = conn.cursor()
            placeholders = ','.join('?' for _ in ids)
            c.execute(f'DELETE FROM "{table}" WHERE "{pk}" IN ({placeholders})', ids)
            total_deleted = c.rowcount

        conn.commit()
        conn.close()
        return jsonify({
            'status': 'deleted',
            'deleted': total_deleted,
            'cascade_logs_deleted': total_logs_cascaded,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/db/clear_table/<table>', methods=['POST'])
def db_clear_table(table):
    """Delete all rows from a table (builds also cascade-deletes logs and artifacts)."""
    if table not in ALLOWED_DB_TABLES:
        return jsonify({'error': 'Invalid or unsupported table'}), 404
    try:
        conn = get_db()
        c = conn.cursor()
        if table == 'builds':
            if has_active_build():
                conn.close()
                return jsonify({'error': 'Cannot clear builds while a build is running.'}), 409
            c.execute('SELECT session_id, result_file FROM builds')
            all_builds = c.fetchall()
            c.execute('SELECT COUNT(*) FROM logs')
            logs_count = c.fetchone()[0]
            c.execute('DELETE FROM builds')
            deleted = c.rowcount
            conn.commit()
            conn.close()
            for sid, rf in all_builds:
                build_sessions.pop(sid, None)
                if rf and os.path.exists(rf):
                    try:
                        os.remove(rf)
                    except OSError:
                        pass
                art_dir = DOWNLOADS_DIR / sid[:8]
                if art_dir.exists() and art_dir.is_dir():
                    shutil.rmtree(art_dir, ignore_errors=True)
            return jsonify({'status': 'cleared', 'deleted': deleted, 'cascade_logs_deleted': logs_count})

        c.execute(f'DELETE FROM "{table}"')
        deleted = c.rowcount
        conn.commit()
        conn.close()
        return jsonify({'status': 'cleared', 'deleted': deleted})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/db/vacuum', methods=['POST'])
def db_vacuum():
    """Run SQLite VACUUM to reclaim unused space after deletions."""
    try:
        conn = get_db()
        conn.execute('VACUUM')
        conn.close()
        size_bytes = DB_PATH.stat().st_size if DB_PATH.exists() else 0
        return jsonify({'status': 'vacuumed', 'size_bytes': size_bytes})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@socketio.on('connect')
def handle_connect():
    emit('connected', {'message': 'Connected to OpenWrt Build Server'})


@socketio.on('disconnect')
def handle_disconnect():
    pass


if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', 5000))
    debug = os.environ.get('DEBUG', 'false').lower() in ('1', 'true', 'yes')
    socketio.run(app, host=host, port=port, debug=debug, allow_unsafe_werkzeug=True)
