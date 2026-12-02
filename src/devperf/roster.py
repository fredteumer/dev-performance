"""👥 Roster: people, their platform identities, extra emails and dated status/role history."""

import csv
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from devperf.db import utcnow
from devperf.ingest.common import COMMIT_TABLES, link_commit_emails
from devperf.ui import Employment, PersonStatus

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATUSES = {s.value for s in PersonStatus}
EMPLOYMENT = {e.value for e in Employment}


class RosterError(ValueError):
    pass


@dataclass
class RosterRow:
    handle: str
    name: str
    gh_logins: list[str] = field(default_factory=list)
    ado_emails: list[str] = field(default_factory=list)
    alt_emails: list[str] = field(default_factory=list)
    team: str | None = None
    title: str | None = None
    level: int | None = None
    employment: str | None = None
    status: str | None = "active"  # None: leave their status history alone (adding accounts)
    effective_from: str = ""
    note: str | None = None


def _split(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(";") if x.strip()]


def check_date(v: str, what: str = "date") -> str:
    if not DATE_RE.match(v):
        raise RosterError(f"{what} must be YYYY-MM-DD, got {v!r}")
    date.fromisoformat(v)
    return v


def read_csv(path: Path, default_from: str) -> list[RosterRow]:
    """Parse and validate a roster CSV. Multi-valued cells are `;`-separated."""
    rows: list[RosterRow] = []
    seen: set[str] = set()
    with path.open(newline="") as fh:
        for n, r in enumerate(csv.DictReader(fh), start=2):
            r = {k: (v or "").strip() for k, v in r.items() if k}
            where = f"{path.name}:{n}"
            handle = r.get("handle", "")
            if not handle or not r.get("name"):
                raise RosterError(f"{where}: handle and name are required")
            if handle in seen:
                raise RosterError(f"{where}: duplicate handle {handle!r}")
            seen.add(handle)
            status = r.get("status") or "active"
            if status not in STATUSES:
                raise RosterError(f"{where}: status must be one of {sorted(STATUSES)}")
            level = r.get("level") or None
            if level is not None and not level.isdigit():
                raise RosterError(f"{where}: level must be a whole number, got {level!r}")
            employment = (r.get("employment") or "").lower() or None
            if employment is not None and employment not in EMPLOYMENT:
                raise RosterError(f"{where}: employment must be one of {sorted(EMPLOYMENT)}")
            rows.append(
                RosterRow(
                    handle=handle,
                    name=r["name"],
                    gh_logins=_split(r.get("gh_login")),
                    ado_emails=[e.lower() for e in _split(r.get("ado_email"))],
                    alt_emails=[e.lower() for e in _split(r.get("alt_emails"))],
                    team=r.get("team") or None,
                    title=r.get("title") or None,
                    level=int(level) if level else None,
                    employment=employment,
                    status=status,
                    effective_from=check_date(r.get("effective_from") or default_from, where),
                    note=r.get("note") or None,
                )
            )
    return rows


def person_id(conn: sqlite3.Connection, handle: str) -> int:
    row = conn.execute("SELECT id FROM people WHERE handle = ?", (handle,)).fetchone()
    if not row:
        raise RosterError(f"no one with handle {handle!r} — see `devperf roster list`")
    return row[0]


def upsert_person(conn: sqlite3.Connection, handle: str, name: str, team: str | None) -> int:
    conn.execute(
        """
        INSERT INTO people (handle, name, team) VALUES (?, ?, ?)
        ON CONFLICT (handle) DO UPDATE SET
            name = excluded.name, team = COALESCE(excluded.team, people.team)
        """,
        (handle, name, team),
    )
    return person_id(conn, handle)


