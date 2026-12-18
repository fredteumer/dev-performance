from pathlib import Path

import pytest

from devperf import db
from devperf.commands.data import fetch_pr, last_backfill_since
from devperf.http import HttpError
from devperf.ingest import ado
from devperf.ingest.common import Identities, link_reverts
from devperf.sources import ado as ado_source

GROUP = "vstfs:///Framework/IdentityDomain/abc\\Acme_Platform"


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    c.execute(
        "INSERT INTO repos (id, source, org, project, name, full_name, external_id, "
        "first_seen_at, last_seen_at) "
        "VALUES (1, 'ado', 'Acme', 'P', 'r', 'P/r', 'R1', 'x', 'x')"
    )
    return c


def ref(unique, name=None):
    return {"uniqueName": unique, "displayName": name or unique}


def system(tid, at, kind, props, who=None):
    return {
        "id": tid,
        "publishedDate": at,
        "properties": {
            "CodeReviewThreadType": {"$value": kind},
            **{k: {"$value": v} for k, v in props.items()},
        },
        "identities": {"1": ref(who)} if who else {},
        "comments": [{"commentType": "system", "author": ref(who or "x@example.org")}],
    }


def human(tid, inline, *comments):
    return {
        "id": tid,
        "publishedDate": comments[0][1],
        "properties": {},
        "threadContext": {"filePath": "/a.py"} if inline else None,
        "comments": [
            {
                "id": i + 1,
                "parentCommentId": 0 if i == 0 else 1,
                "commentType": "text",
                "author": ref(who),
                "publishedDate": at,
                "content": "x" * 5,
            }
            for i, (who, at) in enumerate(comments)
        ],
    }


PR = {
    "pullRequestId": 42,
    "title": "Fix AB#900",
    "status": "completed",
    "isDraft": False,
    "creationDate": "2026-03-01T10:00:00Z",
    "closedDate": "2026-03-02T10:00:00Z",
    "createdBy": ref("Alice@Example.org"),
    "closedBy": ref("bob@example.org"),
    "repository": {"id": "R1", "webUrl": "https://x/r"},
    "sourceRefName": "refs/heads/feat",
    "targetRefName": "refs/heads/main",
    "reviewers": [ref(GROUP), ref("bob@example.org"), ref("carol@example.org")],
}

THREADS = [
    system(
        1,
        "2026-03-01T11:00:00Z",
        "IsDraftUpdate",
        {"CodeReviewIsDraftNowSet": "0", "CodeReviewIsDraftUpdatedByIdentity": "1"},
        "alice@example.org",
    ),
    system(
        2,
        "2026-03-01T12:00:00Z",
        "ReviewersUpdate",
        {
            "CodeReviewReviewersUpdatedAddedIdentity": "1",
            "CodeReviewReviewersUpdatedByIdentity": "1",
        },
        "carol@example.org",
    ),
    human(
        3,
        True,
        ("bob@example.org", "2026-03-01T13:00:00Z"),
        ("alice@example.org", "2026-03-01T14:00:00Z"),
    ),
    system(
        4,
        "2026-03-01T15:00:00Z",
        "VoteUpdate",
        {"CodeReviewVoteResult": "-5", "CodeReviewVotedByIdentity": "1"},
        "bob@example.org",
    ),
    system(
        5,
        "2026-03-01T16:00:00Z",
        "RefUpdate",
        {"CodeReviewRefUpdatedByIdentity": "1", "CodeReviewRefNewHeadCommit": "abc"},
        "alice@example.org",
    ),
    system(
        6,
        "2026-03-02T09:00:00Z",
        "VoteUpdate",
        {"CodeReviewVoteResult": "10", "CodeReviewVotedByIdentity": "1"},
        "bob@example.org",
    ),
    system(
        7,
        "2026-03-02T09:30:00Z",
        "AutoCompleteUpdate",
        {"CodeReviewAutoCompleteNowSet": "1", "CodeReviewAutoCompleteUpdatedByIdentity": "1"},
        "alice@example.org",
    ),
    system(
        8,
        "2026-03-02T10:00:00Z",
        "StatusUpdate",
        {"CodeReviewStatus": "Completed", "CodeReviewStatusUpdatedByIdentity": "1"},
        "bob@example.org",
    ),
    system(9, "2026-03-01T10:00:01Z", "PolicyStatusUpdate", {}, "alice@example.org"),
]


