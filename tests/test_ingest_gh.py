from pathlib import Path

import pytest

from devperf import db
from devperf.ingest import gh
from devperf.ingest.common import Identities, link_reverts


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    c.execute(
        "INSERT INTO repos (id, source, org, name, full_name, external_id, first_seen_at, "
        "last_seen_at) VALUES (1, 'gh', 'acme', 'foo', 'acme/foo', 'R1', 'x', 'x')"
    )
    return c


def user(login, typename="User"):
    return {"__typename": typename, "login": login}


def pr_node(**overrides):
    node = {
        "id": "PR_1",
        "number": 7,
        "title": "Add retry",
        "url": "u",
        "state": "MERGED",
        "isDraft": False,
        "createdAt": "2026-02-01T10:00:00Z",
        "updatedAt": "2026-02-03T00:00:00Z",
        "closedAt": "2026-02-03T00:00:00Z",
        "mergedAt": "2026-02-03T00:00:00Z",
        "baseRefName": "main",
        "headRefName": "feat",
        "additions": 10,
        "deletions": 2,
        "changedFiles": 1,
        "body": "Fixes ab#4512",
        "author": user("alice"),
        "mergedBy": user("bob"),
        "assignees": {"nodes": [{"login": "carol"}]},
        "closingIssuesReferences": {
            "nodes": [{"number": 3, "repository": {"nameWithOwner": "acme/foo"}}]
        },
        "comments": {
            "totalCount": 1,
            "nodes": [
                {
                    "id": "C1",
                    "createdAt": "2026-02-02T00:00:00Z",
                    "bodyText": "lgtm?",
                    "author": user("dependabot", "Bot"),
                },
            ],
        },
        "reviews": {
            "totalCount": 2,
            "nodes": [
                {
                    "id": "RV1",
                    "state": "CHANGES_REQUESTED",
                    "submittedAt": "2026-02-02T09:00:00Z",
                    "createdAt": "2026-02-02T09:00:00Z",
                    "bodyText": "",
                    "author": user("bob"),
                    "comments": {
                        "totalCount": 2,
                        "nodes": [
                            {
                                "id": "IC1",
                                "createdAt": "2026-02-02T09:00:00Z",
                                "bodyText": "nit",
                                "replyTo": None,
                                "author": user("bob"),
                            },
                            {
                                "id": "IC2",
                                "createdAt": "2026-02-02T10:00:00Z",
                                "bodyText": "done",
                                "replyTo": {"id": "IC1"},
                                "author": user("alice"),
                            },
                        ],
                    },
                },
                {
                    "id": "RV2",
                    "state": "PENDING",
                    "submittedAt": None,
                    "createdAt": "x",
                    "bodyText": "",
                    "author": user("dave"),
                    "comments": {"totalCount": 0, "nodes": []},
                },
            ],
        },
        "timelineItems": {
            "pageInfo": {"hasNextPage": False},
            "nodes": [
                {
                    "__typename": "ReviewRequestedEvent",
                    "createdAt": "2026-02-01T12:00:00Z",
                    "actor": user("alice"),
                    "requestedReviewer": {"__typename": "Team", "slug": "core"},
                },
                {
                    "__typename": "ReadyForReviewEvent",
                    "createdAt": "2026-02-01T11:00:00Z",
                    "actor": user("alice"),
                },
                {
                    "__typename": "PullRequestCommit",
                    "commit": {
                        "oid": "abc",
                        "committedDate": "2026-02-02T11:00:00Z",
                        "authoredDate": "2026-02-02T11:00:00Z",
                        "author": {"user": {"login": "alice"}},
                    },
                },
            ],
        },
    }
    node.update(overrides)
    return node


