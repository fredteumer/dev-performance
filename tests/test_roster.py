from pathlib import Path

import pytest

from devperf import db
from devperf import roster as r


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    return c


CSV = """handle,name,gh_login,ado_email,alt_emails,team,title,level,status,effective_from,note
jdoe,Jane Doe,JDoe_acme,JDoe@x.org;jd01@x.org,jane@home.example,t1,Engineer II,2,active,,
"""


def _seed_activity(conn):
    conn.execute(
        "INSERT INTO repos (id, source, org, name, full_name, external_id, first_seen_at, "
        "last_seen_at) VALUES (1, 'gh', 'o', 'r', 'o/r', 'R1', '2026-01-01', '2026-01-01')"
    )
    conn.execute("INSERT INTO identities (id, source, external_id) VALUES (7, 'gh', 'jdoe_acme')")
    for sha, email in [("a", "jane@home.example"), ("b", "jdoe@x.org"), ("c", "other@x.org")]:
        conn.execute(
            "INSERT INTO commits (source, repo_id, sha, author_email, authored_at) "
            "VALUES ('gh', 1, ?, ?, '2026-02-01T00:00:00Z')",
            (sha, email),
        )


def test_import_links_accounts_and_commit_emails_idempotently(conn, tmp_path):
    _seed_activity(conn)
    path = tmp_path / "roster.csv"
    path.write_text(CSV)
    rows = r.read_csv(path, "2026-01-01")
    assert rows[0].ado_emails == ["jdoe@x.org", "jd01@x.org"]

    first = r.import_rows(conn, rows)
    # existing gh identity matched case-insensitively; two ado UPNs created
    assert first["identities"] == 3 and first["commits_linked"] == 2
    authors = dict(conn.execute("SELECT sha, author_id FROM commits").fetchall())
    assert authors["a"] == 7  # personal email → same-platform (gh) identity
    assert authors["b"] == 7 and authors["c"] is None

    again = r.import_rows(conn, rows)
    assert (again["identities"], again["status"], again["roles"], again["commits_linked"]) == (
        0,
        0,
        0,
        0,
    )


def test_link_commits_prefers_the_commits_own_platform_then_lowest_id(conn):
    _seed_activity(conn)  # gh identity 7, gh commits a/b/c
    conn.execute(
        "INSERT INTO people (id, handle, name) VALUES (1, 'jdoe', 'Jane'), (2, 'nob', 'N')"
    )
    conn.execute(
        "INSERT INTO identities (id, person_id, source, external_id) "
        "VALUES (3, 1, 'ado', 'jdoe@x.org'), (9, 1, 'gh', 'jdoe-alt')"
    )
    conn.execute("UPDATE identities SET person_id = 1 WHERE id = 7")
    conn.execute("INSERT INTO person_emails (person_id, email) VALUES (2, 'other@x.org')")
    conn.execute(
        "INSERT INTO commits (source, repo_id, sha, author_email, authored_at) "
        "VALUES ('ado', 1, 'd', 'JDOE@x.org', '2026-02-01T00:00:00Z')"
    )
    assert r.link_commits(conn) == 2  # 'c' is a person with no identities: not counted
    authors = dict(conn.execute("SELECT sha, author_id FROM commits").fetchall())
    assert authors["b"] == 7  # gh commit → gh identity, though the ado one (3) has a lower id
    assert authors["d"] == 3  # ado commit → ado identity
    assert authors["a"] is None and authors["c"] is None
    assert r.link_commits(conn) == 0


