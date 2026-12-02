"""📚 Repo inventory and dated state history.

State is derived from what the platform reports, and only *changes* are written, as
[effective_from, effective_to) periods in repo_state, so `--as-of` queries work for any date.

Derivation (auto):
  archived/disabled on the platform  → archived (from the platform's last-updated date)
  no push for DORMANT_DAYS           → dormant  (from last push + DORMANT_DAYS)
  otherwise                          → active   (from the last push)
  no longer listed by the platform   → deleted  (from the day we noticed)

A manual state (`devperf repos state`) is sticky against active/dormant flips, but archived and
deleted still override it.
"""

import sqlite3
from collections.abc import Callable
from datetime import date, timedelta

from devperf import config, db
from devperf.db import utcnow
from devperf.models import RepoInfo

SOFT_STATES = {"active", "dormant"}
PLATFORM = {"gh": "GitHub", "ado": "ADO"}


def _day(ts: str | None) -> date | None:
    return date.fromisoformat(ts[:10]) if ts else None


def derive(info: RepoInfo, today: date, floor: date) -> tuple[str, date, str]:
    """A repo's state, since when, and why. `floor` (where history starts) dates a repo that
    shows no creation time."""
    if info.is_archived:
        verb = "archived" if info.source == "gh" else "disabled"
        hint = _day(info.archived_hint) or today
        return "archived", min(hint, today), f"auto: {verb} on {PLATFORM[info.source]}"
    pushed = _day(info.pushed_at)
    if pushed is None:
        return "dormant", _day(info.created_at) or floor, "auto: no pushes seen"
    falls_off = pushed + timedelta(days=config.get("dormant_days"))
    if falls_off <= today:
        return "dormant", falls_off, f"auto: no push since {pushed}"
    return "active", pushed, f"auto: pushed {pushed}"


def current_state(conn: sqlite3.Connection, repo_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM repo_state WHERE repo_id = ? AND effective_to IS NULL", (repo_id,)
    ).fetchone()


def set_state(conn: sqlite3.Connection, repo_id: int, state: str, frm: date, reason: str) -> bool:
    """Close the open period and start a new one. Returns False if the state didn't change.

    A change dated on/before the open period's start rewrites that period instead of
    creating a zero/negative-length one.
    """
    cur = current_state(conn, repo_id)
    if cur and cur["state"] == state:
        return False
    start = frm.isoformat()
    if cur and start <= cur["effective_from"]:
        conn.execute(
            "UPDATE repo_state SET state = ?, reason = ?, recorded_at = ? WHERE id = ?",
            (state, reason, utcnow(), cur["id"]),
        )
        return True
    if cur:
        conn.execute("UPDATE repo_state SET effective_to = ? WHERE id = ?", (start, cur["id"]))
    conn.execute(
        "INSERT INTO repo_state (repo_id, state, effective_from, reason) VALUES (?, ?, ?, ?)",
        (repo_id, state, start, reason),
    )
    return True


def follow_rename(conn: sqlite3.Connection, source: str, repo_id: int, old: str, new: str) -> None:
    """📚 Carry a repo rename over to what is keyed by its name, so the renamed repo doesn't
    look like a new one: 📋 GitHub issue keys (`gh:<name>#<n>`), PR links to those issues
    (from any repo) and watermarks. Names match case-insensitively, as on the platforms; a mark
    or link already stored under the new name wins over the old one."""
    if source == "gh":
        conn.execute(
            "UPDATE work_items SET key = 'gh:' || ? || '#' || number"
            " WHERE source = 'gh' AND repo_id = ?",
            (new, repo_id),
        )
        before, after = f"gh:{old}#", f"gh:{new}#"
        old_link = "substr(target_key, 1, length(:before)) = :before COLLATE NOCASE"
        new_link = "substr(target_key, 1, length(:after)) = :after"
        conn.execute(
            "UPDATE OR IGNORE pr_links SET target_key = :after"
            f" || substr(target_key, length(:before) + 1) WHERE {old_link}",
            {"before": before, "after": after},
        )
        conn.execute(
            f"DELETE FROM pr_links WHERE {old_link} AND NOT {new_link}",
            {"before": before, "after": after},
        )
    old_mark = "source = :source AND scope = :old COLLATE NOCASE"
    names = {"source": source, "old": old, "new": new}
    conn.execute(f"UPDATE OR IGNORE watermarks SET scope = :new WHERE {old_mark}", names)
    conn.execute(f"DELETE FROM watermarks WHERE {old_mark} AND scope != :new", names)