def test_store_pr_is_idempotent_and_keeps_the_timeline(conn):
    ids = Identities(conn, "gh")
    gh.store_pr(conn, ids, 1, pr_node())
    gh.store_pr(conn, ids, 1, pr_node(title="Renamed"))

    pr = conn.execute("SELECT * FROM pull_requests").fetchone()
    assert (pr["title"], pr["state"], pr["created_as_draft"]) == ("Renamed", "merged", 1)
    assert conn.execute("SELECT COUNT(*) FROM pull_requests").fetchone()[0] == 1

    kinds = [r[0] for r in conn.execute("SELECT kind FROM pr_events ORDER BY at")]
    assert kinds == ["ready_for_review", "review_requested", "committed"]
    team = conn.execute("SELECT subject_team FROM pr_events WHERE kind = 'review_requested'")
    assert team.fetchone()[0] == "core"

    # PENDING reviews are skipped; inline replies are threaded to their root comment.
    assert [r[0] for r in conn.execute("SELECT state FROM reviews")] == ["changes_requested"]
    replies = conn.execute("SELECT thread_id, is_reply FROM pr_comments WHERE kind = 'inline'")
    assert sorted(tuple(r) for r in replies) == [("IC1", 0), ("IC1", 1)]

    links = sorted(tuple(r) for r in conn.execute("SELECT target_key, kind FROM pr_links"))
    assert links == [("ado:4512", "mentions"), ("gh:acme/foo#3", "closes")]

    bot = conn.execute("SELECT is_bot FROM identities WHERE external_id = 'dependabot'")
    assert bot.fetchone()[0] == 1


SHA = "0123456789abcdef0123456789abcdef01234567"


def test_revert_button_pr_links_the_pr_it_reverts(conn):
    ids = Identities(conn, "gh")
    body = "Reverts acme/foo#7\r\n\r\nBroke the build. Also see other/repo#9."
    gh.store_pr(conn, ids, 1, pr_node(id="PR_9", number=9, title='Revert "Add retry"', body=body))
    # a `Reverts` line naming another repo isn't a link into this one
    gh.store_pr(conn, ids, 1, pr_node(id="PR_10", number=10, body="Reverts other/repo#7"))
    rows = conn.execute("SELECT number, reverts_pr FROM pull_requests ORDER BY number")
    assert [tuple(r) for r in rows] == [(9, 7), (10, None)]


def test_revert_title_is_matched_to_the_merged_pr_even_if_pulled_later(conn):
    ids = Identities(conn, "gh")
    revert = pr_node(
        id="PR_9", number=9, title='Revert "Add retry"', body="", createdAt="2026-02-04T00:00:00Z"
    )
    gh.store_pr(conn, ids, 1, revert)  # newest first: the revert arrives before the original
    gh.store_pr(conn, ids, 1, pr_node(body=""))
    link_reverts(conn, [1])
    rows = conn.execute("SELECT number, reverts_pr FROM pull_requests ORDER BY number")
    assert [tuple(r) for r in rows] == [(7, None), (9, 7)]
    # a re-pull keeps the link (the body says nothing, the title still matches)
    gh.store_pr(conn, ids, 1, revert)
    link_reverts(conn, [1])
    assert conn.execute("SELECT reverts_pr FROM pull_requests WHERE number = 9").fetchone()[0] == 7


def test_revert_titles_naming_a_merge_or_squash_commit_link_that_pr(conn):
    conn.execute(
        "INSERT INTO repos (id, source, org, name, full_name, external_id, first_seen_at, "
        "last_seen_at) VALUES (2, 'gh', 'acme', 'bar', 'acme/bar', 'R2', 'x', 'x')"
    )
    ids = Identities(conn, "gh")
    gh.store_pr(conn, ids, 1, pr_node(body=""))  # #7 "Add retry", merged
    gh.store_pr(conn, ids, 1, pr_node(id="PR_5", number=5, title="Fix bug (#3)", body=""))
    titles = {
        9: 'Revert "Merge pull request #7 from acme/feat"',
        10: 'Revert "Add retry (#7)"',  # squash commit subject: no PR has that title
        11: 'Revert "Fix bug (#3)"',  # a PR has that exact title: it wins over #3
        12: 'Revert "Merge pull request #99 from acme/gone"',  # not pulled (yet)
    }
    for n, title in titles.items():
        node = pr_node(id=f"PR_{n}", number=n, title=title, body="")
        gh.store_pr(conn, ids, 1, {**node, "createdAt": "2026-02-04T00:00:00Z"})
    other = pr_node(id="PR_B", number=13, title='Revert "Add retry"', body="")
    gh.store_pr(conn, ids, 2, {**other, "createdAt": "2026-02-04T00:00:00Z"})
    link_reverts(conn, [1])
    rows = conn.execute("SELECT repo_id, number, reverts_pr FROM pull_requests WHERE number > 8")
    assert sorted(tuple(r) for r in rows) == [
        (1, 9, 7),
        (1, 10, 7),
        (1, 11, 5),
        (1, 12, None),
        (2, 13, None),  # only the repo just pulled is linked
    ]


