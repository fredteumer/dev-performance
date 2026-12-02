-- 🗄️ 0014 — 🌿 commit credit for squash merges.
-- How each PR landed, plus the PR's own commits when it may have been squashed, so `commits`
-- can credit those instead of the one squash commit (see m_contributions in views.sql).

-- The commit the PR landed as: 🐙 mergeCommit (the merge or squash commit, or the last rebased
-- commit) · 🔷 lastMergeCommit.
ALTER TABLE pull_requests ADD COLUMN merge_sha TEXT;
-- 🐙 parents of mergeCommit (2 = merge commit, 1 = squash or rebase). NULL for 🔷 and for GitHub
-- PRs not re-pulled since this migration.
ALTER TABLE pull_requests ADD COLUMN merge_parents INTEGER;
-- 🔷 completionOptions.mergeStrategy: noFastForward · squash · rebase · rebaseMerge. NULL for 🐙
-- (GitHub doesn't expose the merge method).
ALTER TABLE pull_requests ADD COLUMN merge_strategy TEXT;
CREATE INDEX ix_pr_merge_sha ON pull_requests(repo_id, merge_sha);
CREATE INDEX ix_commits_pr ON commits(repo_id, pr_number);

-- A PR's own (branch) commits, pulled only for PRs that may have been squash-merged. A child of
-- the PR: replaced with it on every re-pull. Attributed like commits (login, else email).
CREATE TABLE pr_commits (
    id           INTEGER PRIMARY KEY,
    pr_id        INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    sha          TEXT NOT NULL,
    author_id    INTEGER REFERENCES identities(id),   -- NULL when the email isn't linked
    author_email TEXT,
    author_name  TEXT,
    authored_at  TEXT NOT NULL,
    UNIQUE (pr_id, sha)
);
CREATE INDEX ix_pr_commits_sha ON pr_commits(sha);
CREATE INDEX ix_pr_commits_author_email ON pr_commits(author_email);
