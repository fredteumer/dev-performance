"""🔷 Map Azure DevOps PRs (+ threads, policies), pipeline runs, commits and work items into
the activity tables.

ADO keeps a PR's history as *threads*: system threads record votes, reviewer changes, draft
toggles, pushes, auto-complete and status changes; threads without a type are human comments.
Branch-policy evaluations and the pipeline runs a PR triggered say what its approved → merged
wait was blocked on (⏱️ CI, other required policies, or nobody completing it).
"""

import re
import sqlite3
from typing import Any

from devperf import config
from devperf.db import utcnow
from devperf.ingest.common import (
    Identities,
    ado_mentions,
    created_as_draft,
    insert_events,
    insert_links,
    insert_pr_commits,
    replace_pr,
    reverted_sha,
    upsert,
)

PR_STATE = {"active": "open", "completed": "merged", "abandoned": "closed"}
VOTE = {10: "approved", 5: "approved_with_suggestions", -5: "waiting_for_author", -10: "rejected"}
STATUS_EVENT = {"Completed": "merged", "Abandoned": "closed", "Active": "reopened"}
MERGED_PR = re.compile(r"^(?:Merged PR|Merge pull request) (\d+)\b")  # squash / merge commits
PR_MERGE_REF = re.compile(r"^refs/pull/(\d+)/merge$")
BUILD_POLICY = "0609b952-1397-4640-95ec-e00a01b2c241"  # policy type id of "Build" validation
# ADO's own service identities (branch policies acting on a PR) are `<guid>@<guid>`.
SERVICE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}@", re.I)


def _ref(r: str | None) -> str | None:
    return r.removeprefix("refs/heads/") if r else None


def _team(unique: str) -> str | None:
    """Group identities look like `vstfs:///…\\Team Name` or `[Project]\\Team`."""
    if unique.startswith("vstfs:") or ("\\" in unique and "@" not in unique):
        return unique.rsplit("\\", 1)[-1]
    return None


def _service(ref: dict | None) -> bool:
    """No identity (or a group), or one of ADO's service identities: not a person acting."""
    unique = (ref or {}).get("uniqueName") or ""
    return not unique or _team(unique) is not None or bool(SERVICE.match(unique))


def person(ids: Identities, ref: dict | None, at: str | None = None) -> int | None:
    """Identity id for an ADO IdentityRef (None for groups). UPNs are stored lower-case."""
    unique = (ref or {}).get("uniqueName") or ""
    if not unique or _team(unique):
        return None
    return ids.id(unique.lower(), bot="@" not in unique, name=ref.get("displayName"), seen_at=at)


def _prop(thread: dict, name: str) -> str | None:
    v = (thread.get("properties") or {}).get(name)
    return v.get("$value") if isinstance(v, dict) else v


def _who(thread: dict, name: str) -> dict | None:
    key = _prop(thread, name)
    return (thread.get("identities") or {}).get(str(key)) if key is not None else None


def _subject(ids: Identities, ref: dict | None, at: str) -> tuple[int | None, str | None]:
    unique = (ref or {}).get("uniqueName") or ""
    return person(ids, ref, at), _team(unique) if unique else None


