import gzip
import json
import re
import sqlite3
from collections.abc import Callable, Iterable
from typing import Any

from devperf import config
from devperf.db import utcnow

AB_MENTION = re.compile(r"\bAB#(\d+)\b", re.IGNORECASE)


def ado_mentions(*texts: str | None) -> set[str]:
    """`AB#123` mentions → work item keys (`ado:123`)."""
    return {f"ado:{m}" for t in texts if t for m in AB_MENTION.findall(t)}


# ⏪ Reverts. 🐙 GitHub's revert button opens `Revert "<title>"` with `Reverts owner/repo#N` in
# the body; 🔷 ADO's opens `Revert "<title>"` (matched to a merged PR in link_reverts);
# `git revert` writes "This reverts commit <sha>." into the message. Only the target is stored.
REVERTS_PR = re.compile(r"^\s*Reverts\s+([\w.-]+/[\w.-]+)#(\d+)\b", re.MULTILINE)
REVERTS_COMMIT = re.compile(r"\bThis reverts commit ([0-9a-f]{40})\b")


def reverted_pr(full_name: str, body: str | None) -> int | None:
    """`Reverts acme/foo#12` in a PR body → 12, if it names this PR's own repo."""
    for repo, number in REVERTS_PR.findall(body or ""):
        if repo.lower() == full_name.lower():
            return int(number)
    return None


def reverted_sha(message: str | None) -> str | None:
    """git revert's "This reverts commit <sha>." → that sha."""
    m = REVERTS_COMMIT.search(message or "")
    return m.group(1) if m else None


# What a `Revert "<title>"` names: a merge commit (🐙 `Merge pull request #7 from …`, 🔷
# `Merged PR 7: …`) or a 🐙 squash commit (`Add retry (#7)`) point at PR 7 directly.
MERGE_TITLE = re.compile(r"^(?:Merge pull request #|Merged PR )(\d+)\b")
SQUASH_SUFFIX = re.compile(r"\s*\(#(\d+)\)$")


def _merged_pr(conn: sqlite3.Connection, repo_id: int, pr_id: int, number: int) -> tuple | None:
    return conn.execute(
        "SELECT number FROM pull_requests WHERE repo_id = ? AND number = ? AND id <> ?"
        " AND state = 'merged'",
        (repo_id, number, pr_id),
    ).fetchone()


def link_reverts(conn: sqlite3.Connection, repo_ids: Iterable[int]) -> None:
    """`Revert "<title>"` PRs in these repos with no target yet → the PR a merge commit subject
    names, else the latest merged PR in the same repo with that title (merged before the revert
    was opened), else the PR a squash subject's `(#N)` names. Runs after each repo's PRs: the
    original may be pulled after its revert (🐙 pulls newest first)."""
    for repo_id in repo_ids:
        pending = conn.execute(
            "SELECT id, title, created_at FROM pull_requests WHERE repo_id = ?"
            " AND reverts_pr IS NULL AND title LIKE 'Revert \"%\"'",
            (repo_id,),
        ).fetchall()
        for pr_id, title, created_at in pending:
            if not (title.startswith('Revert "') and title.endswith('"')):
                continue  # LIKE ignores case
            inner = title[8:-1]
            if merge := MERGE_TITLE.match(inner):
                found = _merged_pr(conn, repo_id, pr_id, int(merge.group(1)))
            else:
                found = conn.execute(
                    "SELECT number FROM pull_requests WHERE repo_id = ? AND id <> ?"
                    " AND state = 'merged' AND merged_at <= ? AND title = ?"
                    " ORDER BY merged_at DESC LIMIT 1",
                    (repo_id, pr_id, created_at, inner),
                ).fetchone()
                if not found and (squash := SQUASH_SUFFIX.search(inner)):
                    found = _merged_pr(conn, repo_id, pr_id, int(squash.group(1)))
            if found:
                conn.execute(
                    "UPDATE pull_requests SET reverts_pr = ? WHERE id = ?", (found[0], pr_id)
                )


PR_CHILDREN = ("pr_comments", "reviews", "pr_events", "pr_assignees", "pr_links", "pr_commits")


def upsert(conn: sqlite3.Connection, table: str, row: dict[str, Any], key: tuple[str, ...]) -> int:
    """INSERT … ON CONFLICT(key) DO UPDATE every other column. Returns the row id."""
    cols = list(row)
    sets = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in key)
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
        f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET {sets} RETURNING id"
    )
    return conn.execute(sql, list(row.values())).fetchone()[0]


def replace_pr(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    """Upsert a PR and clear its children so the caller can reinsert them (idempotent re-pulls)."""
    row = {**row, "fetched_at": utcnow()}
    pr_id = upsert(conn, "pull_requests", row, ("source", "external_id"))
    for table in PR_CHILDREN:
        conn.execute(f"DELETE FROM {table} WHERE pr_id = ?", (pr_id,))
    return pr_id


def insert_events(conn: sqlite3.Connection, pr_id: int, events: list[tuple]) -> None:
    conn.executemany(
        "INSERT INTO pr_events (pr_id, kind, at, actor_id, subject_id, subject_team, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(pr_id, *e) for e in events],
    )


def insert_links(conn: sqlite3.Connection, pr_id: int, links: set[tuple[str, str]]) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO pr_links (pr_id, target_key, kind) VALUES (?, ?, ?)",
        [(pr_id, k, kind) for k, kind in sorted(links)],
    )


