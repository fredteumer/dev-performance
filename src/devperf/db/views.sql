-- 📊 Metric definitions. Re-created on every `devperf db migrate` (after the migrations), so edit
-- here rather than in a migration. Every metric is a fact view: one row per event/PR with
-- `identity_id`, `person_id` (NULL = not on the roster), `source`, `scope` (repo full name, or
-- ADO project for work items) and `at` (the timestamp used for time bucketing). Reports filter
-- and bucket these rows; they never redefine a metric.
-- Durations are hours (REAL). Bots are excluded everywhere.

DROP VIEW IF EXISTS v_ident;
DROP VIEW IF EXISTS v_reviews;
DROP VIEW IF EXISTS v_squash_prs;
DROP VIEW IF EXISTS m_contributions;
DROP VIEW IF EXISTS m_reviews;
DROP VIEW IF EXISTS m_review_comments;
DROP VIEW IF EXISTS m_review_speed;
DROP VIEW IF EXISTS m_open_to_request;
DROP VIEW IF EXISTS m_merge_time;
DROP VIEW IF EXISTS m_ticket_to_pr;
DROP VIEW IF EXISTS m_pr_assignees;
DROP VIEW IF EXISTS m_repo_activity;
DROP VIEW IF EXISTS m_review_rounds;
DROP VIEW IF EXISTS m_pr_size;
DROP VIEW IF EXISTS m_open_prs;
DROP VIEW IF EXISTS m_review_pairs;
DROP VIEW IF EXISTS m_reverts;
DROP VIEW IF EXISTS m_pr_reverted;
DROP VIEW IF EXISTS m_pr_drafts;
DROP VIEW IF EXISTS m_calendar;
DROP VIEW IF EXISTS v_calendar;

-- 👥 pkey groups a person's accounts (gh + ado + alternates); unrostered accounts stand alone.
CREATE VIEW v_ident AS
SELECT id, person_id, source, is_bot,
       COALESCE('p' || person_id, 'i' || id) AS pkey
FROM identities;

-- 👀 Reviews with "is the reviewer the PR author?" resolved across accounts.
CREATE VIEW v_reviews AS
SELECT r.*, p.source, p.repo_id, p.author_id,
       ri.person_id AS reviewer_person_id, ri.is_bot AS reviewer_is_bot,
       (ri.pkey = ai.pkey) AS is_self
FROM reviews r
JOIN pull_requests p ON p.id = r.pr_id
JOIN v_ident ri ON ri.id = r.reviewer_id
LEFT JOIN v_ident ai ON ai.id = p.author_id;

-- 🌿 Squash-merged PRs. Their own commits are credited as `commit`s instead of the squash commit.
--   🔷 the completion merge strategy is squash.
--   🐙 GitHub doesn't record the merge method, so: merged, more than one own commit, the merge
--      commit has one parent and isn't one of the PR's own commits, and no other landed commit
--      belongs to the PR except its own commits (pushed straight to a landing branch, e.g. `dev`
--      under an open release PR). A rebase merge lands every rewritten commit, and those already
--      count; a one-commit PR lands one commit whichever way it merged.
CREATE VIEW v_squash_prs AS
SELECT p.id, p.source, p.repo_id, p.number, p.merge_sha
FROM pull_requests p
WHERE p.state = 'merged' AND (
    (p.source = 'ado' AND p.merge_strategy = 'squash')
    OR (p.source = 'gh' AND p.merge_parents = 1
        AND (SELECT COUNT(*) FROM pr_commits pc WHERE pc.pr_id = p.id) > 1
        AND NOT EXISTS (SELECT 1 FROM pr_commits pc WHERE pc.pr_id = p.id AND pc.sha = p.merge_sha)
        AND NOT EXISTS (SELECT 1 FROM commits c WHERE c.repo_id = p.repo_id
                        AND c.pr_number = p.number AND c.sha <> p.merge_sha
                        AND c.sha NOT IN (SELECT sha FROM pr_commits WHERE pr_id = p.id)))
);

-- 📊 Contributions: one row per countable act. kind:
--   commit       landed commit (default branch + merged-PR targets), excluding PR merge/squash
--                commits (those are credited as pr_merged). A squash-merged PR's own commits count
--                instead, once per SHA and only if they didn't land themselves.
--   pr_opened    PR created, by its opener
--   pr_merged    PR merged, credited to its opener
--   review       review/vote on someone else's PR
--   item_closed  work item/issue completed (not removed), credited to assignee, else closer
--   item_triaged work item/issue closed without doing it (🐙 not planned / duplicate, 🔷 Removed):
--                backlog grooming, credited to whoever closed it
--   item_created work item/issue created
CREATE VIEW m_contributions AS
SELECT 'commit' AS kind, c.source, r.full_name AS scope, c.author_id AS identity_id,
       i.person_id, c.authored_at AS at, c.sha AS ref
FROM commits c JOIN repos r ON r.id = c.repo_id JOIN v_ident i ON i.id = c.author_id
WHERE i.is_bot = 0
  -- 🐙 pr_number is the commit's associated PR, so it only marks a merge/squash commit where
  -- the PR's merge commit is unknown (🔷 always: it's set from "Merged PR N" messages).
  AND (c.pr_number IS NULL OR EXISTS (
        SELECT 1 FROM pull_requests p WHERE p.repo_id = c.repo_id AND p.number = c.pr_number
        AND p.source = c.source AND p.merge_parents IS NOT NULL))
  AND NOT EXISTS (
        SELECT 1 FROM pull_requests p WHERE p.repo_id = c.repo_id AND p.merge_sha = c.sha
        AND (p.merge_parents >= 2 OR p.id IN (SELECT id FROM v_squash_prs)))