def _upsert(conn: sqlite3.Connection, info: RepoInfo, now: str) -> tuple[int, bool]:
    row = conn.execute(
        "SELECT id, full_name FROM repos WHERE source = ? AND external_id = ?",
        (info.source, info.external_id),
    ).fetchone()
    conn.execute(
        """
        INSERT INTO repos (source, org, project, name, full_name, external_id, default_branch,
                           url, created_at, pushed_at, is_archived, first_seen_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (source, external_id) DO UPDATE SET
            org = excluded.org, project = excluded.project, name = excluded.name,
            full_name = excluded.full_name, default_branch = excluded.default_branch,
            url = excluded.url,
            created_at = COALESCE(excluded.created_at, repos.created_at),
            pushed_at = COALESCE(excluded.pushed_at, repos.pushed_at),
            is_archived = excluded.is_archived, last_seen_at = excluded.last_seen_at
        """,
        (
            info.source,
            info.org,
            info.project,
            info.name,
            info.full_name,
            info.external_id,
            info.default_branch,
            info.url,
            info.created_at,
            info.pushed_at,
            int(info.is_archived),
            now,
            now,
        ),
    )
    if row:
        if row["full_name"] != info.full_name:
            follow_rename(conn, info.source, row["id"], row["full_name"], info.full_name)
        return row["id"], False
    new_id = conn.execute(
        "SELECT id FROM repos WHERE source = ? AND external_id = ?",
        (info.source, info.external_id),
    ).fetchone()["id"]
    return new_id, True


def reconcile(
    conn: sqlite3.Connection,
    source: str,
    infos: list[RepoInfo],
    today: date,
    in_scope: Callable[[str], bool] | None = None,
    listed: set[str] | None = None,
) -> dict[str, int]:
    """Upsert a platform's repo listing and record any state changes.

    📚 With a scope, `infos` holds only the in-scope repos and `listed` every external id the
    platform listed: a known repo is marked deleted only if it's in scope and wasn't listed, so
    out-of-scope repos (and one renamed out of scope) are left as they were."""
    now = utcnow()
    floor = date.fromisoformat(db.history_start(conn))
    counts = {"seen": len(infos), "new": 0, "changed": 0, "deleted": 0}
    seen: set[int] = set()
    for info in infos:
        repo_id, is_new = _upsert(conn, info, now)
        seen.add(repo_id)
        state, frm, reason = derive(info, today, floor)
        if is_new or current_state(conn, repo_id) is None:
            counts["new"] += 1
            start = min(_day(info.created_at) or floor, frm)
            set_state(conn, repo_id, "active", start, "auto: discovered")
            if state != "active":
                set_state(conn, repo_id, state, frm, reason)
            continue
        cur = current_state(conn, repo_id)
        if cur["state"] == state:
            continue
        if cur["reason"] == "manual" and state in SOFT_STATES:
            continue
        if set_state(conn, repo_id, state, frm, reason):
            counts["changed"] += 1

    for row in conn.execute(
        "SELECT id, full_name, external_id FROM v_repo_current"
        " WHERE source = ? AND state != 'deleted'",
        (source,),
    ).fetchall():
        if in_scope and not in_scope(row["full_name"]):
            continue
        if listed is not None and row["external_id"] in listed:
            continue
        if row["id"] not in seen:
            set_state(conn, row["id"], "deleted", today, "auto: no longer listed")
            counts["deleted"] += 1
    conn.commit()
    return counts


def find(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    rows = (
        conn.execute("SELECT * FROM repos WHERE full_name = ? COLLATE NOCASE", (name,)).fetchall()
        or conn.execute("SELECT * FROM repos WHERE name = ? COLLATE NOCASE", (name,)).fetchall()
    )
    if not rows:
        raise LookupError(f"no repo named {name!r} — try `devperf repos list`")
    if len(rows) > 1:
        options = ", ".join(r["full_name"] for r in rows)
        raise LookupError(f"{name!r} is ambiguous: {options}")
    return rows[0]


def list_as_of(
    conn: sqlite3.Connection,
    as_of: date,
    state: str | None = None,
    source: str | None = None,
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT r.source, r.full_name, r.pushed_at, r.last_seen_at, s.state, s.effective_from,
               s.reason
        FROM repos r
        JOIN repo_state s ON s.repo_id = r.id
         AND s.effective_from <= :d AND (s.effective_to IS NULL OR s.effective_to > :d)
        WHERE (:state IS NULL OR s.state = :state) AND (:source IS NULL OR r.source = :source)
        ORDER BY CASE s.state WHEN 'active' THEN 0 WHEN 'dormant' THEN 1
                              WHEN 'archived' THEN 2 ELSE 3 END,
                 r.pushed_at DESC, r.full_name COLLATE NOCASE
        """,
        {"d": as_of.isoformat(), "state": state, "source": source},
    ).fetchall()
