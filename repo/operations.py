"""Git operations and command execution.

Provides run_command(), PTY-free subprocess streaming, git clone/fetch/
checkout helpers, and ensure_repo_cached(). Depends on repo.cache for
repository resolution but not vice-versa (avoids circular imports).
"""

import os
import shlex
import shutil
import signal
import subprocess
import time
from collections import deque

from app_config import BUILD_DIR, REPOS_DIR
from config import _active_syncs, _active_syncs_guard, get_repo_lock
from extensions import socketio

from repo.cache import (
    get_repo_cache_dir,
    is_valid_git_repo,
    list_repo_branches,
    read_repo_meta,
    write_repo_meta,
)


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


def run_command(session, cmd, cwd=None, env=None):
    """Run a command and stream output in real-time with process group support."""
    if session.status == "stopped":
        return -1

    session.add_output(f"$ {cmd}")
    if cwd is None:
        cwd = session.build_path

    build_env = _subprocess_environment(env)
    build_env.setdefault('GIT_TERMINAL_PROMPT', '0')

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
    from repo.cache import validate_repo_url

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

    run_command(session, "git cherry-pick --abort 2>/dev/null || true", cwd=target_dir)
    run_command(session, "git reset --hard HEAD", cwd=target_dir)
    run_command(session, f"git remote set-url origin {repo_url_q}", cwd=target_dir)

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
    from repo.cache import validate_repo_url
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

    cache_dir = ensure_repo_cached(repo_url, sync=not fresh_build, session=session)
    if session.status == "stopped":
        return False
    session.add_output(f"Main repo cached at repos/{cache_dir.name}")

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