def test_revert_commit_stores_only_the_reverted_sha(conn):
    ids = Identities(conn, "gh")
    node = {
        "oid": "f" * 40,
        "authoredDate": "2026-02-05T00:00:00Z",
        "committedDate": "2026-02-05T00:00:00Z",
        "message": f'Revert "Add retry"\n\nThis reverts commit {SHA}, reversing\nchanges to x.',
        "author": {"email": "a@example.org", "name": "Alice", "user": {"login": "alice"}},
        "associatedPullRequests": {"nodes": []},
    }
    gh.store_commit(conn, ids, 1, node)
    gh.store_commit(conn, ids, 1, {**node, "oid": "e" * 40, "message": "Add retry"})
    rows = conn.execute("SELECT sha, reverts_sha FROM commits ORDER BY sha DESC")
    assert [tuple(r) for r in rows] == [("f" * 40, SHA), ("e" * 40, None)]
    cols = [r[1] for r in conn.execute("PRAGMA table_info(commits)")]
    assert "message" not in cols


def test_pr_converted_to_draft_first_was_not_created_as_draft():
    events = [("converted_to_draft", "t1"), ("ready_for_review", "t2")]
    assert gh.created_as_draft(events, is_draft_now=False) is False
    assert gh.created_as_draft([], is_draft_now=True) is True


def test_data_status_runs_on_an_empty_db(tmp_path):
    from typer.testing import CliRunner

    from devperf.cli import app

    result = CliRunner().invoke(app, ["--db", str(tmp_path / "t.db"), "db", "init"])
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(app, ["--db", str(tmp_path / "t.db"), "data", "status"])
    assert result.exit_code == 0, result.output


# 🌿 Squash merges: a squash-merged PR's own commits count instead of the one squash commit.


def gh_commit(oid, login, at="2026-02-02T11:00:00Z"):
    return {
        "oid": oid,
        "authoredDate": at,
        "committedDate": at,
        "author": {"email": f"{login}@example.org", "name": login, "user": {"login": login}},
    }


def landed(oid, login, pr=7):
    """A landed commit as the history query returns it (associated with PR `pr`)."""
    prs = {"nodes": [{"number": pr}] if pr else []}
    return {**gh_commit(oid, login, "2026-02-03T00:00:00Z"), "associatedPullRequests": prs}


def merged_pr(merge_oid, parents, own):
    return pr_node(
        mergeCommit={"oid": merge_oid, "parents": {"totalCount": parents}},
        commits={"totalCount": len(own), "nodes": [{"commit": c} for c in own]},
    )


OWN = [gh_commit("c1", "alice"), gh_commit("c2", "alice"), gh_commit("c3", "bob")]


def test_merged_pr_keeps_its_merge_commit_and_squash_candidates_their_own_commits(conn):
    ids = Identities(conn, "gh")
    for _ in range(2):  # idempotent
        gh.store_pr(conn, ids, 1, merged_pr("S", 1, OWN))
    pr = conn.execute("SELECT merge_sha, merge_parents FROM pull_requests").fetchone()
    assert tuple(pr) == ("S", 1)
    own = conn.execute(
        "SELECT c.sha, i.external_id, c.author_email FROM pr_commits c"
        " JOIN identities i ON i.id = c.author_id ORDER BY c.sha"
    )
    assert [tuple(r) for r in own] == [
        ("c1", "alice", "alice@example.org"),
        ("c2", "alice", "alice@example.org"),
        ("c3", "bob", "bob@example.org"),
    ]
    gh.store_pr(conn, ids, 1, merged_pr("M", 2, OWN))  # a merge commit: not needed
    assert conn.execute("SELECT COUNT(*) FROM pr_commits").fetchone()[0] == 0


# 📊 Commit credit (m_contributions)


def commit_credit(conn):
    rows = conn.execute(
        "SELECT i.external_id, COUNT(*) FROM m_contributions m JOIN identities i"
        " ON i.id = m.identity_id WHERE kind = 'commit' GROUP BY 1 ORDER BY 1"
    )
    return {r[0]: r[1] for r in rows}


