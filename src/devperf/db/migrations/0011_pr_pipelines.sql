-- 🗄️ 0011 — ⏱️ 🔷 ADO pipeline runs and branch-policy evaluations for PRs, so merge-time can
-- split "approved but not merged" into CI, policy and people time. Times and outcomes only:
-- no logs, no bodies.

-- 1 = the PR's policy evaluations were pulled with it (🔷 ADO), so its approved → merged phase
-- can be split. 0 = not known (🐙 GitHub, or 🔷 pulled before this migration): left unsplit.
ALTER TABLE pull_requests ADD COLUMN checks_fetched INTEGER NOT NULL DEFAULT 0;

-- 🔷 Pipeline (build) runs a PR triggered (reason = pullRequest, branch refs/pull/N/merge).
-- Pulled per project, not per PR, so they're keyed on their own id and point at the PR by
-- (repo_id, pr_number); a re-pulled PR keeps its runs.
CREATE TABLE pr_builds (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL CHECK (source IN ('gh', 'ado')),
    external_id   TEXT NOT NULL,          -- ado build id
    repo_id       INTEGER NOT NULL REFERENCES repos(id),
    pr_number     INTEGER NOT NULL,
    definition_id INTEGER,                -- pipeline id
    definition    TEXT,                   -- pipeline name
    status        TEXT,                   -- completed · inProgress · cancelling · notStarted · …
    result        TEXT,                   -- succeeded · partiallySucceeded · failed · canceled
    queued_at     TEXT,
    started_at    TEXT,
    finished_at   TEXT,
    fetched_at    TEXT NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX ix_pr_builds_pr ON pr_builds(repo_id, pr_number);

-- 🔷 A completed PR's branch-policy evaluations, as of the last time they were read (ADO keeps
-- only the latest per policy). Replaced only when they're read again, so a failed read keeps them.
CREATE TABLE pr_policies (
    id           INTEGER PRIMARY KEY,
    pr_id        INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    external_id  TEXT,                    -- evaluationId
    config_id    INTEGER,                 -- policy configuration id
    type         TEXT,                    -- Build · Minimum number of reviewers · Status · …
    is_build     INTEGER NOT NULL DEFAULT 0,  -- a build-validation policy (CI)
    is_blocking  INTEGER NOT NULL DEFAULT 0,  -- required and enabled
    status       TEXT NOT NULL,           -- queued · running · approved · rejected · notApplicable · broken
    started_at   TEXT,                    -- first evaluated on this PR
    completed_at TEXT,                    -- last finished evaluating
    build_id     TEXT,                    -- the build a build policy last ran
    definition_id INTEGER                 -- the pipeline a build policy requires
);
CREATE INDEX ix_pr_policies_pr ON pr_policies(pr_id);
