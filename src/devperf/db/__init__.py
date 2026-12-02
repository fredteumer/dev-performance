import json
import sqlite3
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from devperf import config


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.db_path()
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _migrations() -> list[tuple[str, str]]:
    folder = resources.files("devperf.db") / "migrations"
    files = sorted(f for f in folder.iterdir() if f.name.endswith(".sql"))
    return [(f.name.removesuffix(".sql"), f.read_text()) for f in files]


def pending(conn: sqlite3.Connection) -> list[str]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    return [v for v, _ in _migrations() if v not in done]


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Apply pending migrations in order, each in its own transaction. Returns versions applied."""
    todo = set(pending(conn))
    applied = []
    for version, sql in _migrations():
        if version not in todo:
            continue
        conn.executescript(
            f"BEGIN;\n{sql}\nINSERT INTO schema_migrations VALUES ('{version}', '{utcnow()}');\n"
            "COMMIT;"
        )
        applied.append(version)
    apply_views(conn)
    return applied


def apply_views(conn: sqlite3.Connection) -> None:
    """📊 Re-create the metric views (db/views.sql). Cheap, and keeps them in step with the code."""
    conn.executescript((resources.files("devperf.db") / "views.sql").read_text())


def history_start(conn: sqlite3.Connection) -> str:
    """📅 Where history starts when nothing else says: `backfill_since` if it's set (env or file),
    else the earliest full backfill's --since in this database, else the default (Jan 1 of the
    current year, only before anything was pulled). So the default window doesn't move on Jan 1."""
    r = config.resolve("backfill_since")
    if r.source != "default":
        return r.value
    row = conn.execute(
        "SELECT MIN(since) FROM sync_runs WHERE kind = 'backfill' AND status = 'ok'"
        " AND scope IS NULL AND since IS NOT NULL"
    ).fetchone()
    return row[0][:10] if row and row[0] else r.value


def start_run(
    conn: sqlite3.Connection,
    source: str,
    kind: str,
    since: str | None = None,
    scope: str | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO sync_runs (source, kind, started_at, status, since, scope) "
        "VALUES (?, ?, ?, 'running', ?, ?)",
        (source, kind, utcnow(), since, scope),
    )
    conn.commit()
    return cur.lastrowid or 0


def finish_run(conn: sqlite3.Connection, run_id: int, status: str, detail: object) -> None:
    """Close the run. A scope still `running` (a crash or Ctrl-C mid-scope) is closed as `failed`
    with the counts of its last commit; `pending` scopes stay pending: they never started."""
    now = utcnow()
    conn.execute(
        "UPDATE sync_runs SET finished_at = ?, status = ?, detail = ? WHERE id = ?",
        (now, status, json.dumps(detail), run_id),
    )
    conn.execute(
        "UPDATE sync_run_scopes SET status = 'failed', finished_at = ?, updated_at = ?"
        " WHERE run_id = ? AND status = 'running'",
        (now, now, run_id),
    )
    conn.commit()


def plan_scopes(conn: sqlite3.Connection, run_id: int, scopes: list[str]) -> None:
    """🔁 Record the scopes (gh repos · ado projects) a run will pull, all `pending`."""
    conn.executemany(
        "INSERT OR IGNORE INTO sync_run_scopes (run_id, scope) VALUES (?, ?)",
        [(run_id, s) for s in scopes],
    )
    conn.commit()


def scope_progress(
    conn: sqlite3.Connection,
    run_id: int,
    scope: str,
    counts: dict,
    status: str = "running",
) -> None:
    """🔁 Update one scope's counts. Doesn't commit: the caller's next data commit carries it,
    so a reader never sees counts ahead of the rows they describe."""
    now = utcnow()
    conn.execute(
        "UPDATE sync_run_scopes SET status = ?, detail = ?, updated_at = ?,"
        " started_at = COALESCE(started_at, ?),"
        " finished_at = CASE WHEN ? IN ('ok', 'failed') THEN ? END"
        " WHERE run_id = ? AND scope = ?",
        (status, json.dumps(counts), now, now, status, now, run_id, scope),
    )


def connect_ro(path: Path | None = None, timeout: float = 2.0) -> sqlite3.Connection:
    """Open the database read-only (no migrations, no journal-mode change), for watching it
    while another process writes. The DB is in WAL mode, so reads see the last commit and don't
    wait for the writer's open transaction."""
    path = path or config.db_path()
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn
