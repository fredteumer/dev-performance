import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_ingest_gh import pr_node
from typer.testing import CliRunner

from devperf import db
from devperf.cli import app
from devperf.commands import data
from devperf.http import HttpError
from devperf.sources import ado, github

runner = CliRunner()
WIDE = {"COLUMNS": "200"}


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    return c


def add_repo(conn, rid, full, source="gh", project=None):
    conn.execute(
        "INSERT INTO repos (id, source, org, project, name, full_name, external_id, "
        "first_seen_at, last_seen_at) VALUES (?, ?, 'acme', ?, ?, ?, ?, 'x', 'x')",
        (rid, source, project, full.split("/")[-1], full, f"R{rid}"),
    )


def scopes(conn, run_id):
    return {
        r["scope"]: (r["status"], data._detail(r["detail"]), r["finished_at"] is not None)
        for r in conn.execute("SELECT * FROM sync_run_scopes WHERE run_id = ?", (run_id,))
    }


def test_gh_pull_records_each_repo_as_a_scope(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("DEVPERF_RAW_DIR", str(tmp_path / "raw"))
    add_repo(conn, 1, "acme/foo")
    add_repo(conn, 2, "acme/bar")

    def prs(c, full, since, sink):
        if full == "acme/bar":
            raise HttpError("502 bad gateway", 502)
        yield pr_node(id="PR_1", number=1)
        yield pr_node(id="PR_2", number=2)

    monkeypatch.setattr(github, "client", lambda: None)
    monkeypatch.setattr(github, "iter_prs", prs)
    monkeypatch.setattr(github, "iter_issues", lambda *a: iter(()))
    monkeypatch.setattr(github, "iter_commits", lambda *a: iter(()))
    rows = conn.execute("SELECT id, full_name, default_branch FROM repos ORDER BY id").fetchall()
    run = db.start_run(conn, "gh", "backfill", since="2026-01-01")
    _, errors = data._pull_gh(conn, rows, lambda *_: "2026-01-01T00:00:00Z", run, False)

    assert len(errors) == 1
    got = scopes(conn, run)
    assert got["acme/foo"] == ("ok", {"prs": 2, "issues": 0, "commits": 0, "truncated": 0}, True)
    status, detail, finished = got["acme/bar"]
    assert (status, detail["prs"], finished) == ("failed", 0, True)
    assert "502" in detail["error"]


def test_ado_pull_records_each_project_as_a_scope(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("DEVPERF_RAW_DIR", str(tmp_path / "raw"))
    add_repo(conn, 1, "Alpha/api", "ado", "Alpha")
    add_repo(conn, 2, "Beta/web", "ado", "Beta")

    def list_prs(c, project, since, sink):
        if project == "Beta":
            raise HttpError("401 unauthorized", 401)
        return []

    monkeypatch.setattr(ado, "client", lambda: None)
    monkeypatch.setattr(ado, "StateCategories", lambda c: lambda *a: "completed")
    monkeypatch.setattr(ado, "list_prs", list_prs)
    monkeypatch.setattr(ado, "work_item_ids", lambda *a: [])
    monkeypatch.setattr(ado, "work_items", lambda *a: iter(()))
    monkeypatch.setattr(ado, "list_pr_builds", lambda *a: iter(()))
    rows = conn.execute(
        "SELECT id, full_name, project, external_id, default_branch, pushed_at FROM repos"
    ).fetchall()
    run = db.start_run(conn, "ado", "sync")
    data._pull_ado(conn, rows, lambda *_: "2026-01-01T00:00:00Z", run, False)

    got = scopes(conn, run)
    assert got["Alpha"] == ("ok", {"prs": 0, "builds": 0, "work_items": 0, "commits": 0}, True)
    assert got["Beta"][0] == "failed"


def gh_fakes(monkeypatch, tmp_path, prs, issues=lambda *a: iter(())):
    monkeypatch.setenv("DEVPERF_RAW_DIR", str(tmp_path / "raw"))
    monkeypatch.setattr(github, "client", lambda: None)
    monkeypatch.setattr(github, "iter_prs", prs)
    monkeypatch.setattr(github, "iter_issues", issues)
    monkeypatch.setattr(github, "iter_commits", lambda *a: iter(()))


def test_a_failed_scope_records_only_committed_counts(conn, monkeypatch, tmp_path):
    add_repo(conn, 1, "acme/foo")  # PRs commit, then issues fail
    add_repo(conn, 2, "acme/bar")  # fails mid-PRs: the PR already stored is rolled back

    def prs(c, full, since, sink):
        yield pr_node(id=f"PR_{full}", number=1)
        if full == "acme/bar":
            raise HttpError("502 bad gateway", 502)

    def issues(c, full, since, sink):
        raise HttpError("503 unavailable", 503)

    gh_fakes(monkeypatch, tmp_path, prs, issues)
    rows = conn.execute("SELECT id, full_name, default_branch FROM repos ORDER BY id").fetchall()
    run = db.start_run(conn, "gh", "backfill", since="2026-01-01")
    data._pull_gh(conn, rows, lambda *_: "2026-01-01T00:00:00Z", run, False)

    got = scopes(conn, run)
    assert got["acme/foo"][0] == "failed" and got["acme/foo"][1]["prs"] == 1
    assert got["acme/bar"][0] == "failed" and got["acme/bar"][1]["prs"] == 0
    stored = conn.execute(
        "SELECT r.full_name, COUNT(*) FROM pull_requests p "
        "JOIN repos r ON r.id = p.repo_id GROUP BY 1"
    ).fetchall()
    assert dict(stored) == {"acme/foo": 1}


def test_a_crash_mid_scope_closes_it_as_failed_and_leaves_the_rest_pending(
    conn, monkeypatch, tmp_path
):
    for i, name in enumerate(("acme/a", "acme/b", "acme/c"), 1):
        add_repo(conn, i, name)

    def prs(c, full, since, sink):
        yield pr_node(id=f"PR_{full}", number=1)
        if full == "acme/b":
            raise KeyboardInterrupt

    gh_fakes(monkeypatch, tmp_path, prs)
    rows = conn.execute("SELECT id, full_name, default_branch FROM repos ORDER BY id").fetchall()
    monkeypatch.setattr(data, "open_db", lambda: conn)
    monkeypatch.setattr(data, "sources", lambda s: ["gh"])
    monkeypatch.setattr(data, "discover_source", lambda *a: True)
    monkeypatch.setattr(data, "_repos", lambda *a: rows)
    with pytest.raises(KeyboardInterrupt):
        data._run(data.Source.gh, None, "backfill", "2026-01-01")

    run = conn.execute("SELECT id, status FROM sync_runs").fetchone()
    assert run["status"] == "failed"
    got = scopes(conn, run["id"])
    assert got["acme/a"] == ("ok", {"prs": 1, "issues": 0, "commits": 0, "truncated": 0}, True)
    assert got["acme/b"] == ("failed", {"prs": 0, "issues": 0, "commits": 0, "truncated": 0}, True)
    assert got["acme/c"] == ("pending", {}, False)


@pytest.fixture
def file_db(tmp_path):
    path = tmp_path / "devperf.db"
    c = db.connect(path)
    db.migrate(c)
    yield path, c
    c.close()


def progress(path, *args):
    return runner.invoke(app, ["--db", str(path), "data", "progress", *args], env=WIDE)


def test_progress_reads_while_a_backfill_holds_a_write_transaction(file_db):
    path, c = file_db
    run = db.start_run(c, "gh", "backfill", since="2026-01-01")
    db.plan_scopes(c, run, ["acme/foo", "acme/bar", "acme/baz"])
    db.scope_progress(c, run, "acme/foo", {"prs": 40, "issues": 3, "commits": 7}, "ok")
    db.scope_progress(c, run, "acme/bar", {"prs": 5, "issues": 0, "commits": 0})
    c.commit()
    # The backfill is mid-repo: an open write transaction with counts not yet committed.
    c.execute("BEGIN IMMEDIATE")
    db.scope_progress(c, run, "acme/bar", {"prs": 999, "issues": 0, "commits": 0})

    result = progress(path)
    c.rollback()

    assert result.exit_code == 0, result.output
    out = result.output
    assert "🐙 gh backfill since 2026-01-01 · running" in out
    assert "1/3 repos done · 45 🔀 PRs · 3 📋 issues · 7 commits" in out
    assert "acme/bar" in out and "running" in out and "999" not in out
    assert "1 pending" in out
    assert c.execute("SELECT COUNT(*) FROM sync_runs").fetchone()[0] == 1  # nothing written


def test_progress_without_a_running_pull_shows_each_sources_last_run(file_db):
    path, c = file_db
    old = db.start_run(c, "ado", "backfill", since="2026-01-01")  # before scopes were recorded
    db.finish_run(c, old, "ok", {"projects": 2, "prs": 12, "work_items": 30, "commits": 4})
    run = db.start_run(c, "gh", "sync")
    db.plan_scopes(c, run, ["acme/foo"])
    db.scope_progress(c, run, "acme/foo", {"prs": 2, "issues": 1, "commits": 9}, "ok")
    db.finish_run(c, run, "ok", {})

    result = progress(path)

    assert result.exit_code == 0, result.output
    assert "no run in progress" in result.output
    assert "🐙 gh sync · ok" in result.output
    assert "1/1 repos done · 2 🔀 PRs · 1 📋 issues · 9 commits" in result.output
    assert "🔷 ado backfill since 2026-01-01 · ok" in result.output
    assert "12 🔀 PRs · 30 📋 items · 4 commits" in result.output


def test_progress_on_an_empty_database(file_db):
    result = progress(file_db[0])
    assert result.exit_code == 0, result.output
    assert "no run in progress" in result.output


def test_progress_retries_a_locked_database_then_says_so(file_db, monkeypatch):
    calls = []

    def locked(conn):
        calls.append(1)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(data, "progress_snapshot", locked)
    monkeypatch.setattr(data.time, "sleep", lambda s: None)
    result = progress(file_db[0])
    assert result.exit_code == 1
    assert "locked" in result.output and "Traceback" not in result.output
    assert len(calls) == data.LOCK_RETRIES

    calls.clear()

    def flaky(conn):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return []

    monkeypatch.setattr(data, "progress_snapshot", flaky)
    assert progress(file_db[0]).exit_code == 0  # the second try reads
    assert len(calls) == 2


def test_progress_watch_exits_cleanly_on_ctrl_c(file_db, monkeypatch):
    def interrupt(s):
        raise KeyboardInterrupt

    monkeypatch.setattr(data.time, "sleep", interrupt)
    result = progress(file_db[0], "--watch", "--every", "2")
    assert result.exit_code == 0, result.output
    assert "no run in progress" in result.output


def test_progress_opens_the_database_read_only(file_db):
    ro = db.connect_ro(file_db[0])
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO sync_runs (source, kind, started_at, status) VALUES (1,1,1,1)")


def test_progress_on_a_database_that_predates_scope_progress(file_db):
    path, c = file_db
    db.start_run(c, "gh", "backfill", since="2026-01-01")
    c.execute("DROP TABLE sync_run_scopes")
    c.commit()
    result = progress(path)
    assert result.exit_code == 0, result.output
    assert "running" in result.output
    assert "per-scope progress not recorded (the database predates it)" in result.output
    assert "0 🔀 PRs" not in result.output


def test_a_silent_open_run_is_stale_and_not_in_progress(file_db):
    path, c = file_db
    done = db.start_run(c, "ado", "sync")
    db.finish_run(c, done, "ok", {"projects": 1, "prs": 3, "work_items": 1, "commits": 2})
    zombie = db.start_run(c, "gh", "backfill", since="2026-01-01")
    db.plan_scopes(c, zombie, ["acme/foo", "acme/bar"])
    db.scope_progress(c, zombie, "acme/foo", {"prs": 4, "issues": 0, "commits": 0})
    hours_ago = (datetime.now(UTC) - data.STALE_AFTER - timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    c.execute("UPDATE sync_runs SET started_at = ? WHERE id = ?", (hours_ago, zombie))
    c.execute("UPDATE sync_run_scopes SET started_at = ?, updated_at = ?", (hours_ago, hours_ago))
    c.commit()

    result = progress(path)

    assert result.exit_code == 0, result.output
    out = result.output
    assert "no run in progress" in out
    assert "🔷 ado sync · ok" in out  # other sources' last pulls still show
    assert "🐙 gh backfill since 2026-01-01 · stale (process likely gone)" in out
    assert "2 never finished" in out
    assert c.execute("SELECT status FROM sync_runs WHERE id = ?", (zombie,)).fetchone()[0] == (
        "running"  # progress never writes
    )


def test_progress_explains_databases_it_cant_read(tmp_path, monkeypatch):
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    empty.write_bytes(b"")
    result = progress(empty)
    assert result.exit_code == 1 and "no schema yet" in result.output
    assert "Traceback" not in result.output

    junk = tmp_path / "junk.db"
    junk.write_text("not sqlite " * 20)
    result = progress(junk)
    assert result.exit_code == 1 and "isn't a SQLite database" in result.output

    def readonly(conn, now=None):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(data, "progress_snapshot", readonly)
    result = progress(empty)
    assert result.exit_code == 1 and "-shm" in result.output
