import os
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from devperf import db, metrics
from devperf.metrics import Filters, Period

DAY = "2026-03-02T"


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    c.executescript(
        f"""
        INSERT INTO repos (id, source, org, name, full_name, external_id, first_seen_at,
                           last_seen_at)
        VALUES (1, 'gh', 'o', 'r', 'o/r', 'R1', '2026-01-01', '2026-01-01');
        INSERT INTO people (id, handle, name, team, created_at) VALUES
            (1, 'ann', 'Ann', 't1', '2026-01-01'), (2, 'bob', 'Bob', 't1', '2026-01-01'),
            (3, 'cy', 'Cy', 't2', '2026-01-01');
        -- ann has two accounts (11, 12); 12 approving her PR is still a self-review
        INSERT INTO identities (id, person_id, source, external_id, is_bot) VALUES
            (11, 1, 'gh', 'ann', 0), (12, 1, 'gh', 'ann-alt', 0), (21, 2, 'gh', 'bob', 0),
            (31, 3, 'gh', 'cy', 0);
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   is_draft, created_as_draft, created_at, merged_at,
                                   fetched_at) VALUES
            (1, 'gh', 1, 1, 'P1', 11, 'merged', 0, 0, '{DAY}00:00:00Z', '{DAY}08:00:00Z', 'x'),
            (2, 'gh', 1, 2, 'P2', 11, 'merged', 0, 0, '{DAY}00:00:00Z', '{DAY}10:00:00Z', 'x');
        INSERT INTO pr_events (pr_id, kind, at, actor_id, subject_id, detail) VALUES
            (1, 'review_requested', '{DAY}00:00:00Z', 11, 21, 'initial'),
            (1, 'review_requested', '{DAY}00:30:00Z', 31, 31, 'joined'),
            (1, 'committed', '{DAY}05:00:00Z', 11, NULL, NULL);
        INSERT INTO reviews (pr_id, reviewer_id, state, submitted_at, has_body, comment_count)
        VALUES
            (1, 12, 'approved', '{DAY}01:00:00Z', 0, 0),
            (1, 21, 'changes_requested', '{DAY}02:00:00Z', 1, 2),
            (1, 21, 'approved', '{DAY}06:00:00Z', 0, 0);
        INSERT INTO commits (source, repo_id, sha, author_id, authored_at, pr_number) VALUES
            ('gh', 1, 'a', 11, '{DAY}03:00:00Z', NULL),
            ('gh', 1, 'b', 11, '{DAY}08:00:00Z', 1);
        INSERT INTO work_items (id, source, key, repo_id, number, is_closed, created_at,
                                activated_at, fetched_at) VALUES
            (1, 'gh', 'gh:o/r#5', 1, 5, 0, '{DAY}12:00:00Z', NULL, 'x');
        INSERT INTO pr_links (pr_id, target_key, kind) VALUES (2, 'gh:o/r#5', 'closes');
        """
    )
    return c


def test_merge_time_splits_phases_and_attributes_the_wait(conn):
    rows = {r["pr_id"]: r for r in conn.execute("SELECT * FROM m_merge_time")}
    reviewed = rows[1]
    # self-approval at 1h ignored → bob first reviews at 2h; push at 5h; approve 6h; merge 8h
    assert reviewed["wait_review_h"] == pytest.approx(2)
    assert reviewed["on_author_h"] == pytest.approx(3)
    assert reviewed["rereview_h"] == pytest.approx(1)
    assert reviewed["approved_to_merge_h"] == pytest.approx(2)
    assert reviewed["stalled_in"] == "on_author" and reviewed["unreviewed"] == 0
    unreviewed = rows[2]
    assert unreviewed["no_review_h"] == pytest.approx(10) and unreviewed["unreviewed"] == 1
    for r in rows.values():
        phases = sum(r[c] for c, _, _ in metrics.PHASES)
        assert phases == pytest.approx(r["total_h"])


def test_merge_time_splits_ado_approved_to_merge_into_ci_policy_and_people(conn):
    conn.executescript(
        f"""
        INSERT INTO repos (id, source, org, project, name, full_name, external_id,
                           first_seen_at, last_seen_at)
        VALUES (2, 'ado', 'Acme', 'P', 'r', 'P/r', 'R2', '2026-01-01', '2026-01-01');
        INSERT INTO identities (id, person_id, source, external_id, is_bot) VALUES
            (13, 1, 'ado', 'ann@example.org', 0), (22, 2, 'ado', 'bob@example.org', 0);
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   created_at, merged_at, checks_fetched, fetched_at) VALUES
            (3, 'ado', 2, 30, '30', 13, 'merged', '{DAY}00:00:00Z', '{DAY}10:00:00Z', 1, 'x'),
            (4, 'ado', 2, 40, '40', 13, 'merged', '{DAY}00:00:00Z', '{DAY}10:00:00Z', 0, 'x'),
            (5, 'ado', 2, 50, '50', 13, 'merged', '{DAY}00:00:00Z', '{DAY}10:00:00Z', 1, 'x');
        INSERT INTO reviews (pr_id, reviewer_id, state, submitted_at) VALUES
            (3, 22, 'approved', '{DAY}02:00:00Z'), (4, 22, 'approved', '{DAY}02:00:00Z'),
            (5, 22, 'approved', '{DAY}02:00:00Z');
        INSERT INTO pr_builds (source, external_id, repo_id, pr_number, definition_id,
                               queued_at, started_at, finished_at, fetched_at) VALUES
            -- PR 30: runs 01-03 and 02:30-04 overlap → CI 02-04 inside the approved window
            ('ado', '901', 2, 30, 3, '{DAY}01:00:00Z', '{DAY}01:05:00Z', '{DAY}03:00:00Z', 'x'),
            ('ado', '902', 2, 30, 3, '{DAY}02:30:00Z', '{DAY}02:45:00Z', '{DAY}04:00:00Z', 'x'),
            ('ado', '903', 2, 30, 3, '{DAY}11:00:00Z', NULL, NULL, 'x'),  -- after merge
            -- an optional pipeline (no required build policy for it) isn't CI
            ('ado', '906', 2, 30, 4, '{DAY}07:00:00Z', NULL, '{DAY}07:30:00Z', 'x'),
            -- PR 40 isn't split, so its run doesn't matter; PR 50's never finished
            ('ado', '904', 2, 40, 3, '{DAY}03:00:00Z', NULL, '{DAY}04:00:00Z', 'x'),
            ('ado', '905', 2, 50, 3, NULL, '{DAY}09:00:00Z', NULL, 'x');
        INSERT INTO pr_policies (pr_id, type, is_build, is_blocking, status, started_at,
                                 completed_at, build_id, definition_id) VALUES
            -- a build policy whose run we have counts as that run (902), not 00-09
            (3, 'Build', 1, 1, 'approved', '{DAY}00:00:00Z', '{DAY}09:00:00Z', '902', 3),
            -- one whose run we don't have counts its own span: CI 06:00-06:30
            (3, 'Build', 1, 1, 'approved', '{DAY}06:00:00Z', '{DAY}06:30:00Z', '999', 3),
            (3, 'Build', 1, 0, 'approved', '{DAY}07:00:00Z', '{DAY}07:30:00Z', '906', 4),
            (5, 'Build', 1, 1, 'approved', '{DAY}09:00:00Z', NULL, '905', 3),
            -- policy 00-05 overlaps CI until 04 → policy 04-05
            (3, 'Comment requirements', 0, 1, 'approved', '{DAY}00:00:00Z', '{DAY}05:00:00Z',
             NULL, NULL),
            -- rejected at merge = bypassed: pending 08 → merge
            (3, 'Required reviewers', 0, 1, 'rejected', '{DAY}08:00:00Z', '{DAY}08:01:00Z',
             NULL, NULL),
            (3, 'Work item linking', 0, 0, 'rejected', '{DAY}00:00:00Z', NULL, NULL, NULL),
            (3, 'Status', 0, 1, 'notApplicable', '{DAY}00:00:00Z', NULL, NULL, NULL);
        """
    )
    rows = {r["pr_id"]: r for r in conn.execute("SELECT * FROM m_merge_time")}
    split = rows[3]
    assert split["ci_h"] == pytest.approx(2.5)
    assert split["policy_h"] == pytest.approx(3)
    assert split["merge_wait_h"] == pytest.approx(2.5)
    assert split["approved_to_merge_h"] == pytest.approx(0)
    assert split["stalled_in"] == "policy"
    unsplit = rows[4]  # policies never pulled: the wait stays whole
    assert unsplit["approved_to_merge_h"] == pytest.approx(8)
    assert unsplit["ci_h"] == unsplit["policy_h"] == unsplit["merge_wait_h"] == 0
    running = rows[5]  # a run with no finish is in flight until merge
    assert (running["ci_h"], running["merge_wait_h"]) == (pytest.approx(1), pytest.approx(7))
    assert rows[1]["approved_to_merge_h"] == pytest.approx(2) and rows[1]["ci_h"] == 0  # 🐙
    for r in rows.values():
        assert min(r[c] for c, _, _ in metrics.PHASES) >= 0
        assert sum(r[c] for c, _, _ in metrics.PHASES) == pytest.approx(r["total_h"])
    rep = metrics.merge_time(conn, Filters(source="ado"), "total", "person")
    names = [c.name for c in rep.cols]
    assert {"CI", "policy", "→merge", "appr→merge"} <= set(names)
    (row,) = rep.rows
    assert row[names.index("CI")] == pytest.approx(3.5 / 30)  # 2.5h + 1h of 30h merged time