def _system_event(ids: Identities, t: dict) -> tuple | None:
    kind_of = _prop(t, "CodeReviewThreadType")
    at = t["publishedDate"]

    def by(prop: str) -> int | None:
        return person(ids, _who(t, f"CodeReview{prop}"), at)

    if kind_of == "IsDraftUpdate":
        to_draft = _prop(t, "CodeReviewIsDraftNowSet") == "1"
        kind = "converted_to_draft" if to_draft else "ready_for_review"
        return kind, at, by("IsDraftUpdatedByIdentity"), None, None, None
    if kind_of == "ReviewersUpdate":
        actor = by("ReviewersUpdatedByIdentity")
        if added := _who(t, "CodeReviewReviewersUpdatedAddedIdentity"):
            subject, team = _subject(ids, added, at)
            detail = None
            if subject is not None and subject == actor:
                detail = "joined"
            elif _service(_who(t, "CodeReviewReviewersUpdatedByIdentity")):
                detail = "auto"  # a branch policy added them
            return "review_requested", at, actor, subject, team, detail
        if removed := _who(t, "CodeReviewReviewersUpdatedRemovedIdentity"):
            subject, team = _subject(ids, removed, at)
            return "review_request_removed", at, actor, subject, team, None
        return None
    if kind_of in ("RefUpdate", "ConflictsResolved"):
        pusher = by("RefUpdatedByIdentity")
        return "committed", at, pusher, pusher, None, _prop(t, "CodeReviewRefNewHeadCommit")
    if kind_of == "StatusUpdate":
        kind = STATUS_EVENT.get(_prop(t, "CodeReviewStatus") or "")
        return (kind, at, by("StatusUpdatedByIdentity"), None, None, None) if kind else None
    if kind_of == "AutoCompleteUpdate":
        on = _prop(t, "CodeReviewAutoCompleteNowSet") == "1"
        kind = "auto_complete_set" if on else "auto_complete_cleared"
        return kind, at, by("AutoCompleteUpdatedByIdentity"), None, None, None
    if kind_of == "ResetMultipleVotes":
        actor = person(ids, (t.get("comments") or [{}])[0].get("author"), at)
        return "votes_reset", at, actor, None, None, None
    return None


def merge_strategy(pr: dict) -> str | None:
    """How a completed PR merged: noFastForward · squash · rebase · rebaseMerge (None if open)."""
    if pr.get("status") != "completed":
        return None
    opts = pr.get("completionOptions") or {}
    if opts.get("mergeStrategy"):
        return opts["mergeStrategy"]
    return "squash" if opts.get("squashMerge") else None  # pre-mergeStrategy PRs


def _initial_requests(ids: Identities, pr: dict, events: list[tuple], author: int | None):
    """Reviewers on the PR with no "added" event were requested when it went up for review.

    Marked `initial`. Mostly the author picked them in the create dialog; ADO doesn't say which
    ones a policy put there (author- and policy-required both show `isRequired`), so they all
    stay normal requests. Only `auto` policy adds need a vote to count."""
    requested = {(e[3], e[4]) for e in events if e[0] == "review_requested"}
    ready = [e[1] for e in events if e[0] == "ready_for_review"]
    is_draft = created_as_draft(events, pr.get("isDraft", False))
    at = (ready[0] if ready else None) if is_draft else pr["creationDate"]
    if not at:
        return []
    out = []
    for r in pr.get("reviewers") or []:
        subject, team = _subject(ids, r, at)
        if (subject, team) in requested or (subject is None and team is None):
            continue
        out.append(("review_requested", at, author, subject, team, "initial"))
    return out