def insert_pr_commits(conn: sqlite3.Connection, pr_id: int, commits: list[tuple]) -> None:
    """A PR's own commits: (sha, author_id, author_email, author_name, authored_at)."""
    conn.executemany(
        "INSERT OR IGNORE INTO pr_commits (pr_id, sha, author_id, author_email, author_name, "
        "authored_at) VALUES (?, ?, ?, ?, ?, ?)",
        [(pr_id, *c) for c in commits],
    )
    if commits:  # re-pulls reinsert them unlinked: keep roster email attribution
        link_commit_emails(conn, "pr_commits", pr_id)


# Commit tables attributed by email, with the SQL for each row's platform.
COMMIT_TABLES = {
    "commits": "commits.source",
    "pr_commits": "(SELECT source FROM pull_requests WHERE id = pr_commits.pr_id)",
}


def link_commit_emails(conn: sqlite3.Connection, table: str, pr_id: int | None = None) -> None:
    """👥 Attribute unlinked rows of a commit table whose email is a roster person's ADO UPN or
    extra email (only `pr_id`'s commits, if given). Prefers the person's identity on the commit's
    own platform, else any of theirs."""
    source = COMMIT_TABLES[table]
    only = f"AND {table}.pr_id = :pr" if pr_id is not None else ""
    # Candidates are paired with their commit up front: SQLite 3.50 can't see the outer
    # `commits` row from the ORDER BY of a correlated subquery in a WITH … UPDATE.
    conn.execute(
        f"""
        WITH em AS (
            SELECT person_id, email FROM person_emails
            UNION
            SELECT person_id, external_id FROM identities
            WHERE source = 'ado' AND person_id IS NOT NULL
        ),
        cand AS (
            SELECT {table}.id AS commit_id, i.id AS identity_id,
                   i.source = {source} AS same_source
            FROM {table}
            JOIN em ON em.email = {table}.author_email COLLATE NOCASE
            JOIN identities i ON i.person_id = em.person_id
            WHERE {table}.author_id IS NULL {only}
        )
        UPDATE {table} SET author_id = (
            SELECT identity_id FROM cand WHERE cand.commit_id = {table}.id
            ORDER BY same_source DESC, identity_id
            LIMIT 1
        )
        WHERE id IN (SELECT commit_id FROM cand)
        """,
        {"pr": pr_id},
    )


def created_as_draft(events: list[tuple], is_draft_now: bool) -> bool:
    """A PR started as a draft if its first draft toggle was "ready for review"."""
    for kind, *_ in events:
        if kind == "ready_for_review":
            return True
        if kind == "converted_to_draft":
            return False
    return is_draft_now


def iso_start(day: str) -> str:
    """'2026-01-01' → '2026-01-01T00:00:00Z'; full timestamps pass through."""
    return day if "T" in day else f"{day}T00:00:00Z"


class Identities:
    """Upserts platform accounts into `identities` and caches their ids for a run."""

    def __init__(self, conn: sqlite3.Connection, source: str):
        self.conn = conn
        self.source = source
        self.cache: dict[str, int] = {}

    def id(
        self,
        login: str | None,
        *,
        bot: bool = False,
        name: str | None = None,
        email: str | None = None,
        seen_at: str | None = None,
    ) -> int | None:
        if not login:
            return None
        self.conn.execute(
            """
            INSERT INTO identities (source, external_id, display_name, email, is_bot,
                                    first_seen_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, external_id) DO UPDATE SET
                display_name  = COALESCE(identities.display_name, excluded.display_name),
                email         = COALESCE(identities.email, excluded.email),
                is_bot        = MAX(identities.is_bot, excluded.is_bot),
                first_seen_at = MIN(COALESCE(identities.first_seen_at, excluded.first_seen_at),
                                    COALESCE(excluded.first_seen_at, identities.first_seen_at)),
                last_seen_at  = MAX(COALESCE(identities.last_seen_at, excluded.last_seen_at),
                                    COALESCE(excluded.last_seen_at, identities.last_seen_at))
            """,
            (self.source, login, name, email, int(bot), seen_at, seen_at),
        )
        if login not in self.cache:
            self.cache[login] = self.conn.execute(
                "SELECT id FROM identities WHERE source = ? AND external_id = ?",
                (self.source, login),
            ).fetchone()[0]
        return self.cache[login]


def set_watermark(conn: sqlite3.Connection, source: str, scope: str, entity: str, value: str):
    conn.execute(
        """
        INSERT INTO watermarks (source, scope, entity, value, updated_at) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (source, scope, entity) DO UPDATE SET
            value = excluded.value, updated_at = excluded.updated_at
        """,
        (source, scope, entity, value, utcnow()),
    )


def get_watermark(conn: sqlite3.Connection, source: str, scope: str, entity: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM watermarks WHERE source = ? AND scope = ? AND entity = ?",
        (source, scope, entity),
    ).fetchone()
    return row[0] if row else None


def raw_sink(source: str, scope: str, run_id: int) -> Callable[[str, Any], None]:
    """Write raw API pages to <data home>/raw/<source>/<scope>/<run>/<label>.json.gz (🔒)."""
    folder = config.raw_dir() / source / scope.replace("/", "__") / f"run-{run_id:05d}"

    def write(label: str, payload: Any) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        with gzip.open(folder / f"{label}.json.gz", "wt") as f:
            json.dump(payload, f)

    return write