def test_bypassed_required_build_is_ci_until_merge_whether_or_not_its_run_was_pulled(conn):
    conn.executescript(
        f"""
        INSERT INTO repos (id, source, org, project, name, full_name, external_id,
                           first_seen_at, last_seen_at)
        VALUES (2, 'ado', 'Acme', 'P', 'r', 'P/r', 'R2', '2026-01-01', '2026-01-01');
        INSERT INTO identities (id, person_id, source, external_id, is_bot) VALUES
            (13, 1, 'ado', 'ann@example.org', 0), (22, 2, 'ado', 'bob@example.org', 0);
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   created_at, merged_at, checks_fetched, fetched_at) VALUES
            (3, 'ado', 2, 30, '30', 13, 'merged', '{DAY}00:00:00Z', '{DAY}10:00:00Z', 1, 'x'),
            (4, 'ado', 2, 40, '40', 13, 'merged', '{DAY}00:00:00Z', '{DAY}10:00:00Z', 1, 'x');
        INSERT INTO reviews (pr_id, reviewer_id, state, submitted_at) VALUES
            (3, 22, 'approved', '{DAY}02:00:00Z'), (4, 22, 'approved', '{DAY}02:00:00Z');
        -- the build fails at 03:00 and both PRs merge past it at 10:00; only PR 30's run is pulled
        INSERT INTO pr_builds (source, external_id, repo_id, pr_number, definition_id, queued_at,
                               finished_at, result, fetched_at)
        VALUES ('ado', '901', 2, 30, 3, '{DAY}02:00:00Z', '{DAY}03:00:00Z', 'failed', 'x');
        INSERT INTO pr_policies (pr_id, type, is_build, is_blocking, status, started_at,
                                 completed_at, build_id, definition_id) VALUES
            (3, 'Build', 1, 1, 'rejected', '{DAY}02:00:00Z', '{DAY}03:00:00Z', '901', 3),
            (4, 'Build', 1, 1, 'rejected', '{DAY}02:00:00Z', '{DAY}03:00:00Z', '902', 3);
        """
    )
    rows = {r["pr_id"]: r for r in conn.execute("SELECT * FROM m_merge_time WHERE pr_id > 2")}
    for r in rows.values():
        assert (r["ci_h"], r["merge_wait_h"]) == (pytest.approx(8), pytest.approx(0))


def test_review_speed_ignores_self_added_and_self_reviews(conn):
    rows = conn.execute("SELECT person_id, first_review_h FROM m_review_speed").fetchall()
    assert [tuple(r) for r in rows] == [(2, pytest.approx(2))]


def test_contributions_skip_self_reviews_and_pr_merge_commits(conn):
    kinds = dict(
        conn.execute(
            "SELECT kind || ':' || person_id, COUNT(*) FROM m_contributions GROUP BY 1"
        ).fetchall()
    )
    assert kinds["commit:1"] == 1
    assert kinds["review:2"] == 2 and "review:1" not in kinds


def test_issue_closed_as_not_planned_is_triage_credited_to_the_closer(conn):
    conn.execute(
        "INSERT INTO work_items (source, key, repo_id, number, state, state_category, is_closed,"
        " assignee_id, closed_by_id, created_at, closed_at, fetched_at) VALUES"
        " ('gh', 'gh:o/r#6', 1, 6, 'closed:not_planned', 'removed', 1, 31, 21,"
        f" '{DAY}00:00:00Z', '{DAY}09:00:00Z', 'x')"
    )
    rows = conn.execute(
        "SELECT kind, person_id FROM m_contributions WHERE kind IN ('item_closed', 'item_triaged')"
    ).fetchall()
    assert [tuple(r) for r in rows] == [("item_triaged", 2)]
    conn.execute(
        "INSERT INTO person_status (person_id, status, effective_from, recorded_at)"
        " VALUES (2, 'active', '2026-01-01', 'x')"
    )
    (bob,) = metrics.stack_rank(conn, Filters(), "month")
    assert bob.values["work_items_closed"] == 1  # 🧹 triage counts as closing in the rank


def test_contributions_total_column_is_the_default_sort_per_person(conn):
    rep = metrics.contributions(conn, Filters(), "total", "person")
    assert all(r[-1] == sum(r[3:-1]) for r in rep.rows)
    ranked = metrics.sort_report(metrics.squeeze(rep), rep.default_sort)
    totals = [r[-1] for r in ranked.rows]
    assert totals == sorted(totals, reverse=True)
    assert metrics.contributions(conn, Filters(), "total", "all").default_sort is None


def test_ticket_linked_after_the_pr_is_retro_and_excluded_from_medians(conn):
    rep = metrics.ticket_to_pr(conn, Filters(), "total", "person")
    assert rep.rows == [["total", "ann", 1, None, None, 1]]


def test_report_filters_by_team_and_period(conn, monkeypatch):
    rep = metrics.reviews(conn, Filters(team="t1"), "month", "person")
    assert rep.rows == [["2026-03", "bob", 2, 1, 0.5, 0, 0]]
    assert not metrics.reviews(conn, Filters(team="t2"), "month", "person").rows
    monkeypatch.setenv("DEVPERF_TRACKING_START", "2026-03-01")
    assert Filters(period=Period.baseline).window() == ("2026-01-01", "2026-03-01")
    assert metrics.contributions(conn, Filters(period=Period.tracked), "total", "all").rows
    assert not metrics.contributions(conn, Filters(period=Period.baseline), "total", "all").rows


def test_percentiles_share_ties_and_respect_direction():
    assert metrics.percentiles({"a": 1, "b": 2, "c": 2, "d": None}, higher=True) == {
        "a": 0.0,
        "b": 75.0,
        "c": 75.0,
        "d": None,
    }
    assert metrics.percentiles({"a": 1.0, "b": 5.0}, higher=False) == {"a": 100.0, "b": 0.0}


def test_zscores_flip_slow_log_scale_and_cap():
    z = metrics.zscores({"a": 0.0, "b": 1.0, "c": 1000.0, "d": None}, higher=False, log=True)
    assert z["a"] > z["b"] > z["c"] and z["d"] is None  # faster is better, None stays None
    many = {str(i): 0.0 for i in range(20)} | {"x": 100.0}
    assert metrics.zscores(many, higher=True, log=False)["x"] == metrics.Z_CAP
    assert metrics.zscores({"a": 3, "b": 3}, higher=True, log=False) == {"a": 0.0, "b": 0.0}


def test_normalize_centers_on_one_with_the_configured_spread(monkeypatch):
    monkeypatch.setenv("DEVPERF_SCORE_SPREAD", "0.15")
    out = metrics.normalize({"a": -2.0, "b": 0.0, "c": 2.0, "d": None})
    assert out["b"] == pytest.approx(1.0) and out["d"] is None
    assert out["c"] - out["b"] == pytest.approx(0.15 * 2 / (8 / 3) ** 0.5)  # z of c × spread
    assert metrics.normalize({"a": 0.5}) == {"a": 1.0}


def test_level_targets_are_dated_history(conn):
    from devperf import roster

    roster.set_period(conn, "level_targets", 1, {"target": 0.95}, "2026-06-01")
    assert metrics.level_targets(conn, "2026-06-01")[1] == 0.90
    assert metrics.level_targets(conn, "2026-06-02") == {1: 0.95, 2: 1.00, 3: 1.10}