def set_period(
    conn: sqlite3.Connection,
    table: str,
    pid: int,
    values: dict[str, object],
    frm: str,
    note: str | None = None,
) -> bool:
    """Dated history for person_status / person_role / person_hours (keyed by person) and
    level_targets (keyed by level, passed as `pid`). False if nothing changed.

    Same rule as repo state: a change dated on/before the open period's start rewrites it.
    """
    key = {
        "person_status": "person_id",
        "person_role": "person_id",
        "person_hours": "person_id",
        "level_targets": "level",
    }
    assert table in key
    kc = key[table]
    cols = list(values)
    cur = conn.execute(
        f"SELECT id, effective_from, {', '.join(cols)} FROM {table} "
        f"WHERE {kc} = ? AND effective_to IS NULL",
        (pid,),
    ).fetchone()
    if cur and all(cur[c] == values[c] for c in cols):
        return False
    if cur and frm <= cur["effective_from"]:
        prev = conn.execute(
            f"SELECT id, {', '.join(cols)} FROM {table} WHERE {kc} = ? AND effective_to = ?",
            (pid, cur["effective_from"]),
        ).fetchone()
        if prev and all(prev[c] == values[c] for c in cols):
            # undoing a same-day change: drop it and reopen the previous period
            conn.execute(f"DELETE FROM {table} WHERE id = ?", (cur["id"],))
            conn.execute(f"UPDATE {table} SET effective_to = NULL WHERE id = ?", (prev["id"],))
            return True
        sets = ", ".join(f"{c} = ?" for c in cols)
        conn.execute(
            f"UPDATE {table} SET {sets}, note = ?, recorded_at = ? WHERE id = ?",
            (*values.values(), note, utcnow(), cur["id"]),
        )
        return True
    if cur:
        conn.execute(f"UPDATE {table} SET effective_to = ? WHERE id = ?", (frm, cur["id"]))
    conn.execute(
        f"INSERT INTO {table} ({kc}, {', '.join(cols)}, effective_from, note) "
        f"VALUES (?, {', '.join('?' for _ in cols)}, ?, ?)",
        (pid, *values.values(), frm, note),
    )
    return True


def end_period(conn: sqlite3.Connection, table: str, pid: int, frm: str) -> bool:
    """Close a person's open period at `frm` (drop it if it starts then or later). False if none."""
    assert table in ("person_hours",)
    cur = conn.execute(
        f"SELECT id, effective_from FROM {table} WHERE person_id = ? AND effective_to IS NULL",
        (pid,),
    ).fetchone()
    if not cur:
        return False
    if frm <= cur["effective_from"]:
        conn.execute(f"DELETE FROM {table} WHERE id = ?", (cur["id"],))
    else:
        conn.execute(f"UPDATE {table} SET effective_to = ? WHERE id = ?", (frm, cur["id"]))
    return True


def move_start(conn: sqlite3.Connection, pid: int, old: str, new: str) -> bool:
    """📅 Start a person's history earlier: for a roster dated from a history start (`old`) that
    has since moved back to `new`. Only first periods that begin exactly at `old` move to `new`:
    an active status (an OOO or leave start isn't moved), the role and the working hours. A
    period starting at any other date (a later promotion, a later hire) is left alone. False if
    nothing moved."""
    moved = False
    for table, extra in (
        ("person_status", " AND status = 'active'"),
        ("person_role", ""),
        ("person_hours", ""),
    ):
        earlier = conn.execute(
            f"SELECT 1 FROM {table} WHERE person_id = ? AND effective_from < ? LIMIT 1",
            (pid, old),
        ).fetchone()
        if earlier:
            continue
        cur = conn.execute(
            f"UPDATE {table} SET effective_from = ? WHERE person_id = ? AND effective_from = ?"
            + extra,
            (new, pid, old),
        )
        moved |= cur.rowcount > 0
    return moved


def set_span(
    conn: sqlite3.Connection, pid: int, status: str, frm: str, to: str, note: str | None = None
) -> None:
    """🌴 Record a status for [frm, to) anywhere in a person's history (e.g. past OOO).

    Overlapping periods are trimmed or split around it, so what was true before and after is kept.
    """
    if to <= frm:
        raise RosterError(f"--to ({to}) must be after --from ({frm})")
    rows = conn.execute(
        "SELECT * FROM person_status WHERE person_id = ? AND effective_from < ?"
        " AND (effective_to IS NULL OR effective_to > ?) ORDER BY effective_from",
        (pid, to, frm),
    ).fetchall()
    for r in rows:
        ends_after = r["effective_to"] is None or r["effective_to"] > to
        if r["effective_from"] < frm:
            conn.execute("UPDATE person_status SET effective_to = ? WHERE id = ?", (frm, r["id"]))
            if ends_after:  # split: the same status resumes when the span ends
                conn.execute(
                    "INSERT INTO person_status (person_id, status, effective_from, effective_to,"
                    " note) VALUES (?, ?, ?, ?, ?)",
                    (pid, r["status"], to, r["effective_to"], r["note"]),
                )
        elif ends_after:
            conn.execute("UPDATE person_status SET effective_from = ? WHERE id = ?", (to, r["id"]))
        else:
            conn.execute("DELETE FROM person_status WHERE id = ?", (r["id"],))
    conn.execute(
        "INSERT INTO person_status (person_id, status, effective_from, effective_to, note)"
        " VALUES (?, ?, ?, ?, ?)",
        (pid, status, frm, to, note),
    )