def store_pr(
    conn: sqlite3.Connection,
    ids: Identities,
    repo_id: int,
    pr: dict,
    threads: list[dict],
    work_item_ids: list[str],
    policies: list[dict] | None = None,
    commits: list[dict] | None = None,
) -> dict[str, int]:
    """`policies` = the PR's policy evaluations. None = not read this time (open PR, or the
    call failed): the policies stored before, and checks_fetched, are kept. `commits` are the
    PR's own commits, fetched for completed PRs (used for `first_commit_at`, and stored in
    `pr_commits` for squash merges); None = not read this time, keeping any stored
    `first_commit_at`."""
    created = pr["creationDate"]
    author = person(ids, pr.get("createdBy"), created)
    events: list[tuple] = []
    votes: list[tuple[str, int | None, int]] = []  # (at, reviewer, vote)
    comments: list[dict] = []
    for t in sorted(threads, key=lambda t: t["publishedDate"]):
        kind_of = _prop(t, "CodeReviewThreadType")
        if kind_of == "VoteUpdate":
            at = t["publishedDate"]
            voter = person(ids, _who(t, "CodeReviewVotedByIdentity"), at)
            vote = int(_prop(t, "CodeReviewVoteResult") or 0)
            if vote:
                votes.append((at, voter, vote))
            else:
                events.append(("vote_reset", at, voter, None, None, None))
        elif kind_of:
            if e := _system_event(ids, t):
                events.append(e)
        else:
            inline = t.get("threadContext") is not None
            for c in t.get("comments") or []:
                if c.get("commentType") != "text" or c.get("isDeleted"):
                    continue
                comments.append(
                    {
                        "external_id": f"{t['id']}/{c['id']}",
                        "author_id": person(ids, c.get("author"), c["publishedDate"]),
                        "kind": "inline" if inline else "conversation",
                        "thread_id": str(t["id"]),
                        "is_reply": int(bool(c.get("parentCommentId"))),
                        "created_at": c["publishedDate"],
                        "body_len": len(c.get("content") or ""),
                    }
                )
    events += _initial_requests(ids, pr, events, author)
    events.sort(key=lambda e: e[1])

    status = pr["status"]
    closed_at = pr.get("closedDate")
    merged = status == "completed"
    stamps = [created, closed_at, *(e[1] for e in events), *(c["created_at"] for c in comments)]
    strategy = merge_strategy(pr)
    checks = {} if policies is None else {"checks_fetched": 1}
    first_commit = (
        {}
        if commits is None
        else {
            "first_commit_at": min(
                (d for c in commits if (d := (c.get("author") or {}).get("date"))),
                default=None,
            )
        }
    )
    pr_id = replace_pr(
        conn,
        {
            **checks,
            **first_commit,
            "source": "ado",
            "repo_id": repo_id,
            "number": pr["pullRequestId"],
            "external_id": str(pr["pullRequestId"]),
            "title": pr.get("title"),
            "url": f"{pr['repository'].get('webUrl', '')}/pullrequest/{pr['pullRequestId']}",
            "author_id": author,
            "state": PR_STATE.get(status, "open"),
            "is_draft": int(bool(pr.get("isDraft"))),
            "created_as_draft": int(created_as_draft(events, bool(pr.get("isDraft")))),
            "created_at": created,
            "updated_at": max(s for s in stamps if s),
            "closed_at": closed_at,
            "merged_at": closed_at if merged else None,
            "merged_by_id": person(ids, pr.get("closedBy"), closed_at) if merged else None,
            "base_ref": _ref(pr.get("targetRefName")),
            "head_ref": _ref(pr.get("sourceRefName")),
            "additions": None,
            "deletions": None,
            "changed_files": None,
            "merge_sha": (pr.get("lastMergeCommit") or {}).get("commitId") if merged else None,
            "merge_parents": None,
            "merge_strategy": strategy,
            "reverts_pr": None,  # ⏪ re-derived from the title by link_reverts after the pull
        },
    )
    insert_events(conn, pr_id, events)
    if strategy == "squash":
        insert_pr_commits(conn, pr_id, [_pr_commit(c) for c in commits or []])
    if policies is not None:
        conn.execute("DELETE FROM pr_policies WHERE pr_id = ?", (pr_id,))
        insert_policies(conn, pr_id, policies)

    # A vote is a review; comments the reviewer left since their previous vote belong to it.
    for at, voter, vote in votes:
        mine = [
            c
            for c in comments
            if c["author_id"] == voter and c.get("review_id") is None and c["created_at"] <= at
        ]
        review_id = conn.execute(
            "INSERT INTO reviews (pr_id, external_id, reviewer_id, state, submitted_at, "
            "has_body, comment_count) VALUES (?, ?, ?, ?, ?, 0, ?) RETURNING id",
            (pr_id, f"vote:{at}", voter, VOTE.get(vote, str(vote)), at, len(mine)),
        ).fetchone()[0]
        for c in mine:
            c["review_id"] = review_id
    for c in comments:
        conn.execute(
            "INSERT INTO pr_comments (pr_id, review_id, external_id, author_id, kind, thread_id, "
            "is_reply, created_at, body_len) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                pr_id,
                c.get("review_id"),
                c["external_id"],
                c["author_id"],
                c["kind"],
                c["thread_id"],
                c["is_reply"],
                c["created_at"],
                c["body_len"],
            ),
        )

    links = {(f"ado:{w}", "linked") for w in work_item_ids}
    links |= {(k, "mentions") for k in ado_mentions(pr.get("title"), pr.get("description"))}
    insert_links(conn, pr_id, links)
    return {"truncated": 0}