def test_stack_rank_cohort_is_active_rostered_people(conn):
    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, recorded_at) VALUES
            (1, 'active', '2026-01-01', 'x'), (2, 'active', '2026-01-01', 'x'),
            (3, 'departed', '2026-01-01', 'x');
        INSERT INTO person_role (person_id, title, level, effective_from, recorded_at) VALUES
            (1, 'E I', 1, '2026-01-01', 'x'), (2, 'E II', 2, '2026-01-01', 'x');
        """
    )
    rows = {r.handle: r for r in metrics.stack_rank(conn, Filters(), "month")}
    assert set(rows) == {"ann", "bob"}  # cy departed → not ranked
    ann, bob = rows["ann"], rows["bob"]
    assert (ann.level, bob.level) == (1, 2)
    # bob did reviews, ann authored; ann has no review-speed data → left out of her mean
    assert bob.pcts["reviews_given"] == 100 and ann.pcts["reviews_given"] == 0
    assert ann.pcts["review_speed"] is None and bob.pcts["review_speed"] == 50
    assert ann.values["commit_to_merge"] == pytest.approx(9)  # median of 8h and 10h
    assert ann.values["commit_to_pr"] is None  # no first_commit_at recorded on fixture PRs
    assert ann.values["draft_rate"] == 0.0
    # weighted mean of the percentiles she has; missing ones drop out
    got = [(p, metrics.WEIGHTS[k]) for k, p in ann.pcts.items() if p is not None]
    assert ann.pct_score == pytest.approx(sum(p * w for p, w in got) / sum(w for _, w in got))
    # bob merged nothing: nothing to rate for 📝, ⏪ or 🔁 (missing, not 0 or 100)
    assert bob.values["draft_rate"] is None
    assert bob.values["revert_rate"] is None and bob.pcts["pushback_rate"] is None
    assert (ann.target, bob.target) == (0.90, 1.00)  # seeded level targets
    assert ann.vs_target == pytest.approx(ann.score - 0.90)
    assert ann.score + bob.score == pytest.approx(2.0)  # centered on 1.00


def test_rank_cli_combines_months_per_person_by_default(conn, monkeypatch):
    import csv
    import io

    from typer.testing import CliRunner

    from devperf.cli import app
    from devperf.commands import report

    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, recorded_at) VALUES
            (1, 'active', '2026-01-01', 'x'), (2, 'active', '2026-01-01', 'x');
        INSERT INTO commits (source, repo_id, sha, author_id, authored_at) VALUES
            ('gh', 1, 'c', 11, '2026-04-02T03:00:00Z');
        """
    )
    monkeypatch.setattr(report, "open_db", lambda: conn)
    runner = CliRunner()
    total = runner.invoke(app, ["report", "rank", "--format", "csv"])
    monthly = runner.invoke(app, ["report", "rank", "--by", "month", "--format", "csv"])
    assert total.exit_code == monthly.exit_code == 0
    total_rows = list(csv.DictReader(io.StringIO(total.output)))
    monthly_rows = list(csv.DictReader(io.StringIO(monthly.output)))
    assert {r["person"] for r in total_rows} == {"ann", "bob"}
    assert len(total_rows) == 2
    assert {r["period"] for r in monthly_rows} == {"2026-03", "2026-04"}


def test_rank_timeline_keeps_cohort_and_missing_periods(conn):
    conn.executescript(
        """
        INSERT INTO person_status
            (person_id, status, effective_from, effective_to, recorded_at) VALUES
            (1, 'active', '2026-01-01', NULL, 'x'),
            (2, 'active', '2026-01-01', '2026-03-23', 'x'),
            (2, 'ooo', '2026-03-23', NULL, 'x');
        INSERT INTO commits (source, repo_id, sha, author_id, authored_at) VALUES
            ('gh', 1, 'e', 11, '2026-02-23T03:00:00Z'),
            ('gh', 1, 'c', 21, '2026-03-16T03:00:00Z'),
            ('gh', 1, 'd', 11, '2026-03-23T03:00:00Z');
        """
    )
    f = Filters(since="2026-02-23", until="2026-03-30")
    buckets, series = metrics.rank_timeline(conn, f, "week")
    assert buckets == ["2026-02-23", "2026-03-02", "2026-03-09", "2026-03-16", "2026-03-23"]
    expected = {(r.bucket, r.handle): r.rank for r in metrics.stack_rank(conn, f, "week")}
    assert series == {
        h: [
            expected.get(("2026-02-23", h)),
            expected[("2026-03-02", h)],
            None,
            expected.get(("2026-03-16", h)),
            expected.get(("2026-03-23", h)),
        ]
        for h in ("ann", "bob")
    }
    assert series["bob"][0] is None  # no rank inputs before bob's first activity
    assert series["ann"][3] is None  # active, but no rank inputs while bob has activity
    assert metrics.rank_timeline(conn, replace(f, people=["bob"]), "week") == (
        buckets,
        {"bob": series["bob"]},
    )
    assert series["bob"][-1] is None
    assert metrics.rank_timeline(conn, replace(f, since="2026-03-30"), "week") == ([], {})

    middle = replace(f, since="2026-03-16", until="2026-03-23")
    (bob,) = metrics.stack_rank(conn, middle, "week")
    assert bob.handle == "bob" and bob.rank == 1
    assert bob.pcts["commits"] == 50  # ann is not included in bob's cohort
    assert metrics.rank(conn, replace(middle, people=["ann"]), "week").rows == []
    assert metrics.levels(conn, middle, "week").rows[0][2] == 1