def test_squash_pr_credits_its_three_commits_not_the_squash_commit(conn):
    ids = Identities(conn, "gh")
    for _ in range(2):  # re-ingesting the PR and its commits changes nothing
        gh.store_pr(conn, ids, 1, merged_pr("S", 1, OWN))
        gh.store_commit(conn, ids, 1, landed("S", "alice"))
    assert commit_credit(conn) == {"alice": 2, "bob": 1}
    assert conn.execute("SELECT COUNT(*) FROM pr_commits").fetchone()[0] == 3


def test_merge_commit_pr_counts_branch_commits_not_the_merge_commit(conn):
    ids = Identities(conn, "gh")
    gh.store_pr(conn, ids, 1, merged_pr("M", 2, OWN))
    for oid, login in [("c1", "alice"), ("c2", "alice"), ("c3", "bob"), ("M", "carol")]:
        gh.store_commit(conn, ids, 1, landed(oid, login))
    assert commit_credit(conn) == {"alice": 2, "bob": 1}
    assert conn.execute("SELECT COUNT(*) FROM pr_commits").fetchone()[0] == 0


def test_rebase_merged_pr_is_not_double_counted(conn):
    ids = Identities(conn, "gh")
    # Rebasing rewrites c1..c3 as r1..r3; the last one is the PR's merge commit.
    gh.store_pr(conn, ids, 1, merged_pr("r3", 1, OWN))
    for oid, login in [("r1", "alice"), ("r2", "alice"), ("r3", "bob")]:
        gh.store_commit(conn, ids, 1, landed(oid, login))
    assert commit_credit(conn) == {"alice": 2, "bob": 1}


def test_one_commit_pr_counts_its_landed_commit_once(conn):
    ids = Identities(conn, "gh")
    gh.store_pr(conn, ids, 1, merged_pr("S", 1, OWN[:1]))
    gh.store_commit(conn, ids, 1, landed("S", "alice"))
    assert commit_credit(conn) == {"alice": 1}


def test_squash_pr_commits_that_landed_elsewhere_count_once(conn):
    ids = Identities(conn, "gh")
    gh.store_pr(conn, ids, 1, merged_pr("S", 1, OWN))
    # The same branch squashed into a second target: its commits are credited once.
    gh.store_pr(conn, ids, 1, {**merged_pr("S2", 1, OWN), "id": "PR_2", "number": 8})
    gh.store_commit(conn, ids, 1, landed("S", "alice"))
    gh.store_commit(conn, ids, 1, landed("S2", "alice", pr=8))
    gh.store_commit(conn, ids, 1, landed("c3", "bob", pr=None))  # c3 also landed directly
    assert commit_credit(conn) == {"alice": 2, "bob": 1}


def test_release_squash_whose_commits_landed_on_dev_counts_them_once(conn):
    ids = Identities(conn, "gh")
    # dev → main release PR #9, squashed. Its commits landed on dev first; c3 was pushed to dev
    # while #9 was open, so GitHub associates it with #9.
    gh.store_pr(conn, ids, 1, {**merged_pr("S", 1, OWN), "id": "PR_9", "number": 9})
    gh.store_commit(conn, ids, 1, landed("c1", "alice", pr=None))
    gh.store_commit(conn, ids, 1, landed("c2", "alice", pr=None))
    gh.store_commit(conn, ids, 1, landed("c3", "bob", pr=9))
    gh.store_commit(conn, ids, 1, landed("S", "carol", pr=9))
    assert commit_credit(conn) == {"alice": 2, "bob": 1}


def test_commits_of_prs_pulled_before_merge_info_stay_excluded(conn):
    ids = Identities(conn, "gh")
    gh.store_pr(conn, ids, 1, pr_node())  # no mergeCommit: as pulled before migration 0014
    gh.store_commit(conn, ids, 1, landed("M", "carol"))
    gh.store_commit(conn, ids, 1, landed("d1", "dave", pr=None))
    assert commit_credit(conn) == {"dave": 1}


# 📚 Renaming a repo (#6): issue keys, PR → issue links and watermarks follow the new name.
def issue_node(number=3, title="Flaky retry"):
    return {
        "id": f"I_{number}",
        "number": number,
        "title": title,
        "url": "u",
        "state": "CLOSED",
        "stateReason": "COMPLETED",
        "createdAt": "2026-01-20T10:00:00Z",
        "updatedAt": "2026-02-03T00:00:00Z",
        "closedAt": "2026-02-03T00:00:00Z",
        "issueType": None,
        "author": user("carol"),
        "assignees": {"nodes": [{"login": "alice"}]},
        "timelineItems": {
            "nodes": [
                {"__typename": "AssignedEvent", "createdAt": "2026-01-25T10:00:00Z"},
                {
                    "__typename": "ClosedEvent",
                    "createdAt": "2026-02-03T00:00:00Z",
                    "actor": user("alice"),
                },
            ]
        },
    }


