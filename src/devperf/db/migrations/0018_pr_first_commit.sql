-- 🗄️ 0018 — ⏱️ earliest commit timestamp on each PR, for coding → PR and coding → merge.
-- Populated from the PR's commits (`MIN(authored_at)`) at ingest; backfilled below for PRs
-- whose own commits are already stored in `pr_commits`. NULL for older PRs until re-pulled.

ALTER TABLE pull_requests ADD COLUMN first_commit_at TEXT;

UPDATE pull_requests
SET first_commit_at = (
    SELECT MIN(pc.authored_at) FROM pr_commits pc WHERE pc.pr_id = pull_requests.id
)
WHERE EXISTS (SELECT 1 FROM pr_commits pc WHERE pc.pr_id = pull_requests.id);