def test_rank_requires_usable_input_but_accepts_zero_duration(conn, monkeypatch):
    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, recorded_at) VALUES
            (1, 'active', '2026-01-01', 'x'), (2, 'active', '2026-01-01', 'x');
        """
    )
    empty = {i.key: (0 if i.kind == "int" else None) for i in metrics.RANK_INPUTS}
    monkeypatch.setattr(
        metrics,
        "rank_inputs",
        lambda conn, f, grain: {
            ("2026-03", "ann"): empty,
            ("2026-03", "bob"): {**empty, "review_speed": 0.0},
        },
    )
    (bob,) = metrics.stack_rank(conn, Filters(), "month")
    assert bob.handle == "bob" and bob.values["review_speed"] == 0


def test_weighted_mean_renormalizes_over_missing_inputs():
    w = {"a": 1, "b": 2, "c": 2}
    assert metrics.wmean({"a": 1.0, "b": 4.0, "c": -1.0}, w) == pytest.approx((1 + 8 - 2) / 5)
    # b is missing: left out with its weight, not scored as 0
    assert metrics.wmean({"a": 1.0, "b": None, "c": 4.0}, w) == pytest.approx((1 + 8) / 3)
    assert metrics.wmean({"a": None, "b": None, "c": None}, w) is None


def test_rank_weights_reflect_quality_speed_and_open_priorities():
    w = dict(metrics.WEIGHTS)
    assert w.pop("revert_rate") == w.pop("pushback_rate") == w.pop("commit_to_merge") == 2
    assert w.pop("draft_rate") == 0.5
    assert set(w.values()) == {1}
    quality = [i for i in metrics.RANK_INPUTS if i.key in ("revert_rate", "pushback_rate")]
    assert not any(i.higher or i.kind in ("int", "dur") for i in quality)  # fewer is better
    draft = next(i for i in metrics.RANK_INPUTS if i.key == "draft_rate")
    assert draft.higher and draft.kind == "pct"


def _ranked(conn, monkeypatch, given: dict[str, dict], avail=None):
    """stack_rank over stubbed inputs for these handles (added to the roster, active)."""
    for h in given:
        pid = conn.execute("SELECT id FROM people WHERE handle = ?", (h,)).fetchone()
        if pid is None:
            pid = conn.execute(
                "INSERT INTO people (handle, name, created_at) VALUES (?, ?, '2026-01-01')"
                " RETURNING id",
                (h, h),
            ).fetchone()
        conn.execute(
            "INSERT INTO person_status (person_id, status, effective_from, recorded_at)"
            " VALUES (?, 'active', '2026-01-01', 'x')",
            (pid[0],),
        )
    empty = {i.key: (0 if i.kind == "int" else None) for i in metrics.RANK_INPUTS}

    def values(given: dict) -> dict:
        out = {**empty, **given}
        for k in ("draft_rate", "revert_rate", "pushback_rate"):  # rates are given as (events, PRs)
            if k in given:
                e, n = given[k]
                out |= {k: e / n, f"{k}:events": e, f"{k}:n": n}
        return out

    inputs = {("2026-03", h): values(v) for h, v in given.items()}
    monkeypatch.setattr(metrics, "rank_inputs", lambda conn, f, grain: inputs)
    if avail:
        monkeypatch.setattr(metrics, "availability", lambda conn, hs, s, e: avail)
    return {r.handle: r for r in metrics.stack_rank(conn, Filters(), "month")}


def _two_people(conn, monkeypatch, ann: dict, bob: dict, avail=None):
    return _ranked(conn, monkeypatch, {"ann": ann, "bob": bob}, avail)


@pytest.mark.parametrize("quality", ["revert_rate", "pushback_rate"])
def test_quality_input_outweighs_a_count_input(conn, monkeypatch, quality):
    # ann is one SD ahead on commits and one SD behind on reverts (or push-back): with equal
    # weights they'd tie (and ann would sort first by handle); at 2× the quality input wins.
    # No shrinking here (α = 0), so the rate's z is a plain ±1 too.
    monkeypatch.setenv("DEVPERF_RATE_PRIOR_N", "0")
    rows = _two_people(
        conn, monkeypatch, {"commits": 3, quality: (1, 2)}, {"commits": 2, quality: (0, 2)}
    )
    ann, bob = rows["ann"], rows["bob"]
    assert (bob.rank, ann.rank) == (1, 2) and bob.score > ann.score
    assert (ann.zs["commits"], ann.zs[quality]) == (1.0, pytest.approx(-1.0))
    # five count inputs (z = +1 for commits, 0 for the rest) weigh 1, the quality input 2;
    # the ⏱️ inputs and the other rate have no data and drop out with their weight
    assert metrics.wmean(ann.zs, metrics.WEIGHTS) == pytest.approx((1 - 2) / (5 + 2))
    assert ann.pct_score == pytest.approx(metrics.wmean(ann.pcts, metrics.WEIGHTS))
    assert ann.pcts[quality] == 0 and bob.pcts[quality] == 100


def test_many_reverts_rank_below_an_otherwise_identical_person(conn, monkeypatch):
    same = {"merged_prs": 4, "commits": 2, "review_speed": 3.0, "pushback_rate": (2, 4)}
    rows = _two_people(
        conn, monkeypatch, {**same, "revert_rate": (2, 4)}, {**same, "revert_rate": (0, 4)}
    )
    assert rows["bob"].rank == 1 and rows["ann"].rank == 2
    assert rows["ann"].score < 1.0 < rows["bob"].score


def test_levels_with_person_keeps_the_whole_cohort(conn, monkeypatch):
    rows = _two_people(conn, monkeypatch, {"commits": 3}, {"commits": 2})
    (row,) = metrics.levels(conn, Filters(people=["ann"]), "month").rows
    assert row[2] == 1 and row[4] == pytest.approx(rows["ann"].score) and row[4] > 1.0


def test_rates_are_not_scaled_by_availability(conn, monkeypatch):
    # ann was available half the period: her commits are scaled up to bob's pace, but a rate
    # is already per piece of work, so her lower revert rate stays lower
    rows = _two_people(
        conn,
        monkeypatch,
        {"commits": 1, "revert_rate": (1, 4)},
        {"commits": 2, "revert_rate": (1, 2)},
        avail={"ann": 0.5, "bob": 1.0},
    )
    assert rows["ann"].pcts["commits"] == rows["bob"].pcts["commits"] == 50
    assert rows["ann"].pcts["revert_rate"] == 100
    assert rows["ann"].values["revert_rate"] == 0.25


def test_rates_shrink_toward_the_pooled_rate(monkeypatch):
    monkeypatch.setenv("DEVPERF_RATE_PRIOR_N", "5")
    # 1 revert of 1 PR vs 1 of 50: pooled rate 2/51; one PR barely moves ann off it
    out = metrics.shrink({"ann": (1, 1), "bob": (1, 50), "cy": (0, 0)})
    pooled = 2 / 51
    assert out["ann"] == pytest.approx((1 + 5 * pooled) / 6) and out["ann"] < 0.25
    assert out["bob"] == pytest.approx((1 + 5 * pooled) / 55) and out["bob"] < out["ann"]
    assert out["cy"] is None  # no PRs: still nothing to rate
    # one clean PR no longer ties 50 clean PRs for best: it sits between them and 1 in 50
    out = metrics.shrink({"one": (0, 1), "clean": (0, 50), "slip": (1, 50)})
    assert out["clean"] < out["one"] < out["slip"]
    # nobody reverted: the pooled rate is 0 and so is everyone's
    assert metrics.shrink({"a": (0, 3), "b": (0, 10)}) == {"a": 0.0, "b": 0.0}


def test_shrink_flips_a_one_pr_clean_record_below_fifty_with_one_revert(conn, monkeypatch):
    given = {"ann": {"revert_rate": (0, 1)}, "bob": {"revert_rate": (1, 50)}}
    given["cy"] = {"revert_rate": (10, 20)}
    raw = [0, 1 / 50, 10 / 20]
    sd = (sum((x - sum(raw) / 3) ** 2 for x in raw) / 3) ** 0.5
    pooled = 11 / 71

    def z(e, n, a):  # fixed scale, lower is better
        return -((e + a * pooled) / (n + a) - pooled) / sd

    monkeypatch.setenv("DEVPERF_RATE_PRIOR_N", "5")
    rows = _ranked(conn, monkeypatch, given)
    ann, bob = rows["ann"], rows["bob"]
    assert ann.zs["revert_rate"] == pytest.approx(z(0, 1, 5))  # ≈ 0.11
    assert bob.zs["revert_rate"] == pytest.approx(z(1, 50, 5))  # ≈ 0.53
    assert bob.score > ann.score and bob.pcts["revert_rate"] > ann.pcts["revert_rate"]
    # without the shrink, one clean PR beats 1 revert in 50
    monkeypatch.setenv("DEVPERF_RATE_PRIOR_N", "0")
    conn.execute("DELETE FROM person_status")
    rows = _ranked(conn, monkeypatch, given)
    assert rows["ann"].score > rows["bob"].score
    assert rows["ann"].zs["revert_rate"] == pytest.approx(z(0, 1, 0))  # ≈ 0.67


def test_one_revert_among_single_pr_people_is_a_small_z(conn, monkeypatch):
    # five people with one PR each, one reverted: re-standardizing would give her −2.0 whatever
    # the shrink; on the raw rates' scale it's (2/6 − 0.2) / 0.4 = −1/3
    monkeypatch.setenv("DEVPERF_RATE_PRIOR_N", "5")
    given = {h: {"revert_rate": (0, 1)} for h in ("ann", "bob", "cy", "dee", "eve")}
    rows = _ranked(conn, monkeypatch, given | {"ann": {"revert_rate": (1, 1)}})
    assert rows["ann"].zs["revert_rate"] == pytest.approx(-1 / 3)
    assert rows["bob"].zs["revert_rate"] == pytest.approx(1 / 12)


@pytest.mark.parametrize("bad", ["abc", "nan", "inf", "-1"])
def test_rate_prior_must_be_a_number_not_below_zero(conn, monkeypatch, bad):
    from typer.testing import CliRunner

    from devperf.cli import app
    from devperf.commands import report

    for ok in ("0", "2.5"):
        monkeypatch.setenv("DEVPERF_RATE_PRIOR_N", str(ok))
        assert metrics.config.rate_prior_n() == float(ok)
    monkeypatch.setenv("DEVPERF_RATE_PRIOR_N", str(bad))
    with pytest.raises(ValueError, match="DEVPERF_RATE_PRIOR_N"):
        metrics.config.rate_prior_n()
    monkeypatch.setattr(report, "open_db", lambda: conn)
    for cmd in (["rank"], ["curve"], ["rank-over-time"], ["person", "ann"]):
        result = CliRunner().invoke(app, ["report", *cmd])
        assert result.exit_code == 2 and "❌" in result.output, cmd
        assert "DEVPERF_RATE_PRIOR_N" in result.output


def test_one_revert_of_one_pr_scores_below_one_of_fifty(conn, monkeypatch):
    rows = _two_people(conn, monkeypatch, {"revert_rate": (1, 1)}, {"revert_rate": (1, 50)})
    assert rows["bob"].score > rows["ann"].score
    assert rows["ann"].values["revert_rate"] == 1.0  # --values shows the raw rate


def test_all_zero_rates_score_everyone_level(conn, monkeypatch):
    rows = _two_people(conn, monkeypatch, {"revert_rate": (0, 3)}, {"revert_rate": (0, 10)})
    assert rows["ann"].zs["revert_rate"] == rows["bob"].zs["revert_rate"] == 0.0
    assert rows["ann"].pcts["revert_rate"] == rows["bob"].pcts["revert_rate"] == 50
    assert rows["ann"].score == rows["bob"].score == pytest.approx(1.0)


def test_rank_inputs_rate_reverts_per_shipped_work_and_pushback_per_reviewed_pr(conn):
    # bob reverts ann's PR 1 with his PR 3 (merged, unreviewed), and her direct commit a
    conn.executescript(
        f"""
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   created_at, merged_at, reverts_pr, fetched_at) VALUES
            (3, 'gh', 1, 3, 'P3', 21, 'merged', '{DAY}11:00:00Z', '{DAY}12:00:00Z', 1, 'x');
        INSERT INTO commits (source, repo_id, sha, author_id, authored_at, pr_number, reverts_sha)
        VALUES ('gh', 1, 'ra', 21, '{DAY}13:00:00Z', NULL, 'a');
        """
    )
    values = metrics.rank_inputs(conn, Filters(), "total")
    ann, bob = values[("total", "ann")], values[("total", "bob")]
    # ann merged PRs 1 and 2; PR 1 got reverted. The direct-commit revert isn't in the rate:
    # commits include PRs' own commits, so there's no clean denominator for it
    assert ann["revert_rate"] == pytest.approx(1 / 2)
    assert (ann["revert_rate:events"], ann["revert_rate:n"]) == (1, 2)
    # PR 1 was sent back once; unreviewed PR 2 is left out (it'd halve her rate to 0.5)
    assert ann["pushback_rate"] == 1.0
    # bob's only merged PR is a revert: not in the ⏪ denominator, and nobody reviewed it
    assert bob["revert_rate"] is None and bob["pushback_rate"] is None


def test_pr_reverted_by_a_revert_commit_of_its_merge_commit_is_flagged(conn):
    # ann's PR 1 merged as commit m1; bob reverts m1 with a direct `git revert`
    conn.execute(
        "INSERT INTO commits (source, repo_id, sha, author_id, authored_at, committed_at,"
        " pr_number, reverts_sha) VALUES"
        f" ('gh', 1, 'm1', 11, '{DAY}08:00:00Z', '{DAY}08:00:00Z', 1, NULL),"
        f" ('gh', 1, 'r1', 21, '{DAY}20:00:00Z', '{DAY}20:00:00Z', NULL, 'm1')"
    )
    rows = conn.execute("SELECT ref, reverted, reverted_at FROM m_pr_reverted ORDER BY ref")
    assert [tuple(r) for r in rows] == [("1", 1, f"{DAY}20:00:00Z"), ("2", 0, None)]


def test_revert_rate_sits_on_the_reverted_prs_merge(conn):
    d = "2026-03-"
    conn.executescript(
        f"""
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   created_at, merged_at, reverts_pr, fetched_at) VALUES
        -- bob merges 4 and 5 in ann's week; he reverts 4 himself the next week (PR 6)
            (4, 'gh', 1, 4, 'P4', 21, 'merged', '{d}02T01:00:00Z', '{d}02T02:00:00Z', NULL, 'x'),
            (5, 'gh', 1, 5, 'P5', 21, 'merged', '{d}03T01:00:00Z', '{d}03T02:00:00Z', NULL, 'x'),
            (6, 'gh', 1, 6, 'P6', 21, 'merged', '{d}10T01:00:00Z', '{d}10T02:00:00Z', 4, 'x'),
        -- merged with no merge time: not a merged PR for the rate
            (7, 'gh', 1, 7, 'P7', 21, 'merged', '{d}03T01:00:00Z', NULL, NULL, 'x'),
        -- cy reverts ann's PR 1 two weeks after it merged
            (3, 'gh', 1, 3, 'P3', 31, 'merged', '{d}16T01:00:00Z', '{d}16T02:00:00Z', 1, 'x');
        """
    )
    rows = conn.execute(
        "SELECT ref, person_id, at, reverted, reverted_at, is_self FROM m_pr_reverted ORDER BY ref"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("1", 1, f"{DAY}08:00:00Z", 1, f"{d}16T02:00:00Z", 0),
        ("2", 1, f"{DAY}10:00:00Z", 0, None, 0),
        ("4", 2, f"{d}02T02:00:00Z", 1, f"{d}10T02:00:00Z", 1),  # self-reverts count
        ("5", 2, f"{d}03T02:00:00Z", 0, None, 0),
    ]  # revert PRs 3 and 6, and PR 7 (no merged_at), aren't rows
    week = metrics.rank_inputs(conn, Filters(), "week")
    # the revert of PR 1 lands in the week PR 1 merged: rates stay in [0, 1]
    assert week[("2026-03-02", "ann")]["revert_rate"] == 0.5
    assert week[("2026-03-02", "bob")]["revert_rate"] == 0.5
    assert week[("2026-03-09", "bob")]["revert_rate"] is None  # only a revert PR merged
    assert week[("2026-03-16", "cy")]["revert_rate"] is None
    assert ("2026-03-16", "ann") not in week


def test_commit_to_merge_and_commit_to_pr_include_coding_phase(conn):
    conn.executescript(
        f"""
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   is_draft, created_as_draft, first_commit_at, created_at,
                                   merged_at, fetched_at) VALUES
            -- PR 3: first commit 4h before opening as draft; 16h draft; 1h live → 21h total
            (3, 'gh', 1, 3, 'P3', 11, 'merged', 0, 1, '2026-03-01T20:00:00Z',
             '{DAY}00:00:00Z', '{DAY}17:00:00Z', 'x'),
            -- PR 4: opened as empty draft 2h before first commit → coding_h clamped to 0h
            (4, 'gh', 1, 4, 'P4', 11, 'merged', 0, 1, '{DAY}02:00:00Z',
             '{DAY}00:00:00Z', '{DAY}06:00:00Z', 'x');
        INSERT INTO pr_events (pr_id, kind, at) VALUES
            (3, 'ready_for_review', '{DAY}16:00:00Z'),
            (4, 'ready_for_review', '{DAY}05:00:00Z');
        """
    )
    rows = {r["pr_id"]: r for r in conn.execute("SELECT * FROM m_merge_time")}
    assert rows[3]["coding_h"] == pytest.approx(4)
    assert rows[3]["draft_h"] == pytest.approx(16)
    assert rows[3]["total_h"] == pytest.approx(21)
    assert rows[3]["has_first_commit"] == 1
    assert rows[4]["coding_h"] == pytest.approx(0)
    assert rows[4]["total_h"] == pytest.approx(6)
    assert rows[4]["has_first_commit"] == 1
    assert rows[1]["coding_h"] == pytest.approx(0) and rows[1]["has_first_commit"] == 0
    for r in rows.values():
        assert min(r[c] for c, _, _ in metrics.PHASES) >= 0
        assert sum(r[c] for c, _, _ in metrics.PHASES) == pytest.approx(r["total_h"])

    values = metrics.rank_inputs(conn, Filters(), "total")[("total", "ann")]
    # commit_to_merge uses all 4 merged PRs: 6h, 8h, 10h, 21h → median 9h
    assert values["commit_to_merge"] == pytest.approx(9)
    # commit_to_pr uses only PRs with first_commit_at recorded (PR 3: 4h, PR 4: 0h → median 2h)
    assert values["commit_to_pr"] == pytest.approx(2)


def test_draft_phase_reviews_do_not_count_as_pushback(conn):
    conn.executescript(
        f"""
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   is_draft, created_as_draft, created_at, merged_at,
                                   fetched_at) VALUES
            (3, 'gh', 1, 3, 'P3', 11, 'merged', 0, 1, '{DAY}00:00:00Z', '{DAY}10:00:00Z', 'x');
        INSERT INTO pr_events (pr_id, kind, at) VALUES
            (3, 'ready_for_review', '{DAY}04:00:00Z'),
            (3, 'converted_to_draft', '{DAY}06:00:00Z'),
            (3, 'ready_for_review', '{DAY}08:00:00Z');
        INSERT INTO reviews (pr_id, reviewer_id, state, submitted_at, has_body, comment_count)
        VALUES
            -- initial draft feedback: excluded from pushback
            (3, 21, 'changes_requested', '{DAY}02:00:00Z', 1, 1),
            -- re-drafted window feedback: excluded from pushback
            (3, 21, 'changes_requested', '{DAY}07:00:00Z', 1, 1),
            -- live review after ready: counts as pushback
            (3, 21, 'changes_requested', '{DAY}08:30:00Z', 1, 1),
            (3, 21, 'approved', '{DAY}09:00:00Z', 0, 0);
        """
    )
    row = conn.execute("SELECT reviews, pushback FROM m_review_rounds WHERE pr_id = 3").fetchone()
    assert tuple(row) == (4, 1)


def test_review_speed_starts_clock_when_draft_becomes_ready(conn):
    conn.executescript(
        f"""
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   is_draft, created_as_draft, created_at, fetched_at) VALUES
            -- PR 3: draft opened at 00:00, bob & cy requested at 01:00, ready at 04:00
            (3, 'gh', 1, 3, 'P3', 11, 'open', 0, 1, '{DAY}00:00:00Z', 'x'),
            -- PR 4: still a draft, bob requested at 01:00, never marked ready → omitted
            (4, 'gh', 1, 4, 'P4', 11, 'open', 1, 1, '{DAY}00:00:00Z', 'x');
        INSERT INTO pr_events (pr_id, kind, at, actor_id, subject_id) VALUES
            (3, 'review_requested', '{DAY}01:00:00Z', 11, 21),
            (3, 'review_requested', '{DAY}01:00:00Z', 11, 31),
            (3, 'ready_for_review', '{DAY}04:00:00Z', 11, NULL),
            (4, 'review_requested', '{DAY}01:00:00Z', 11, 21);
        INSERT INTO reviews (pr_id, reviewer_id, state, submitted_at, has_body, comment_count)
        VALUES
            -- bob reviewed after ready: timed from 04:00 → 2h
            (3, 21, 'approved', '{DAY}06:00:00Z', 0, 0),
            -- cy reviewed proactively while still in draft: clamped to 0h
            (3, 31, 'commented', '{DAY}02:00:00Z', 1, 0);
        """
    )
    rows = conn.execute(
        "SELECT pr_id, person_id, at, first_review_h, decision_h FROM m_review_speed"
        " WHERE pr_id IN (3, 4) ORDER BY pr_id, person_id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (3, 2, f"{DAY}04:00:00Z", pytest.approx(2), pytest.approx(2)),
        (3, 3, f"{DAY}04:00:00Z", pytest.approx(0), None),
    ]


def test_draft_rate_rewards_using_draft_on_merged_non_revert_prs(conn, monkeypatch):
    conn.executescript(
        f"""
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   is_draft, created_as_draft, created_at, merged_at, reverts_pr,
                                   fetched_at) VALUES
            -- PR 3: started as draft (counts)
            (3, 'gh', 1, 3, 'P3', 11, 'merged', 0, 1,
             '{DAY}00:00:00Z', '{DAY}04:00:00Z', NULL, 'x'),
            -- PR 4: converted to draft later (counts)
            (4, 'gh', 1, 4, 'P4', 11, 'merged', 0, 0,
             '{DAY}00:00:00Z', '{DAY}05:00:00Z', NULL, 'x'),
            -- PR 5: revert PR started as draft (excluded from m_pr_drafts like m_pr_reverted)
            (5, 'gh', 1, 5, 'P5', 11, 'merged', 0, 1,
             '{DAY}06:00:00Z', '{DAY}07:00:00Z', 1, 'x');
        INSERT INTO pr_events (pr_id, kind, at) VALUES (4, 'converted_to_draft', '{DAY}01:00:00Z');
        """
    )
    values = metrics.rank_inputs(conn, Filters(), "total")[("total", "ann")]
    # ann merged 4 non-revert PRs (1, 2, 3, 4); 2 of them used draft (3, 4)
    assert values["draft_rate"] == pytest.approx(0.5)
    assert (values["draft_rate:events"], values["draft_rate:n"]) == (2, 4)

    # higher draft_rate gives a positive boost in stack_rank
    rows = _two_people(
        conn,
        monkeypatch,
        {"commits": 5, "draft_rate": (4, 4)},
        {"commits": 5, "draft_rate": (0, 4)},
    )
    assert rows["ann"].rank == 1 and rows["ann"].score > rows["bob"].score
    assert rows["ann"].zs["draft_rate"] > 0 > rows["bob"].zs["draft_rate"]


def test_person_report_explains_no_rank_for_active_person_without_data(conn):
    from devperf import person

    conn.execute(
        "INSERT INTO person_status (person_id, status, effective_from, recorded_at) "
        "VALUES (1, 'active', '2026-01-01', 'x')"
    )
    f = Filters(since="2026-03-09", until="2026-03-16")
    p = person.profile(conn, "ann", f, "week")
    assert p.now.rank is None
    assert any("no usable rank data" in line for line in person.summary(p))


def test_rank_chart_cli_and_gap_rendering(conn, monkeypatch):
    import plotext
    from typer.testing import CliRunner

    from devperf.cli import app
    from devperf.commands import report

    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, recorded_at) VALUES
            (1, 'active', '2026-01-01', 'x'), (2, 'active', '2026-01-01', 'x');
        INSERT INTO commits (source, repo_id, sha, author_id, authored_at) VALUES
            ('gh', 1, 'c', 21, '2026-03-16T03:00:00Z');
        """
    )
    monkeypatch.setattr(report, "open_db", lambda: conn)
    original_plot = plotext.plot
    segments = []

    def plot(x, y, **kwargs):
        segments.append((x, y))
        return original_plot(x, y, **kwargs)

    monkeypatch.setattr(plotext, "plot", plot)
    result = CliRunner().invoke(
        app,
        [
            "report",
            "rank-over-time",
            "--since",
            "2026-03-02",
            "--until",
            "2026-03-23",
            "--person",
            "bob",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "rank per week" in result.output and "#1 is best" in result.output
    assert "bob" in result.output and "ann" not in result.output
    assert [x for x, _ in segments] == [[0], [2]]
    assert all(y[0] < 0 for _, y in segments)

    empty = CliRunner().invoke(
        app, ["report", "rank-over-time", "--since", "2026-03-09", "--until", "2026-03-16"]
    )
    assert empty.exit_code == 1 and "no rank data" in empty.output


def test_ooo_span_splits_status_history(conn):
    from devperf import roster

    conn.execute(
        "INSERT INTO person_status (person_id, status, effective_from) VALUES (1, 'active', "
        "'2026-01-01')"
    )
    roster.set_span(conn, 1, "ooo", "2026-03-02", "2026-03-09")
    roster.set_span(conn, 1, "leave", "2026-02-02", "2026-02-04")  # earlier, out of order
    roster.set_span(conn, 1, "ooo", "2026-03-01", "2026-03-10")  # swallows the first span
    rows = conn.execute(
        "SELECT status, effective_from, effective_to FROM person_status WHERE person_id = 1"
        " ORDER BY effective_from"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("active", "2026-01-01", "2026-02-02"),
        ("leave", "2026-02-02", "2026-02-04"),
        ("active", "2026-02-04", "2026-03-01"),
        ("ooo", "2026-03-01", "2026-03-10"),
        ("active", "2026-03-10", None),
    ]
    with pytest.raises(roster.RosterError):
        roster.set_span(conn, 1, "ooo", "2026-03-10", "2026-03-10")


def test_time_off_scales_availability_and_drops_mostly_absent(conn):
    from devperf import roster

    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, recorded_at) VALUES
            (1, 'active', '2026-01-01', 'x'), (2, 'active', '2026-01-01', 'x');
        """
    )
    roster.set_span(conn, 1, "ooo", "2026-03-16", "2026-04-01")  # out 12 of March's 22 weekdays
    march = metrics.availability(conn, ["ann", "bob"], "2026-03-01", "2026-04-01")
    assert march == {"ann": pytest.approx(10 / 22), "bob": 1.0}
    assert metrics.availability(conn, ["ann"], "2026-03-21", "2026-03-23") == {"ann": 1.0}
    rows = {r.handle: r for r in metrics.stack_rank(conn, Filters(), "month")}
    assert rows["ann"].avail == pytest.approx(10 / 22)
    assert rows["ann"].values["commits"] == 1  # raw counts are kept for display
    roster.set_span(conn, 1, "ooo", "2026-03-03", "2026-04-01")  # in only 1 of 22 weekdays
    assert "ann" not in {r.handle for r in metrics.stack_rank(conn, Filters(), "month")}


def test_curve_keeps_cohort_and_compares_levels_to_targets(conn, monkeypatch):
    from typer.testing import CliRunner

    from devperf.cli import app
    from devperf.commands import report

    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, recorded_at) VALUES
            (1, 'active', '2026-01-01', 'x'), (2, 'active', '2026-01-01', 'x');
        INSERT INTO person_role (person_id, title, level, effective_from, recorded_at) VALUES
            (1, 'E I', 1, '2026-01-01', 'x'), (2, 'E II', 2, '2026-01-01', 'x');
        """
    )
    c = metrics.curve(conn, Filters(people=["bob"]))
    assert [r.handle for r in c.rows] == ["bob"]  # the point shown …
    assert set(c.levels) == {1, 2}  # … but ann still shapes the cohort and level averages
    ann = next(r for r in metrics.curve(conn, Filters()).rows if r.handle == "ann")
    assert c.levels[1] == (0.90, pytest.approx(ann.score), 1)
    monkeypatch.setattr(report, "open_db", lambda: conn)
    result = CliRunner().invoke(app, ["report", "curve"])
    assert result.exit_code == 0, result.output
    assert "score distribution" in result.output and "lvl 1: 🎯 0.90" in result.output