def rename(conn, full_name):
    from datetime import date

    from devperf import repos
    from devperf.models import RepoInfo

    org, name = full_name.split("/")
    info = RepoInfo(
        source="gh", org=org, project=None, name=name, full_name=full_name, external_id="R1",
        default_branch="main", url=None, created_at="2025-06-01T00:00:00Z",
        pushed_at="2026-02-03T00:00:00Z", is_archived=False, archived_hint=None,
    )  # fmt: skip
    repos.reconcile(conn, "gh", [info], date(2026, 2, 4))


def keys(conn):
    return [r[0] for r in conn.execute("SELECT key FROM work_items ORDER BY key")]


def test_renamed_repo_keeps_one_row_per_issue_and_its_links_and_marks(conn):
    from devperf.ingest.common import get_watermark, set_watermark

    ids = Identities(conn, "gh")
    gh.store_issue(conn, ids, 1, "acme/foo", issue_node())
    gh.store_pr(conn, ids, 1, pr_node())  # closes acme/foo#3
    set_watermark(conn, "gh", "acme/foo", "issues", "2026-02-03T00:00:00Z")

    rename(conn, "acme/bar")
    gh.store_issue(conn, ids, 1, "acme/bar", issue_node(title="Flaky retries"))

    assert keys(conn) == ["gh:acme/bar#3"]
    assert conn.execute("SELECT title FROM work_items").fetchone()[0] == "Flaky retries"
    assert get_watermark(conn, "gh", "acme/bar", "issues") == "2026-02-03T00:00:00Z"
    assert get_watermark(conn, "gh", "acme/foo", "issues") is None
    # The PR was pulled before the rename and isn't pulled again; its link still resolves.
    linked = conn.execute("SELECT item_key FROM m_ticket_to_pr").fetchall()
    assert [r[0] for r in linked] == ["gh:acme/bar#3"]


def test_case_only_rename_moves_keys_links_and_marks_without_losing_them(conn):
    from devperf.ingest.common import get_watermark, set_watermark

    ids = Identities(conn, "gh")
    gh.store_issue(conn, ids, 1, "acme/foo", issue_node())
    gh.store_pr(conn, ids, 1, pr_node())
    set_watermark(conn, "gh", "acme/foo", "pulls", "2026-02-03T00:00:00Z")

    rename(conn, "acme/Foo")

    assert keys(conn) == ["gh:acme/Foo#3"]
    links = [r[0] for r in conn.execute("SELECT target_key FROM pr_links WHERE kind = 'closes'")]
    assert links == ["gh:acme/Foo#3"]
    marks = conn.execute("SELECT scope FROM watermarks WHERE source = 'gh'").fetchall()
    assert [r[0] for r in marks] == ["acme/Foo"]
    assert get_watermark(conn, "gh", "acme/Foo", "pulls") == "2026-02-03T00:00:00Z"