def test_store_pr_maps_threads_to_timeline_reviews_and_comments(conn):
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, PR, THREADS, ["900", "901"])
    ado.store_pr(conn, ids, 1, PR, THREADS, ["900", "901"])  # idempotent

    pr = conn.execute("SELECT * FROM pull_requests").fetchone()
    assert (pr["state"], pr["created_as_draft"], pr["base_ref"]) == ("merged", 1, "main")
    assert pr["merged_at"] == "2026-03-02T10:00:00Z"
    assert conn.execute("SELECT COUNT(*) FROM pull_requests").fetchone()[0] == 1

    events = conn.execute(
        "SELECT e.kind, i.external_id, e.subject_team, e.detail FROM pr_events e "
        "LEFT JOIN identities i ON i.id = e.subject_id ORDER BY e.id"
    ).fetchall()
    assert [tuple(e) for e in events] == [
        ("ready_for_review", None, None, None),
        # bob and the group were on the PR when it was published; carol joined herself later.
        ("review_requested", None, "Acme_Platform", "initial"),
        ("review_requested", "bob@example.org", None, "initial"),
        ("review_requested", "carol@example.org", None, "joined"),
        ("committed", "alice@example.org", None, "abc"),
        ("auto_complete_set", None, None, None),
        ("merged", None, None, None),
    ]

    reviews = conn.execute("SELECT state, comment_count FROM reviews ORDER BY submitted_at")
    assert [tuple(r) for r in reviews] == [("waiting_for_author", 1), ("approved", 0)]
    comments = conn.execute("SELECT kind, is_reply, review_id IS NOT NULL FROM pr_comments")
    assert sorted(tuple(c) for c in comments) == [("inline", 0, 1), ("inline", 1, 0)]

    links = sorted(tuple(r) for r in conn.execute("SELECT target_key, kind FROM pr_links"))
    assert links == [("ado:900", "linked"), ("ado:900", "mentions"), ("ado:901", "linked")]

    # UPNs are stored lower-case so commits can be linked by email.
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM identities WHERE external_id = 'alice@example.org'"
        ).fetchone()[0]
        == 1
    )


POLICY = "00000002-0000-8888-8000-000000000000@2c895908-04e0-4952-89fd-54b0046d6288"


def test_auto_added_reviewers_who_never_vote_are_not_unanswered_requests(conn):
    def reviewers(tid, at, by, who, change="Added"):
        props = {
            f"CodeReviewReviewersUpdated{change}Identity": "2",
            "CodeReviewReviewersUpdatedByIdentity": "1",
        }
        t = system(tid, at, "ReviewersUpdate", props, by)
        t["identities"]["2"] = ref(who)
        return t

    def vote(tid, at, who):
        props = {"CodeReviewVoteResult": "10", "CodeReviewVotedByIdentity": "1"}
        return system(tid, at, "VoteUpdate", props, who)

    pr = {
        **PR,
        "status": "active",
        "closedDate": None,
        # bob was picked by the author in the create dialog; dan and erin came from a policy.
        "reviewers": [
            ref(GROUP),
            ref("bob@example.org"),
            {**ref("dan@example.org"), "isRequired": True},
            {**ref("erin@example.org"), "isRequired": True},
        ],
    }
    threads = [
        reviewers(1, "2026-03-01T10:00:05Z", POLICY, "dan@example.org"),  # never votes
        reviewers(2, "2026-03-01T10:00:06Z", POLICY, "erin@example.org"),
        vote(3, "2026-03-01T12:00:00Z", "erin@example.org"),
    ]
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, pr, threads, [])

    details = conn.execute(
        "SELECT i.external_id, e.detail FROM pr_events e JOIN identities i ON i.id = e.subject_id"
        " WHERE e.kind = 'review_requested' ORDER BY i.external_id"
    ).fetchall()
    assert [tuple(d) for d in details] == [
        ("bob@example.org", "initial"),
        ("dan@example.org", "auto"),
        ("erin@example.org", "auto"),
    ]

    def speed():
        rows = conn.execute(
            "SELECT i.external_id, m.at, m.first_review_h, m.pr_state FROM m_review_speed m"
            " JOIN identities i ON i.id = m.identity_id ORDER BY i.external_id"
        )
        return [tuple(r) for r in rows]

    # dan never voted: not a request. erin voted: she keeps her timing. bob was asked by the
    # author and hasn't answered: a real, unanswered request.
    assert speed() == [
        ("bob@example.org", PR["creationDate"], None, "open"),
        ("erin@example.org", "2026-03-01T10:00:06Z", pytest.approx(2, abs=0.01), "open"),
    ]

    # The author removes dan and adds him back by hand: a real request, timed from that add.
    asked = [
        reviewers(4, "2026-03-01T14:00:00Z", "alice@example.org", "dan@example.org", "Removed"),
        reviewers(5, "2026-03-01T15:00:00Z", "alice@example.org", "dan@example.org"),
    ]
    ado.store_pr(conn, ids, 1, pr, [*threads, *asked], [])
    assert ("dan@example.org", "2026-03-01T15:00:00Z", None, "open") in speed()


