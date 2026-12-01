import sqlite3
from datetime import datetime

from app_config import BASE_DIR


DB_PATH = BASE_DIR / "builds.db"


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(active_statuses):
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute(
        """CREATE TABLE IF NOT EXISTS builds (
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
    )"""
    )

    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='builds'")
    builds_sql_row = cursor.fetchone()
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='logs'")
    logs_sql_row = cursor.fetchone()

    needs_migration = False
    if logs_sql_row and logs_sql_row[0]:
        logs_sql = logs_sql_row[0].upper()
        if "ON DELETE CASCADE" not in logs_sql or "CREATED_AT" not in logs_sql:
            needs_migration = True
    if builds_sql_row and builds_sql_row[0]:
        if "UNIQUE" not in builds_sql_row[0].upper():
            needs_migration = True

    if needs_migration:
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute(
            """CREATE TABLE IF NOT EXISTS builds_new (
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
        )"""
        )
        cursor.execute(
            """INSERT OR IGNORE INTO builds_new
            (id, session_id, status, repo_url, branch, jobs, cherry_pick_commits,
             cherry_pick_remote, cherry_pick_branch, config_file, packages,
             target, profile, device, fresh_build, start_time, end_time, result_file, output)
            SELECT id, COALESCE(session_id, id), status, repo_url, branch, jobs, cherry_pick_commits,
                   cherry_pick_remote, cherry_pick_branch, config_file, packages,
                   target, profile, device, fresh_build, start_time, end_time, result_file, output
            FROM builds"""
        )
        cursor.execute("DROP TABLE builds")
        cursor.execute("ALTER TABLE builds_new RENAME TO builds")

        cursor.execute(
            """CREATE TABLE IF NOT EXISTS logs_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            line TEXT,
            timestamp TEXT,
            created_at TEXT,
            FOREIGN KEY (session_id) REFERENCES builds(session_id) ON DELETE CASCADE
        )"""
        )
        if logs_sql_row:
            cursor.execute(
                """INSERT INTO logs_new (id, session_id, line, timestamp, created_at)
                SELECT l.id, l.session_id, l.line, l.timestamp, l.timestamp
                FROM logs l
                WHERE EXISTS (SELECT 1 FROM builds b WHERE b.session_id = l.session_id)"""
            )
            cursor.execute("DROP TABLE logs")
        cursor.execute("ALTER TABLE logs_new RENAME TO logs")
        cursor.execute("PRAGMA foreign_keys=ON")
    else:
        cursor.execute(
            """CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            line TEXT,
            timestamp TEXT,
            created_at TEXT,
            FOREIGN KEY (session_id) REFERENCES builds(session_id) ON DELETE CASCADE
        )"""
        )

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_logs_session_id ON logs(session_id)")

    # Older databases predate the subtarget column; add it in place.
    cursor.execute("PRAGMA table_info(builds)")
    build_columns = {row[1] for row in cursor.fetchall()}
    if 'subtarget' not in build_columns:
        cursor.execute("ALTER TABLE builds ADD COLUMN subtarget TEXT DEFAULT ''")
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS cherry_picks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sha TEXT UNIQUE NOT NULL,
        added_at TEXT
    )"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS saved_options (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        category TEXT NOT NULL,
        value TEXT NOT NULL,
        target_hint TEXT DEFAULT '',
        created_at TEXT,
        UNIQUE(category, value)
    )"""
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_saved_options_cat ON saved_options(category)")

    now_iso = datetime.now().isoformat()
    for column in (
        "repo_url",
        "branch",
        "cherry_pick_remote",
        "cherry_pick_branch",
        "target",
        "profile",
        "device",
        "packages",
    ):
        cursor.execute(
            f"""INSERT OR IGNORE INTO saved_options (category, value, target_hint, created_at)
            SELECT ?, TRIM({column}), COALESCE(TRIM(target), ''), COALESCE(start_time, ?)
            FROM builds
            WHERE {column} IS NOT NULL AND TRIM({column}) != ''""",
            (column, now_iso),
        )

    # A service restart kills child processes, so anything left active/queued in
    # the database is stale. Mark it stopped instead of showing a build that can
    # never finish.
    stale_statuses = tuple(dict.fromkeys([*active_statuses, 'queued', 'pending']))
    placeholders = ",".join("?" for _ in stale_statuses)
    cursor.execute(
        f"UPDATE builds SET status = 'stopped', end_time = COALESCE(end_time, ?) "
        f"WHERE status IN ({placeholders})",
        (now_iso, *stale_statuses),
    )

    conn.commit()
    conn.close()
