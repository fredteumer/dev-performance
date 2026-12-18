"""🐙 Map GitHub GraphQL nodes into the activity tables."""

import sqlite3
from typing import Any

from devperf.db import utcnow
from devperf.ingest.common import (
    Identities,
    ado_mentions,
    created_as_draft,
    insert_events,
    insert_links,
    insert_pr_commits,
    replace_pr,
    reverted_pr,
    reverted_sha,
    upsert,
)

__all__ = ["created_as_draft", "store_commit", "store_issue", "store_pr"]

PR_STATE = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}
EVENT_KIND = {
    "ReadyForReviewEvent": "ready_for_review",
    "ConvertToDraftEvent": "converted_to_draft",
    "ReviewRequestedEvent": "review_requested",
    "ReviewRequestRemovedEvent": "review_request_removed",
    "AssignedEvent": "assigned",
    "UnassignedEvent": "unassigned",
    "PullRequestCommit": "committed",
    "HeadRefForcePushedEvent": "force_pushed",
    "MergedEvent": "merged",
    "ClosedEvent": "closed",
    "ReopenedEvent": "reopened",
}


def _actor(ids: Identities, who: dict | None, at: str | None = None) -> int | None:
    if not who or not who.get("login"):
        return None
    login = who["login"]
    bot = who.get("__typename") == "Bot" or login.endswith("[bot]")
    return ids.id(login, bot=bot, seen_at=at)


def _events(ids: Identities, nodes: list[dict]) -> list[tuple]:
    rows = []
    for t in nodes:
        kind = EVENT_KIND.get(t.get("__typename", ""))
        if not kind:
            continue
        actor = subject = team = detail = None
        if kind == "committed":
            commit = t["commit"]
            at = commit["committedDate"]
            author = commit.get("author") or {}
            subject = ids.id((author.get("user") or {}).get("login"), seen_at=at)
            detail = commit["oid"]
        else:
            at = t["createdAt"]
            actor = _actor(ids, t.get("actor"), at)
            who = t.get("requestedReviewer") or t.get("assignee")
            if who and who.get("__typename") == "Team":
                team = who.get("slug")
            else:
                subject = _actor(ids, who, at)
        rows.append((kind, at, actor, subject, team, detail))
    rows.sort(key=lambda r: r[1])
    return rows


def _first_commit_at(node: dict) -> str | None:
    """⏱️ Earliest authoredDate across the PR's commits (`commits`, else timeline commits)."""
    own = (node.get("commits") or {}).get("nodes") or []
    dates = [d for n in own if (d := (n.get("commit") or {}).get("authoredDate"))]
    if not dates:
        timeline = (node.get("timelineItems") or {}).get("nodes") or []
        dates = [
            d
            for t in timeline
            if t.get("__typename") == "PullRequestCommit"
            and (
                d := (t.get("commit") or {}).get("authoredDate")
                or (t.get("commit") or {}).get("committedDate")
            )
        ]
    return min(dates) if dates else None


def store_pr(conn: sqlite3.Connection, ids: Identities, repo_id: int, node: dict) -> dict[str, int]:
    """Upsert one PR and replace its children. Returns counts (incl. truncated collections)."""
    events = _events(ids, node["timelineItems"]["nodes"])
    merge = node.get("mergeCommit") or {}
    merge_parents = (merge.get("parents") or {}).get("totalCount") if merge else None
    (full_name,) = conn.execute("SELECT full_name FROM repos WHERE id = ?", (repo_id,)).fetchone()
    pr_id = replace_pr(
        conn,
        {
            "source": "gh",
            "repo_id": repo_id,
            "number": node["number"],
            "external_id": node["id"],
            "title": node["title"],
            "url": node["url"],
            "author_id": _actor(ids, node.get("author"), node["createdAt"]),
            "state": PR_STATE[node["state"]],
            "is_draft": int(node["isDraft"]),
            "created_as_draft": int(created_as_draft(events, node["isDraft"])),
            "first_commit_at": _first_commit_at(node),
            "created_at": node["createdAt"],
            "updated_at": node["updatedAt"],
            "closed_at": node["closedAt"],
            "merged_at": node["mergedAt"],
            "merged_by_id": _actor(ids, node.get("mergedBy"), node["mergedAt"]),
            "base_ref": node["baseRefName"],
            "head_ref": node["headRefName"],
            "additions": node["additions"],
            "deletions": node["deletions"],
            "changed_files": node["changedFiles"],
            "merge_sha": merge.get("oid"),
            "merge_parents": merge_parents,
            "reverts_pr": reverted_pr(full_name, node.get("body")),
        },
    )
    insert_events(conn, pr_id, events)
    for a in node["assignees"]["nodes"]:
        conn.execute(
            "INSERT OR IGNORE INTO pr_assignees (pr_id, identity_id) VALUES (?, ?)",
            (pr_id, ids.id(a["login"])),
        )

    truncated = 0
    # 🌿 A merged PR whose merge commit has one parent was squashed or rebased: keep its own
    # commits so a squash can credit them (views.sql decides which it was).
    own = node.get("commits") or {"totalCount": 0, "nodes": []}
    if node["state"] == "MERGED" and merge_parents == 1:
        truncated += own["totalCount"] > len(own["nodes"])
        insert_pr_commits(conn, pr_id, [_pr_commit(ids, n["commit"]) for n in own["nodes"]])

    reviews = node["reviews"]
    truncated += reviews["totalCount"] > len(reviews["nodes"])
    for r in reviews["nodes"]:
        if r["state"] == "PENDING":
            continue
        at = r["submittedAt"] or r["createdAt"]
        comments = r["comments"]
        truncated += comments["totalCount"] > len(comments["nodes"])
        review_id = conn.execute(
            "INSERT INTO reviews (pr_id, external_id, reviewer_id, state, submitted_at, "
            "has_body, comment_count) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (
                pr_id,
                r["id"],
                _actor(ids, r.get("author"), at),
                r["state"].lower(),
                at,
                int(bool((r.get("bodyText") or "").strip())),
                comments["totalCount"],
            ),
        ).fetchone()[0]
        for c in comments["nodes"]:
            reply_to = (c.get("replyTo") or {}).get("id")
            _comment(conn, ids, pr_id, review_id, c, "inline", reply_to or c["id"], bool(reply_to))

    convo = node["comments"]
    truncated += convo["totalCount"] > len(convo["nodes"])
    for c in convo["nodes"]:
        _comment(conn, ids, pr_id, None, c, "conversation", None, False)

    links = {
        (f"gh:{i['repository']['nameWithOwner']}#{i['number']}", "closes")
        for i in node["closingIssuesReferences"]["nodes"]
    }
    links |= {(key, "mentions") for key in ado_mentions(node["title"], node.get("body"))}
    insert_links(conn, pr_id, links)
    return {"truncated": truncated}