def test_open_to_request_on_ado_is_draft_to_publish(conn):
    def add_reviewer(tid, at, who):
        props = {
            "CodeReviewReviewersUpdatedAddedIdentity": "2",
            "CodeReviewReviewersUpdatedByIdentity": "1",
        }
        t = system(tid, at, "ReviewersUpdate", props, "alice@example.org")
        t["identities"]["2"] = ref(who)
        return t

    def publish(tid, at, to_draft="0"):
        props = {"CodeReviewIsDraftNowSet": to_draft, "CodeReviewIsDraftUpdatedByIdentity": "1"}
        return system(tid, at, "IsDraftUpdate", props, "alice@example.org")

    active = {**PR, "status": "active", "closedDate": None, "reviewers": []}
    ids = Identities(conn, "ado")
    # 1: draft; bob added while still a draft (not notified), published 3h after it was opened.
    draft = [add_reviewer(1, "2026-03-01T10:30:00Z", "bob@example.org")]
    draft.append(publish(2, "2026-03-01T13:00:00Z"))
    ado.store_pr(conn, ids, 1, {**active, "pullRequestId": 1}, draft, [])
    # 2: created as a real PR with no reviewers at all: published at creation.
    ado.store_pr(conn, ids, 1, {**active, "pullRequestId": 2}, [], [])
    # 3: still a draft, never published.
    ado.store_pr(conn, ids, 1, {**active, "pullRequestId": 3, "isDraft": True}, [], [])
    # 4: published, back to draft, published again: the first publish counts.
    flips = [publish(1, "2026-03-01T11:00:00Z"), publish(2, "2026-03-01T12:00:00Z", "1")]
    flips.append(publish(3, "2026-03-01T15:00:00Z"))
    ado.store_pr(conn, ids, 1, {**active, "pullRequestId": 4}, flips, [])

    rows = conn.execute(
        "SELECT p.number, m.created_as_draft, m.hours FROM m_open_to_request m"
        " JOIN pull_requests p ON p.id = m.pr_id ORDER BY p.number"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (1, 1, pytest.approx(3)),
        (2, 0, 0),
        (3, 1, None),
        (4, 1, pytest.approx(1)),
    ]


def test_commits_link_to_ado_accounts_by_email(conn):
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, PR, [], [])
    commit = {
        "commitId": "s1",
        "comment": "Merged PR 42: Fix",
        "author": {"name": "Alice", "email": "ALICE@example.org", "date": "2026-03-02T10:00:00Z"},
    }
    ado.store_commit(conn, ids, 1, commit)
    assert ado.link_commit_authors(conn) == 1
    row = conn.execute("SELECT pr_number, author_id IS NOT NULL FROM commits").fetchone()
    assert tuple(row) == (42, 1)


SHA = "0123456789abcdef0123456789abcdef01234567"


def test_revert_pr_is_linked_to_the_merged_pr_with_that_title(conn):
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, {**PR, "title": "Fix login"}, [], [])
    revert = {
        **PR,
        "pullRequestId": 50,
        "title": 'Revert "Fix login"',
        "creationDate": "2026-03-03T10:00:00Z",
        "closedDate": "2026-03-03T12:00:00Z",
        "sourceRefName": "refs/heads/main-revert-from-1a2b3c4",
    }
    ado.store_pr(conn, ids, 1, revert, [], [])
    # an open PR with the same title, or one merged after the revert was opened, isn't the target
    later = {**PR, "pullRequestId": 51, "title": "Fix login", "closedDate": "2026-03-04T10:00:00Z"}
    ado.store_pr(conn, ids, 1, later, [], [])
    ado.store_pr(conn, ids, 1, {**PR, "pullRequestId": 52, "title": 'Revert "Nothing"'}, [], [])
    link_reverts(conn, [1])
    rows = conn.execute("SELECT number, reverts_pr FROM pull_requests ORDER BY number")
    assert [tuple(r) for r in rows] == [(42, None), (50, 42), (51, None), (52, None)]


