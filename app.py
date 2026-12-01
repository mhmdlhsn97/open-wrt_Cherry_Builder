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
import re
import signal
import shlex
import socket
import hashlib
import fcntl
import pty
import select
import struct
import termios
import tempfile
import zipfile
import gzip
from collections import deque
from pathlib import Path
from datetime import datetime, timedelta
from urllib.parse import urlparse
from flask import Flask, request, jsonify, send_file, render_template
from flask_socketio import SocketIO, emit
from flask_cors import CORS
from werkzeug.utils import secure_filename

from app_config import (
    BASE_DIR,
    BUILD_DIR,
    REPOS_DIR,
    REPOS_FINAL_DIR,
    DOWNLOADS_DIR,
    CONFIGS_DIR,
    FIRMWARE_BLOBS_DIR,
)
from database import DB_PATH, get_db, init_db
from build_request import BuildRequest
from build_state import BuildStateMachine, ACTIVE_STATUSES as STATE_ACTIVE_STATUSES
from build_locks import repository_lock, workspace_lock
from kconfig import KconfigParser, KconfigSymbol, KconfigMenu, KconfigComment, KconfigChoice
from kconfig_engine import get_engine as get_kconfig_engine, refresh_cached_signature

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "webui" / "templates"),
    static_folder=str(BASE_DIR / "webui" / "static"),
)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'openwrt-build-secret-key')
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

ACTIVE_STATUSES = STATE_ACTIVE_STATUSES
ALLOWED_DB_TABLES = {'builds': 'id', 'logs': 'id', 'cherry_picks': 'id', 'saved_options': 'id'}
OPTION_CATEGORIES = ('repo_url', 'branch', 'cherry_pick_remote', 'cherry_pick_branch', 'target', 'subtarget', 'profile', 'device', 'packages')

build_sessions = {}
build_queue = []  # queued builds waiting for an active build to finish
_active_build_slot = None  # session_id currently owning the single build slot
_build_queue_guard = threading.RLock()
_repo_locks = {}
_repo_locks_guard = threading.Lock()
_active_syncs = {}
_active_syncs_guard = threading.Lock()


def get_repo_lock(key):
    with _repo_locks_guard:
        if key not in _repo_locks:
            _repo_locks[key] = threading.Lock()
        return _repo_locks[key]