UNION ALL
SELECT 'commit', s.source, r.full_name, pc.author_id, i.person_id, pc.authored_at, pc.sha
FROM (SELECT pc.*, ROW_NUMBER() OVER (PARTITION BY sq.repo_id, pc.sha ORDER BY pc.id) AS nth
      FROM pr_commits pc JOIN v_squash_prs sq ON sq.id = pc.pr_id) pc
JOIN v_squash_prs s ON s.id = pc.pr_id
JOIN repos r ON r.id = s.repo_id JOIN v_ident i ON i.id = pc.author_id
WHERE pc.nth = 1 AND i.is_bot = 0
  AND NOT EXISTS (SELECT 1 FROM commits c WHERE c.repo_id = s.repo_id AND c.sha = pc.sha)
UNION ALL
SELECT 'pr_opened', p.source, r.full_name, p.author_id, i.person_id, p.created_at, p.number
FROM pull_requests p JOIN repos r ON r.id = p.repo_id JOIN v_ident i ON i.id = p.author_id
WHERE i.is_bot = 0
UNION ALL
SELECT 'pr_merged', p.source, r.full_name, p.author_id, i.person_id, p.merged_at, p.number
FROM pull_requests p JOIN repos r ON r.id = p.repo_id JOIN v_ident i ON i.id = p.author_id
WHERE p.state = 'merged' AND i.is_bot = 0
UNION ALL
SELECT 'review', v.source, r.full_name, v.reviewer_id, v.reviewer_person_id, v.submitted_at,
       v.pr_id
FROM v_reviews v JOIN repos r ON r.id = v.repo_id
WHERE v.is_self = 0 AND v.reviewer_is_bot = 0 AND v.state <> 'dismissed'
UNION ALL
SELECT 'item_closed', w.source, COALESCE(r.full_name, w.project), i.id, i.person_id,
       w.closed_at, w.key
FROM work_items w LEFT JOIN repos r ON r.id = w.repo_id
JOIN v_ident i ON i.id = COALESCE(w.assignee_id, w.closed_by_id)
WHERE w.state_category = 'completed' AND w.closed_at IS NOT NULL AND i.is_bot = 0
UNION ALL
SELECT 'item_triaged', w.source, COALESCE(r.full_name, w.project), i.id, i.person_id,
       w.closed_at, w.key
FROM work_items w LEFT JOIN repos r ON r.id = w.repo_id JOIN v_ident i ON i.id = w.closed_by_id
WHERE w.state_category = 'removed' AND w.closed_at IS NOT NULL AND i.is_bot = 0
UNION ALL
SELECT 'item_created', w.source, COALESCE(r.full_name, w.project), i.id, i.person_id,
       w.created_at, w.key
FROM work_items w LEFT JOIN repos r ON r.id = w.repo_id JOIN v_ident i ON i.id = w.created_by_id
WHERE i.is_bot = 0;