def test_revert_link_follows_a_retitled_pr_and_merge_commit_titles(conn):
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, PR, [], [])  # PR 42, merged
    revert = {**PR, "pullRequestId": 50, "title": 'Revert "Merged PR 42: Fix AB#900"'}
    ado.store_pr(conn, ids, 1, revert, [], [])
    link_reverts(conn, [1])
    assert (
        conn.execute("SELECT reverts_pr FROM pull_requests WHERE number = 50").fetchone()[0] == 42
    )
    ado.store_pr(conn, ids, 1, {**revert, "title": "Restore the login fix"}, [], [])
    link_reverts(conn, [1])
    assert (
        conn.execute("SELECT reverts_pr FROM pull_requests WHERE number = 50").fetchone()[0] is None
    )


def test_revert_commit_links_the_reverted_sha(conn):
    ids = Identities(conn, "ado")
    commit = {
        "commitId": "c" * 40,
        "comment": f'Revert "Fix login"\n\nThis reverts commit {SHA}.',
        "author": {"name": "Alice", "email": "alice@example.org", "date": "2026-03-03T10:00:00Z"},
    }
    ado.store_commit(conn, ids, 1, commit)
    assert conn.execute("SELECT reverts_sha FROM commits").fetchone()[0] == SHA


class FakeClient:
    """Serves a commit list page and single-commit reads; records which paths were read.
    Single reads of commits in `fail` raise the given HTTP status."""

    def __init__(self, items, full, fail=None):
        self.items, self.full, self.fail, self.paths = items, full, fail or {}, []

    def get(self, path, params=None):
        self.paths.append(path)
        if path.endswith("/commits"):
            return {"value": self.items}, {}
        sha = path.rsplit("/", 1)[-1]
        if sha in self.fail:
            raise HttpError(f"HTTP {self.fail[sha]}", self.fail[sha])
        return {"commitId": sha, "comment": self.full}, {}


def test_truncated_revert_messages_are_read_in_full():
    full = f'Revert "Fix login"\n\nThis reverts commit {SHA}.'
    items = [
        {"commitId": "r1", "comment": 'Revert "Fix login"\n\nThis rev', "commentTruncated": True},
        {
            "commitId": "o1",
            "comment": "Long unrelated subject that got cut",
            "commentTruncated": True,
        },
        {"commitId": "o2", "comment": "Short", "commentTruncated": False},
    ]
    c = FakeClient(items, full)
    got = {
        x["commitId"]: x["comment"] for x in ado_source.list_commits(c, "P", "R1", ["main"], "s")
    }
    assert got["r1"] == full and got["o1"].endswith("got cut")
    assert [p for p in c.paths if not p.endswith("/commits")] == [
        "P/_apis/git/repositories/R1/commits/r1"
    ]


def test_a_failed_full_message_read_keeps_the_rest_of_the_branch():
    cut = 'Revert "Fix login"\n\nThis rev'
    items = [
        {"commitId": "r1", "comment": cut, "commentTruncated": True},
        {"commitId": "r2", "comment": cut, "commentTruncated": True},
        {"commitId": "o1", "comment": "Short", "commentTruncated": False},
    ]
    for status in (404, 500):
        c = FakeClient(items, f'Revert "Fix login"\n\nThis reverts commit {SHA}.', {"r1": status})
        got = {
            x["commitId"]: x["comment"]
            for x in ado_source.list_commits(c, "P", "R1", ["main"], "s")
        }
        assert got["r1"] == cut and SHA in got["r2"] and got["o1"] == "Short"


def test_work_item_closed_and_activated_dates(conn):
    ids = Identities(conn, "ado")
    item = {
        "id": 900,
        "fields": {
            "System.TeamProject": "P",
            "System.WorkItemType": "User Story",
            "System.State": "Done",
            "System.CreatedDate": "2026-02-01T00:00:00Z",
            "System.CreatedBy": ref("alice@example.org"),
            "Microsoft.VSTS.Common.ActivatedDate": "2026-02-10T00:00:00Z",
            "Microsoft.VSTS.Common.StateChangeDate": "2026-03-01T00:00:00Z",
        },
    }
    ado.store_work_item(conn, ids, item, "completed")
    row = conn.execute("SELECT key, is_closed, activated_at, closed_at FROM work_items").fetchone()
    assert tuple(row) == ("ado:900", 1, "2026-02-10T00:00:00Z", "2026-03-01T00:00:00Z")