def _pr_commit(ids: Identities, commit: dict) -> tuple:
    author: dict[str, Any] = commit.get("author") or {}
    login = (author.get("user") or {}).get("login")
    at = commit["authoredDate"]
    return (
        commit["oid"],
        ids.id(login, name=author.get("name"), seen_at=at),
        author.get("email"),
        author.get("name"),
        at,
    )


def _comment(conn, ids, pr_id, review_id, c, kind, thread_id, is_reply) -> None:
    conn.execute(
        "INSERT INTO pr_comments (pr_id, review_id, external_id, author_id, kind, thread_id, "
        "is_reply, created_at, body_len) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            pr_id,
            review_id,
            c["id"],
            _actor(ids, c.get("author"), c["createdAt"]),
            kind,
            thread_id,
            int(is_reply),
            c["createdAt"],
            len(c.get("bodyText") or ""),
        ),
    )


def store_issue(
    conn: sqlite3.Connection, ids: Identities, repo_id: int, full_name: str, node: dict
) -> None:
    timeline = node["timelineItems"]["nodes"]
    assigned = [t["createdAt"] for t in timeline if t["__typename"] == "AssignedEvent"]
    closes = [t for t in timeline if t["__typename"] == "ClosedEvent"]
    closed = node["state"] == "CLOSED"
    state = node["state"].lower()
    if closed and node.get("stateReason"):
        state += f":{node['stateReason'].lower()}"
    assignees = node["assignees"]["nodes"]
    upsert(
        conn,
        "work_items",
        {
            "source": "gh",
            "key": f"gh:{full_name}#{node['number']}",
            "repo_id": repo_id,
            "project": None,
            "number": node["number"],
            "type": (node.get("issueType") or {}).get("name") or "Issue",
            "title": node["title"],
            "url": node["url"],
            "state": state,
            "state_category": _issue_category(state),
            "is_closed": int(closed),
            "created_by_id": _actor(ids, node.get("author"), node["createdAt"]),
            "assignee_id": ids.id(assignees[0]["login"]) if assignees else None,
            "created_at": node["createdAt"],
            "activated_at": min(assigned) if assigned else None,
            "closed_at": node["closedAt"],
            "closed_by_id": _actor(ids, closes[-1].get("actor"), closes[-1]["createdAt"])
            if closed and closes
            else None,
            "updated_at": node["updatedAt"],
            "fetched_at": utcnow(),
        },
        ("source", "key"),
    )


def _issue_category(state: str) -> str:
    if state == "open":
        return "proposed"
    return "removed" if state in ("closed:not_planned", "closed:duplicate") else "completed"


def store_commit(conn: sqlite3.Connection, ids: Identities, repo_id: int, node: dict) -> None:
    author: dict[str, Any] = node.get("author") or {}
    login = (author.get("user") or {}).get("login")
    prs = (node.get("associatedPullRequests") or {}).get("nodes") or []
    upsert(
        conn,
        "commits",
        {
            "source": "gh",
            "repo_id": repo_id,
            "sha": node["oid"],
            "author_id": ids.id(login, name=author.get("name"), seen_at=node["authoredDate"]),
            "author_email": author.get("email"),
            "author_name": author.get("name"),
            "authored_at": node["authoredDate"],
            "committed_at": node["committedDate"],
            "additions": node.get("additions"),
            "deletions": node.get("deletions"),
            "pr_number": prs[0]["number"] if prs else None,
            "reverts_sha": reverted_sha(node.get("message")),
        },
        ("repo_id", "sha"),
    )