def _pr_commit(c: dict) -> tuple:
    """(sha, author_id, email, name, authored_at); linked by email like landed commits."""
    author: dict[str, Any] = c.get("author") or {}
    email = (author.get("email") or "").lower() or None
    return c["commitId"], None, email, author.get("name"), author.get("date")


def insert_policies(conn: sqlite3.Connection, pr_id: int, evaluations: list[dict]) -> None:
    """Branch-policy evaluations → pr_policies. Blocking = required and enabled."""
    rows = []
    for e in evaluations:
        cfg = e.get("configuration") or {}
        ptype = cfg.get("type") or {}
        name = ptype.get("displayName")
        rows.append(
            (
                pr_id,
                e.get("evaluationId"),
                cfg.get("id"),
                name,
                int(ptype.get("id") == BUILD_POLICY or name == "Build"),
                int(bool(cfg.get("isBlocking")) and cfg.get("isEnabled", True) is not False),
                e.get("status") or "unknown",
                e.get("startedDate"),
                e.get("completedDate"),
                str(b) if (b := (e.get("context") or {}).get("buildId")) is not None else None,
                (cfg.get("settings") or {}).get("buildDefinitionId"),
            )
        )
    conn.executemany(
        "INSERT INTO pr_policies (pr_id, external_id, config_id, type, is_build, is_blocking, "
        "status, started_at, completed_at, build_id, definition_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def build_pr(build: dict) -> tuple[str, int] | None:
    """(ADO repo id, PR number) a pipeline run was triggered for, or None (not an ADO PR).

    The PR's repo is triggerInfo's `pr.triggerRepository`: `repository` is the repo the
    pipeline's YAML lives in, which can be another one. Older runs without it fall back."""
    trigger = build.get("triggerInfo") or {}
    repo = build.get("repository") or {}
    repo_id = trigger.get("pr.triggerRepository") or repo.get("id")
    repo_type = trigger.get("pr.triggerRepository.Type") or repo.get("type") or "TfsGit"
    if repo_type != "TfsGit" or not repo_id:
        return None  # 🚧 out-of-scope: ADO pipelines building GitHub PRs
    number = trigger.get("pr.number")
    if not number:
        m = PR_MERGE_REF.match(build.get("sourceBranch") or "")
        number = m.group(1) if m else None
    return (repo_id, int(number)) if number and str(number).isdigit() else None


def store_build(conn: sqlite3.Connection, repo_id: int, pr_number: int, b: dict) -> None:
    """One pipeline run a PR triggered: timing and outcome only (no logs)."""
    definition = b.get("definition") or {}
    upsert(
        conn,
        "pr_builds",
        {
            "source": "ado",
            "external_id": str(b["id"]),
            "repo_id": repo_id,
            "pr_number": pr_number,
            "definition_id": definition.get("id"),
            "definition": definition.get("name"),
            "status": b.get("status"),
            "result": b.get("result"),
            "queued_at": b.get("queueTime"),
            "started_at": b.get("startTime"),
            "finished_at": b.get("finishTime"),
            "fetched_at": utcnow(),
        },
        ("source", "external_id"),
    )


def store_commit(conn: sqlite3.Connection, ids: Identities, repo_id: int, c: dict) -> None:
    author: dict[str, Any] = c.get("author") or {}
    m = MERGED_PR.match(c.get("comment") or "")
    upsert(
        conn,
        "commits",
        {
            "source": "ado",
            "repo_id": repo_id,
            "sha": c["commitId"],
            "author_id": None,  # linked by email in link_commit_authors()
            "author_email": (author.get("email") or "").lower() or None,
            "author_name": author.get("name"),
            "authored_at": author.get("date"),
            "committed_at": (c.get("committer") or {}).get("date"),
            "additions": None,
            "deletions": None,
            "pr_number": int(m.group(1)) if m else None,
            "reverts_sha": reverted_sha(c.get("comment")),
        },
        ("repo_id", "sha"),
    )


def link_commit_authors(conn: sqlite3.Connection) -> int:
    """ADO commits only carry an email; link those that match a known ADO identity (UPN)."""
    cur = conn.execute(
        """
        UPDATE commits SET author_id = (
            SELECT i.id FROM identities i
            WHERE i.source = 'ado' AND i.external_id = commits.author_email
        )
        WHERE source = 'ado' AND author_id IS NULL AND author_email IS NOT NULL
        """
    )
    linked = cur.rowcount
    cur = conn.execute(
        """
        UPDATE pr_commits SET author_id = (
            SELECT i.id FROM identities i
            WHERE i.source = 'ado' AND i.external_id = pr_commits.author_email
        )
        WHERE author_id IS NULL
          AND pr_id IN (SELECT id FROM pull_requests WHERE source = 'ado')
          AND author_email IN (SELECT external_id FROM identities WHERE source = 'ado')
        """
    )
    return linked + cur.rowcount


def _removed_by(item: dict, changes: list[dict] | None) -> tuple[dict | None, str | None]:
    """Who moved the item into its current state, and when, from its state-change updates."""
    state = item["fields"].get("System.State")
    for u in reversed(changes or []):
        f = u.get("fields") or {}
        if (f.get("System.State") or {}).get("newValue") == state:
            return u.get("revisedBy"), (f.get("System.ChangedDate") or {}).get("newValue")
    return None, None


def store_work_item(
    conn: sqlite3.Connection,
    ids: Identities,
    item: dict,
    category: str | None,
    changes: list[dict] | None = None,
):
    """`changes` (state-change updates) name the closer when ClosedBy is empty, as for Removed."""
    f = item["fields"]
    project = f["System.TeamProject"]
    closed = category in ("completed", "removed")
    closed_at = f.get("Microsoft.VSTS.Common.ClosedDate") or (
        f.get("Microsoft.VSTS.Common.StateChangeDate") if closed else None
    )
    closer = f.get("Microsoft.VSTS.Common.ClosedBy")
    if closed and not closer:
        closer, changed_at = _removed_by(item, changes)
        closed_at = closed_at or changed_at
    created = f["System.CreatedDate"]
    org_url = config.get("ado_org_url").rstrip("/")
    upsert(
        conn,
        "work_items",
        {
            "source": "ado",
            "key": f"ado:{item['id']}",
            "repo_id": None,
            "project": project,
            "number": item["id"],
            "type": f.get("System.WorkItemType"),
            "title": f.get("System.Title"),
            "url": f"{org_url}/{project}/_workitems/edit/{item['id']}",
            "state": f.get("System.State"),
            "state_category": category,
            "area_path": f.get("System.AreaPath"),
            "is_closed": int(closed),
            "created_by_id": person(ids, f.get("System.CreatedBy"), created),
            "assignee_id": person(ids, f.get("System.AssignedTo")),
            "created_at": created,
            "activated_at": f.get("Microsoft.VSTS.Common.ActivatedDate"),
            "closed_at": closed_at if closed else None,
            "closed_by_id": person(ids, closer, closed_at) if closed else None,
            "updated_at": f.get("System.ChangedDate"),
            "fetched_at": utcnow(),
        },
        ("source", "key"),
    )