def test_removed_work_item_is_credited_to_whoever_removed_it(conn):
    ids = Identities(conn, "ado")
    item = {
        "id": 901,
        "fields": {
            "System.TeamProject": "P",
            "System.WorkItemType": "Bug",
            "System.State": "Removed",
            "System.CreatedDate": "2026-02-01T00:00:00Z",
            "System.CreatedBy": ref("alice@example.org"),
            "System.AssignedTo": ref("carol@example.org"),
            "Microsoft.VSTS.Common.StateChangeDate": "2026-03-05T00:00:00Z",
        },
    }

    def change(state, who, at):
        return {
            "revisedBy": ref(who),
            "fields": {"System.State": {"newValue": state}, "System.ChangedDate": {"newValue": at}},
        }

    changes = [
        change("Removed", "dan@example.org", "2026-03-01T00:00:00Z"),
        change("New", "alice@example.org", "2026-03-02T00:00:00Z"),
        change("Removed", "bob@example.org", "2026-03-05T00:00:00Z"),  # the last removal counts
    ]
    ado.store_work_item(conn, ids, item, "removed", changes)
    rows = conn.execute(
        "SELECT kind, i.external_id, at FROM m_contributions m JOIN identities i"
        " ON i.id = m.identity_id WHERE kind LIKE 'item_%' ORDER BY kind"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("item_created", "alice@example.org", "2026-02-01T00:00:00Z"),
        ("item_triaged", "bob@example.org", "2026-03-05T00:00:00Z"),
    ]


def test_backfill_defaults_to_the_last_full_backfill_date(conn):
    assert last_backfill_since(conn, "ado")[1] == "default"
    for since, scope, status in [
        ("2026-02-01", None, "ok"),
        ("2025-06-01", "one-repo", "ok"),  # scoped runs don't move the default
        ("2025-01-01", None, "failed"),  # nor do failed ones
    ]:
        run = db.start_run(conn, "ado", "backfill", since=since, scope=scope)
        db.finish_run(conn, run, status, {})
    assert last_backfill_since(conn, "ado") == ("2026-02-01", "last backfill")
    assert last_backfill_since(conn, "gh")[1] == "default"


def test_landing_branches_are_default_plus_merged_pr_targets(conn):
    from devperf.commands.data import landing_branches

    ids = Identities(conn, "ado")
    for n, (status, target) in enumerate(
        [("completed", "dev"), ("completed", "dev"), ("completed", "main"), ("active", "wip")]
    ):
        pr = {**PR, "pullRequestId": n, "status": status, "targetRefName": f"refs/heads/{target}"}
        ado.store_pr(conn, ids, 1, pr, [], [])
    assert landing_branches(conn, 1, "main") == ["main", "dev"]
    assert landing_branches(conn, 1, None) == ["dev", "main"]


# 🌿 Squash merges: a squash-merged PR's own commits count instead of the one squash commit.


def ado_commit(sha, who, comment="work"):
    at = "2026-03-01T12:00:00Z"
    return {
        "commitId": sha,
        "comment": comment,
        "author": {"name": who, "email": f"{who.upper()}@example.org", "date": at},
        "committer": {"name": who, "email": f"{who}@example.org", "date": at},
    }


def completed(strategy, merge_sha):
    return {
        **PR,
        "completionOptions": {"mergeStrategy": strategy},
        "lastMergeCommit": {"commitId": merge_sha},
    }


OWN = [ado_commit("c1", "alice"), ado_commit("c2", "alice"), ado_commit("c3", "bob")]


def test_merge_strategy_reads_completion_options():
    assert ado.merge_strategy(completed("squash", "S")) == "squash"
    assert ado.merge_strategy({**PR, "completionOptions": {"squashMerge": True}}) == "squash"
    assert ado.merge_strategy(completed("noFastForward", "M")) == "noFastForward"
    assert ado.merge_strategy({**completed("squash", "S"), "status": "active"}) is None


def test_squash_pr_keeps_its_own_commits_linked_by_email(conn):
    ids = Identities(conn, "ado")
    for _ in range(2):  # idempotent
        ado.store_pr(conn, ids, 1, completed("squash", "S"), [], [], commits=OWN)
    pr = conn.execute("SELECT merge_sha, merge_strategy FROM pull_requests").fetchone()
    assert tuple(pr) == ("S", "squash")
    assert ado.link_commit_authors(conn) == 3  # alice opened the PR, bob completed it
    own = conn.execute(
        "SELECT c.sha, c.author_email, i.external_id FROM pr_commits c"
        " JOIN identities i ON i.id = c.author_id ORDER BY c.sha"
    )
    assert [tuple(r) for r in own] == [
        ("c1", "alice@example.org", "alice@example.org"),
        ("c2", "alice@example.org", "alice@example.org"),
        ("c3", "bob@example.org", "bob@example.org"),
    ]


