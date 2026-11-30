"""Build session management.

Extracted from app.py — BuildSession class handling build lifecycle,
state transitions, output streaming, DB persistence, and build commands.
"""

import os
import re
import shutil
import json
import subprocess
from collections import deque
from datetime import datetime

from flask import request
from flask_socketio import emit

from extensions import socketio
from app_config import BASE_DIR
from database import get_db, DB_PATH
from build_request import BuildRequest
from build_state import BuildStateMachine
from config import build_sessions, build_queue


class BuildSession:
    """Represents an in-progress OpenWrt build.

    Manages the build state machine, command output streaming,
    SQLite persistence (logs + builds tables), and build command
    execution (make, defconfig, feeds, etc.).
    """

    def __init__(self, session_id, config):
        if isinstance(config, BuildRequest):
            request = config
        else:
            request = BuildRequest.from_payload(config)
            request.validate()
        config_dict = request.to_dict()
        self.request = request
        self.session_id = session_id
        self.config = config_dict
        self.state = BuildStateMachine("pending")
        self.status = self.state.status
        self.output = deque(maxlen=5000)  # buffered output lines
        self.log_buffer = []  # (session_id, line, timestamp, created_at) tuples
        self.process = None  # subprocess.Popen handle
        self.build_path = None  # path to build_workspace/openwrt_<hash>/
        self.result_file = None  # path to .result.txt when build finishes
        self.start_time = None
        self.end_time = None
        self.device = config_dict.get('device', '')

        # Per-session lock for safe cross-thread/process access
        self._lock = threading.Lock()
        self._proc_lock = threading.Lock()

    def add_output(self, line):
        """Add a line of command output; emit to browser via Socket.IO."""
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
        """Persist buffered log entries to the SQLite logs table."""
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

    def set_status(self, new_status):
        """Transition the build state machine; emit status change to browser."""
        try:
            self.status = self.state.transition(new_status)
        except Exception:
            return False
        socketio.emit('build_status', {'session_id': self.session_id, 'status': self.status})
        try:
            conn = get_db()
            conn.execute('UPDATE builds SET status = ? WHERE session_id = ?',
                         (self.status, self.session_id))
            conn.commit()
            conn.close()
        except Exception:
            pass
        return True

    def save_to_db(self):
        """Upsert the builds row and flush pending logs."""
        try:
            conn = get_db()
            c = conn.cursor()
            c.execute('''INSERT INTO builds
                (id, session_id, status, repo_url, branch, jobs, cherry_pick_commits,
                 cherry_pick_remote, cherry_pick_branch, config_file, packages,
                 target, profile, device, fresh_build, start_time, end_time, result_file, output)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                 self.result_file, '\\n'.join(self.output)))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"DB save error: {e}")
        self.flush_logs_to_db()

    def __del__(self):
        # Clean up any running process on deletion
        if self.process and self.process.poll() is None:
            terminate_process_group(self.process)