def calendar_token(conn: sqlite3.Connection, prefix: str) -> str:
    """🌴 The one Outlook calendar token starting with `prefix` (case-insensitive)."""
    p = prefix.strip().upper().removeprefix("PII:").split(";")[0]
    rows = [
        r[0]
        for r in conn.execute(
            "SELECT token FROM calendar_owners WHERE token LIKE ? || '%'", (p,)
        ).fetchall()
    ]
    if len(rows) != 1:
        found = "no" if not rows else f"{len(rows)}"
        raise RosterError(f"{found} calendars match {prefix!r} (see: devperf roster calendars)")
    return rows[0]


def link_calendar(conn: sqlite3.Connection, pid: int | None, token: str) -> None:
    """🌴 Point a calendar token at a person (None unlinks). History follows the link."""
    conn.execute(
        "UPDATE calendar_owners SET person_id = ?, linked_at = ? WHERE token = ?",
        (pid, None if pid is None else utcnow(), token),
    )


def link_identity(conn: sqlite3.Connection, pid: int, source: str, external_id: str) -> str:
    """Attach an account to a person. Returns 'linked' | 'new' | 'kept' | 'conflict:<handle>'.

    GitHub logins are case-insensitive; ADO UPNs are stored lower-cased.
    """
    row = conn.execute(
        "SELECT i.id, i.person_id, p.handle FROM identities i LEFT JOIN people p "
        "ON p.id = i.person_id WHERE i.source = ? AND i.external_id = ? COLLATE NOCASE",
        (source, external_id),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO identities (person_id, source, external_id) VALUES (?, ?, ?)",
            (pid, source, external_id),
        )
        return "new"
    if row["person_id"] == pid:
        return "kept"
    if row["person_id"] is not None:
        return f"conflict:{row['handle']}"
    conn.execute("UPDATE identities SET person_id = ? WHERE id = ?", (pid, row["id"]))
    return "linked"


def add_emails(conn: sqlite3.Connection, pid: int, emails: list[str]) -> list[tuple[str, str]]:
    """Add extra commit emails to a person. Like accounts, an email that already belongs to
    someone else is never moved: it's returned as (email, their handle) to warn about."""
    taken = []
    for e in emails:
        row = conn.execute(
            "SELECT e.person_id, p.handle FROM person_emails e JOIN people p ON p.id = e.person_id"
            " WHERE e.email = ?",
            (e,),
        ).fetchone()
        if row is None:
            conn.execute("INSERT INTO person_emails (person_id, email) VALUES (?, ?)", (pid, e))
        elif row["person_id"] != pid:
            taken.append((e, row["handle"]))
    return taken


def link_commits(conn: sqlite3.Connection) -> int:
    """Attribute unlinked commits (landed, and squash-merged PRs' own) whose email is a roster
    person's ADO UPN or extra email.

    Prefers the person's identity on the commit's own platform, else any of theirs.
    """
    before = conn.total_changes
    for table in COMMIT_TABLES:
        link_commit_emails(conn, table)
    return conn.total_changes - before  # rowcount is -1 for WITH … UPDATE