def test_roster_attributes_squash_pr_commits_by_email(conn):
    from devperf import roster

    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, completed("squash", "S"), [], [], commits=OWN)
    conn.execute("INSERT INTO people (id, handle, name, created_at) VALUES (1, 'bob', 'Bob', 'x')")
    conn.execute("INSERT INTO identities (source, external_id, person_id) VALUES ('gh', 'b0', 1)")
    conn.execute("INSERT INTO person_emails (person_id, email) VALUES (1, 'bob@example.org')")
    emails = {r["author_email"] for r in roster.unlinked_commit_emails(conn, 10)}
    assert emails == {"alice@example.org", "bob@example.org"}
    assert roster.link_commits(conn) == 1
    linked = "SELECT i.external_id FROM pr_commits c JOIN identities i ON i.id = c.author_id"
    assert [r[0] for r in conn.execute(linked)] == ["b0"]
    ado.store_pr(conn, ids, 1, completed("squash", "S"), [], [], commits=OWN)  # a re-pull keeps it
    assert [r[0] for r in conn.execute(linked)] == ["b0"]


# 📊 Commit credit (m_contributions)


def commit_credit(conn):
    ado.link_commit_authors(conn)
    rows = conn.execute(
        "SELECT i.external_id, COUNT(*) FROM m_contributions m JOIN identities i"
        " ON i.id = m.identity_id WHERE kind = 'commit' GROUP BY 1 ORDER BY 1"
    )
    return {r[0]: r[1] for r in rows}


def test_squash_pr_credits_its_three_commits_not_the_squash_commit(conn):
    ids = Identities(conn, "ado")
    for _ in range(2):  # re-ingesting the PR and its commits changes nothing
        ado.store_pr(conn, ids, 1, completed("squash", "S"), [], [], commits=OWN)
        ado.store_commit(conn, ids, 1, ado_commit("S", "alice", "Merged PR 42: Fix"))
    assert commit_credit(conn) == {"alice@example.org": 2, "bob@example.org": 1}
    assert conn.execute("SELECT COUNT(*) FROM pr_commits").fetchone()[0] == 3


def test_merge_commit_pr_is_unchanged(conn):
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, completed("noFastForward", "M"), [], [])
    for c in [*OWN, ado_commit("M", "carol", "Merged PR 42: Fix")]:
        ado.store_commit(conn, ids, 1, c)
    assert commit_credit(conn) == {"alice@example.org": 2, "bob@example.org": 1}


def test_rebase_merged_pr_is_not_double_counted(conn):
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, completed("rebase", "r3"), [], [])
    for sha, who in [("r1", "alice"), ("r2", "alice"), ("r3", "bob")]:
        ado.store_commit(conn, ids, 1, ado_commit(sha, who))
    assert commit_credit(conn) == {"alice@example.org": 2, "bob@example.org": 1}


def test_squash_pr_commits_already_landed_count_once(conn):
    ids = Identities(conn, "ado")
    # e.g. a release PR squashed from dev: its commits already landed on dev.
    ado.store_pr(conn, ids, 1, completed("squash", "S"), [], [], commits=OWN)
    for c in [*OWN, ado_commit("S", "alice", "Merged PR 42: Release")]:
        ado.store_commit(conn, ids, 1, c)
    assert commit_credit(conn) == {"alice@example.org": 2, "bob@example.org": 1}


def evaluation(eid, name, status, started, completed=None, blocking=True, build_id=None):
    type_id = ado.BUILD_POLICY if name == "Build" else "fa4e907d-c16b-4a4c-9dfa-4916e5d171ab"
    return {
        "evaluationId": eid,
        "artifactId": "vstfs:///CodeReview/CodeReviewId/p1/42",
        "status": status,
        "startedDate": started,
        "completedDate": completed,
        "configuration": {
            "id": 7,
            "isBlocking": blocking,
            "isEnabled": True,
            "type": {"id": type_id, "displayName": name},
            "settings": {"buildDefinitionId": 3} if name == "Build" else {},
        },
        "context": {"buildId": build_id} if build_id else {},
    }