def test_last_window_and_sort_by_column():
    assert metrics.last_since("7d", date(2026, 11, 9)) == "2026-11-02"
    assert metrics.last_since("1m", date(2026, 11, 9)) == "2026-10-10"
    with pytest.raises(ValueError):
        metrics.last_since("7x")
    rep = metrics.Report(
        "t",
        [metrics.Col("person", "text"), metrics.Col("🔀 opened"), metrics.Col("🔀 merged")],
        [["a", 1, None], ["b", 0, 5], ["c", 2, 3]],
    )
    out = metrics.sort_report(rep, "merged")
    assert [c.name for c in out.cols][0] == "#"
    assert [r[:2] for r in out.rows] == [[1, "b"], [2, "c"], [3, "a"]]  # None sorts last
    assert [r[1] for r in metrics.sort_report(rep, "opened:asc").rows] == ["b", "a", "c"]
    with pytest.raises(ValueError, match="several"):
        metrics.sort_report(rep, "e")  # opened + merged


def test_touched_lists_repos_per_person(conn):
    rep = metrics.touched(conn, Filters(), "total", "person")
    by_person = {r[1]: r for r in rep.rows}
    # ann: 2 PRs opened + merged, 1 non-merge commit on o/r; bob: 2 reviews
    assert by_person["ann"][2:9] == ["gh", "o/r", 2, 2, 1, 0, 0]
    assert by_person["bob"][7] == 2
    summary = metrics.touched(conn, Filters(), "total", "person", summary=True)
    assert {r[1]: r[2] for r in summary.rows} == {"ann": 1, "bob": 1}