-- 👀 One row per review/vote on someone else's PR. with_comments = the review carries a body
-- or at least one comment (ADO: the reviewer's comments since their previous vote).
CREATE VIEW m_reviews AS
SELECT v.id AS review_id, v.pr_id, v.source, r.full_name AS scope, v.reviewer_id AS identity_id,
       v.reviewer_person_id AS person_id, v.submitted_at AS at, v.state, v.comment_count,
       (v.comment_count > 0 OR v.has_body = 1) AS with_comments
FROM v_reviews v JOIN repos r ON r.id = v.repo_id
WHERE v.is_self = 0 AND v.reviewer_is_bot = 0 AND v.state <> 'dismissed';

-- 💬 One row per comment written on someone else's PR (thread starts and replies).
CREATE VIEW m_review_comments AS
SELECT c.id AS comment_id, c.pr_id, p.source, r.full_name AS scope, c.author_id AS identity_id,
       ci.person_id, c.created_at AS at, c.kind, c.is_reply
FROM pr_comments c
JOIN pull_requests p ON p.id = c.pr_id
JOIN repos r ON r.id = p.repo_id
JOIN v_ident ci ON ci.id = c.author_id
LEFT JOIN v_ident ai ON ai.id = p.author_id
WHERE ci.is_bot = 0 AND ci.pkey IS NOT ai.pkey;

-- ⏱️ Reviewer clearance: one row per (PR, individually requested reviewer). Reviewers who
-- added themselves (ADO "joined") and the author aren't requests. 🔷 Reviewers an ADO branch
-- policy added ("auto": a service identity, a group or nobody added them) count only if they
-- voted on the PR: policies add whole lists of people who are never expected to answer.
-- Reviewers already on the PR when it went up for review ("initial") are normal requests: ADO
-- doesn't say whether the author or a policy put them there. If a person (re-)adds an auto
-- reviewer, that's a real request, timed from the first such add. Requests made while a PR is in
-- draft start their clock at the first subsequent ready_for_review event (requests on PRs still
-- in draft are omitted; an early review before ready measures 0h). The reviewer's answer is
-- matched across all their accounts. NULL first_review_h = never reviewed.
CREATE VIEW m_review_speed AS
WITH ev AS (
    SELECT e.pr_id, e.subject_id, e.at,
           (p.source = 'ado' AND COALESCE(e.detail, '') = 'auto') AS is_auto
    FROM pr_events e JOIN pull_requests p ON p.id = e.pr_id
    WHERE e.kind = 'review_requested' AND e.subject_id IS NOT NULL
      AND COALESCE(e.detail, '') <> 'joined'
),
req AS (
    SELECT pr_id, subject_id,
           COALESCE(MIN(CASE WHEN is_auto = 0 THEN at END), MIN(at)) AS requested_at,
           MIN(is_auto) AS auto_added
    FROM ev
    GROUP BY pr_id, subject_id
),
eff AS (
    SELECT q.pr_id, q.subject_id, q.requested_at, q.auto_added,
           CASE
               WHEN COALESCE(
                   (SELECT e.kind = 'converted_to_draft'
                    FROM pr_events e
                    WHERE e.pr_id = q.pr_id
                      AND e.kind IN ('ready_for_review', 'converted_to_draft')
                      AND e.at <= q.requested_at
                    ORDER BY e.at DESC, e.id DESC
                    LIMIT 1),
                   p.created_as_draft
               ) = 1
               THEN (SELECT MIN(e.at) FROM pr_events e
                     WHERE e.pr_id = q.pr_id AND e.kind = 'ready_for_review'
                       AND e.at >= q.requested_at)
               ELSE q.requested_at
           END AS effective_at
    FROM req q
    JOIN pull_requests p ON p.id = q.pr_id
),
ans AS (
    SELECT q.pr_id, q.subject_id, q.effective_at,
        (SELECT MIN(v.submitted_at) FROM v_reviews v JOIN v_ident vi ON vi.id = v.reviewer_id
         WHERE v.pr_id = q.pr_id AND vi.pkey = si.pkey AND v.submitted_at >= q.requested_at
        ) AS first_review_at,
        (SELECT MIN(v.submitted_at) FROM v_reviews v JOIN v_ident vi ON vi.id = v.reviewer_id
         WHERE v.pr_id = q.pr_id AND vi.pkey = si.pkey AND v.submitted_at >= q.requested_at
           AND v.state IN ('approved', 'approved_with_suggestions', 'changes_requested',
                           'waiting_for_author', 'rejected')
        ) AS decision_at,
        EXISTS (SELECT 1 FROM v_reviews v JOIN v_ident vi ON vi.id = v.reviewer_id
                WHERE v.pr_id = q.pr_id AND vi.pkey = si.pkey) AS voted,
        q.auto_added, si.person_id, si.is_bot, (si.pkey = ai.pkey) AS is_self
    FROM eff q
    JOIN v_ident si ON si.id = q.subject_id
    JOIN pull_requests p ON p.id = q.pr_id
    LEFT JOIN v_ident ai ON ai.id = p.author_id
    WHERE q.effective_at IS NOT NULL
)
SELECT a.pr_id, p.source, r.full_name AS scope, a.subject_id AS identity_id, a.person_id,
       a.effective_at AS at, p.state AS pr_state,
       CASE WHEN a.first_review_at IS NOT NULL
            THEN MAX((julianday(a.first_review_at) - julianday(a.effective_at)) * 24, 0)
       END AS first_review_h,
       CASE WHEN a.decision_at IS NOT NULL
            THEN MAX((julianday(a.decision_at) - julianday(a.effective_at)) * 24, 0)
       END AS decision_h
FROM ans a JOIN pull_requests p ON p.id = a.pr_id JOIN repos r ON r.id = p.repo_id
WHERE a.is_self = 0 AND a.is_bot = 0 AND (a.auto_added = 0 OR a.voted = 1);

-- ⏱️ Author: how long a PR took to go up for review. NULL = it never did.
--   🐙 PR opened (draft or not) → first real review request.
--   🔷 draft → published (first "ready for review" toggle). ADO adds reviewers when a PR is
--      published, so a request is ≈ publish time; PRs created as non-drafts measure 0.
CREATE VIEW m_open_to_request AS
SELECT p.id AS pr_id, p.source, r.full_name AS scope, p.author_id AS identity_id, i.person_id,
       p.created_at AS at, p.created_as_draft, p.state AS pr_state,
       (julianday(CASE
            WHEN p.source <> 'ado' THEN
                (SELECT MIN(e.at) FROM pr_events e
                 WHERE e.pr_id = p.id AND e.kind = 'review_requested'
                   AND COALESCE(e.detail, '') <> 'joined')
            WHEN p.created_as_draft = 1 THEN
                (SELECT MIN(e.at) FROM pr_events e
                 WHERE e.pr_id = p.id AND e.kind = 'ready_for_review')
            ELSE p.created_at
        END) - julianday(p.created_at)) * 24 AS hours
FROM pull_requests p JOIN repos r ON r.id = p.repo_id JOIN v_ident i ON i.id = p.author_id
WHERE i.is_bot = 0;

-- ⏱️ Time to merge, decomposed. Milestones are clamped so they're monotonic and every phase
-- sums to the total:
--   first commit → created (coding, author; 0 when first_commit_at is absent or after created)
--   → ready (draft, author) → first request (to_request, author)
--   → first review by someone else (wait_review, reviewer)
--   → last approval: split into on_author (changes requested / waiting for author → next push)
--     and rereview (the rest, reviewer)
--   → merged. 🔷 ADO PRs whose policies were pulled (checks_fetched) split this wait into
--     ci (a run of a required PR pipeline in flight, or a required build policy pending;
--     runs of optional pipelines don't block a merge, so they don't count), policy (another
--     required policy pending, not overlapping CI) and merge_wait (nothing pending: people
--     hadn't completed it). Other PRs (🐙 GitHub, older 🔷 pulls) keep it whole as
--     approved_to_merge. A required policy is pending from its first evaluation to its last
--     completion if it passed, else until merge (bypassed); a passed build policy whose run
--     was pulled counts as that run instead.
-- Missing milestones collapse to the next one (e.g. merged without approval → no
-- approved_to_merge). PRs merged without any review by someone else put everything after
-- draft into no_review instead. has_first_commit = 1 when first_commit_at was recorded
-- (coding_h is real, not a fallback 0). stalled_in = the longest phase.
CREATE VIEW m_merge_time AS
WITH base AS (
    SELECT p.id, p.source, p.repo_id, p.number, p.author_id, ai.pkey AS apkey, ai.person_id,
           p.first_commit_at, p.created_at, p.merged_at, p.checks_fetched AS checks,
           CASE WHEN p.created_as_draft = 1 THEN
               (SELECT MIN(at) FROM pr_events WHERE pr_id = p.id AND kind = 'ready_for_review')
           END AS ready_at,
           (SELECT MIN(at) FROM pr_events WHERE pr_id = p.id AND kind = 'review_requested'
                AND COALESCE(detail, '') <> 'joined') AS req_at
    FROM pull_requests p JOIN v_ident ai ON ai.id = p.author_id
    WHERE p.state = 'merged' AND p.merged_at IS NOT NULL AND ai.is_bot = 0
),
rv AS (
    SELECT b.*,
        (SELECT MIN(v.submitted_at) FROM v_reviews v JOIN v_ident vi ON vi.id = v.reviewer_id
         WHERE v.pr_id = b.id AND vi.pkey <> b.apkey AND v.state <> 'dismissed'
           AND v.submitted_at <= b.merged_at) AS first_review_at,
        (SELECT MAX(v.submitted_at) FROM v_reviews v JOIN v_ident vi ON vi.id = v.reviewer_id
         WHERE v.pr_id = b.id AND vi.pkey <> b.apkey
           AND v.state IN ('approved', 'approved_with_suggestions')
           AND v.submitted_at <= b.merged_at) AS approved_at
    FROM base b
),
ms AS (
    SELECT rv.*,
        CASE WHEN first_commit_at IS NOT NULL AND julianday(first_commit_at) < julianday(created_at)
             THEN julianday(first_commit_at) ELSE julianday(created_at) END AS ms_,
        julianday(created_at) AS m0,
        julianday(merged_at) AS m5
    FROM rv
),
ms1 AS (
    SELECT ms.*, MIN(MAX(julianday(COALESCE(ready_at, created_at)), m0), m5) AS m1 FROM ms
),
ms2 AS (
    SELECT ms1.*, MIN(MAX(julianday(COALESCE(req_at, first_review_at, approved_at, merged_at)),
                          m1), m5) AS m2 FROM ms1
),
ms3 AS (
    SELECT ms2.*, MIN(MAX(julianday(COALESCE(first_review_at, approved_at, merged_at)), m2), m5)
               AS m3 FROM ms2
),
ms4 AS (
    SELECT ms3.*, MIN(MAX(julianday(COALESCE(approved_at, merged_at)), m3), m5) AS m4 FROM ms3
),
-- Each "please change" review starts a wait on the author that ends at their next push (or
-- the approval). Several such reviews before one push count once.
cr AS (
    SELECT m.id, MIN(julianday(v.submitted_at)) AS a,
           MIN(COALESCE(
               (SELECT MIN(julianday(e.at)) FROM pr_events e
                WHERE e.pr_id = m.id AND e.kind IN ('committed', 'force_pushed')
                  AND e.at > v.submitted_at), m.m4), m.m4) AS b
    FROM ms4 m JOIN v_reviews v ON v.pr_id = m.id
    WHERE v.state IN ('changes_requested', 'waiting_for_author', 'rejected')
      AND julianday(v.submitted_at) >= m.m3 AND julianday(v.submitted_at) < m.m4
    GROUP BY m.id, b
),
oa AS (SELECT id, SUM(MAX(b - a, 0)) AS on_author FROM cr GROUP BY id),
-- ⏱️ 🔷 What blocked approved → merged: CI and policy spans clipped to [m4, m5], then each
-- set's union length (gaps and islands), so overlapping runs count once.
blk AS (
    SELECT m.id, 'ci' AS kind, m.m4 AS lo, m.m5 AS hi,
           julianday(COALESCE(b.queued_at, b.started_at)) AS s,
           COALESCE(julianday(b.finished_at), m.m5) AS e
    FROM ms4 m JOIN pr_builds b
        ON b.source = m.source AND b.repo_id = m.repo_id AND b.pr_number = m.number
    WHERE m.checks = 1 AND m.m5 > m.m4
      AND EXISTS (SELECT 1 FROM pr_policies rq
                  WHERE rq.pr_id = m.id AND rq.is_build = 1 AND rq.is_blocking = 1
                    AND rq.status <> 'notApplicable' AND rq.definition_id = b.definition_id)
    UNION ALL
    SELECT m.id, CASE WHEN pp.is_build = 1 THEN 'ci' ELSE 'policy' END, m.m4, m.m5,
           julianday(pp.started_at),
           CASE WHEN pp.status = 'approved' THEN julianday(pp.completed_at) ELSE m.m5 END
    FROM ms4 m JOIN pr_policies pp ON pp.pr_id = m.id
    WHERE m.checks = 1 AND m.m5 > m.m4 AND pp.is_blocking = 1
      AND pp.status <> 'notApplicable' AND pp.started_at IS NOT NULL
      AND NOT (pp.status = 'approved' AND pp.completed_at IS NULL)
      AND NOT (pp.is_build = 1 AND pp.status = 'approved' AND EXISTS (
          SELECT 1 FROM pr_builds b WHERE b.source = m.source AND b.repo_id = m.repo_id
              AND b.pr_number = m.number AND b.external_id = pp.build_id
              AND b.definition_id = pp.definition_id))
),
iv AS (
    SELECT id, grp, MAX(s, lo) AS s, MIN(COALESCE(e, hi), hi) AS e
    FROM (SELECT blk.*, 'ci' AS grp FROM blk WHERE kind = 'ci'
          UNION ALL SELECT blk.*, 'any' FROM blk)
    WHERE s IS NOT NULL AND MAX(s, lo) < MIN(COALESCE(e, hi), hi)
),
iv1 AS (
    SELECT iv.*, MAX(e) OVER (PARTITION BY id, grp ORDER BY s, e
                              ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS reach
    FROM iv
),
iv2 AS (
    SELECT iv1.*, SUM(reach IS NULL OR s > reach) OVER (PARTITION BY id, grp ORDER BY s, e
                                                         ROWS UNBOUNDED PRECEDING) AS island
    FROM iv1
),
isl AS (SELECT id, grp, MAX(e) - MIN(s) AS len FROM iv2 GROUP BY id, grp, island),
cov AS (
    SELECT id, SUM(CASE WHEN grp = 'ci' THEN len ELSE 0 END) AS ci,
           SUM(CASE WHEN grp = 'any' THEN len ELSE 0 END) AS any_
    FROM isl GROUP BY id
),
ph AS (
    SELECT m.id, m.source, m.repo_id, m.author_id, m.person_id, m.merged_at,
           (m.first_commit_at IS NOT NULL) AS has_first_commit,
           (m.m5 - m.ms_) * 24 AS total_h,
           (m.m0 - m.ms_) * 24 AS coding_h,
           (m.m1 - m.m0) * 24 AS draft_h,
           (m.m2 - m.m1) * 24 * r AS to_request_h,
           (m.m3 - m.m2) * 24 * r AS wait_review_h,
           MIN(COALESCE(oa.on_author, 0), m.m4 - m.m3) * 24 * r AS on_author_h,
           MAX((m.m4 - m.m3) - COALESCE(oa.on_author, 0), 0) * 24 * r AS rereview_h,
           MIN(COALESCE(cov.ci, 0), m.m5 - m.m4) * 24 * r * m.checks AS ci_h,
           MAX(MIN(COALESCE(cov.any_, 0), m.m5 - m.m4) - MIN(COALESCE(cov.ci, 0), m.m5 - m.m4),
               0) * 24 * r * m.checks AS policy_h,
           MAX((m.m5 - m.m4) - MIN(COALESCE(cov.any_, 0), m.m5 - m.m4), 0) * 24 * r * m.checks
               AS merge_wait_h,
           (m.m5 - m.m4) * 24 * r * (1 - m.checks) AS approved_to_merge_h,
           (m.m5 - m.m1) * 24 * (1 - r) AS no_review_h,
           1 - r AS unreviewed
    FROM (SELECT ms4.*, first_review_at IS NOT NULL AS r FROM ms4) m
    LEFT JOIN oa ON oa.id = m.id
    LEFT JOIN cov ON cov.id = m.id
)
SELECT ph.id AS pr_id, ph.source, r.full_name AS scope, ph.author_id AS identity_id,
       ph.person_id, ph.merged_at AS at, ph.has_first_commit, ph.total_h, ph.coding_h, ph.draft_h,
       ph.to_request_h, ph.wait_review_h, ph.on_author_h, ph.rereview_h, ph.ci_h, ph.policy_h,
       ph.merge_wait_h, ph.approved_to_merge_h, ph.no_review_h, ph.unreviewed,
       CASE MAX(ph.coding_h, ph.draft_h, ph.to_request_h, ph.wait_review_h, ph.on_author_h,
                ph.rereview_h, ph.ci_h, ph.policy_h, ph.merge_wait_h, ph.approved_to_merge_h,
                ph.no_review_h)
           WHEN ph.no_review_h THEN 'no_review'
           WHEN ph.wait_review_h THEN 'wait_review'
           WHEN ph.approved_to_merge_h THEN 'approved_to_merge'
           WHEN ph.ci_h THEN 'ci'
           WHEN ph.policy_h THEN 'policy'
           WHEN ph.merge_wait_h THEN 'merge_wait'
           WHEN ph.on_author_h THEN 'on_author'
           WHEN ph.rereview_h THEN 'rereview'
           WHEN ph.to_request_h THEN 'to_request'
           WHEN ph.draft_h THEN 'draft'
           ELSE 'coding'
       END AS stalled_in
FROM ph JOIN repos r ON r.id = ph.repo_id;

-- 📋 Ticket → PR: one row per linked work item, using its earliest linked PR. Credited to that
-- PR's author. from_created_h / from_active_h are NULL when the PR predates the ticket / its
-- activation (retro-linked); retro_linked flags those.
CREATE VIEW m_ticket_to_pr AS
WITH firsts AS (
    SELECT w.id AS item_id, w.key, w.created_at AS item_created, w.activated_at,
           (SELECT p.id FROM pr_links l JOIN pull_requests p ON p.id = l.pr_id
            WHERE l.target_key = w.key ORDER BY p.created_at, p.id LIMIT 1) AS pr_id
    FROM work_items w
)
SELECT f.key AS item_key, f.pr_id, p.source, r.full_name AS scope,
       p.author_id AS identity_id, i.person_id, p.created_at AS at,
       CASE WHEN julianday(p.created_at) >= julianday(f.item_created)
            THEN (julianday(p.created_at) - julianday(f.item_created)) * 24 END AS from_created_h,
       CASE WHEN julianday(p.created_at) >= julianday(f.activated_at)
            THEN (julianday(p.created_at) - julianday(f.activated_at)) * 24 END AS from_active_h,
       julianday(p.created_at) < julianday(f.item_created) AS retro_linked
FROM firsts f
JOIN pull_requests p ON p.id = f.pr_id
JOIN repos r ON r.id = p.repo_id
JOIN v_ident i ON i.id = p.author_id
WHERE i.is_bot = 0;

-- 🔀 PR assignees: one row per (PR, assignee), tracked separately from the opener (= author).
-- GitHub only: ADO PRs have no assignee field. is_self = assigned to the PR's own author.
CREATE VIEW m_pr_assignees AS
SELECT p.id AS pr_id, p.source, r.full_name AS scope, a.identity_id, ai.person_id,
       p.created_at AS at, p.state,
       COALESCE(ai.pkey = au.pkey, 0) AS is_self,
       CASE WHEN p.merged_at IS NOT NULL
            THEN (julianday(p.merged_at) - julianday(p.created_at)) * 24 END AS to_merge_h
FROM pr_assignees a
JOIN pull_requests p ON p.id = a.pr_id
JOIN repos r ON r.id = p.repo_id
JOIN v_ident ai ON ai.id = a.identity_id
LEFT JOIN v_ident au ON au.id = p.author_id
WHERE ai.is_bot = 0;

-- 📚 Repo activity: every non-bot act on a repo (contributions + PR comments), by anyone,
-- rostered or not. Work items count only when linked to a repo (not just an ADO project).
CREATE VIEW m_repo_activity AS
SELECT r.id AS repo_id, c.source, c.scope, c.identity_id, c.person_id, c.at, c.kind
FROM m_contributions c JOIN repos r ON r.source = c.source AND r.full_name = c.scope
UNION ALL
SELECT p.repo_id, c.source, c.scope, c.identity_id, c.person_id, c.at, 'comment'
FROM m_review_comments c JOIN pull_requests p ON p.id = c.pr_id;

-- 🔁 Review rounds: one row per merged PR (non-bot opener), credited to its opener at merge.
-- Counts only what happened on or before merge, from reviewers other than the author:
--   reviews   every submitted review/vote (incl. 🐙 "commented"), minus dismissed
--   pushback  reviews that sent it back once live (changes requested / waiting for author /
--             rejected); blocking reviews submitted while the PR was in draft are excluded so
--             early draft feedback isn't penalized
--   comments  review comments and replies from others
CREATE VIEW m_review_rounds AS
SELECT p.id AS pr_id, p.source, r.full_name AS scope, p.author_id AS identity_id,
       ai.person_id, p.merged_at AS at,
       (SELECT COUNT(*) FROM m_reviews v
        WHERE v.pr_id = p.id AND v.at <= p.merged_at) AS reviews,
       (SELECT COUNT(DISTINCT vi.pkey) FROM m_reviews v JOIN v_ident vi ON vi.id = v.identity_id
        WHERE v.pr_id = p.id AND v.at <= p.merged_at) AS reviewers,
       (SELECT COUNT(*) FROM m_reviews v
        WHERE v.pr_id = p.id AND v.at <= p.merged_at
          AND v.state IN ('changes_requested', 'waiting_for_author', 'rejected')
          AND COALESCE(
              (SELECT e.kind = 'converted_to_draft'
               FROM pr_events e
               WHERE e.pr_id = p.id
                 AND e.kind IN ('ready_for_review', 'converted_to_draft')
                 AND e.at <= v.at
               ORDER BY e.at DESC, e.id DESC
               LIMIT 1),
              p.created_as_draft
          ) = 0) AS pushback,
       (SELECT COUNT(*) FROM m_review_comments c
        WHERE c.pr_id = p.id AND c.at <= p.merged_at) AS comments
FROM pull_requests p
JOIN repos r ON r.id = p.repo_id
JOIN v_ident ai ON ai.id = p.author_id
WHERE p.state = 'merged' AND p.merged_at IS NOT NULL AND ai.is_bot = 0;

-- 🔀 PR size: one row per merged PR (non-bot opener), credited to its opener at merge.
-- lines = additions + deletions. 🐙 GitHub only: ADO doesn't report line counts, so 🔷 rows
-- are NULL (left out of averages, never counted as 0).
CREATE VIEW m_pr_size AS
SELECT p.id AS pr_id, p.source, r.full_name AS scope, p.author_id AS identity_id,
       ai.person_id, p.merged_at AS at, p.additions, p.deletions, p.changed_files,
       p.additions + p.deletions AS lines
FROM pull_requests p
JOIN repos r ON r.id = p.repo_id
JOIN v_ident ai ON ai.id = p.author_id
WHERE p.state = 'merged' AND p.merged_at IS NOT NULL AND ai.is_bot = 0;

-- 🚧 Open PRs right now (non-bot opener), credited to the opener at creation. reviews = reviews
-- from others so far (m_reviews); lines NULL on 🔷 ADO.
CREATE VIEW m_open_prs AS
SELECT p.id AS pr_id, p.source, r.full_name AS scope, p.author_id AS identity_id,
       ai.person_id, p.created_at AS at, p.is_draft, p.additions + p.deletions AS lines,
       (SELECT COUNT(*) FROM m_reviews v WHERE v.pr_id = p.id) AS reviews,
       (SELECT MAX(v.at) FROM m_reviews v WHERE v.pr_id = p.id) AS last_review_at
FROM pull_requests p
JOIN repos r ON r.id = p.repo_id
JOIN v_ident ai ON ai.id = p.author_id
WHERE p.state = 'open' AND ai.is_bot = 0;

-- 🤝 Review partners: each review on someone else's PR (m_reviews) seen from both sides.
--   gave  person = reviewer, other = PR author
--   got   person = PR author, other = reviewer
-- other_pkey groups the other side's accounts (v_ident.pkey).
CREATE VIEW m_review_pairs AS
SELECT 'gave' AS kind, v.source, v.scope, v.identity_id, v.person_id, v.at, v.pr_id,
       ai.pkey AS other_pkey, ai.person_id AS other_person_id, ai.id AS other_identity_id
FROM m_reviews v JOIN pull_requests p ON p.id = v.pr_id JOIN v_ident ai ON ai.id = p.author_id
WHERE ai.is_bot = 0
UNION ALL
SELECT 'got', v.source, v.scope, p.author_id, ai.person_id, v.at, v.pr_id,
       ri.pkey, ri.person_id, ri.id
FROM m_reviews v
JOIN pull_requests p ON p.id = v.pr_id
JOIN v_ident ai ON ai.id = p.author_id
JOIN v_ident ri ON ri.id = v.identity_id
WHERE ai.is_bot = 0;

-- ⏪ Reverts: one row per reverted PR or commit, credited to the author of the work that got
-- reverted (not to whoever reverted it), at the time the revert landed. The links are resolved
-- at ingest (pull_requests.reverts_pr, commits.reverts_sha). kind:
--   pr      a merged PR undone by a merged revert PR (🐙 "Reverts owner/repo#N", or a
--           `Revert "<title>"` PR matched at ingest, which is how 🔷 ADO's revert button names
--           it), or by a landed `git revert` of a commit that shipped in it (its merge/squash
--           commit, or any commit of it: the PR opener is its author, as everywhere else)
--   commit  a landed commit that shipped in no known PR, undone by a landed `git revert`
-- A commit lands when its PR merged, else when it was committed. Revert commits inside a
-- matched revert PR are that PR's revert, not a second one. Only the first revert of a piece
-- of work counts (a matched revert PR wins over a revert commit for the same PR). Reverting a
-- revert (putting the work back) isn't counted against anyone, so work put back that way and
-- reverted again isn't counted either (an undercount). ref / revert_ref = PR number or sha of
-- the original / the revert. to_revert_h = original landed → revert landed (never negative).
-- is_self = the author reverted their own work (accounts matched by v_ident.pkey). pr_id = the
-- reverted PR (NULL for a commit).
CREATE VIEW m_reverts AS
WITH landed AS (
    SELECT c.id, c.source, c.repo_id, c.sha, c.author_id, c.reverts_sha, p.id AS pr_id,
           COALESCE(p.merged_at, c.committed_at, c.authored_at) AS landed_at,
           COALESCE(p.reverts_pr IS NOT NULL, 0) AS in_revert_pr
    FROM commits c
    LEFT JOIN pull_requests p ON p.repo_id = c.repo_id AND p.number = c.pr_number
        AND p.state = 'merged' AND p.merged_at IS NOT NULL
),
hits AS (
    SELECT o.id AS target, 'pr' AS kind, 0 AS prio, v.merged_at AS at,
           CAST(v.number AS TEXT) AS revert_ref, v.author_id AS reverter_id
    FROM pull_requests v
    JOIN pull_requests o ON o.repo_id = v.repo_id AND o.number = v.reverts_pr
    WHERE v.state = 'merged' AND v.merged_at IS NOT NULL
      AND o.state = 'merged' AND o.merged_at IS NOT NULL AND o.reverts_pr IS NULL
    UNION ALL
    SELECT COALESCE(o.pr_id, o.id), CASE WHEN o.pr_id IS NULL THEN 'commit' ELSE 'pr' END, 1,
           c.landed_at, c.sha, c.author_id
    FROM landed c
    JOIN landed o ON o.repo_id = c.repo_id AND o.sha = c.reverts_sha AND o.id <> c.id
    WHERE c.reverts_sha IS NOT NULL AND c.in_revert_pr = 0
      AND o.reverts_sha IS NULL AND o.in_revert_pr = 0
),
firsts AS (
    SELECT h.*, ROW_NUMBER() OVER (PARTITION BY h.kind, h.target
                                   ORDER BY h.prio, h.at, h.revert_ref) AS n
    FROM hits h
)
SELECT 'pr' AS kind, o.source, r.full_name AS scope, o.author_id AS identity_id, ai.person_id,
       f.at, CAST(o.number AS TEXT) AS ref, f.revert_ref,
       MAX(julianday(f.at) - julianday(o.merged_at), 0) * 24 AS to_revert_h,
       COALESCE(vi.pkey = ai.pkey, 0) AS is_self, o.id AS pr_id
FROM firsts f
JOIN pull_requests o ON o.id = f.target
JOIN repos r ON r.id = o.repo_id
JOIN v_ident ai ON ai.id = o.author_id
LEFT JOIN v_ident vi ON vi.id = f.reverter_id
WHERE f.kind = 'pr' AND f.n = 1 AND ai.is_bot = 0
UNION ALL
SELECT 'commit', o.source, r.full_name, o.author_id, ai.person_id, f.at, o.sha, f.revert_ref,
       MAX(julianday(f.at) - julianday(o.landed_at), 0) * 24,
       COALESCE(vi.pkey = ai.pkey, 0), NULL
FROM firsts f
JOIN landed o ON o.id = f.target
JOIN repos r ON r.id = o.repo_id
JOIN v_ident ai ON ai.id = o.author_id
LEFT JOIN v_ident vi ON vi.id = f.reverter_id
WHERE f.kind = 'commit' AND f.n = 1 AND ai.is_bot = 0;

-- ⏪ Reverted or not: one row per merged PR (non-bot opener, merged_at known) that isn't itself
-- a revert (reverts_pr set), credited to its opener at merge. reverted = m_reverts has it (its
-- first revert, by m_reverts' rules); reverted_at = when that revert landed; is_self = the
-- author reverted it themselves (still counted: it's their work undone). Bucketed by the merge,
-- so a late revert changes the period the PR merged in, and reverted / merged stays in [0, 1].
CREATE VIEW m_pr_reverted AS
SELECT p.id AS pr_id, p.source, r.full_name AS scope, p.author_id AS identity_id, ai.person_id,
       p.merged_at AS at, CAST(p.number AS TEXT) AS ref,
       (v.pr_id IS NOT NULL) AS reverted, v.at AS reverted_at, COALESCE(v.is_self, 0) AS is_self
FROM pull_requests p
JOIN repos r ON r.id = p.repo_id
JOIN v_ident ai ON ai.id = p.author_id
LEFT JOIN m_reverts v ON v.pr_id = p.id  -- at most one row per PR: its first revert
WHERE p.state = 'merged' AND p.merged_at IS NOT NULL AND p.reverts_pr IS NULL
  AND ai.is_bot = 0;

-- 📝 Draft PRs: one row per merged non-revert PR (non-bot opener, merged_at known), credited to
-- its opener at merge. used_draft = started as a draft or was converted to draft at any point.
-- Bucketed by the merge so used_draft / merged stays in [0, 1].
CREATE VIEW m_pr_drafts AS
SELECT p.id AS pr_id, p.source, r.full_name AS scope, p.author_id AS identity_id, ai.person_id,
       p.merged_at AS at,
       (p.created_as_draft = 1 OR EXISTS (
           SELECT 1 FROM pr_events e WHERE e.pr_id = p.id AND e.kind = 'converted_to_draft'
       )) AS used_draft
FROM pull_requests p
JOIN repos r ON r.id = p.repo_id
JOIN v_ident ai ON ai.id = p.author_id
WHERE p.state = 'merged' AND p.merged_at IS NOT NULL AND p.reverts_pr IS NULL
  AND ai.is_bot = 0;

-- 🌴 Calendar time per person per working day (Outlook free/busy, see docs/outlook-calendar.md).
-- `at` is the day; source 'outlook', scope = the calendar token. calendar_owners is the pointer
-- from token to person, so linking a calendar attributes its whole history. If a person somehow
-- has two linked calendars, a day takes the larger of each.
--   work_h     working hours that day (Outlook setting, `devperf roster hours`, or DEVPERF_WORK_HOURS)
--   ooo_h      OOO within working hours
--   meeting_h  busy outside OOO (tentative doesn't count)
--   free_h     the rest: work_h − ooo_h − meeting_h ("uptime")
--   focus_h    free time in unbroken blocks of DEVPERF_FOCUS_MIN_H (2h) or more; busy and OOO
--              break a block, tentative and working elsewhere don't. With two calendars a day
--              takes the smaller one's focus if it fits in free_h, else 0: blocks aren't merged
--              across calendars, and any value is one calendar's (0 or a sum of 2h+ blocks).
--              NULL for days derived before migration 0016 (re-run `devperf data calendar`)
CREATE VIEW m_calendar AS
SELECT 'outlook' AS source, MIN(d.token) AS scope, NULL AS identity_id, o.person_id,
       d.day AS at, MAX(d.work_h) AS work_h, MAX(d.ooo_h) AS ooo_h,
       MAX(d.meeting_h) AS meeting_h, MAX(d.tentative_h) AS tentative_h,
       MAX(MAX(d.work_h) - MAX(d.ooo_h) - MAX(d.meeting_h), 0) AS free_h,
       CASE WHEN COUNT(d.focus_h) < COUNT(*) THEN NULL
            WHEN MIN(d.focus_h) <= MAX(d.work_h) - MAX(d.ooo_h) - MAX(d.meeting_h) + 1e-6
            THEN MIN(MIN(d.focus_h), MAX(MAX(d.work_h) - MAX(d.ooo_h) - MAX(d.meeting_h), 0))
            ELSE 0 END AS focus_h
FROM calendar_days d
JOIN calendar_owners o ON o.token = d.token
WHERE o.person_id IS NOT NULL
GROUP BY o.person_id, d.day;

-- 🌴 Read-only export of everyone's calendar blocks for outside tools: one row per block, linked
-- calendars only, times in UTC. Not a metric; m_calendar is the metric.
CREATE VIEW v_calendar AS
SELECT p.handle, p.name, b.token, b.start_at, b.end_at, b.show_as,
       ROUND((julianday(b.end_at) - julianday(b.start_at)) * 24, 2) AS hours
FROM calendar_blocks b
JOIN calendar_owners o ON o.token = b.token
JOIN people p ON p.id = o.person_id;