POLICIES = [
    evaluation(
        "e1", "Build", "approved", "2026-03-01T10:00:00Z", "2026-03-02T09:40:00Z", build_id=501
    ),
    evaluation("e2", "Comment requirements", "approved", "2026-03-01T13:00:00Z", "x"),
    evaluation("e3", "Work item linking", "rejected", "2026-03-01T10:00:00Z", blocking=False),
]


def test_store_pr_keeps_policy_evaluations_and_marks_checks_known(conn):
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, PR, THREADS, [], POLICIES)
    ado.store_pr(conn, ids, 1, PR, THREADS, [], POLICIES)  # idempotent
    rows = conn.execute(
        "SELECT type, is_build, is_blocking, status, build_id, definition_id FROM pr_policies"
        " ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("Build", 1, 1, "approved", "501", 3),
        ("Comment requirements", 0, 1, "approved", None, None),
        ("Work item linking", 0, 0, "rejected", None, None),
    ]
    assert conn.execute("SELECT checks_fetched FROM pull_requests").fetchone()[0] == 1
    ado.store_pr(conn, ids, 1, PR, THREADS, [])  # not read this time: keep what we had
    assert conn.execute("SELECT checks_fetched FROM pull_requests").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM pr_policies").fetchone()[0] == 3
    ado.store_pr(conn, ids, 1, PR, THREADS, [], [])  # read, and none apply
    assert conn.execute("SELECT COUNT(*) FROM pr_policies").fetchone()[0] == 0


