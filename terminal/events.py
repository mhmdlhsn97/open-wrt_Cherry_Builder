"""Socket.IO event handlers for the browser-based terminal.

Delegates PTY session lifecycle to TerminalSessionManager.
"""

import os

from flask import request
from flask_socketio import emit

from extensions import socketio
from terminal.manager import manager


@socketio.on('disconnect')
def handle_disconnect():
    pass


@socketio.on('terminal_start')
def handle_terminal_start(data):
    """Start a PTY process running a command in a given cwd."""
    sid = request.sid
    cwd = (data.get('cwd') or '').strip()
    cmd = (data.get('cmd') or 'make menuconfig').strip()
    if not cwd or not os.path.isdir(cwd):
        emit('terminal_output', {'data': '\x1b[1;31m✗ Invalid repos_final path: %s\x1b[0m\r\n' % cwd})
        return
    success, message = manager.start(sid, cwd, cmd)
    if not success:
        emit('terminal_output', {'data': '\x1b[1;31m✗ %s\x1b[0m\r\n' % message})
        return
    emit('terminal_started', {})


@socketio.on('terminal_input')
def handle_terminal_input(data):
    """Forward keystrokes from the browser to the PTY."""
    sid = request.sid
    manager.write_input(sid, data.get('data', ''))


@socketio.on('terminal_resize')
def handle_terminal_resize(data):
    """Resize the PTY window and notify the child process (SIGWINCH)."""
    sid = request.sid
    try:
        cols = int(data.get('cols', 80))
        rows = int(data.get('rows', 24))
    except (TypeError, ValueError):
        return
    manager.resize(sid, cols, rows)