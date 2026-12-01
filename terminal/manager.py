"""PTY-based terminal session management.

Encapsulates the lifecycle of browser-backed PTY sessions (used for
make menuconfig). Each session maps a Socket.IO sid to a PTY master fd,
a subprocess, and a reader thread.
"""

import fcntl
import os
import pty
import select
import signal
import struct
import subprocess
import termios
import threading

from config import _terminal_sessions, _terminal_sessions_guard
from extensions import socketio


class TerminalSessionManager:
    """Manages PTY sessions keyed by Socket.IO session id."""

    def __init__(self):
        self._sessions = _terminal_sessions
        self._guard = _terminal_sessions_guard

    def start(self, sid, cwd, cmd):
        """Start a PTY process running cmd in cwd for sid.

        Returns (success: bool, message: str).
        """
        with self._guard:
            if sid in self._sessions:
                return False, "Terminal already running for this session."
            try:
                master, slave = pty.openpty()
            except OSError as exc:
                return False, f"Failed to open PTY: {exc}"
            try:
                proc = subprocess.Popen(
                    cmd,
                    shell=True,
                    cwd=cwd,
                    stdin=slave,
                    stdout=slave,
                    stderr=slave,
                    start_new_session=True,
                    env={**os.environ.copy(), 'TERM': 'xterm-256color', 'LANG': 'C.UTF-8'},
                )
            except Exception as exc:
                os.close(master)
                os.close(slave)
                return False, f"Failed to start command: {exc}"
            os.close(slave)
            reader_thread = threading.Thread(target=self._pty_reader, args=(sid,), daemon=True)
            self._sessions[sid] = {
                'master': master,
                'proc': proc,
                'cwd': cwd,
                'thread': reader_thread,
            }
            reader_thread.start()
        return True, ""

    def is_active(self, sid):
        with self._guard:
            return sid in self._sessions

    def get_session(self, sid):
        with self._guard:
            return self._sessions.get(sid)

    def write_input(self, sid, data):
        """Forward keystrokes from the browser to the PTY."""
        sess = self.get_session(sid)
        if not sess:
            return
        try:
            os.write(sess['master'], data.encode(errors='replace'))
        except OSError:
            pass

    def resize(self, sid, cols, rows):
        """Resize the PTY window and notify the child process (SIGWINCH)."""
        sess = self.get_session(sid)
        if not sess:
            return
        cols = max(10, min(400, cols))
        rows = max(5, min(200, rows))
        try:
            winsize = struct.pack('HHHH', rows, cols, 0, 0)
            fcntl.ioctl(sess['master'], termios.TIOCSWINSZ, winsize)
        except OSError:
            pass
        try:
            os.kill(sess['proc'].pid, signal.SIGWINCH)
        except OSError:
            pass

    def stop(self, sid):
        """Stop and clean up a terminal session."""
        with self._guard:
            sess = self._sessions.pop(sid, None)
        if sess:
            try:
                os.close(sess['master'])
            except OSError:
                pass
            try:
                sess['proc'].terminate()
            except Exception:
                pass

    def _pty_reader(self, sid):
        """Read from PTY master fd and emit output to the socket.io client."""
        while True:
            with self._guard:
                sess = self._sessions.get(sid)
            if not sess:
                break
            master = sess['master']
            try:
                r, _, _ = select.select([master], [], [], 0.5)
                if not r:
                    if sess['proc'].poll() is not None:
                        break
                    continue
                try:
                    data = os.read(master, 4096)
                except OSError:
                    break
                if not data:
                    break
                socketio.emit('terminal_output', {'data': data.decode(errors='replace')}, room=sid)
            except Exception:
                break
        with self._guard:
            sess = self._sessions.pop(sid, None)
        if sess:
            try:
                os.close(sess['master'])
            except OSError:
                pass
            try:
                sess['proc'].terminate()
            except Exception:
                pass
        try:
            socketio.emit('terminal_closed', {}, room=sid)
        except Exception:
            pass


manager = TerminalSessionManager()