def test_import_warns_instead_of_stealing_an_account(conn, tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text(CSV + "jd2,Other,jdoe_acme,,,t1,,,active,,\n")
    out = r.import_rows(conn, r.read_csv(path, "2026-01-01"))
    assert out["warnings"] == ["jd2: gh jdoe_acme already belongs to jdoe"]


def test_role_history_and_same_day_undo(conn):
    pid = r.upsert_person(conn, "jdoe", "Jane", None)
    r.set_period(conn, "person_role", pid, {"title": "E I", "level": 1}, "2026-01-01")
    r.set_period(conn, "person_role", pid, {"title": "E II", "level": 2}, "2026-06-01")
    hist = conn.execute(
        "SELECT title, effective_from, effective_to FROM person_role ORDER BY id"
    ).fetchall()
    assert [tuple(h) for h in hist] == [
        ("E I", "2026-01-01", "2026-06-01"),
        ("E II", "2026-06-01", None),
    ]
    # correcting the promotion on its own date reopens the previous period
    r.set_period(conn, "person_role", pid, {"title": "E I", "level": 1}, "2026-06-01")
    hist = conn.execute("SELECT title, effective_from, effective_to FROM person_role").fetchall()
    assert [tuple(h) for h in hist] == [("E I", "2026-01-01", None)]


def test_read_csv_rejects_bad_rows(tmp_path):
    path = tmp_path / "roster.csv"
    path.write_text(CSV.replace("active", "fired"))
    with pytest.raises(r.RosterError, match="status must be one of"):
        r.read_csv(path, "2026-01-01")


def test_employment_is_validated_and_kept_as_role_history(conn, tmp_path):
    path = tmp_path / "roster.csv"
    head = "handle,name,title,level,employment,effective_from\n"
    path.write_text(head + "jdoe,Jane Doe,Engineer I,1,Contractor,2026-01-01\n")
    r.import_rows(conn, r.read_csv(path, "2026-01-01"))
    path.write_text(head + "jdoe,Jane Doe,Engineer I,1,fte,2026-06-01\n")
    assert r.import_rows(conn, r.read_csv(path, "2026-01-01"))["roles"] == 1
    hist = conn.execute(
        "SELECT employment, effective_from, effective_to FROM person_role ORDER BY 2"
    ).fetchall()
    assert [tuple(h) for h in hist] == [
        ("contractor", "2026-01-01", "2026-06-01"),
        ("fte", "2026-06-01", None),
    ]
    path.write_text(head + "jdoe,Jane Doe,Engineer I,1,vendor,2026-06-01\n")
    with pytest.raises(r.RosterError, match="employment must be one of"):
        r.read_csv(path, "2026-01-01")


def _periods(conn, table: str, col: str) -> list[tuple]:
    sql = f"SELECT {col}, effective_from, effective_to FROM {table} ORDER BY effective_from"
    return [tuple(x) for x in conn.execute(sql)]


def test_move_start_moves_only_periods_that_began_at_the_old_start(conn):
    pid = r.upsert_person(conn, "jdoe", "J Doe", None)
    r.set_period(conn, "person_status", pid, {"status": "active"}, "2026-01-01")
    r.set_period(conn, "person_status", pid, {"status": "leave"}, "2026-05-01")
    r.set_period(conn, "person_hours", pid, {"schedule": "mon-fri 09:00-17:00"}, "2026-01-01")
    role = {"title": "Sr", "level": 3, "employment": "fte"}
    r.set_period(conn, "person_role", pid, role, "2026-06-01")  # a promotion, not the start
    assert r.move_start(conn, pid, "2026-01-01", "2025-07-01")
    assert _periods(conn, "person_status", "status") == [
        ("active", "2025-07-01", "2026-05-01"),
        ("leave", "2026-05-01", None),
    ]
    assert _periods(conn, "person_role", "title") == [("Sr", "2026-06-01", None)]
    assert _periods(conn, "person_hours", "schedule") == [
        ("mon-fri 09:00-17:00", "2025-07-01", None)
    ]
    assert not r.move_start(conn, pid, "2026-01-01", "2025-07-01")  # nothing left at the old start


def test_move_start_leaves_a_later_hire_and_a_first_period_out(conn):
    late = r.upsert_person(conn, "late", "L", None)
    r.set_period(conn, "person_status", late, {"status": "active"}, "2026-03-01")
    away = r.upsert_person(conn, "away", "A", None)
    r.set_period(conn, "person_status", away, {"status": "leave"}, "2026-01-01")
    assert not r.move_start(conn, late, "2026-01-01", "2025-07-01")
    assert not r.move_start(conn, away, "2026-01-01", "2025-07-01")
    assert [x[1] for x in _periods(conn, "person_status", "status")] == ["2026-01-01", "2026-03-01"]


def test_an_email_that_belongs_to_someone_else_is_kept_and_warned_about(conn):
    rows = [
        r.RosterRow("jdoe", "J Doe", alt_emails=["jd@home.example"], effective_from="2026-01-01"),
        r.RosterRow("asmith", "A Smith", alt_emails=["JD@home.example", "as@home.example"]),
    ]
    rows[1].effective_from = "2026-01-01"
    out = r.import_rows(conn, rows)
    assert out["warnings"] == ["asmith: email JD@home.example already belongs to jdoe"]
    owners = dict(
        conn.execute(
            "SELECT e.email, p.handle FROM person_emails e JOIN people p ON p.id = e.person_id"
        ).fetchall()
    )
    assert owners == {"jd@home.example": "jdoe", "as@home.example": "asmith"}
    assert r.import_rows(conn, rows[:1])["warnings"] == []  # their own: kept, no warning


def test_a_row_without_a_status_leaves_status_history_alone(conn):
    r.import_rows(conn, [r.RosterRow("jdoe", "J", status=None, effective_from="2026-01-01")])
    assert conn.execute("SELECT COUNT(*) FROM person_status").fetchone()[0] == 0


def test_roster_add_and_import_warn_about_an_email_someone_else_has(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from devperf.cli import app

    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path))
    run = CliRunner().invoke
    assert run(app, ["db", "init"]).exit_code == 0
    assert (
        run(app, ["roster", "add", "jdoe", "--name", "J", "--email", "jd@home.example"]).exit_code
        == 0
    )
    added = run(app, ["roster", "add", "asmith", "--name", "A", "--email", "JD@home.example"])
    assert added.exit_code == 0
    assert "asmith: email jd@home.example already belongs to jdoe" in added.output
    csv = tmp_path / "team.csv"
    csv.write_text("handle,name,alt_emails\nlpark,L,jd@home.example\n")
    imported = run(app, ["roster", "import", str(csv)])
    assert "lpark: email jd@home.example already belongs to jdoe" in imported.output
