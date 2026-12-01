"""Flask extensions — initialized in app.py.

The SocketIO instance lives here so that other modules (terminal, api
blueprints, build pipeline) can import `socketio` without importing
`app`, avoiding circular imports.
"""

from flask_socketio import SocketIO

socketio = SocketIO(cors_allowed_origins="*", async_mode='threading')