def import_rows(conn: sqlite3.Connection, rows: list[RosterRow]) -> dict:
    """Idempotent: re-importing the same CSV changes nothing."""
    out: dict = {"people": 0, "identities": 0, "status": 0, "roles": 0, "warnings": []}
    for r in rows:
        pid = upsert_person(conn, r.handle, r.name, r.team)
        out["people"] += 1
        accounts = [("gh", x) for x in r.gh_logins] + [("ado", x) for x in r.ado_emails]
        for source, ext in accounts:
            res = link_identity(conn, pid, source, ext)
            if res.startswith("conflict:"):
                owner = res.split(":", 1)[1]
                out["warnings"].append(f"{r.handle}: {source} {ext} already belongs to {owner}")
            elif res != "kept":
                out["identities"] += 1
        for email, owner in add_emails(conn, pid, r.alt_emails):
            out["warnings"].append(f"{r.handle}: email {email} already belongs to {owner}")
        status = {"status": r.status}
        if r.status and set_period(conn, "person_status", pid, status, r.effective_from, r.note):
            out["status"] += 1
        role = {"title": r.title, "level": r.level, "employment": r.employment}
        if r.title and set_period(conn, "person_role", pid, role, r.effective_from):
            out["roles"] += 1
    out["commits_linked"] = link_commits(conn)
    conn.commit()
    return out


def current_employment(conn: sqlite3.Connection, pid: int) -> str | None:
    row = conn.execute(
        "SELECT employment FROM person_role WHERE person_id = ? AND effective_to IS NULL", (pid,)
    ).fetchone()
    return row[0] if row else None


def list_people(
    conn: sqlite3.Connection, as_of: str, team: str | None = None, status: str | None = None
) -> list[sqlite3.Row]:
    sql = """
        SELECT p.handle, p.name, p.team, s.status, r.title, r.level, r.employment,
            (SELECT group_concat(external_id, ' ') FROM identities
             WHERE person_id = p.id AND source = 'gh') AS gh,
            (SELECT group_concat(external_id, ' ') FROM identities
             WHERE person_id = p.id AND source = 'ado') AS ado,
            (SELECT COUNT(*) FROM pull_requests pr JOIN identities i ON i.id = pr.author_id
             WHERE i.person_id = p.id) AS prs,
            (SELECT COUNT(*) FROM reviews rv JOIN identities i ON i.id = rv.reviewer_id
             WHERE i.person_id = p.id) AS reviews,
            (SELECT COUNT(*) FROM commits c JOIN identities i ON i.id = c.author_id
             WHERE i.person_id = p.id) AS commits
        FROM people p
        LEFT JOIN person_status s ON s.person_id = p.id AND s.effective_from <= :d
             AND (s.effective_to IS NULL OR s.effective_to > :d)
        LEFT JOIN person_role r ON r.person_id = p.id AND r.effective_from <= :d
             AND (r.effective_to IS NULL OR r.effective_to > :d)
        WHERE (:team IS NULL OR p.team = :team) AND (:status IS NULL OR s.status = :status)
        ORDER BY p.team, r.level DESC, p.handle
    """
    return conn.execute(sql, {"d": as_of, "team": team, "status": status}).fetchall()


def unmatched(conn: sqlite3.Connection, source: str | None, limit: int) -> list[sqlite3.Row]:
    """Active accounts not on the roster, busiest first (PRs + reviews + commits)."""
    sql = """
        SELECT i.source, i.external_id, i.display_name,
            (SELECT COUNT(*) FROM pull_requests WHERE author_id = i.id) AS prs,
            (SELECT COUNT(*) FROM reviews WHERE reviewer_id = i.id) AS reviews,
            (SELECT COUNT(*) FROM commits WHERE author_id = i.id) AS commits
        FROM identities i
        WHERE i.person_id IS NULL AND i.is_bot = 0 AND (:src IS NULL OR i.source = :src)
        ORDER BY prs + reviews + commits DESC, i.external_id
        LIMIT :lim
    """
    return conn.execute(sql, {"src": source, "lim": limit}).fetchall()


def unlinked_commit_emails(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    """Commit emails not linked to an account: landed commits and PRs' own commits."""
    return conn.execute(
        """
        SELECT source, author_email, MAX(author_name) AS name, COUNT(*) AS commits
        FROM (SELECT source, author_email, author_name FROM commits WHERE author_id IS NULL
              UNION ALL
              SELECT p.source, c.author_email, c.author_name FROM pr_commits c
              JOIN pull_requests p ON p.id = c.pr_id WHERE c.author_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM commits x WHERE x.repo_id = p.repo_id
                              AND x.sha = c.sha))
        GROUP BY source, author_email ORDER BY commits DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
