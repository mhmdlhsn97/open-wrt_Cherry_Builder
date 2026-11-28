import threading
from contextlib import contextmanager


_locks = {}
_locks_guard = threading.Lock()


def get_named_lock(key):
    with _locks_guard:
        if key not in _locks:
            _locks[key] = threading.RLock()
        return _locks[key]


@contextmanager
def repository_lock(repo_url):
    key = f"repository:{repo_url.strip().rstrip('/')}"
    with get_named_lock(key):
        yield


@contextmanager
def workspace_lock(repo_url, branch):
    key = f"workspace:{repo_url.strip().rstrip('/')}:{branch.strip()}"
    with get_named_lock(key):
        yield
