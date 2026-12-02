from datetime import date
from pathlib import Path

import pytest

from devperf import db, repos
from devperf.models import RepoInfo


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    return c


def info(pushed: str | None, archived: bool = False, rid: str = "R1") -> RepoInfo:
    return RepoInfo(
        source="gh",
        org="acme",
        project=None,
        name="foo",
        full_name="acme/foo",
        external_id=rid,
        default_branch="main",
        url=None,
        created_at="2025-06-01T00:00:00Z",
        pushed_at=pushed,
        is_archived=archived,
        archived_hint="2026-09-15T00:00:00Z",
    )


def history(conn) -> list[tuple]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT state, effective_from, effective_to FROM repo_state ORDER BY effective_from"
        )
    ]


def test_migrate_is_idempotent(conn):
    assert db.migrate(conn) == []


def test_repo_falls_off_and_comes_back(conn):
    repos.reconcile(conn, "gh", [info("2026-03-01T10:00:00Z")], date(2026, 3, 5))
    assert history(conn) == [("active", "2025-06-01", None)]

    # No push for 60 days → dormant, dated when it fell off, not when we noticed.
    counts = repos.reconcile(conn, "gh", [info("2026-03-01T10:00:00Z")], date(2026, 6, 1))
    assert counts["changed"] == 1
    assert history(conn) == [
        ("active", "2025-06-01", "2026-04-30"),
        ("dormant", "2026-04-30", None),
    ]

    repos.reconcile(conn, "gh", [info("2026-07-04T09:00:00Z")], date(2026, 7, 5))
    assert history(conn)[-1] == ("active", "2026-07-04", None)

    assert [r["state"] for r in repos.list_as_of(conn, date(2026, 5, 15))] == ["dormant"]
    assert [r["state"] for r in repos.list_as_of(conn, date(2026, 4, 1))] == ["active"]


def test_manual_state_is_sticky_until_archived(conn):
    repos.reconcile(conn, "gh", [info("2026-03-01T00:00:00Z")], date(2026, 3, 5))
    repo_id = conn.execute("SELECT id FROM repos").fetchone()["id"]
    repos.set_state(conn, repo_id, "dormant", date(2026, 3, 10), "manual")

    repos.reconcile(conn, "gh", [info("2026-03-20T00:00:00Z")], date(2026, 3, 21))
    assert repos.current_state(conn, repo_id)["state"] == "dormant"

    repos.reconcile(conn, "gh", [info("2026-03-20T00:00:00Z", archived=True)], date(2026, 10, 1))
    cur = repos.current_state(conn, repo_id)
    assert (cur["state"], cur["effective_from"]) == ("archived", "2026-09-15")


def test_unlisted_repo_is_marked_deleted_only_for_that_source(conn):
    repos.reconcile(conn, "gh", [info("2026-03-01T00:00:00Z")], date(2026, 3, 5))
    assert repos.reconcile(conn, "ado", [], date(2026, 3, 6))["deleted"] == 0
    assert repos.reconcile(conn, "gh", [], date(2026, 3, 7))["deleted"] == 1
    assert history(conn)[-1] == ("deleted", "2026-03-07", None)