def test_assignees_split_own_and_others_prs(conn):
    # ann opened PRs 1 and 2; ann (alt account) assigned to 1, bob assigned to both
    conn.executescript(
        "INSERT INTO pr_assignees (pr_id, identity_id) VALUES (1, 12), (1, 21), (2, 21);"
    )
    rows = {r[1]: r for r in metrics.assignees(conn, Filters(), "total", "person").rows}
    assert rows["ann"][2:6] == [1, 1, 0, 1]  # assigned · own · others' · merged
    assert rows["bob"][2:6] == [2, 0, 2, 2]
    assert rows["bob"][7] == 9.0  # median of 8h and 10h to merge


def test_repo_activity_shows_quiet_buckets_and_falloff(conn):
    assert metrics.buckets_between("month", "2026-01-15", "2026-03-01") == [
        "2026-01",
        "2026-02",
        "2026-03",
    ]
    assert metrics.buckets_between("week", "2026-03-04", "2026-03-10") == [
        "2026-03-02",
        "2026-03-09",
    ]
    assert metrics.sparkline([0, 1, 4]) == "·▂▇"
    f = Filters(since="2026-01-01", until="2026-05-01")
    rep = metrics.repo_activity(conn, f, "month", counts=True)
    names = [c.name for c in rep.cols]
    assert names[3:7] == ["26-01", "26-02", "26-03", "26-04"]  # until is exclusive
    (row,) = rep.rows
    assert row[0] == "o/r" and row[3:7] == [0, 0, row[names.index("acts")], 0]
    assert row[names.index("💤 days")] == (date(2026, 4, 30) - date(2026, 3, 2)).days
    assert row[names.index("30d vs avg")] == "💤 quiet"