def test_migration_0017_removes_rename_duplicates_and_keeps_the_rest(conn):
    """Seed what a repo renamed acme/old_name → acme/old-name → acme/new-name left behind, then
    apply 0017 again."""
    from devperf.ingest.common import get_watermark, set_watermark

    conn.execute("DROP INDEX ux_work_items_gh_issue")
    conn.execute("DELETE FROM schema_migrations WHERE version LIKE '0017%'")
    conn.execute("UPDATE repos SET full_name = 'acme/new-name', name = 'new-name' WHERE id = 1")
    conn.execute(
        "INSERT INTO repos (id, source, org, name, full_name, external_id, first_seen_at, "
        "last_seen_at) VALUES (2, 'gh', 'acme', 'other', 'acme/other', 'R2', 'x', 'x')"
    )
    ids = Identities(conn, "gh")
    for name, number, title in [
        ("acme/old_name", 45, "old"),
        ("acme/old-name", 45, "older"),
        ("acme/new-name", 45, "current"),  # 45: two duplicates of the current row
        ("acme/old_name", 46, "stale"),
        ("acme/old-name", 46, "fresh"),  # 46: never pulled under the current name
        ("acme/new-name", 47, "untouched"),
    ]:
        gh.store_issue(conn, ids, 1, name, issue_node(number, title))
    gh.store_issue(conn, ids, 2, "acme/other", issue_node(3, "other repo"))
    conn.execute("UPDATE work_items SET fetched_at = '2026-01-01' WHERE title = 'stale'")
    conn.execute("UPDATE work_items SET fetched_at = '2026-02-01' WHERE title = 'fresh'")
    refs = [("acme/old-name", 45), ("acme/old_name", 46), ("acme/other", 3)]
    gh.store_pr(
        conn,
        ids,
        1,
        pr_node(
            closingIssuesReferences={
                "nodes": [{"number": n, "repository": {"nameWithOwner": r}} for r, n in refs]
            }
        ),
    )
    set_watermark(conn, "gh", "acme/old_name", "issues", "2026-01-01T00:00:00Z")
    set_watermark(conn, "gh", "acme/old-name", "issues", "2026-01-15T00:00:00Z")
    set_watermark(conn, "gh", "acme/old-name", "commits", "2026-01-15T00:00:00Z")
    set_watermark(conn, "gh", "acme/new-name", "issues", "2026-02-01T00:00:00Z")
    set_watermark(conn, "gh", "acme/other", "issues", "2026-02-01T00:00:00Z")
    conn.commit()

    assert [v for v in db.migrate(conn) if v.startswith("0017")]

    rows = conn.execute("SELECT key, title FROM work_items ORDER BY key").fetchall()
    assert [tuple(r) for r in rows] == [
        ("gh:acme/new-name#45", "current"),
        ("gh:acme/new-name#46", "fresh"),
        ("gh:acme/new-name#47", "untouched"),
        ("gh:acme/other#3", "other repo"),
    ]
    links = conn.execute("SELECT target_key FROM pr_links WHERE kind = 'closes' ORDER BY 1")
    assert [r[0] for r in links] == [
        "gh:acme/new-name#45",
        "gh:acme/new-name#46",
        "gh:acme/other#3",
    ]
    marks = conn.execute("SELECT scope, entity, value FROM watermarks ORDER BY 1, 2").fetchall()
    assert [tuple(r) for r in marks] == [
        ("acme/new-name", "commits", "2026-01-15T00:00:00Z"),  # moved over: none under the new name
        ("acme/new-name", "issues", "2026-02-01T00:00:00Z"),  # kept: the new name's own
        ("acme/other", "issues", "2026-02-01T00:00:00Z"),
    ]
    assert get_watermark(conn, "gh", "acme/old_name", "issues") is None


def test_store_pr_records_earliest_commit_authored_date(conn):
    ids = Identities(conn, "gh")
    commits = [
        gh_commit("c2", "alice", "2026-02-01T08:00:00Z"),
        gh_commit("c1", "alice", "2026-01-31T18:00:00Z"),
    ]
    gh.store_pr(conn, ids, 1, merged_pr("M", 2, commits))
    got = conn.execute("SELECT first_commit_at FROM pull_requests WHERE number = 7").fetchone()[0]
    assert got == "2026-01-31T18:00:00Z"

    # When `commits` isn't present on the node, falls back to PullRequestCommit in timelineItems.
    gh.store_pr(conn, ids, 1, pr_node(id="PR_8", number=8))
    got = conn.execute("SELECT first_commit_at FROM pull_requests WHERE number = 8").fetchone()[0]
    assert got == "2026-02-02T11:00:00Z"


def test_migration_0018_backfills_first_commit_at_from_pr_commits(conn):
    ids = Identities(conn, "gh")
    commits = [
        gh_commit("c2", "alice", "2026-02-01T08:00:00Z"),
        gh_commit("c1", "alice", "2026-01-31T18:00:00Z"),
    ]
    gh.store_pr(conn, ids, 1, merged_pr("S", 1, commits))
    conn.execute("DROP VIEW m_merge_time")
    conn.execute("ALTER TABLE pull_requests DROP COLUMN first_commit_at")
    conn.execute("DELETE FROM schema_migrations WHERE version LIKE '0018%'")
    conn.commit()

    assert [v for v in db.migrate(conn) if v.startswith("0018")]
    got = conn.execute("SELECT first_commit_at FROM pull_requests WHERE number = 7").fetchone()[0]
    assert got == "2026-01-31T18:00:00Z"
