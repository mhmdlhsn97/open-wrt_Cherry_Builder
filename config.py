"""Application-wide configuration constants and shared globals.

Holds module-level state that was previously defined inline in app.py.
Kept separate so other modules can import it without importing app
(which would create circular imports).
"""

from threading import Lock

# Allowed database tables for the DB management API
ALLOWED_DB_TABLES = {
    'builds': 'id',
    'logs': 'id',
    'cherry_picks': 'id',
    'saved_options': 'id',
}

# Config option categories persisted to saved_options
OPTION_CATEGORIES = (
    'repo_url',
    'branch',
    'cherry_pick_remote',
    'cherry_pick_branch',
    'target',
    'subtarget',
    'profile',
    'device',
    'packages',
)

# --- Shared build state (migrated from app.py) ---

build_sessions = {}
build_queue = []  # queued builds waiting for an active build to finish

# Repo lock management
_repo_locks = {}
_repo_locks_guard = Lock()

# Active repo sync tracking
_active_syncs = {}
_active_syncs_guard = Lock()

# Terminal sessions (transitional home; moves to terminal/manager.py)
_terminal_sessions = {}  # sid -> {master, proc, thread}
_terminal_sessions_guard = Lock()


def get_repo_lock(key):
    """Return a per-key threading.Lock, creating it lazily."""
    with _repo_locks_guard:
        if key not in _repo_locks:
            _repo_locks[key] = Lock()
        return _repo_locks[key]