def test_review_rounds_per_author_skip_unreviewed_in_averages(conn):
    (row,) = metrics.review_rounds(conn, Filters(), "total", "person").rows
    # ann: PR 1 has bob's changes-requested + approval (her alt's approval is a self-review);
    # PR 2 merged unreviewed
    assert row[1:4] == ["ann", 2, 0.5]
    assert row[4:] == [2, 2, 1, 0, 1.0, 1]


def test_year_buckets_and_bounds():
    assert metrics.buckets_between("year", "2025-06-01", "2026-03-01") == ["2025", "2026"]
    assert metrics.bucket_bounds("year", "2026", ("2026-03-01", None)) == (
        "2026-03-01",
        "2027-01-01",
    )


def test_person_profile_sizes_reviews_and_chart(conn):
    from devperf import person

    # PR 1 has a GitHub line count; PR 2 has none (as ADO PRs) and stays out of the average
    conn.execute("UPDATE pull_requests SET additions = 10, deletions = 2 WHERE id = 1")
    f = Filters(since="2026-03-01", until="2026-03-04")
    p = person.profile(conn, "ann", f, "day")
    assert p.chart.buckets == ["2026-03-01", "2026-03-02", "2026-03-03"]
    assert p.chart.series["commit"] == [0, 1, 0]  # the PR's merge commit isn't a commit
    assert p.chart.series["pr_opened"] == [0, 2, 0]
    assert "review" not in p.chart.series  # her alt account approving her PR is a self-review
    h = p.now
    assert (h.merged, h.sized, h.avg_lines) == (2, 1, 12)
    # unreviewed PR 2 is left out of reviews/PR but shows as the unreviewed share
    assert (h.avg_reviews, h.unreviewed) == (2.0, 0.5)
    repos = next(s for s in p.sections if s.title == "📚 per repo")
    (row,) = repos.rows
    names = [c.name for c in repos.cols]
    assert row[names.index("lines/PR")] == 12 and row[names.index("👀/PR")] == 2.0
    lines = person.summary(p)
    assert any("🐙 1 of 2" in line for line in lines)
    assert any("(+5 vs previous)" in line for line in lines)  # prior window was empty
    with pytest.raises(person.PersonError):
        person.profile(conn, "nobody", f, "day")


def test_person_prior_window_in_flight_and_partners(conn, monkeypatch):
    from devperf import person

    monkeypatch.setattr(person, "STALE_DAYS", 10_000)  # the fixture is months old
    f = Filters(people=["ann"], since="2026-03-01", until="2026-03-04")
    assert person.prior_window(f).window() == ("2026-02-26", "2026-03-01")
    # bob opens a PR and asks ann to review it; she hasn't yet
    conn.executescript(
        """
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   is_draft, created_as_draft, created_at, fetched_at)
        VALUES (3, 'gh', 1, 3, 'P3', 21, 'open', 0, 0, '2026-03-03T00:00:00Z', 'x');
        INSERT INTO pr_events (pr_id, kind, at, actor_id, subject_id, detail)
        VALUES (3, 'review_requested', '2026-03-03T01:00:00Z', 21, 11, NULL);
        """
    )
    assert [r[1] for r in person.waiting_on_them(conn, f).rows] == ["r#3"]
    assert person.in_flight(conn, f).rows == []
    assert [r[1] for r in person.in_flight(conn, replace(f, people=["bob"])).rows] == ["r#3"]
    # bob reviewed ann's PR 1 twice; her alt account's approval is a self-review
    assert person.partners(conn, f).rows == [["bob", 2, 0]]
    assert person.partners(conn, replace(f, people=["bob"])).rows == [["ann", 0, 2]]


def test_person_context_lists_time_off_and_role_changes_in_window(conn):
    from devperf import person

    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, effective_to, note)
        VALUES (1, 'active', '2026-01-01', '2026-03-02', NULL),
               (1, 'ooo', '2026-03-02', '2026-03-05', 'vacation'),
               (1, 'active', '2026-03-05', NULL, NULL);
        INSERT INTO person_role (person_id, title, level, effective_from, effective_to)
        VALUES (1, 'Engineer I', 1, '2026-01-01', '2026-03-03'),
               (1, 'Engineer II', 2, '2026-03-03', NULL);
        """
    )
    assert person.context(conn, "ann", ("2026-03-01", "2026-03-04")) == [
        "👥 ooo 2026-03-02 → 2026-03-05 (vacation)",
        "👥 became Engineer II (lvl 2) on 2026-03-03",
    ]


NOTES = """\
# 2026-03-05
## Wins
Shipped the login fix. PRIVATE-NOTE-A

# 2026-02-20
Earlier meeting. PRIVATE-NOTE-B

