-- 🗃️ 0012 — ⏪ reverts: what a PR or commit reverted, resolved at ingest from its title, body or
-- commit message (which aren't stored). Both point into the same repo, and the target may not
-- be pulled (yet), so neither is a foreign key; m_reverts (views.sql) joins them.
ALTER TABLE pull_requests ADD COLUMN reverts_pr INTEGER;   -- number of the PR this PR reverts
ALTER TABLE commits ADD COLUMN reverts_sha TEXT;           -- sha of the commit this commit reverts

CREATE INDEX ix_pr_repo_number ON pull_requests(repo_id, number);
CREATE INDEX ix_pr_reverts ON pull_requests(repo_id, reverts_pr) WHERE reverts_pr IS NOT NULL;
CREATE INDEX ix_commits_reverts ON commits(repo_id, reverts_sha) WHERE reverts_sha IS NOT NULL;