init_db(ACTIVE_STATUSES)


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
    env = _subprocess_environment()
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
        if isinstance(config, BuildRequest):
            request = config
        else:
            request = BuildRequest.from_payload(config)
            request.validate()
        config = request.to_dict()
        self.request = request
        self.session_id = session_id
        self.config = config
        self.state = BuildStateMachine("pending")
        self.status = self.state.status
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
        try:
            self.status = self.state.transition(status)
        except Exception:
            return False
        socketio.emit('build_status', {'session_id': self.session_id, 'status': status})
        try:
            conn = get_db()
            conn.execute('UPDATE builds SET status = ? WHERE session_id = ?', (status, self.session_id))
            conn.commit()
            conn.close()
        except Exception:
            pass
        return True

    def save_to_db(self):
        # Ensure parent builds row exists before flushing logs (upsert avoids triggering ON DELETE CASCADE)
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('''INSERT INTO builds
                (id, session_id, status, repo_url, branch, jobs, cherry_pick_commits,
                 cherry_pick_remote, cherry_pick_branch, config_file, packages,
                 target, subtarget, profile, device, fresh_build, start_time, end_time, result_file, output)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    subtarget = excluded.subtarget,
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
                 self.config.get('target', ''), self.config.get('subtarget', ''),
                 self.config.get('profile', ''),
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

    build_env = _subprocess_environment(env)
    build_env.setdefault('GIT_TERMINAL_PROMPT', '0')

    proc = None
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
        return proc.returncode
    except Exception as e:
        session.add_output(f"ERROR: {str(e)}")
        return -1
    finally:
        if proc is not None and proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        with session._proc_lock:
            session.process = None


def _subprocess_environment(overrides=None):
    child_env = os.environ.copy()
    if overrides:
        child_env.update(overrides)
    child_env.pop('LC_ALL', None)
    return child_env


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


# --- Browser terminal (PTY) sessions -------------------------------------
#
# Powers the /terminal page, which runs a real `make menuconfig` inside a
# prepared repos_final tree and streams the PTY output over Socket.IO.

TERMINAL_COMMAND = 'make menuconfig'
_terminal_sessions = {}  # sid -> {'master', 'proc', 'cwd', 'thread'}
_terminal_sessions_guard = threading.Lock()


def _resolve_terminal_cwd(raw_path):
    """Resolve a requested working directory, restricted to REPOS_FINAL_DIR."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        candidate = Path(raw_path).expanduser().resolve()
        root = REPOS_FINAL_DIR.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_dir():
        return None
    return candidate


def _close_terminal_session(sid, terminate=True):
    with _terminal_sessions_guard:
        sess = _terminal_sessions.pop(sid, None)
    if not sess:
        return
    try:
        os.close(sess['master'])
    except OSError:
        pass
    if terminate:
        terminate_process_group(sess['proc'])


def _terminal_reader(sid):
    """Forward PTY output to the browser until the child exits."""
    while True:
        with _terminal_sessions_guard:
            sess = _terminal_sessions.get(sid)
        if not sess:
            return
        try:
            readable, _, _ = select.select([sess['master']], [], [], 0.5)
        except (OSError, ValueError):
            break
        if not readable:
            if sess['proc'].poll() is not None:
                break
            continue
        try:
            data = os.read(sess['master'], 65536)
        except OSError:
            break
        if not data:
            break
        try:
            socketio.emit(
                'terminal_output',
                {'data': data.decode('utf-8', errors='replace')},
                room=sid,
            )
        except Exception:
            break
    _close_terminal_session(sid, terminate=False)
    try:
        socketio.emit('terminal_closed', {}, room=sid)
    except Exception:
        pass


@socketio.on('terminal_start')
def handle_terminal_start(data):
    """Start `make menuconfig` in a validated repos_final tree for this client."""
    sid = request.sid
    data = data or {}
    cwd = _resolve_terminal_cwd(data.get('cwd'))
    if cwd is None:
        emit('terminal_output', {'data':
            '\x1b[1;31m✗ Invalid source tree. It must be an existing directory inside '
            f'{REPOS_FINAL_DIR}.\x1b[0m\r\n'})
        emit('terminal_closed', {})
        return

    requested_cmd = (data.get('cmd') or TERMINAL_COMMAND).strip()
    if requested_cmd != TERMINAL_COMMAND:
        emit('terminal_output', {'data':
            f'\x1b[1;31m✗ Unsupported command {requested_cmd!r}; '
            f'only "{TERMINAL_COMMAND}" is allowed.\x1b[0m\r\n'})
        emit('terminal_closed', {})
        return

    with _terminal_sessions_guard:
        if sid in _terminal_sessions:
            emit('terminal_output', {'data':
                '\x1b[1;33m⚠ A terminal is already running for this session.\x1b[0m\r\n'})
            return
        try:
            master, slave = pty.openpty()
        except OSError as exc:
            emit('terminal_output', {'data':
                f'\x1b[1;31m✗ Failed to open a PTY: {exc}\x1b[0m\r\n'})
            return
        env = _subprocess_environment({
            'TERM': 'xterm-256color',
            'LANG': 'C.UTF-8',
            'GIT_TERMINAL_PROMPT': '0',
        })
        try:
            proc = subprocess.Popen(
                TERMINAL_COMMAND.split(),
                cwd=str(cwd),
                stdin=slave,
                stdout=slave,
                stderr=slave,
                start_new_session=True,
                env=env,
                close_fds=True,
            )
        except Exception as exc:
            os.close(master)
            os.close(slave)
            emit('terminal_output', {'data':
                f'\x1b[1;31m✗ Failed to start menuconfig: {exc}\x1b[0m\r\n'})
            return
        os.close(slave)
        _terminal_sessions[sid] = {
            'master': master, 'proc': proc, 'cwd': str(cwd), 'thread': None,
        }

    reader_thread = threading.Thread(target=_terminal_reader, args=(sid,), daemon=True)
    with _terminal_sessions_guard:
        if sid in _terminal_sessions:
            _terminal_sessions[sid]['thread'] = reader_thread
    reader_thread.start()
    emit('terminal_started', {'cwd': str(cwd), 'cmd': TERMINAL_COMMAND})


@socketio.on('terminal_input')
def handle_terminal_input(data):
    """Forward browser keystrokes to the PTY."""
    with _terminal_sessions_guard:
        sess = _terminal_sessions.get(request.sid)
    if not sess:
        return
    payload = (data or {}).get('data', '')
    if not isinstance(payload, str) or not payload:
        return
    try:
        os.write(sess['master'], payload.encode('utf-8', errors='replace'))
    except OSError:
        pass


@socketio.on('terminal_resize')
def handle_terminal_resize(data):
    """Resize the PTY window and notify the child process (SIGWINCH)."""
    with _terminal_sessions_guard:
        sess = _terminal_sessions.get(request.sid)
    if not sess:
        return
    try:
        cols = max(20, min(400, int((data or {}).get('cols', 80))))
        rows = max(5, min(200, int((data or {}).get('rows', 24))))
    except (TypeError, ValueError):
        return
    try:
        fcntl.ioctl(sess['master'], termios.TIOCSWINSZ,
                    struct.pack('HHHH', rows, cols, 0, 0))
    except OSError:
        pass
    try:
        os.kill(sess['proc'].pid, signal.SIGWINCH)
    except OSError:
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


def checkout_branch_from_remote(session, repo_dir, branch, remote, remote_ref):
    """Fetch a requested ref and make it the checked-out branch in repo_dir."""
    branch_q = shlex.quote(branch)
    remote_ref_q = shlex.quote(remote_ref)
    ret = run_command(session, f"git fetch {remote} {remote_ref_q}", cwd=repo_dir)
    if ret != 0:
        return False
    return run_command(
        session,
        f"git checkout -B {branch_q} FETCH_HEAD",
        cwd=repo_dir,
    ) == 0


def git_operations(session, config):
    """Sync repos/ cache (clone/fetch only) — no copy to build_workspace. Copying happens in prepare_repos_final + copy_repos_final_to_build."""
    session.set_status("cloning")
    repo_url = validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git'))
    if not repo_url:
        session.add_output("ERROR: Invalid main repository URL.")
        return False

    branch = (config.get('branch') or 'main').strip() or 'main'
    cherry_pick_remote = (
        validate_repo_url(config.get('cherry_pick_remote', ''))
        if config.get('use_cherry_picks', True) is not False else ''
    )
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


def _firmware_blob_paths(root_path, blob_rel_path):
    if not isinstance(blob_rel_path, str) or not blob_rel_path.strip() or '\\' in blob_rel_path:
        raise ValueError(f"Invalid firmware blob path: {blob_rel_path!r}")
    relative_path = Path(blob_rel_path)
    if relative_path.is_absolute() or any(part in ('', '.', '..') for part in relative_path.parts):
        raise ValueError(f"Invalid firmware blob path: {blob_rel_path!r}")
    blob_root = FIRMWARE_BLOBS_DIR.resolve()
    src = (blob_root / relative_path).resolve()
    try:
        src.relative_to(blob_root)
    except ValueError as exc:
        raise ValueError(f"Firmware blob path escapes storage: {blob_rel_path}") from exc

    firmware_root = Path(root_path) / "files" / "lib" / "firmware"
    dest = firmware_root / relative_path
    try:
        dest.resolve().relative_to(firmware_root.resolve())
    except ValueError as exc:
        raise ValueError(f"Firmware destination escapes overlay: {blob_rel_path}") from exc
    return src, dest, relative_path


FIRMWARE_MANIFEST_NAME = '.builder_firmware_blobs.json'


def _firmware_manifest_path(root_path):
    return Path(root_path) / FIRMWARE_MANIFEST_NAME


def _read_firmware_manifest(root_path):
    try:
        data = json.loads(_firmware_manifest_path(root_path).read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(data, list):
        return set()
    return {entry for entry in data if isinstance(entry, str) and entry.strip()}


def _write_firmware_manifest(root_path, entries):
    path = _firmware_manifest_path(root_path)
    if not entries:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(sorted(entries), indent=2) + '\n')
    temporary.replace(path)


def _record_staged_blob(root_path, relative_path):
    entries = _read_firmware_manifest(root_path)
    entries.add(relative_path)
    _write_firmware_manifest(root_path, entries)


def _forget_staged_blob(root_path, relative_path):
    entries = _read_firmware_manifest(root_path)
    entries.discard(relative_path)
    _write_firmware_manifest(root_path, entries)


def stage_firmware_blob(session, root_path, blob_rel_path):
    src, dest, relative_path = _firmware_blob_paths(root_path, blob_rel_path)
    if not src.is_file():
        raise FileNotFoundError(f"Firmware blob not found: {blob_rel_path}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    _record_staged_blob(root_path, relative_path.as_posix())
    session.add_output(
        f"Firmware blob copied: {blob_rel_path} -> files/lib/firmware/{relative_path.as_posix()}"
    )
    return dest


def unstage_firmware_blob(session, root_path, blob_rel_path):
    _, dest, relative_path = _firmware_blob_paths(root_path, blob_rel_path)
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
        session.add_output(f"Firmware blob removed: files/lib/firmware/{relative_path.as_posix()}")
    _forget_staged_blob(root_path, relative_path.as_posix())
    return dest


def copy_firmware_blobs(session, config, root_path):
    """Stage selected firmware blobs in an OpenWrt rootfs overlay.

    Returns False when a requested blob cannot be staged: building without a
    firmware file the user explicitly selected would produce a quietly wrong
    image.
    """
    fw_blobs = config.get('firmware_blobs', [])
    if not isinstance(fw_blobs, (list, tuple, set)):
        session.add_output("ERROR: firmware blob selection must be a list.")
        return False

    failed = []
    desired = set()
    for blob_rel_path in fw_blobs:
        try:
            stage_firmware_blob(session, root_path, blob_rel_path)
            if isinstance(blob_rel_path, str):
                desired.add(Path(blob_rel_path).as_posix())
        except (ValueError, FileNotFoundError) as exc:
            session.add_output(f"ERROR: {exc}")
            failed.append(str(blob_rel_path))

    if failed:
        session.add_output(
            "ERROR: requested firmware blob(s) could not be staged: " + ", ".join(failed)
        )
        return False

    # An explicit (possibly empty) selection replaces the previous overlay.
    # A caller that omits the key entirely leaves the overlay untouched.
    if 'firmware_blobs' in config:
        stale = _read_firmware_manifest(root_path) - desired
        for blob_rel_path in sorted(stale):
            try:
                unstage_firmware_blob(session, root_path, blob_rel_path)
            except ValueError:
                _forget_staged_blob(root_path, blob_rel_path)
        if stale:
            session.add_output(
                f"Removed {len(stale)} deselected firmware blob(s) from the overlay."
            )
    return True


def sync_firmware_overlay(session, source_root, destination_root):
    """Make the build workspace firmware overlay match repos_final."""
    source = Path(source_root) / "files" / "lib" / "firmware"
    destination = Path(destination_root) / "files" / "lib" / "firmware"
    if destination.is_symlink() or destination.is_file():
        destination.unlink()
    elif destination.exists():
        shutil.rmtree(destination)

    if source.is_dir():
        shutil.copytree(source, destination)
        session.add_output(f"Firmware overlay copied from repos_final: {destination}")
    else:
        session.add_output("No firmware overlay in repos_final; cleared build workspace firmware overlay.")


def repos_final_source_signature(config):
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
    signature = repos_final_source_signature(config)
    repo_hash = hashlib.md5(f"{signature['repo_url']}_{signature['branch']}".encode()).hexdigest()[:8]
    return REPOS_FINAL_DIR / f"openwrt_{repo_hash}"


def get_requested_repos_final():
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
    repo_hash = Path(repos_final_path).name.removeprefix('openwrt_')
    return REPOS_FINAL_DIR / ".builder_state" / f"{repo_hash}.json"


def save_repos_final_metadata(config, repos_final_path, cherry_pick_summary=None):
    metadata_path = repos_final_metadata_path(repos_final_path)
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    head = subprocess.run(
        ['git', '-C', str(repos_final_path), 'rev-parse', 'HEAD'],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout.strip()
    payload = {
        'version': 1,
        'source': repos_final_source_signature(config),
        'head': head,
        'prepared_at': datetime.now().isoformat(),
    }
    if cherry_pick_summary:
        payload['cherry_picks'] = cherry_pick_summary
    temporary_path = metadata_path.with_suffix('.tmp')
    temporary_path.write_text(json.dumps(payload))
    temporary_path.replace(metadata_path)


def read_repos_final_metadata(repos_final_path):
    """Return the metadata dict for a prepared tree (empty when unavailable)."""
    try:
        data = json.loads(repos_final_metadata_path(repos_final_path).read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def get_prepared_repos_final(config):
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
            check=True,
        ).stdout.strip()
        head = subprocess.run(
            ['git', '-C', str(repos_final_path), 'rev-parse', 'HEAD'],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if current != signature['branch'] or head != metadata.get('head'):
        return None
    return repos_final_path


_CHERRY_PICK_PRESERVE_ITEMS = (
    '.config',
    '.config.old',
    'feeds',
    'package/feeds',
    'tmp',
)


def _remove_path(path):
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _preserve_tree_state(repos_final_path):
    """Move .config/feeds/tmp aside so a repos_final refresh keeps them."""
    tree = Path(repos_final_path)
    preserve_dir = tree.parent / f".preserve_{tree.name}_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    moved = []
    for relative in _CHERRY_PICK_PRESERVE_ITEMS:
        source = tree / relative
        if not (source.exists() or source.is_symlink()):
            continue
        target = preserve_dir / relative.replace('/', '__')
        try:
            preserve_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            moved.append(relative)
        except OSError:
            continue
    if not moved:
        shutil.rmtree(preserve_dir, ignore_errors=True)
        return None
    return {'dir': preserve_dir, 'moved': moved}


def _restore_tree_state(repos_final_path, state, session):
    """Put the preserved .config/feeds/tmp back into the refreshed tree."""
    if not state:
        return
    tree = Path(repos_final_path)
    for relative in state['moved']:
        source = Path(state['dir']) / relative.replace('/', '__')
        target = tree / relative
        if not (source.exists() or source.is_symlink()):
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            _remove_path(target)
            shutil.move(str(source), str(target))
            session.add_output(f"Restored {relative} from the previous repos_final.")
        except OSError as exc:
            session.add_output(f"WARNING: could not restore {relative}: {exc}")
    shutil.rmtree(state['dir'], ignore_errors=True)


def _git_capture(cwd, *args):
    try:
        proc = subprocess.run(
            ['git', *args], cwd=str(cwd), capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    return proc.stdout.strip()


def _apply_cherry_picks(session, repos_final_path, commits):
    """Apply commits in order, logging conflicts and skipping already-applied ones.

    A plain cherry-pick is attempted first so conflicts can be reported; when a
    commit conflicts it is replayed with ``-X theirs`` (the previous behaviour).
    Commits that produce no changes are skipped instead of failing the build.
    """
    summary = {'applied': [], 'conflicts': {}, 'skipped': [], 'failed': None}
    tree = Path(repos_final_path)
    for commit in commits:
        if session.status == 'stopped':
            summary['failed'] = commit
            return summary
        short = commit[:12]
        exists = subprocess.run(
            ['git', 'cat-file', '-e', commit], cwd=str(tree), capture_output=True
        ).returncode == 0
        if not exists:
            session.add_output(f"ERROR: cherry-pick commit {short} was not found in the cherry-pick repository.")
            summary['failed'] = commit
            return summary

        session.add_output(f"Cherry-picking {commit} into repos_final ...")
        if run_command(session, f"git cherry-pick {shlex.quote(commit)}", cwd=tree) == 0:
            summary['applied'].append(commit)
            continue

        unmerged = [
            line for line in
            _git_capture(tree, 'diff', '--name-only', '--diff-filter=U').splitlines()
            if line.strip()
        ]
        if unmerged:
            summary['conflicts'][commit] = unmerged
            session.add_output(f"CONFLICT in {short} ({len(unmerged)} file(s)); auto-resolving with -X theirs:")
            for name in unmerged[:12]:
                session.add_output(f"  conflict: {name}")
            if len(unmerged) > 12:
                session.add_output(f"  ... {len(unmerged) - 12} more")
            run_command(session, "git cherry-pick --abort 2>/dev/null || true", cwd=tree)
            if run_command(session, f"git cherry-pick -X theirs {shlex.quote(commit)}", cwd=tree) == 0:
                summary['applied'].append(commit)
                session.add_output(
                    f"Cherry-pick {short} applied; conflicts resolved in favour of the picked commit."
                )
                continue
            session.add_output(f"ERROR: cherry-pick {short} still failed after conflict resolution; aborting.")
            run_command(session, "git cherry-pick --abort 2>/dev/null || true", cwd=tree)
            summary['failed'] = commit
            return summary

        session.add_output(f"Cherry-pick {short} produced no changes (already applied); skipping.")
        summary['skipped'].append(commit)
        if run_command(session, "git cherry-pick --skip", cwd=tree) != 0:
            run_command(session, "git cherry-pick --abort 2>/dev/null || true", cwd=tree)
    return summary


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

    preserve_state = None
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
        preserve_state = _preserve_tree_state(repos_final_path)
        if preserve_state:
            session.add_output(
                "Preserving from the previous repos_final: "
                + ", ".join(preserve_state['moved'])
            )
        shutil.rmtree(repos_final_path, ignore_errors=True)
        repos_final_path.mkdir(parents=True, exist_ok=True)
        cache_src_q = shlex.quote(f"{cache_dir}/.")
        dest_q = shlex.quote(str(repos_final_path))
        ret = run_command(session, f"cp -a {cache_src_q} {dest_q}", cwd=REPOS_FINAL_DIR)
        if ret != 0:
            return None

    if session.status == "stopped":
        return None

    session.add_output(f"Checking out main repository branch '{branch}' in repos_final...")
    ret = run_command(
        session,
        f"git remote set-url origin {shlex.quote(repo_url)}",
        cwd=repos_final_path,
    )
    if ret != 0 or not checkout_branch_from_remote(
        session, repos_final_path, branch, "origin", branch
    ):
        session.add_output(f"ERROR: Failed to check out main repository branch '{branch}'.")
        return None

    if preserve_state:
        _restore_tree_state(repos_final_path, preserve_state, session)
        preserve_state = None

    # Apply cherry-picks into repos_final workspace if configured
    cherry_pick_summary = None
    use_cherry_picks = config.get('use_cherry_picks', True) is not False
    cherry_pick_remote = validate_repo_url(config.get('cherry_pick_remote', '')) if use_cherry_picks else ''
    cherry_pick_branch = (config.get('cherry_pick_branch') or '').strip() if use_cherry_picks else ''
    cherry_pick_commits = [
        c.strip() for c in config.get('cherry_pick_commits', []) if c and c.strip()
    ] if use_cherry_picks else []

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

        cherry_pick_summary = _apply_cherry_picks(session, repos_final_path, cherry_pick_commits)
        if cherry_pick_summary['failed']:
            session.add_output("ERROR: a cherry-pick failed; repos_final preparation aborted.")
            return None
        session.add_output(
            "Cherry-picks: {applied} applied, {conflicts} with conflicts, {skipped} skipped.".format(
                applied=len(cherry_pick_summary['applied']),
                conflicts=len(cherry_pick_summary['conflicts']),
                skipped=len(cherry_pick_summary['skipped']),
            )
        )

    if not copy_firmware_blobs(session, config, repos_final_path):
        session.add_output("ERROR: aborting source preparation because the firmware overlay is incomplete.")
        return None
    save_repos_final_metadata(config, repos_final_path, cherry_pick_summary)

    session.add_output(f"repos_final ready: {repos_final_path}")
    return repos_final_path


def copy_repos_final_to_build(session, config):
    """
    Copy repos_final source into build_workspace/openwrt_<hash>/ for actual building.
    This keeps build_workspace separate from repos_final so build artifacts (14-15GB) don't pollute repos_final.
    """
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

    source_remote = "build_source"
    ret = run_command(
        session,
        f"git remote remove {source_remote} 2>/dev/null || true",
        cwd=build_path,
    )
    if ret != 0:
        return None
    ret = run_command(
        session,
        f"git remote add {source_remote} {shlex.quote(str(repos_final_path))}",
        cwd=build_path,
    )
    if ret != 0:
        return None
    if run_command(session, "git reset --hard HEAD", cwd=build_path) != 0:
        return None
    if not checkout_branch_from_remote(session, build_path, branch, source_remote, "HEAD"):
        session.add_output(f"ERROR: Failed to update build workspace to branch '{branch}'.")
        return None

    if session.status == "stopped":
        return None

    # Menuconfig (step 5) saves .config into repos_final. A reused build
    # workspace would otherwise keep its old .config and silently ignore the
    # user's menuconfig changes.
    source_config = repos_final_path / ".config"
    target_config = build_path / ".config"
    try:
        if source_config.is_file() and (
            not target_config.is_file() or source_config.read_bytes() != target_config.read_bytes()
        ):
            shutil.copy2(source_config, target_config)
            session.add_output("Synced .config from repos_final (menuconfig changes) into the build workspace.")
    except OSError as exc:
        session.add_output(f"WARNING: could not sync .config from repos_final: {exc}")

    sync_firmware_overlay(session, repos_final_path, build_path)
    session.build_path = build_path
    session.add_output(f"Build workspace ready: {build_path}")
    return build_path


def list_openwrt_targets(source_path):
    """Discover targets/subtargets by parsing OpenWrt target Makefiles."""
    import re as _re
    repo_entry = Path(source_path)

    targets = {}
    NON_SUBTARGET_DIRS = {'dts', 'image', 'files', 'base-files', 'include', 'config', 'patches', 'modules.mk'}

    linux_dir = repo_entry / "target" / "linux"
    if not linux_dir.exists():
        return targets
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
        targets[tname] = subtargets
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
    """List package names from one OpenWrt source tree."""
    return sorted({
        package['name']
        for package in list_openwrt_packages_with_category(build_path)
    })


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


def _feed_heads(root_path):
    """Return {feed_name: git HEAD} for feed checkouts inside a source tree."""
    feeds_dir = Path(root_path) / "feeds"
    heads = {}
    if not feeds_dir.is_dir():
        return heads
    for entry in sorted(feeds_dir.iterdir()):
        if not entry.is_dir() or not (entry / ".git").exists():
            continue
        try:
            result = subprocess.run(
                ['git', '-C', str(entry), 'rev-parse', 'HEAD'],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        sha = result.stdout.strip()
        if result.returncode == 0 and sha:
            heads[entry.name] = sha
    return heads


def _sync_feeds_from_prepared(session, prepared_root, build_root):
    """Mirror prepared feed checkouts into the build workspace without network access.

    Returns the prepared feed map when the prepared tree owns usable feed
    checkouts, otherwise None so the caller can fall back to a network update.
    """
    prepared = _feed_heads(prepared_root)
    if not prepared:
        return None

    current = _feed_heads(build_root)
    build_feeds = Path(build_root) / "feeds"
    build_feeds.mkdir(parents=True, exist_ok=True)
    copied = []
    removed = []

    for name, sha in prepared.items():
        if current.get(name) == sha:
            continue
        source = Path(prepared_root) / "feeds" / name
        destination = build_feeds / name
        if not source.is_dir():
            continue
        if destination.exists():
            shutil.rmtree(destination, ignore_errors=True)
        shutil.copytree(source, destination, symlinks=True)
        copied.append(name)

    for name in current:
        if name not in prepared:
            extra = build_feeds / name
            if extra.exists():
                shutil.rmtree(extra, ignore_errors=True)
                removed.append(name)

    for conf_name in ("feeds.conf", "feeds.conf.default"):
        source = Path(prepared_root) / conf_name
        destination = Path(build_root) / conf_name
        try:
            if source.is_file() and (
                not destination.is_file() or source.read_bytes() != destination.read_bytes()
            ):
                shutil.copy2(source, destination)
        except OSError:
            pass

    if copied:
        session.add_output("Feeds synced from prepared source: " + ", ".join(copied))
    if removed:
        session.add_output("Stale feeds removed from build workspace: " + ", ".join(removed))
    return prepared


def update_feeds(session, prepared_root=None):
    """Install OpenWrt feeds, reusing prepared local checkouts when possible."""
    session.set_status("updating_feeds")

    if prepared_root is not None:
        prepared_feeds = _sync_feeds_from_prepared(session, prepared_root, session.build_path)
        if prepared_feeds:
            session.add_output("Rebuilding feed indexes from local checkouts (no network needed)...")
            if run_command(session, "./scripts/feeds update -i -a") == 0:
                session.add_output("Installing feeds from prepared checkouts...")
                if run_command(session, "./scripts/feeds install -a") == 0:
                    session.add_output("Feeds installed from prepared checkouts.")
                    return True
                if session.status == "stopped":
                    return False
            elif session.status == "stopped":
                return False
            session.add_output("Local feed install failed; falling back to a network feed update...")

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


BUILDER_PACKAGES_BEGIN = '# >>> builder packages >>>'
BUILDER_PACKAGES_END = '# <<< builder packages <<<'

# Target *options* (not board/subtarget/device selections). They must survive a
# target change; used as a safety net when the target tree cannot be discovered.
TARGET_OPTION_PREFIXES = (
    'CONFIG_TARGET_ROOTFS_',
    'CONFIG_TARGET_INITRAMFS_',
    'CONFIG_TARGET_IMAGES_',
    'CONFIG_TARGET_UBIFS_',
    'CONFIG_TARGET_SQUASHFS_',
    'CONFIG_TARGET_PREINIT_',
    'CONFIG_TARGET_INIT_',
    'CONFIG_TARGET_SIGNED_',
    'CONFIG_TARGET_KERNEL_',
    'CONFIG_TARGET_FILESYSTEMS',
)
TARGET_OPTION_SYMBOLS = {
    'CONFIG_TARGET_PER_DEVICE_ROOTFS',
    'CONFIG_TARGET_EXTRA_IMAGES',
    'CONFIG_TARGET_ALL_PROFILES',
    'CONFIG_TARGET_MULTI_PROFILE',
}


def _strip_target_selection_lines(lines, target, subtarget, build_path):
    """Drop board/subtarget/device selections, preserving target *options*.

    ``CONFIG_TARGET_ROOTFS_*``, ``CONFIG_TARGET_INITRAMFS_*``,
    ``CONFIG_TARGET_UBIFS_*`` and similar symbols configure the selected target
    and must survive a target change. Only symbols naming a board, subtarget or
    device are reset.
    """
    boards = set()
    prefixes = set()
    try:
        discovered = list_openwrt_targets(build_path)
    except Exception:
        discovered = {}
    for board, subtargets in discovered.items():
        boards.add(board)
        prefixes.add(f"{board}_")
        for sub in subtargets:
            boards.add(f"{board}_{sub}")

    arch = (target or '').split('/')[0].strip()
    if arch:
        boards.add(arch)
        prefixes.add(f"{arch}_")
        if subtarget:
            boards.add(f"{arch}_{subtarget}")

    kept = []
    removed = 0
    for line in lines:
        match = re.match(r'^CONFIG_TARGET_([A-Za-z0-9_.\-]+)=y$', line.strip())
        if match:
            symbol = match.group(1)
            if symbol in boards or any(symbol.startswith(prefix) for prefix in prefixes):
                removed += 1
                continue
            if not discovered and not (
                f"CONFIG_TARGET_{symbol}".startswith(TARGET_OPTION_PREFIXES)
                or f"CONFIG_TARGET_{symbol}" in TARGET_OPTION_SYMBOLS
            ):
                # Without a target tree we cannot name other boards, but any
                # CONFIG_TARGET_*=y that is not a known target option must be a
                # stale board/subtarget/device selection.
                removed += 1
                continue
        kept.append(line)
    return kept, removed


def _strip_builder_package_block(lines):
    """Remove the package block previously written by the builder."""
    kept = []
    inside = False
    for line in lines:
        marker = line.strip()
        if marker == BUILDER_PACKAGES_BEGIN:
            inside = True
            continue
        if marker == BUILDER_PACKAGES_END:
            inside = False
            continue
        if not inside:
            kept.append(line)
    return kept


def _previous_build_packages(config):
    """Packages selected for the previous completed build of this repo/branch."""
    repo_url = validate_repo_url(config.get('repo_url', ''))
    branch = (config.get('branch') or '').strip()
    if not repo_url or not branch:
        return set()
    try:
        conn = get_db()
        row = conn.execute(
            "SELECT packages FROM builds WHERE repo_url = ? AND branch = ? "
            "AND status = 'completed' "
            "ORDER BY COALESCE(end_time, start_time) DESC LIMIT 1",
            (repo_url, branch),
        ).fetchone()
        conn.close()
    except Exception:
        return set()
    if not row or not row[0]:
        return set()
    return {pkg.strip() for pkg in row[0].split(',') if pkg.strip()}


def configure_build(session, config):
    """Configure the build with provided .config, target/profile, and packages."""
    session.set_status("configuring")

    config_file = (config.get('config_file') or config.get('uploaded_config_path') or '').strip()
    packages = config.get('packages', [])
    target = (config.get('target') or '').strip()
    subtarget = (config.get('subtarget') or '').strip()
    profile = (config.get('profile') or '').strip()
    use_menuconfig_config = bool(config.get('use_menuconfig_config'))
    dot_config = session.build_path / ".config"
    had_config = dot_config.exists()

    if use_menuconfig_config:
        # The .config saved by menuconfig (web editor or terminal) wins; the
        # form fields are ignored so nothing is injected on top of it.
        if config_file:
            session.add_output(f"Ignoring the custom config file ({config_file}) because menuconfig mode is enabled.")
        config_file = ''
        packages = []
        target = ''
        subtarget = ''
        profile = ''
        session.add_output("Using the .config saved by menuconfig; target/profile/packages fields are ignored.")
        if not dot_config.is_file():
            session.add_output(
                "ERROR: 'Use .config from menuconfig' is enabled but the build workspace has no .config. "
                "Run the web editor or the menuconfig terminal first."
            )
            return False

    # Combine target/subtarget into "arch/subtarget" format for _append_target_profile_config
    if target and subtarget and '/' not in target:
        target_combined = f"{target}/{subtarget}"
    else:
        target_combined = target

    lines = []
    if config_file:
        session.add_output(f"Using config file: {config_file}")
        if os.path.exists(config_file):
            shutil.copy(config_file, dot_config)
            lines = dot_config.read_text(errors='replace').splitlines()
            had_config = True
        else:
            session.add_output(f"ERROR: Config file not found: {config_file}")
            return False
        if target_combined or packages:
            session.add_output(
                "Note: the uploaded .config controls target selection; the form target/profile is ignored. "
                "Selected packages are still applied."
            )
    elif target and had_config:
        # Keep the existing .config (menuconfig / previous build) but drop stale
        # board, subtarget and device selections so the form target wins.
        lines = dot_config.read_text(errors='replace').splitlines()
        lines, removed = _strip_target_selection_lines(
            lines, target_combined, subtarget, session.build_path
        )
        session.add_output(
            f"Preserved existing .config selections; reset {removed} stale target-selection line(s)."
        )
    elif had_config:
        lines = dot_config.read_text(errors='replace').splitlines()

    lines = _strip_builder_package_block(lines)

    target_lines = []
    if target_combined and not config_file:
        session.add_output(f"Applying target/profile to .config: target={target_combined}, profile={profile or '(default)'}")
        _append_target_profile_config(target_lines, target_combined, profile)

    package_lines = []
    seen_packages = set()
    if packages:
        session.add_output(f"Adding packages: {', '.join(packages)}")
        for pkg in packages:
            pkg_clean = pkg.strip()
            if not pkg_clean or pkg_clean in seen_packages:
                continue
            if not re.match(r'^[a-zA-Z0-9_.\-+]+$', pkg_clean):
                session.add_output(f"Invalid package name skipped: {pkg_clean}")
                continue
            seen_packages.add(pkg_clean)
            package_lines.append(f"CONFIG_PACKAGE_{pkg_clean}=y")

    # Older builder versions appended packages without a marker block. The
    # previous completed build's package list lets us remove entries the user
    # has since deselected without touching unrelated menuconfig selections.
    stale_packages = set()
    if not config_file and not use_menuconfig_config:
        stale_packages = _previous_build_packages(config) - seen_packages
    if stale_packages:
        stale_lines = {f"CONFIG_PACKAGE_{pkg}=y" for pkg in stale_packages}
        remaining = [line for line in lines if line.strip() not in stale_lines]
        removed = len(lines) - len(remaining)
        lines = remaining
        if removed:
            session.add_output(
                f"Removed {removed} package selection(s) that are no longer selected."
            )

    lines.extend(target_lines)
    if package_lines:
        lines.extend([BUILDER_PACKAGES_BEGIN, *package_lines, BUILDER_PACKAGES_END])

    if lines:
        content = "\n".join(lines).rstrip("\n") + "\n"
        try:
            if not had_config or dot_config.read_text(errors='replace') != content:
                dot_config.write_text(content)
        except OSError as e:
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
    # OpenWrt only understands V=s (verbose) and V=sc (verbose + continue on error).
    flags = []
    if config.get('debug_l2'):
        flags.append('V=sc')
    elif config.get('debug_l1'):
        flags.append('V=s')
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
    targets_dir = bin_dir / "targets"
    config = getattr(session, 'config', {}) or {}
    target = (config.get('target') or '').strip().strip('/')
    subtarget = (config.get('subtarget') or '').strip().strip('/')
    image_exts = {'.img', '.bin', '.gz', '.xz', '.tar', '.zip', '.itb'}

    roots = []
    strict_fresh = False
    if targets_dir.is_dir():
        if target:
            expected = targets_dir / target
            if subtarget:
                expected = expected / subtarget
            if expected.is_dir():
                roots = [expected]
            else:
                session.add_output(f"WARNING: expected artifact directory not found: {expected}")
                roots = [targets_dir]
                strict_fresh = True
        else:
            roots = [targets_dir]
    elif bin_dir.is_dir():
        roots = [bin_dir]

    candidates = []
    for root in roots:
        for file in root.rglob("*"):
            if not file.is_file():
                continue
            try:
                relative = file.relative_to(root)
            except ValueError:
                continue
            # bin/targets/*/packages and bin/packages contain package indexes,
            # not firmware. Copying Packages.gz/sha256sums as "artifacts" is wrong.
            if 'packages' in relative.parts:
                continue
            if file.name.lower().startswith('packages'):
                continue
            if (
                file.suffix in image_exts
                or file.suffix == '.manifest'
                or file.name.lower() == 'sha256sums'
            ):
                candidates.append(file)

    candidates = list(dict.fromkeys(candidates))

    # Prefer files produced by this build; old images from an earlier target or
    # profile must not be offered as this build's firmware.
    if candidates and session.start_time:
        cutoff = session.start_time.timestamp() - 120
        newer = [f for f in candidates if f.stat().st_mtime >= cutoff]
        if newer:
            candidates = newer
        elif strict_fresh:
            candidates = []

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
    session.add_output("No build artifacts found in bin/targets for the selected target.")


def run_build(session_id, config):
    """Run a build while holding one exclusive workspace lock."""
    request = config if isinstance(config, BuildRequest) else BuildRequest.from_payload(config)
    request.validate()
    normalized = request.to_dict()
    with workspace_lock(request.repo_url, request.branch):
        _run_build(session_id, normalized)


def _run_build(session_id, config):
    """Main build thread function."""
    session = build_sessions[session_id]
    session.start_time = datetime.now()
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
        if session.status == "stopped":
            return
        repos_final_path = get_prepared_repos_final(config)
        if repos_final_path is not None:
            session.add_output("=== [1/4] Reusing prepared repositories ===")
            session.set_status("preparing_repos_final")
            session.add_output(
                "Prepared repo, branch, and cherry-picks match this build; skipping repository sync and cherry-picks."
            )
            if not copy_firmware_blobs(session, config, repos_final_path):
                if session.status != "stopped":
                    session.set_status("failed")
                return
        else:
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
        if not update_feeds(session, repos_final_path):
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
        try:
            session.end_time = datetime.now()
            duration = session.end_time - session.start_time if session.start_time else timedelta(0)
            session.add_output(f"=== Build Finished ({session.status.upper()}) in {duration} ===")
            session.save_to_db()
            socketio.emit('build_complete', {
                'session_id': session_id,
                'status': session.status,
                'result_file': session.result_file,
                'artifacts': get_session_artifacts(session_id),
            })
        finally:
            _release_build_slot(session_id)
            promoted = _claim_next_queued_build()
            if promoted:
                _launch_build_thread(*promoted)


def get_active_session():
    for s in list(build_sessions.values()):
        if s.status in ACTIVE_STATUSES:
            return s
    return None


def has_active_build():
    return get_active_session() is not None


def _release_build_slot(session_id):
    global _active_build_slot
    with _build_queue_guard:
        if _active_build_slot == session_id:
            _active_build_slot = None


def has_build_work_pending():
    """True when a build is running, starting, or waiting in the queue."""
    with _build_queue_guard:
        if _active_build_slot is not None or build_queue:
            return True
    return has_active_build()


def _claim_next_queued_build():
    """Promote the next runnable queued build and mark it as the slot owner."""
    global _active_build_slot
    with _build_queue_guard:
        if _active_build_slot is not None:
            return None
        while build_queue:
            candidate = build_queue.pop(0)
            candidate_session = build_sessions.get(candidate)
            if candidate_session is None:
                continue
            if candidate_session.status in ('stopped', 'completed', 'failed'):
                continue
            if not candidate_session.set_status('starting'):
                continue
            _active_build_slot = candidate
            return candidate, candidate_session
    return None


def _launch_build_thread(session_id, session):
    """Start the build thread, releasing the slot and promoting the queue on failure."""
    thread = threading.Thread(target=run_build, args=(session_id, session.config))
    thread.daemon = True
    try:
        thread.start()
    except Exception as exc:  # extremely rare, but never leave the slot stuck
        session.add_output(f"ERROR: could not start build thread: {exc}")
        session.set_status('failed')
        session.save_to_db()
        _release_build_slot(session_id)
        promoted = _claim_next_queued_build()
        if promoted:
            _launch_build_thread(*promoted)


# --- Pages ---

@app.route('/')
def index():
    return render_template('index.html', active_page='builder')


@app.route('/db')
def db_page():
    return render_template('db.html', active_page='db')


@app.route('/menuconfig')
def menuconfig_page():
    return render_template('menuconfig.html', active_page='menuconfig')


@app.route('/menuconfig/editor')
def menuconfig_editor_page():
    """Web form Kconfig editor backed by the KconfigLib engine."""
    return render_template('kconfig-editor.html', active_page='menuconfig')


@app.route('/terminal')
def terminal_page():
    """Serve the browser terminal used to run `make menuconfig`."""
    return render_template('terminal.html', active_page='terminal')


# --- Menuconfig package picker APIs ---

@app.route('/api/menuconfig/packages', methods=['GET'])
def menuconfig_packages():
    """List packages from repos_final/ with current selection state from last build config, grouped by category."""
    try:
        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status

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

        if target:
            linux_dir = repo_entry / "target" / "linux" / target
            if subtarget:
                linux_dir = linux_dir / subtarget
            if not linux_dir.exists():
                return jsonify({'error': f"Target path not found in repos_final: {target}"}), 404

        for package in list_openwrt_packages_with_category(repo_entry):
            key = f"{package['category']}/{package['name']}"
            if key not in seen_keys:
                seen_keys.add(key)
                packages.append({
                    'name': package['name'],
                    'selected': package['name'] in selected,
                    'category': package['category'],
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


@app.route('/api/menuconfig/repos_final_path', methods=['GET'])
def menuconfig_repos_final_path():
    """Return the prepared repos_final path for a repo_url + branch pair."""
    try:
        repo_url = validate_repo_url(request.args.get('repo_url', ''))
        branch = (request.args.get('branch') or '').strip()
        if not repo_url or not branch or not BuildRequest._valid_branch(branch):
            return jsonify({
                'error': 'A valid repo_url and branch are required.',
                'path': None,
                'exists': False,
            }), 400

        repos_final_path = repos_final_path_for_config({
            'repo_url': repo_url,
            'branch': branch,
        })
        exists = repos_final_path.exists() and is_valid_git_repo(repos_final_path)
        return jsonify({'path': str(repos_final_path), 'exists': exists})
    except Exception as e:
        return jsonify({'error': str(e), 'path': None, 'exists': False}), 500


# --- Kconfig / menuconfig APIs ---

_kconfig_parsers = {}
_kconfig_parse_lock = threading.Lock()


def _get_kconfig_parser(repo_url, branch):
    """Get or create a KconfigParser for the given repos_final source."""
    key = f"{repo_url}|{branch}"
    if key in _kconfig_parsers:
        return _kconfig_parsers[key]
    repos_final_path = repos_final_path_for_config({'repo_url': repo_url, 'branch': branch})
    if not repos_final_path or not repos_final_path.exists():
        return None
    parser = KconfigParser(str(repos_final_path))
    _kconfig_parsers[key] = parser
    return parser


def _parse_kconfig_tree(parser, target=None):
    """Parse the full Kconfig tree for a repos_final source and resolve values.

    The parser instance is cached per repo/branch, so the tree, symbol table and
    loaded .config values are rebuilt from scratch on every call. Parsing is
    serialised because the cached parser is shared between requests.
    """
    with _kconfig_parse_lock:
        parser._source_stack.clear()
        parser.tree = []
        parser.symbols.clear()
        parser._config_values = {}

        # Use the saved .config so prompts/values match what menuconfig wrote.
        config_path = Path(parser.root_dir) / ".config"
        if config_path.exists():
            parser.load_config(str(config_path))

        # Parse top-level target Config.in (target symbols and architecture symbols)
        target_config = Path(parser.root_dir) / "target" / "Config.in"
        if target_config.exists():
            parser._parse_file(str(target_config), parser.tree)

        # If a target is selected, parse target-specific Config.in files
        if target:
            target_dir = Path(parser.root_dir) / "target" / "linux" / target
            if target_dir.exists():
                target_config_in = target_dir / "Config.in"
                if target_config_in.exists():
                    parser._parse_file(str(target_config_in), parser.tree)
                # Also parse image Config.in files for profiles
                image_dir = target_dir / "image"
                if image_dir.exists():
                    for config_in in sorted(image_dir.glob("Config.in")):
                        parser._parse_file(str(config_in), parser.tree)

        # Parse package Config.in files from package/ and feeds/
        for pkg_root_name in ("package", "feeds"):
            pkg_root = Path(parser.root_dir) / pkg_root_name
            if not pkg_root.exists():
                continue
            for config_in in sorted(pkg_root.rglob("Config.in")):
                parser._parse_file(str(config_in), parser.tree)

        parser.resolve()
        return parser.flatten(parser.tree)


# --- KconfigLib engine helpers ---

_kconfig_engine_lock = threading.RLock()


def _get_kconfig_engine_for(repo_url, branch):
    """Return a cached KconfigLib engine for a prepared tree, or None."""
    if not repo_url or not branch:
        return None
    try:
        repos_final_path = repos_final_path_for_config({'repo_url': repo_url, 'branch': branch})
    except Exception:
        return None
    if not repos_final_path or not (repos_final_path / 'Config.in').is_file():
        return None
    try:
        return get_kconfig_engine(repos_final_path)
    except Exception as exc:  # noqa: BLE001 - fall back to the simple parser
        app.logger.warning('KconfigLib could not parse %s: %s', repos_final_path, exc)
        return None


def _kconfig_json_response(payload, engine=None, cache_key=None):
    """JSON response for read-only Kconfig endpoints, gzipped when accepted.

    The compressed body is cached on the engine instance (``_gzip_cache``) and
    cleared by ``set_values``/``save``, so it can never serve stale values.
    """
    body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    accepts_gzip = 'gzip' in request.headers.get('Accept-Encoding', '').lower()
    if accepts_gzip and len(body) > 1024:
        cache = None
        if engine is not None and cache_key is not None:
            cache = getattr(engine, '_gzip_cache', None)
            if cache is None:
                cache = {}
                engine._gzip_cache = cache
        if cache is not None and cache_key in cache:
            compressed = cache[cache_key]
        else:
            compressed = gzip.compress(body, 6)
            if cache is not None:
                if len(cache) >= 16:
                    cache.clear()
                cache[cache_key] = compressed
        response = app.response_class(compressed, mimetype='application/json')
        response.headers['Content-Encoding'] = 'gzip'
        response.headers['Vary'] = 'Accept-Encoding'
        return response
    response = app.response_class(body, mimetype='application/json')
    response.headers['Vary'] = 'Accept-Encoding'
    return response


@app.route('/api/kconfig/tree', methods=['GET'])
def kconfig_tree():
    """Real Kconfig menu tree (KconfigLib) for the web editor."""
    try:
        repo_url = validate_repo_url(request.args.get('repo_url', ''))
        branch = (request.args.get('branch') or '').strip()
        if not repo_url or not branch or not BuildRequest._valid_branch(branch):
            return jsonify({'error': 'A valid repo_url and branch are required.'}), 400

        engine = _get_kconfig_engine_for(repo_url, branch)
        if engine is None:
            return jsonify({
                'error': 'Prepared repos_final tree with Config.in not found. '
                         'Prepare the source and run "Update & install feeds" first.',
            }), 404

        mode = request.args.get('mode', 'visible')
        query = request.args.get('q', '')
        with _kconfig_engine_lock:
            tree = engine.tree(mode=mode, query=query)
            stats = engine.stats()

        payload = {
            'repo_url': repo_url,
            'branch': branch,
            'engine': 'kconfiglib',
            'mode': tree['mode'],
            'nodes': tree['nodes'],
            'stats': {**stats, 'tree': tree['stats']},
        }
        return _kconfig_json_response(payload, engine, ('tree', tree['mode'], query))
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/kconfig/targets', methods=['GET'])
def kconfig_targets():
    """Get available targets from the repos_final target/linux directory structure."""
    try:
        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status

        linux_dir = repo_entry / "target" / "linux"
        if not linux_dir.exists():
            return jsonify({'targets': []})

        targets = []
        for target_entry in sorted(linux_dir.iterdir()):
            if not target_entry.is_dir():
                continue
            tname = target_entry.name
            # Read subtargets from Makefile
            subtargets = []
            makefile = target_entry / "Makefile"
            if makefile.exists():
                try:
                    content = makefile.read_text(errors='replace')
                    import re as _re
                    m = _re.search(r'SUBTARGETS\s*:?=\s*(.+)', content)
                    if m:
                        subtargets = m.group(1).split()
                except Exception:
                    pass
            targets.append({
                'name': tname,
                'subtargets': subtargets,
            })

        return jsonify({'targets': targets})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/kconfig/symbols', methods=['GET'])
def kconfig_symbols():
    """Get the full Kconfig symbol tree for the selected repos_final source."""
    try:
        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status

        repo_url = request.args.get('repo_url', '')
        branch = request.args.get('branch', '')
        target = request.args.get('target', '').strip() or None

        # Prefer the real Kconfig implementation when the tree can be parsed.
        engine = _get_kconfig_engine_for(validate_repo_url(repo_url), (branch or '').strip())
        if engine is not None:
            with _kconfig_engine_lock:
                data = engine.tree(mode='visible')
                stats = engine.stats()
            nodes = []
            for entry in data['nodes']:
                kind = entry['type']
                depth = entry.get('depth', 0)
                if kind == 'symbol':
                    nodes.append({
                        'type': 'symbol',
                        'depth': depth,
                        'name': entry['name'],
                        'sym_type': entry['sym_type'],
                        'prompt': entry['prompt'],
                        'help': entry['help'],
                        'depends_on': entry['depends_on'],
                        'default': entry['default'],
                        'select': [],
                        'visible': entry['visible'],
                        'value': entry['value'],
                        'choice': entry.get('choice', ''),
                    })
                elif kind == 'menu':
                    nodes.append({
                        'type': 'menu',
                        'depth': depth,
                        'name': entry['name'],
                        'depends_on': '',
                        'visible': entry['visible'],
                    })
                elif kind == 'comment':
                    nodes.append({
                        'type': 'comment',
                        'depth': depth,
                        'text': entry['text'],
                        'depends_on': '',
                        'visible': entry['visible'],
                    })
                elif kind == 'choice':
                    nodes.append({
                        'type': 'choice',
                        'depth': depth,
                        'name': entry['name'] or 'Choice',
                        'depends_on': '',
                        'visible': entry['visible'],
                        'children': entry['children'],
                    })
            payload = {
                'symbols': nodes,
                'target': target,
                'total': len(nodes),
                'engine': 'kconfiglib',
                'stats': {**stats, 'tree': data['stats']},
            }
            return _kconfig_json_response(payload, engine, ('symbols', target or ''))

        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status

        parser = _get_kconfig_parser(repo_url, branch)
        if parser is None:
            return jsonify({'error': 'Kconfig parser not available'}), 404

        # Values are loaded from the tree's .config by _parse_kconfig_tree.
        flat = _parse_kconfig_tree(parser, target)

        # Convert to serializable format
        nodes = []
        for entry in flat:
            node = entry['node']
            if isinstance(node, KconfigSymbol):
                nodes.append({
                    'type': 'symbol',
                    'depth': entry['depth'],
                    'name': node.name,
                    'sym_type': node.type,
                    'prompt': node.prompt,
                    'help': node.help_text,
                    'depends_on': node.depends_on,
                    'default': node.default,
                    'select': node.select,
                    'visible': node.visible,
                    'value': node.value,
                })
            elif isinstance(node, KconfigMenu):
                nodes.append({
                    'type': 'menu',
                    'depth': entry['depth'],
                    'name': node.name,
                    'depends_on': node.depends_on,
                    'visible': node.visible,
                })
            elif isinstance(node, KconfigComment):
                nodes.append({
                    'type': 'comment',
                    'depth': entry['depth'],
                    'text': node.text,
                    'depends_on': node.depends_on,
                    'visible': node.visible,
                })
            elif isinstance(node, KconfigChoice):
                nodes.append({
                    'type': 'choice',
                    'depth': entry['depth'],
                    'name': node.name or 'Target',
                    'depends_on': node.depends_on,
                    'visible': node.visible,
                    'children': [c.name for c in node.children if isinstance(c, KconfigSymbol)],
                })

        return jsonify({
            'symbols': nodes,
            'target': target,
            'total': len(nodes),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/kconfig/config', methods=['GET'])
def kconfig_config():
    """Read current .config values for the selected repos_final source."""
    try:
        target = request.args.get('target', '').strip() or None
        repo_url = request.args.get('repo_url', '')
        branch = request.args.get('branch', '')

        engine = _get_kconfig_engine_for(validate_repo_url(repo_url), (branch or '').strip())
        if engine is not None:
            with _kconfig_engine_lock:
                values = engine.values()
                stats = engine.stats()
            payload = {
                'config': values,
                'config_path': str(engine.config_path),
                'engine': 'kconfiglib',
                'stats': stats,
            }
            return _kconfig_json_response(payload, engine, ('config',))

        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status

        parser = _get_kconfig_parser(repo_url, branch)
        if parser is None:
            return jsonify({'error': 'Kconfig parser not available'}), 404

        # OpenWrt reads the top-level .config; per-target .config files are ignored.
        config_path = Path(parser.root_dir) / ".config"

        values = {}
        if config_path and config_path.exists():
            parser.load_config(str(config_path))
            for name, val in parser._config_values.items():
                values[name] = val

        return jsonify({'config': values, 'config_path': str(config_path) if config_path else None})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _format_config_line(name, value, symbol_type):
    text = '' if value is None else str(value).strip()
    lowered = text.lower()
    if symbol_type in ('bool', 'def_bool') or not symbol_type:
        if lowered in ('y', '1', 'true', 'yes', 'on'):
            return f"CONFIG_{name}=y"
        if lowered in ('m', 'module', '2'):
            return f"CONFIG_{name}=m"
        if lowered in ('', 'n', '0', 'false', 'no', 'off'):
            return f"# CONFIG_{name} is not set"
    if symbol_type == 'string':
        if not (text.startswith('"') and text.endswith('"')):
            text = f'"{text}"'
        return f"CONFIG_{name}={text}"
    if symbol_type in ('int', 'hex'):
        return f"CONFIG_{name}={text}"
    if lowered in ('n', '0', 'false', 'no', 'off'):
        return f"# CONFIG_{name} is not set"
    return f"CONFIG_{name}={text}"


def _merge_config_selections(config_path, selections, parser):
    """Update only the requested symbols in an existing .config."""
    path = Path(config_path)
    lines = path.read_text(errors='replace').splitlines() if path.exists() else []
    positions = {}
    for index, line in enumerate(lines):
        match = re.match(r'^(?:# )?CONFIG_([A-Za-z0-9_]+)(?:=.*| is not set)$', line.strip())
        if match:
            positions[match.group(1)] = index

    saved = 0
    for name, value in selections.items():
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_]+', name):
            continue
        symbol = parser.get_symbol(name) if parser is not None else None
        symbol_type = getattr(symbol, 'type', '') if symbol is not None else ''
        new_line = _format_config_line(name, value, symbol_type)
        if name in positions:
            lines[positions[name]] = new_line
        else:
            positions[name] = len(lines)
            lines.append(new_line)
        saved += 1

    path.write_text("\n".join(lines).rstrip("\n") + "\n")
    return saved


@app.route('/api/kconfig/save', methods=['POST'])
def kconfig_save():
    """Save .config with user selections."""
    try:
        data = request.json or {}
        repo_url = validate_repo_url(data.get('repo_url', ''))
        branch = (data.get('branch') or '').strip()
        target = (data.get('target') or '').strip()
        selections = data.get('selections', {})

        if not repo_url or not branch:
            return jsonify({'error': 'repo_url and branch are required'}), 400

        if not isinstance(selections, dict):
            return jsonify({'error': 'selections must be an object'}), 400

        engine = _get_kconfig_engine_for(repo_url, branch)
        if engine is not None:
            with _kconfig_engine_lock:
                saved = engine.set_values(selections)
                config_path = engine.save()
                stats = engine.stats()
                refresh_cached_signature(engine.tree_path)
            return jsonify({
                'status': 'saved',
                'config_path': str(config_path),
                'saved_count': saved,
                'engine': 'kconfiglib',
                'stats': stats,
            })

        parser = _get_kconfig_parser(repo_url, branch)
        if parser is None:
            return jsonify({'error': 'Kconfig parser not available'}), 404

        # Symbol types are needed to format values correctly (string quoting etc.).
        if not parser.symbols:
            _parse_kconfig_tree(parser, target or None)

        # OpenWrt builds always use the top-level .config.
        config_path = Path(parser.root_dir) / ".config"

        config_path.parent.mkdir(parents=True, exist_ok=True)
        # Keep the previous config around, mirroring what kconfig's conf does.
        if config_path.exists():
            try:
                shutil.copy2(config_path, config_path.parent / (config_path.name + '.old'))
            except OSError:
                pass
        saved = _merge_config_selections(config_path, selections, parser)

        return jsonify({
            'status': 'saved',
            'config_path': str(config_path),
            'saved_count': saved,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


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
    try:
        limit = min(50, max(1, int(data.get('limit', 25))))
    except (TypeError, ValueError):
        limit = 25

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
    global _active_build_slot
    try:
        build_request = BuildRequest.from_payload(request.json or {})
        build_request.validate()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    config = build_request.to_dict()
    session_id = str(uuid.uuid4())
    session = BuildSession(session_id, config)
    build_sessions[session_id] = session

    with _build_queue_guard:
        if _active_build_slot is not None or build_queue or has_active_build():
            # Queue the build; it will start when the active one finishes
            build_queue.append(session_id)
            session.set_status("queued")
            return jsonify({
                'session_id': session_id,
                'status': 'queued',
                'queue_position': len(build_queue),
            })

        _active_build_slot = session_id
        if not session.set_status("starting"):
            _active_build_slot = None
            return jsonify({'error': 'Could not start the build'}), 500

    _launch_build_thread(session_id, session)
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


# Artifacts live in builds/<session_id[:8]>/<filename>. The session prefix is
# always the first eight characters of a UUID, so anything else is rejected
# before touching the filesystem.
_ARTIFACT_SESSION_RE = re.compile(r'^[0-9a-f]{8}$')


def _safe_artifact_path(session_id, filename):
    """Resolve an artifact file inside DOWNLOADS_DIR, or return None.

    Guards against path traversal from a crafted session id or filename.
    """
    sid8 = (session_id or '')[:8]
    if not _ARTIFACT_SESSION_RE.fullmatch(sid8) or not filename:
        return None
    try:
        root = DOWNLOADS_DIR.resolve()
        candidate = (root / sid8 / os.path.basename(filename)).resolve()
        candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    if candidate.is_file():
        return candidate
    return None


@app.route('/api/download/<session_id>')
@app.route('/api/download/<session_id>/<path:filename>')
def download_build(session_id, filename=None):
    if filename:
        target_path = _safe_artifact_path(session_id, filename)
        if target_path is None:
            return jsonify({'error': 'Artifact file not found'}), 404
        return send_file(target_path, as_attachment=True, download_name=target_path.name)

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
    if session:
        # A queued build has no process yet: drop it from the queue instead of
        # stopping whatever build happens to be running right now.
        removed_from_queue = False
        with _build_queue_guard:
            if session_id in build_queue:
                build_queue.remove(session_id)
                removed_from_queue = True
        if removed_from_queue:
            session.set_status("stopped")
            session.end_time = datetime.now()
            session.save_to_db()
            return jsonify({'status': 'stopped', 'session_id': session_id, 'queued': True})
        return _stop_session(session)

    # Session is no longer in memory (e.g. the service restarted): only clear
    # the stale DB row. Never stop an unrelated active build.
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute(
            "UPDATE builds SET status = 'stopped', end_time = COALESCE(end_time, ?) "
            "WHERE session_id = ?",
            (datetime.now().isoformat(), session_id),
        )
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
    with _build_queue_guard:
        queued_ids = list(build_queue)
    for sid in queued_ids:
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


@app.route('/api/clear_cache', methods=['POST'])
def clear_cache():
    if has_build_work_pending():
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
    global _active_build_slot
    data = request.json or {}
    config = data.get('config', {})
    config['fresh_build'] = True
    try:
        build_request = BuildRequest.from_payload(config)
        build_request.validate()
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    config = build_request.to_dict()

    session_id = str(uuid.uuid4())
    session = BuildSession(session_id, config)
    build_sessions[session_id] = session

    with _build_queue_guard:
        if _active_build_slot is not None or build_queue or has_active_build():
            build_sessions.pop(session_id, None)
            return jsonify({'error': 'A build is already running. Stop it before starting a new one.'}), 409
        _active_build_slot = session_id
        if not session.set_status("starting"):
            _active_build_slot = None
            build_sessions.pop(session_id, None)
            return jsonify({'error': 'Could not start the fresh build'}), 500

    _launch_build_thread(session_id, session)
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
            'subtarget': session.config.get('subtarget', ''),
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
                            config_file, packages, jobs, fresh_build, start_time, end_time, result_file,
                            subtarget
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
                    'subtarget': row[17] or '',
                    'profile': row[6],
                    'cherry_pick_remote': row[7],
                    'cherry_pick_branch': row[8],
                    'config': {
                        'repo_url': row[2] or '',
                        'branch': row[3] or '',
                        'device': row[4] or '',
                        'target': row[5] or '',
                        'subtarget': row[17] or '',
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
                            cherry_pick_branch, packages, config_file, start_time, end_time, result_file,
                            subtarget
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
                'subtarget': row[14] or '',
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
            keep = max(0, int(keep))
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid keep value'}), 400
    try:
        days = max(1, int(data.get('days', 7)))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid days value'}), 400

    try:
        conn = get_db()
        c = conn.cursor()
        if keep is not None:
            # Keep the newest `keep` builds, delete the rest
            c.execute("SELECT session_id FROM builds ORDER BY COALESCE(start_time, '') DESC")
            all_builds = c.fetchall()
            to_delete = [row[0] for row in all_builds[keep:]]
        else:
            cutoff_str = (datetime.now() - timedelta(days=days)).isoformat()
            c.execute(
                "SELECT session_id FROM builds WHERE COALESCE(start_time, '') < ?",
                (cutoff_str,),
            )
            to_delete = [row[0] for row in c.fetchall()]

        active = get_active_session()
        deleted_builds = 0
        deleted_logs = 0
        for sid in to_delete:
            if active and active.session_id == sid:
                continue
            deleted, log_cnt = _delete_build_by_session(conn, sid)
            deleted_builds += deleted
            deleted_logs += log_cnt

        conn.commit()
        conn.close()
        return jsonify({
            'status': 'deleted',
            'logs_deleted': deleted_logs,
            'builds_deleted': deleted_builds,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/files')
def list_files():
    """Render the server files page: repos, prepared sources, workspaces and artifacts."""
    repos = [_file_entry(p) for p in _iter_dir(REPOS_DIR) if p.is_dir()]
    workspaces = [_file_entry(p) for p in _iter_dir(BUILD_DIR) if p.is_dir()]

    prepared = []
    for entry in _iter_dir(REPOS_FINAL_DIR):
        if not entry.is_dir() or entry.name.startswith('.'):
            continue
        item = _file_entry(entry)
        config = entry / '.config'
        item['has_config'] = config.is_file()
        if item['has_config']:
            config_size = config.stat().st_size
            item['config_size_h'] = _human_size(config_size)
            item['config_mtime'] = _timestamp(config)
            item['config_url'] = f'/files/config/{entry.name}'
        prepared.append(item)

    downloads = []
    if DOWNLOADS_DIR.exists():
        session_files = {}
        loose_files = []
        for entry in _iter_dir(DOWNLOADS_DIR):
            if entry.is_dir():
                if not _ARTIFACT_SESSION_RE.fullmatch(entry.name):
                    continue
                files = []
                for artifact in _iter_dir(entry):
                    if not artifact.is_file():
                        continue
                    item = _file_entry(artifact, f'/files/download/{entry.name}/{artifact.name}')
                    item['icon'] = _artifact_icon(artifact.name)
                    files.append(item)
                if files:
                    session_files[entry.name] = files
            elif entry.is_file():
                item = _file_entry(entry, f'/files/raw/{entry.name}')
                item['icon'] = _artifact_icon(entry.name)
                loose_files.append(item)

        downloads = [
            _download_group(name, f'builds/{name}/', files,
                            f'/files/download-session/{name}.zip')
            for name, files in session_files.items()
        ]
        if loose_files:
            downloads.append(_download_group('loose', 'builds/ (loose files)', loose_files))
        downloads.sort(key=lambda group: group['mtime'] or '', reverse=True)

    total_files = sum(group['count'] for group in downloads)
    total_size = sum(group['size'] for group in downloads)
    return render_template(
        'files.html',
        repos=repos,
        workspaces=workspaces,
        prepared=prepared,
        downloads=downloads,
        total_download_files=total_files,
        total_download_bytes=_human_size(total_size),
        active_page='files',
    )


def _download_group(session, label, files, zip_url=None):
    """Group artifact files from one builds/<session>/ folder for the UI."""
    total = sum(item['size'] for item in files)
    return {
        'session': session,
        'label': label,
        'count': len(files),
        'size': total,
        'size_h': _human_size(total),
        'mtime': max((item['mtime'] for item in files), default='-'),
        'zip_url': zip_url,
        'files': files,
    }


def _human_size(num):
    """Format a byte count for display."""
    try:
        size = float(num)
    except (TypeError, ValueError):
        return '-'
    if size < 1024:
        return f'{int(size)} B'
    for unit in ('KB', 'MB', 'GB', 'TB'):
        size /= 1024.0
        if size < 1024 or unit == 'TB':
            return f'{size:.1f} {unit}'
    return f'{size:.1f} TB'


def _timestamp(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
    except OSError:
        return '-'


def _file_entry(path, url=None):
    """Build a template-friendly description of a file or directory."""
    try:
        size = path.stat().st_size if path.is_file() else 0
    except OSError:
        size = 0
    return {
        'name': path.name,
        'size': size,
        'size_h': _human_size(size),
        'mtime': _timestamp(path),
        'url': url,
    }


def _iter_dir(path):
    try:
        return sorted((p for p in path.iterdir()), key=lambda p: p.name.lower())
    except OSError:
        return []


_ARTIFACT_ICONS = {
    '.bin': 'fas fa-microchip',
    '.img': 'fas fa-compact-disc',
    '.itb': 'fas fa-box',
    '.gz': 'fas fa-file-archive',
    '.xz': 'fas fa-file-archive',
    '.zip': 'fas fa-file-zipper',
    '.tar': 'fas fa-file-archive',
    '.manifest': 'fas fa-file-lines',
    '.json': 'fas fa-file-code',
    '.txt': 'fas fa-file-lines',
    '.config': 'fas fa-sliders',
}


def _artifact_icon(name):
    lowered = (name or '').lower()
    for suffix, icon in _ARTIFACT_ICONS.items():
        if lowered.endswith(suffix):
            return icon
    return 'fas fa-file'


@app.route('/files/download/<session>/<path:filename>')
def files_download(session, filename):
    """Download one firmware artifact from builds/<session>/."""
    target = _safe_artifact_path(session, filename)
    if target is None:
        return jsonify({'error': 'Artifact file not found'}), 404
    return send_file(target, as_attachment=True, download_name=target.name, conditional=True)


@app.route('/files/raw/<path:filename>')
def files_raw(filename):
    """Download a file that sits directly inside builds/ (not in a session folder)."""
    try:
        root = DOWNLOADS_DIR.resolve()
        candidate = (root / os.path.basename(filename or '')).resolve()
        candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return jsonify({'error': 'File not found'}), 404
    if not candidate.is_file():
        return jsonify({'error': 'File not found'}), 404
    return send_file(candidate, as_attachment=True, download_name=candidate.name, conditional=True)


@app.route('/files/config/<name>')
def files_config(name):
    """Download the saved .config of a prepared repos_final tree."""
    if not re.fullmatch(r'openwrt_[0-9a-f]{8}', name or ''):
        return jsonify({'error': 'Config not found'}), 404
    try:
        root = REPOS_FINAL_DIR.resolve()
        candidate = (root / name / '.config').resolve()
        candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return jsonify({'error': 'Config not found'}), 404
    if not candidate.is_file():
        return jsonify({'error': 'Config not found'}), 404
    return send_file(candidate, as_attachment=True, download_name=f'{name}.config', conditional=True)


def _zip_buffer(entries):
    """Build a zip archive in memory; entries are (path, arcname) tuples."""
    buffer = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path, arcname in entries:
            archive.write(path, arcname=arcname)
    buffer.seek(0)
    return buffer


@app.route('/files/download-session/<session>.zip')
def files_download_session_zip(session):
    """Download one builds/<session>/ folder as a zip (files at archive root)."""
    if not _ARTIFACT_SESSION_RE.fullmatch(session or ''):
        return jsonify({'error': 'Session not found'}), 404
    try:
        root = DOWNLOADS_DIR.resolve()
        folder = (root / session).resolve()
        folder.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return jsonify({'error': 'Session not found'}), 404
    if not folder.is_dir():
        return jsonify({'error': 'Session not found'}), 404
    files = [item for item in _iter_dir(folder) if item.is_file()]
    if not files:
        return jsonify({'error': 'No artifacts in this session'}), 404
    buffer = _zip_buffer([(item, item.name) for item in files])
    return send_file(
        buffer,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f'openwrt-{session}.zip',
        max_age=0,
        conditional=False,
    )


@app.route('/files/download-all')
def files_download_all():
    """Bundle every stored firmware artifact into a single zip download."""
    artifacts = []
    if DOWNLOADS_DIR.exists():
        for entry in _iter_dir(DOWNLOADS_DIR):
            if not entry.is_dir() or not _ARTIFACT_SESSION_RE.fullmatch(entry.name):
                continue
            artifacts.extend(item for item in _iter_dir(entry) if item.is_file())
    if not artifacts:
        return jsonify({'error': 'No artifacts available'}), 404

    buffer = _zip_buffer(
        [(artifact, f'{artifact.parent.name}/{artifact.name}') for artifact in artifacts]
    )
    return send_file(
        buffer,
        mimetype='application/zip',
        as_attachment=True,
        download_name='openwrt-artifacts.zip',
        max_age=0,
        conditional=False,
    )


@app.route('/api/delete_build/<session_id>', methods=['DELETE'])
def delete_build(session_id):
    active = get_active_session()
    if active and active.session_id == session_id:
        return jsonify({'error': 'Cannot delete an actively running build. Stop it first.'}), 409
    try:
        conn = get_db()
        deleted, logs_deleted = _delete_build_by_session(conn, session_id)
        conn.commit()
        conn.close()
        if not deleted:
            return jsonify({'error': 'Build not found'}), 404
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
                            cherry_pick_branch, config_file, packages, target, profile, fresh_build,
                            subtarget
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
                'subtarget': row[12] or '',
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
    """Discover targets/subtargets from the selected repos_final source only."""
    try:
        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status
        targets = list_openwrt_targets(repo_entry)
        return jsonify({'targets': targets})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/repos_final/profiles', methods=['GET'])
def repos_final_profiles():
    """Discover profiles for a target/subtarget by parsing image .mk files."""
    try:
        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status
        target = request.args.get('target', '').strip()
        subtarget = request.args.get('subtarget', '').strip() or None
        if not target:
            return jsonify({'error': 'target parameter required'}), 400
        profiles = list_openwrt_profiles(repo_entry, target, subtarget)
        return jsonify({'target': target, 'subtarget': subtarget, 'profiles': sorted(profiles)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/repos_final/packages', methods=['GET'])
def repos_final_packages():
    """List packages from the selected repos_final tree only."""
    try:
        repo_entry, error, status = get_requested_repos_final()
        if error:
            return jsonify({'error': error}), status
        return jsonify({'packages': list_openwrt_packages(repo_entry)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/workflow_state')
def workflow_state():
    """Summarise the build workflow state (cache, repos_final, feeds, targets) for a repo/branch."""
    try:
        repo_url = validate_repo_url(request.args.get('repo_url', ''))
        branch = (request.args.get('branch') or '').strip()
        if (not repo_url or not BuildRequest._valid_repo_url(repo_url)
                or not branch or not BuildRequest._valid_branch(branch)):
            return jsonify({'error': 'A valid repo_url and branch are required.'}), 400

        cache_dir = get_repo_cache_dir(repo_url)
        cached = is_valid_git_repo(cache_dir)
        branches = list_repo_branches(cache_dir) if cached else []
        meta = read_repo_meta(cache_dir) if cache_dir.exists() else {}

        repos_final_path = repos_final_path_for_config({'repo_url': repo_url, 'branch': branch})
        exists = repos_final_path.exists() and is_valid_git_repo(repos_final_path)

        prepared_at = None
        head = None
        has_config = False
        feeds_updated = False
        feeds_installed = False
        target_count = 0
        cherry_picks = {}
        if exists:
            metadata = read_repos_final_metadata(repos_final_path)
            prepared_at = metadata.get('prepared_at')
            head = metadata.get('head')
            cherry_picks = metadata.get('cherry_picks') or {}
            has_config = (repos_final_path / '.config').is_file()
            feeds_dir = repos_final_path / 'feeds'
            feeds_updated = feeds_dir.is_dir() and any(feeds_dir.iterdir())
            installed_dir = repos_final_path / 'package' / 'feeds'
            feeds_installed = installed_dir.is_dir() and any(installed_dir.iterdir())
            target_count = len(list_openwrt_targets(repos_final_path))

        build_path = BUILD_DIR / repos_final_path.name
        active = get_active_session()
        return jsonify({
            'repo_url': repo_url,
            'branch': branch,
            'source': {
                'folder': cache_dir.name,
                'cached': cached,
                'branch_count': len(branches),
                'branches': branches[:300],
                'last_synced': meta.get('last_synced'),
            },
            'repos_final': {
                'path': str(repos_final_path),
                'exists': exists,
                'prepared_at': prepared_at,
                'head': head,
                'has_config': has_config,
                'feeds_updated': feeds_updated,
                'feeds_installed': feeds_installed,
                'target_count': target_count,
                'cherry_picks': cherry_picks,
            },
            'build_workspace': {
                'path': str(build_path),
                'exists': build_path.exists(),
            },
            'active_build': {
                'session_id': active.session_id,
                'status': active.status,
                'start_time': active.start_time.isoformat() if active.start_time else None,
            } if active else None,
            'queue_length': len(list(build_queue)),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


class _TempSession:
    """Lightweight session-like object for standalone repos_final build API.

    Streams its output to the browser via the ``workflow_progress`` Socket.IO
    event so the UI can show live progress for prepare/feeds operations.
    """
    def __init__(self, session_id, task='task'):
        self.session_id = session_id
        self.task = task
        self.state = BuildStateMachine("pending")
        self.status = self.state.status
        self.output = []
        self._lock = threading.Lock()
        self._proc_lock = threading.Lock()
        self.process = None
        self.build_path = None

    def add_output(self, line):
        timestamp = datetime.now().strftime("%H:%M:%S")
        entry = f"[{timestamp}] {line}"
        with self._lock:
            self.output.append(entry)
        print(entry)
        try:
            socketio.emit('workflow_progress', {'task': self.task, 'line': entry})
        except Exception:
            pass

    def set_status(self, status):
        try:
            self.status = self.state.transition(status)
        except Exception:
            return False
        return True


@app.route('/api/repos_final/build', methods=['POST'])
def repos_final_build():
    """Standalone endpoint to build/prepare repos_final from a config without running a full build."""
    if has_build_work_pending():
        return jsonify({'error': 'A build is already running. Stop it before building repos_final.'}), 409
    config = request.json or {}
    repo_url = validate_repo_url(config.get('repo_url', 'https://github.com/openwrt/openwrt.git'))
    if not repo_url:
        return jsonify({'error': 'Invalid repository URL'}), 400
    branch = (config.get('branch') or 'main').strip() or 'main'
    fresh_build = bool(config.get('fresh_build', False))

    temp_session = _TempSession(f"repos_final_{uuid.uuid4().hex[:8]}", task='prepare')
    socketio.emit('workflow_event', {'task': 'prepare', 'status': 'started'})
    try:
        with workspace_lock(repo_url, branch):
            if not fresh_build:
                prepared = get_prepared_repos_final(config)
                if prepared is not None:
                    temp_session.add_output(
                        "Source tree already prepared for this repository/branch/cherry-picks — reusing it."
                    )
                    if not copy_firmware_blobs(temp_session, config, prepared):
                        socketio.emit('workflow_event', {
                            'task': 'prepare', 'status': 'error',
                            'message': 'Firmware overlay could not be staged',
                        })
                        return jsonify({
                            'error': 'Firmware overlay could not be staged',
                            'output': temp_session.output,
                        }), 500
                    socketio.emit('workflow_event', {
                        'task': 'prepare', 'status': 'done', 'path': str(prepared), 'skipped': True,
                    })
                    return jsonify({
                        'status': 'ok',
                        'repos_final_path': str(prepared),
                        'skipped': True,
                        'cherry_picks': read_repos_final_metadata(prepared).get('cherry_picks') or {},
                        'output': temp_session.output,
                    })
            result = prepare_repos_final(temp_session, config)
        if result is None:
            socketio.emit('workflow_event', {'task': 'prepare', 'status': 'error',
                                             'message': 'Failed to prepare repos_final'})
            return jsonify({'error': 'Failed to prepare repos_final', 'output': temp_session.output}), 500
        socketio.emit('workflow_event', {'task': 'prepare', 'status': 'done',
                                         'path': str(result)})
        return jsonify({
            'status': 'ok',
            'repos_final_path': str(result),
            'cherry_picks': read_repos_final_metadata(result).get('cherry_picks') or {},
            'output': temp_session.output,
        })
    except Exception as e:
        socketio.emit('workflow_event', {'task': 'prepare', 'status': 'error', 'message': str(e)})
        return jsonify({'error': str(e), 'output': temp_session.output}), 500


@app.route('/api/repos_final/feeds', methods=['POST'])
def repos_final_feeds():
    """Run ./scripts/feeds update -a and ./scripts/feeds install -a on repos_final."""
    if has_build_work_pending():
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

    temp_session = _TempSession(f"repos_final_feeds_{uuid.uuid4().hex[:8]}", task='feeds')
    socketio.emit('workflow_event', {'task': 'feeds', 'status': 'started'})
    try:
        with workspace_lock(repo_url, branch):
            session = temp_session
            session.build_path = repos_final_path

            session.set_status("updating_feeds")
            session.add_output("=== Feeds Update on repos_final ===")
            ret = run_command(session, "./scripts/feeds update -a", cwd=repos_final_path)
            if ret != 0:
                socketio.emit('workflow_event', {'task': 'feeds', 'status': 'error',
                                                 'message': 'feeds update failed'})
                return jsonify({'error': 'feeds update failed', 'output': session.output}), 500

            if session.status == "stopped":
                socketio.emit('workflow_event', {'task': 'feeds', 'status': 'error',
                                                 'message': 'stopped'})
                return jsonify({'error': 'stopped', 'output': session.output}), 500

            session.add_output("=== Feeds Install on repos_final ===")
            ret = run_command(session, "./scripts/feeds install -a", cwd=repos_final_path)
            if ret != 0:
                socketio.emit('workflow_event', {'task': 'feeds', 'status': 'error',
                                                 'message': 'feeds install failed'})
                return jsonify({'error': 'feeds install failed', 'output': list(session.output)}), 500

            socketio.emit('workflow_event', {'task': 'feeds', 'status': 'done',
                                             'path': str(repos_final_path)})
            return jsonify({
                'status': 'ok',
                'repos_final_path': str(repos_final_path),
                'output': session.output,
            })
    except Exception as e:
        socketio.emit('workflow_event', {'task': 'feeds', 'status': 'error', 'message': str(e)})
        return jsonify({'error': str(e), 'output': temp_session.output}), 500


@app.route('/api/repos_final/clear', methods=['POST'])
def repos_final_clear():
    """Delete the prepared repos_final source tree for a repo/branch pair."""
    if has_build_work_pending():
        return jsonify({'error': 'A build is already running. Stop it before clearing repos_final.'}), 409

    data = request.json or {}
    repo_url = validate_repo_url(data.get('repo_url', ''))
    branch = (data.get('branch') or 'main').strip() or 'main'
    if not repo_url or not BuildRequest._valid_repo_url(repo_url):
        return jsonify({'error': 'A valid repo_url is required.'}), 400
    if not BuildRequest._valid_branch(branch):
        return jsonify({'error': 'Invalid branch name.'}), 400

    repos_final_path = repos_final_path_for_config({'repo_url': repo_url, 'branch': branch})
    existed = repos_final_path.exists()

    try:
        with workspace_lock(repo_url, branch):
            if existed:
                shutil.rmtree(repos_final_path, ignore_errors=True)
            metadata_path = repos_final_metadata_path(repos_final_path)
            if metadata_path.exists():
                metadata_path.unlink()
        return jsonify({
            'status': 'cleared',
            'path': str(repos_final_path),
            'existed': existed,
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/repos_final/firmware_blob', methods=['POST'])
def repos_final_firmware_blob():
    """Copy or remove one selected firmware blob from the prepared source overlay."""
    if has_build_work_pending():
        return jsonify({'error': 'A build is already running.'}), 409

    data = request.json or {}
    repo_url = validate_repo_url(data.get('repo_url', ''))
    branch = (data.get('branch') or 'main').strip() or 'main'
    blob_rel_path = data.get('rel_path')
    selected = data.get('selected')
    if not repo_url:
        return jsonify({'error': 'Invalid repository URL'}), 400
    if not isinstance(selected, bool):
        return jsonify({'error': 'selected must be a boolean'}), 400

    repo_hash = hashlib.md5(f"{repo_url}_{branch}".encode()).hexdigest()[:8]
    repos_final_path = REPOS_FINAL_DIR / f"openwrt_{repo_hash}"
    if not repos_final_path.exists() or not is_valid_git_repo(repos_final_path):
        return jsonify({'error': 'repos_final not found. Copy main repo + apply cherry-picks first.'}), 404

    temp_session = _TempSession(f"firmware_blob_{uuid.uuid4().hex[:8]}")
    try:
        with workspace_lock(repo_url, branch):
            if has_build_work_pending():
                return jsonify({'error': 'A build is already running.'}), 409
            if selected:
                dest = stage_firmware_blob(temp_session, repos_final_path, blob_rel_path)
                action = 'copied'
            else:
                dest = unstage_firmware_blob(temp_session, repos_final_path, blob_rel_path)
                action = 'removed'
        return jsonify({
            'status': action,
            'path': str(dest),
            'output': temp_session.output,
        })
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except FileNotFoundError as exc:
        return jsonify({'error': str(exc)}), 404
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
            if has_build_work_pending():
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
    """Clean up a PTY terminal (if any) when the browser disconnects."""
    _close_terminal_session(request.sid)


def _local_ipv4_addresses():
    """Best-effort list of non-loopback IPv4 addresses for the startup banner."""
    addresses = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.append(info[4][0])
    except OSError:
        pass
    for probe in ('8.8.8.8', '1.1.1.1'):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe, 80))
            addresses.append(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            sock.close()
    unique = []
    for ip in addresses:
        if ip and ip not in unique and not ip.startswith('127.'):
            unique.append(ip)
    return unique


if __name__ == '__main__':
    import argparse
    cli_parser = argparse.ArgumentParser(
        description='OpenWrt Custom Firmware Builder - Web Server and CLI tools')
    cli_parser.add_argument('--host', default=os.environ.get('HOST', '0.0.0.0'),
                            help='Bind address (default: HOST env or 0.0.0.0)')
    cli_parser.add_argument('--port', default=os.environ.get('PORT', '5000'),
                            help='TCP port (default: PORT env or 5000)')
    cli_parser.add_argument('--debug', action='store_true',
                            default=os.environ.get('DEBUG', 'false').lower() in ('1', 'true', 'yes'),
                            help='Enable Flask debug mode (never enable it on a shared LAN)')
    sub = cli_parser.add_subparsers(dest='command')
    mcfg = sub.add_parser('menuconfig', help='Run CLI-level Kconfig menuconfig (terminal UI)')
    mcfg.add_argument('repos_final', help='Path to prepared repos_final source tree')
    mcfg.add_argument('--target', default='', help='Optional OpenWrt target filter')
    mcfg.add_argument('--config', default='', help='Path to .config file (default: <repos_final>/.config)')
    args = cli_parser.parse_args()

    if args.command == 'menuconfig':
        from cli_menuconfig import run_menuconfig
        raise SystemExit(run_menuconfig(
            args.repos_final,
            target=args.target or None,
            config_path=args.config or None,
        ))

    host = (args.host or '0.0.0.0').strip() or '0.0.0.0'
    try:
        port = int(args.port)
    except (TypeError, ValueError):
        cli_parser.error(f"invalid port: {args.port!r}")

    print(f'OpenWrt Builder listening on {host}:{port} (debug={args.debug})')
    if host in ('0.0.0.0', '::', ''):
        for ip in _local_ipv4_addresses():
            print(f'  LAN URL: http://{ip}:{port}')
    if args.debug:
        print('WARNING: Flask debug mode is enabled; do not expose it to untrusted networks.')
    if args.host in ('127.0.0.1', 'localhost'):
        print('WARNING: bound to loopback only; LAN clients will not be able to connect.')

    socketio.run(
        app,
        host=host,
        port=port,
        debug=args.debug,
        use_reloader=False,
        allow_unsafe_werkzeug=True,
    )