# not a date
PRIVATE-NOTE-C
"""


def _closed_item(conn):
    conn.execute(
        "UPDATE work_items SET state_category = 'completed', closed_at = ?, assignee_id = 11,"
        " title = 'Fix the login' WHERE id = 1",
        (f"{DAY}12:00:00Z",),
    )


def test_between_meetings_lists_work_since_the_previous_1x1(conn):
    from devperf import person

    _closed_item(conn)
    f = Filters(since="2026-03-01", until="2026-03-10")
    days = ["2026-03-05", "2026-02-20", "2026-04-01"]  # file order doesn't matter
    meeting, after = person.between_meetings(conn, "ann", f, days)
    # the 1:1 before the window still bounds the stretch; the April one is outside the window
    assert (meeting.meeting, meeting.since, meeting.until) == (
        "2026-03-05",
        "2026-02-20",
        "2026-03-05",
    )
    assert meeting.counts == {"commit": 1, "pr_opened": 2, "pr_merged": 2, "item_closed": 1}
    assert [p.split()[1] for p in meeting.prs] == ["r#1", "r#2"]
    assert meeting.items == ["🐙 r#5 Fix the login"]
    assert (after.meeting, after.since, after.until, after.counts) == (
        None,
        "2026-03-05",
        "2026-03-10",
        {},
    )
    assert person.between_meetings(conn, "ann", f, ["2026-02-20"]) == []


def _person_cli(conn, monkeypatch, tmp_path, *args, terminal=True, tty=True):
    import io

    from rich.console import Console
    from typer.testing import CliRunner

    from devperf.cli import app
    from devperf.commands import report

    monkeypatch.setenv("DEVPERF_NOTES", str(tmp_path))
    monkeypatch.setattr(report, "open_db", lambda: conn)
    monkeypatch.setattr(report, "_stdout_tty", lambda: tty)
    screen = io.StringIO()
    monkeypatch.setattr(
        report,
        "console",
        Console(file=screen, force_terminal=terminal, color_system=None, width=160),
    )
    cmd = ["report", "person", "ann", "--since", "2026-03-01", "--until", "2026-03-10", *args]
    result = CliRunner().invoke(app, cmd)
    assert result.exit_code == 0, result.output
    return screen.getvalue(), result.output


def test_person_report_shows_1x1_notes_on_a_terminal_only(conn, monkeypatch, tmp_path):
    _closed_item(conn)
    conn.commit()
    (tmp_path / "ann.md").write_text(NOTES, encoding="utf-8")
    before = conn.total_changes

    screen, out = _person_cli(conn, monkeypatch, tmp_path)
    assert "📓 2026-03-05 · shipped 2026-02-20 → 2026-03-05" in screen
    assert "PRIVATE-NOTE-A" in screen and "## Wins" in screen
    assert "r#1" in screen and "r#5 Fix the login" in screen and "📓 since the last 1:1" in screen
    assert "PRIVATE-NOTE-B" not in screen  # its meeting is before the window
    assert "PRIVATE-NOTE-C" not in screen  # under a malformed heading
    assert "ann.md line 8: heading isn't `# YYYY-MM-DD`" in out

    # --format md and piped output can land on disk: no note text, one line on stderr instead.
    # Rich calls a redirected stdout a terminal under FORCE_COLOR: the real fd decides.
    for args, terminal, tty in (
        (["--format", "md"], True, True),
        ([], False, False),
        ([], True, False),
    ):
        screen, out = _person_cli(conn, monkeypatch, tmp_path, *args, terminal=terminal, tty=tty)
        assert "PRIVATE-NOTE" not in screen + out
        assert "1:1 notes not shown (1 in this window)" in out

    # reading notes never writes to the database
    assert conn.total_changes == before
    assert not any("PRIVATE-NOTE" in line for line in conn.iterdump())


def test_person_report_skips_the_empty_stretch_of_a_1x1_on_the_first_day(
    conn, monkeypatch, tmp_path
):
    (tmp_path / "ann.md").write_text("# 2026-03-01\nKickoff.\n", encoding="utf-8")
    screen, _ = _person_cli(conn, monkeypatch, tmp_path)
    assert "📓 2026-03-01 ─" in screen and "Kickoff." in screen
    assert "2026-03-01 → 2026-03-01" not in screen
    assert "📓 since the last 1:1 · shipped 2026-03-01 → 2026-03-10" in screen


def test_person_report_withholds_notes_when_handles_differ_only_by_case(
    conn, monkeypatch, tmp_path
):
    (tmp_path / "ann.md").write_text(NOTES, encoding="utf-8")
    conn.execute("INSERT INTO people (id, handle, name, created_at) VALUES (4, 'Ann', 'A', 'x')")
    screen, out = _person_cli(conn, monkeypatch, tmp_path)
    assert "PRIVATE-NOTE" not in screen + out
    assert "handle ann collides with Ann on case-insensitive disks" in out


def test_stdout_tty_checks_the_real_file_descriptor(monkeypatch):
    import io
    import sys

    from devperf.commands import report

    monkeypatch.setattr(sys, "stdout", io.StringIO())  # no fileno(): not a terminal
    assert report._stdout_tty() is False
    with open(os.devnull, "w") as devnull:
        monkeypatch.setattr(sys, "stdout", devnull)
        assert report._stdout_tty() is False


def test_person_report_without_notes_prints_one_dim_line(conn, monkeypatch, tmp_path):
    screen, _ = _person_cli(conn, monkeypatch, tmp_path)
    assert screen.count("📓") == 1 and "no 1:1 notes in this window" in screen


def test_employment_filter_uses_the_type_on_the_day(conn):
    conn.executescript(
        """
        INSERT INTO person_status (person_id, status, effective_from, recorded_at) VALUES
            (1, 'active', '2026-01-01', 'x'), (2, 'active', '2026-01-01', 'x');
        INSERT INTO person_role (person_id, title, level, employment, effective_from,
                                 effective_to, recorded_at) VALUES
            (1, 'E I', 1, 'fte', '2026-01-01', NULL, 'x'),
            (2, 'E I', 1, 'contractor', '2026-01-01', '2026-03-03', 'x'),
            (2, 'E I', 1, 'fte', '2026-03-03', NULL, 'x');
        """
    )
    # bob's reviews on 2026-03-02 happened while he was a contractor
    contractor = Filters(employment="contractor")
    assert metrics.reviews(conn, contractor, "total", "person").rows[0][1] == "bob"
    assert not metrics.reviews(conn, Filters(employment="fte"), "total", "person").rows
    by_month = {r.handle: r.employment for r in metrics.stack_rank(conn, Filters(), "month")}
    assert by_month == {"ann": "fte", "bob": "fte"}  # type as of the end of the bucket
    rows = metrics.stack_rank(conn, Filters(employment="fte", until="2026-03-03"), "total")
    assert [r.handle for r in rows] == ["ann"]


def test_reverts_credit_the_reverted_author_once_per_piece_of_work(conn):
    d2 = "2026-03-03T"
    conn.executescript(
        f"""
        INSERT INTO repos (id, source, org, project, name, full_name, external_id,
                           first_seen_at, last_seen_at)
        VALUES (2, 'ado', 'a', 'P', 'r', 'P/r', 'R2', '2026-01-01', '2026-01-01');
        INSERT INTO identities (id, person_id, source, external_id, is_bot) VALUES
            (41, 2, 'ado', 'bob@example.org', 0), (42, 3, 'ado', 'cy@example.org', 0);
        -- 🐙 bob reverts ann's PR 1 a day after it merged (and again later: counted once);
        -- ann's alt account reverts her PR 2; cy reverts bob's revert (re-applying: not counted)
        -- and an open revert of PR 2 hasn't landed
        INSERT INTO pull_requests (id, source, repo_id, number, external_id, author_id, state,
                                   created_at, merged_at, reverts_pr, fetched_at) VALUES
            (3, 'gh', 1, 3, 'P3', 21, 'merged', '{d2}00:00:00Z', '{d2}08:00:00Z', 1, 'x'),
            (4, 'gh', 1, 4, 'P4', 21, 'merged', '{d2}09:00:00Z', '{d2}10:00:00Z', 1, 'x'),
            (5, 'gh', 1, 5, 'P5', 12, 'merged', '{DAY}11:00:00Z', '{DAY}12:00:00Z', 2, 'x'),
            (6, 'gh', 1, 6, 'P6', 31, 'merged', '{d2}11:00:00Z', '{d2}12:00:00Z', 3, 'x'),
            (7, 'gh', 1, 7, 'P7', 31, 'open', '{d2}11:00:00Z', NULL, 2, 'x'),
        -- 🔷 bob's PR 20 reverted by cy's PR 21 (matched by title at ingest)
            (20, 'ado', 2, 20, '20', 41, 'merged', '{DAY}00:00:00Z', '{DAY}06:00:00Z', NULL, 'x'),
            (21, 'ado', 2, 21, '21', 42, 'merged', '{DAY}07:00:00Z', '{DAY}09:00:00Z', 20, 'x'),
        -- a revert of a PR's merge commit is that PR's revert, credited to its author (cy), not
        -- to the merge commit's author (bob): 🐙 inside an unmatched revert PR 10, 🔷 direct
            (9, 'gh', 1, 9, 'P9', 31, 'merged', '{DAY}12:00:00Z', '{DAY}13:00:00Z', NULL, 'x'),
            (10, 'gh', 1, 10, 'P10', 11, 'merged', '{d2}12:00:00Z', '{d2}13:00:00Z', NULL, 'x'),
            (22, 'ado', 2, 22, '22', 42, 'merged', '{DAY}09:00:00Z', '{DAY}10:00:00Z', NULL, 'x');
        -- 🌿 cy reverts bob's direct commit; the revert commits inside revert PR 3, and a
        -- revert of PR 2's merge commit, are the same reverts as the PR rows (not counted twice)
        INSERT INTO commits (source, repo_id, sha, author_id, authored_at, committed_at,
                             pr_number, reverts_sha) VALUES
            ('gh', 1, 'o1', 21, '{DAY}00:00:00Z', '{DAY}00:00:00Z', NULL, NULL),
            ('gh', 1, 'r1', 31, '{DAY}06:00:00Z', '{DAY}06:00:00Z', NULL, 'o1'),
            ('gh', 1, 'm1', 11, '{DAY}08:00:00Z', '{DAY}08:00:00Z', 1, NULL),
            ('gh', 1, 'r2', 21, '{d2}07:00:00Z', '{d2}07:00:00Z', 3, 'm1'),
            ('gh', 1, 'm2', 11, '{DAY}10:00:00Z', '{DAY}10:00:00Z', 2, NULL),
            ('gh', 1, 'r3', 21, '{DAY}11:00:00Z', '{DAY}11:00:00Z', NULL, 'm2'),
            ('ado', 2, 'o2', 41, '{DAY}00:00:00Z', '{DAY}01:00:00Z', NULL, NULL),
            ('ado', 2, 'r4', 41, '{DAY}02:00:00Z', '{DAY}03:00:00Z', NULL, 'o2'),
            ('gh', 1, 'm9', 21, '{DAY}13:00:00Z', '{DAY}13:00:00Z', 9, NULL),
            ('gh', 1, 'r9', 11, '{d2}12:00:00Z', '{d2}12:00:00Z', 10, 'm9'),
            ('ado', 2, 'm22', 41, '{DAY}10:00:00Z', '{DAY}10:00:00Z', 22, NULL),
            ('ado', 2, 'r22', 41, '{DAY}14:00:00Z', '{DAY}14:00:00Z', NULL, 'm22');
        """
    )
    rows = conn.execute(
        "SELECT kind, source, person_id, ref, revert_ref, to_revert_h, is_self FROM m_reverts"
        " ORDER BY source, kind, ref"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("commit", "ado", 2, "o2", "r4", pytest.approx(2), 1),
        ("pr", "ado", 2, "20", "21", pytest.approx(3), 0),
        ("pr", "ado", 3, "22", "r22", pytest.approx(4), 0),
        ("commit", "gh", 2, "o1", "r1", pytest.approx(6), 0),
        ("pr", "gh", 1, "1", "3", pytest.approx(24), 0),
        ("pr", "gh", 1, "2", "5", pytest.approx(2), 1),
        ("pr", "gh", 3, "9", "r9", pytest.approx(24), 0),  # landed when PR 10 merged
    ]
    first = conn.execute("SELECT * FROM m_reverts LIMIT 1").fetchone().keys()
    assert first[:5] == ["kind", "source", "scope", "identity_id", "person_id"] and "at" in first
    pr_ids = conn.execute("SELECT kind, pr_id IS NULL FROM m_reverts").fetchall()
    assert all(is_null == (kind == "commit") for kind, is_null in pr_ids)

    rep = metrics.reverts(conn, Filters(), "total", "person")
    by_person = {r[1]: r for r in rep.rows}
    # reverted · PRs · commits · by self · median · p75
    assert by_person["ann"][2:6] == [2, 2, 0, 1]
    assert by_person["ann"][6] == pytest.approx(13)
    assert by_person["ann"][8] == ["🐙 o/r#2", "🐙 o/r#1"]
    assert by_person["bob"][2:6] == [3, 1, 2, 1]
    assert by_person["bob"][8] == ["🔷 P/r@o2", "🐙 o/r@o1", "🔷 P/r#20"]
    assert by_person["cy"][2:7] == [2, 2, 0, 0, pytest.approx(14)]
    ado_only = metrics.reverts(conn, Filters(source="ado"), "month", "person")
    assert [r[:3] for r in ado_only.rows] == [["2026-03", "bob", 2], ["2026-03", "cy", 1]]
    assert rep.default_sort == "reverted"