class RoutedClient:
    """Answers GETs by path suffix; an HttpError value is raised. Records every call."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        for suffix, answer in self.answers.items():
            if path.endswith(suffix):
                if callable(answer):
                    answer = answer(params or {})
                if isinstance(answer, HttpError):
                    raise answer
                return answer
        raise AssertionError(f"unexpected GET {path}")


DETAIL = {"/threads": ({"value": THREADS}, {}), "/workitems": ({"value": [{"id": "900"}]}, {})}
WITH_PROJECT = {**PR, "repository": {**PR["repository"], "project": {"id": "p1"}}}


def test_policy_errors_are_reported_and_keep_what_was_stored(conn):
    ok = RoutedClient(
        {
            **DETAIL,
            "/policy/evaluations": ({"value": POLICIES}, {}),
            "/commits": ({"value": OWN}, {}),
        }
    )
    pr, threads, links, policies, commits, errs = fetch_pr(ok, "P", WITH_PROJECT)
    assert (len(threads), links, len(policies), len(commits), errs) == (
        len(THREADS),
        ["900"],
        3,
        3,
        [],
    )
    artifact = ok.calls[-1][1]["artifactId"]
    assert artifact == "vstfs:///CodeReview/CodeReviewId/p1/42"
    ids = Identities(conn, "ado")
    ado.store_pr(conn, ids, 1, pr, threads, links, policies, commits=commits)
    assert conn.execute("SELECT first_commit_at FROM pull_requests").fetchone()[0] == (
        "2026-03-01T12:00:00Z"
    )
    assert conn.execute("SELECT COUNT(*) FROM pr_commits").fetchone()[0] == 0  # not squashed

    down = RoutedClient(
        {
            **DETAIL,
            "/policy/evaluations": HttpError("503 GET x", 503),
            "/commits": HttpError("503 GET c", 503),
        }
    )
    pr, threads, links, policies, commits, errs = fetch_pr(down, "P", WITH_PROJECT)
    assert threads and policies is None and commits is None
    assert errs == ["P PR 42 commits: 503 GET c", "P PR 42 policies: 503 GET x"]
    ado.store_pr(conn, ids, 1, pr, threads, links, policies, commits=commits)
    row = conn.execute("SELECT checks_fetched, first_commit_at FROM pull_requests").fetchone()
    assert tuple(row) == (1, "2026-03-01T12:00:00Z")
    assert conn.execute("SELECT COUNT(*) FROM pr_policies").fetchone()[0] == 3

    broken = RoutedClient({"/threads": HttpError("500 GET y", 500)})
    _, threads, _, _, _, errs = fetch_pr(broken, "P", WITH_PROJECT)
    assert threads is None and errs == ["P PR 42: 500 GET y"]


def test_open_prs_skip_the_policy_and_commits_calls():
    c = RoutedClient(DETAIL)
    _, _, _, policies, commits, errs = fetch_pr(c, "P", {**WITH_PROJECT, "status": "active"})
    assert policies is None and commits is None and errs == []
    assert not any("policy" in path or path.endswith("/commits") for path, _ in c.calls)


def test_completed_prs_fetch_commits_and_squash_skips_pr_on_commit_error():
    squashed = {**WITH_PROJECT, "completionOptions": {"mergeStrategy": "squash"}}
    policies = {"/policy/evaluations": ({"value": []}, {})}
    c = RoutedClient({**DETAIL, **policies, "/commits": ({"value": OWN}, {})})
    _, threads, _, _, commits, errs = fetch_pr(c, "P", squashed)
    assert threads and [x["commitId"] for x in commits] == ["c1", "c2", "c3"] and errs == []
    # non-squash completed PRs also fetch commits (for first_commit_at), without skipping on error
    c = RoutedClient({**DETAIL, **policies, "/commits": ({"value": OWN}, {})})
    _, threads, _, _, commits, errs = fetch_pr(c, "P", WITH_PROJECT)
    assert threads and len(commits) == 3 and errs == []
    down = RoutedClient({**DETAIL, **policies, "/commits": HttpError("503 GET z", 503)})
    _, threads, _, _, _, errs = fetch_pr(down, "P", squashed)
    assert threads is None and errs == ["P PR 42: 503 GET z"]
    _, threads, _, _, commits, errs = fetch_pr(down, "P", WITH_PROJECT)
    assert threads and commits is None and errs == ["P PR 42 commits: 503 GET z"]


def build(bid, number=42, repo="R1", **over):
    return {
        "id": bid,
        "buildNumber": f"20260302.{bid}",
        "status": "completed",
        "result": "succeeded",
        "reason": "pullRequest",
        "queueTime": "2026-03-02T09:00:00Z",
        "startTime": "2026-03-02T09:05:00Z",
        "finishTime": "2026-03-02T09:40:00Z",
        "sourceBranch": f"refs/pull/{number}/merge",
        "triggerInfo": {"pr.number": str(number), "pr.sourceBranch": "refs/heads/feat"},
        "definition": {"id": 3, "name": "ci"},
        "repository": {"id": repo, "type": "TfsGit"},
        **over,
    }


def test_pr_pipeline_runs_map_to_their_pr_and_upsert(conn):
    assert ado.build_pr(build(1)) == ("R1", 42)
    assert ado.build_pr(build(2, triggerInfo={})) == ("R1", 42)  # from refs/pull/42/merge
    assert ado.build_pr(build(3, repository={"id": "acme/x", "type": "GitHub"})) is None
    assert ado.build_pr(build(4, triggerInfo={}, sourceBranch="refs/heads/main")) is None
    # YAML kept in another repo: `repository` is the YAML repo, the PR's is the trigger repo
    shared = build(
        5,
        repository={"id": "YAML", "type": "TfsGit"},
        triggerInfo={
            "pr.number": "42",
            "pr.triggerRepository": "R1",
            "pr.triggerRepository.Type": "TfsGit",
        },
    )
    assert ado.build_pr(shared) == ("R1", 42)
    gh_pr = build(6, triggerInfo={"pr.number": "7", "pr.triggerRepository.Type": "GitHub"})
    assert ado.build_pr(gh_pr) is None
    ado.store_build(conn, 1, 42, build(501, result="failed"))
    ado.store_build(conn, 1, 42, build(501))  # re-pulled: updated, not duplicated
    rows = conn.execute(
        "SELECT external_id, pr_number, definition, result, queued_at, finished_at FROM pr_builds"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("501", 42, "ci", "succeeded", "2026-03-02T09:00:00Z", "2026-03-02T09:40:00Z")
    ]


def test_pr_builds_follow_the_continuation_token():
    from devperf.sources import ado as source

    def page(params):
        if params.get("continuationToken") == "t2":
            return {"value": [build(3)]}, {}  # no token: last page
        return {"value": [build(1), build(2)]}, {"x-ms-continuationtoken": "t2"}

    c = RoutedClient({"/_apis/build/builds": page})
    pages = []
    runs = list(source.list_pr_builds(c, "P", "2026-03-01T00:00:00Z", lambda k, v: pages.append(k)))
    assert [b["id"] for b in runs] == [1, 2, 3]
    assert pages == ["builds-000000", "builds-000001"]
    first, second = (params for _, params in c.calls)
    assert "continuationToken" not in first and second["continuationToken"] == "t2"
    for params in (first, second):
        assert params["reasonFilter"] == "pullRequest"
        assert (params["queryOrder"], params["minTime"]) == (
            "finishTimeAscending",
            "2026-03-01T00:00:00Z",
        )
