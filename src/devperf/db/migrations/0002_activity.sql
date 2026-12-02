-- 🗄️ 0002 — activity: PRs (+ timeline, reviews, comments, assignees, links), commits, work items.
-- Shared by 🐙 GitHub and 🔷 ADO. Each PR is replaced wholesale on re-pull (children cascade),
-- so pulls stay idempotent.

ALTER TABLE identities ADD COLUMN is_bot INTEGER NOT NULL DEFAULT 0;

-- 🔀 Pull requests --------------------------------------------------------------------------

CREATE TABLE pull_requests (
    id               INTEGER PRIMARY KEY,
    source           TEXT NOT NULL CHECK (source IN ('gh', 'ado')),
    repo_id          INTEGER NOT NULL REFERENCES repos(id),
    number           INTEGER NOT NULL,     -- gh number · ado pullRequestId
    external_id      TEXT NOT NULL,        -- gh node id · ado pullRequestId
    title            TEXT,
    url              TEXT,
    author_id        INTEGER REFERENCES identities(id),   -- the opener = "author"
    state            TEXT NOT NULL CHECK (state IN ('open', 'merged', 'closed')),
    is_draft         INTEGER NOT NULL DEFAULT 0,          -- now
    created_as_draft INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT,
    closed_at        TEXT,
    merged_at        TEXT,
    merged_by_id     INTEGER REFERENCES identities(id),
    base_ref         TEXT,
    head_ref         TEXT,
    additions        INTEGER,
    deletions        INTEGER,
    changed_files    INTEGER,
    fetched_at       TEXT NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX ix_pr_repo_created ON pull_requests(repo_id, created_at);
CREATE INDEX ix_pr_author_created ON pull_requests(author_id, created_at);

CREATE TABLE pr_assignees (
    pr_id       INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    identity_id INTEGER NOT NULL REFERENCES identities(id),
    PRIMARY KEY (pr_id, identity_id)
);

-- Timeline. kind: ready_for_review · converted_to_draft · review_requested ·
-- review_request_removed · assigned · unassigned · committed · force_pushed · merged ·
-- closed · reopened (ADO adds its own kinds in a later migration if needed).
CREATE TABLE pr_events (
    id           INTEGER PRIMARY KEY,
    pr_id        INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    at           TEXT NOT NULL,
    actor_id     INTEGER REFERENCES identities(id),
    subject_id   INTEGER REFERENCES identities(id),   -- requested reviewer / assignee / commit author
    subject_team TEXT,                                -- requested team (gh)
    detail       TEXT
);
CREATE INDEX ix_pr_events ON pr_events(pr_id, at);
CREATE INDEX ix_pr_events_subject ON pr_events(subject_id, kind, at);

-- 👀 Reviews. state: approved · changes_requested · commented · dismissed
-- (ado votes: approved · approved_with_suggestions · waiting_for_author · rejected)
CREATE TABLE reviews (
    id            INTEGER PRIMARY KEY,
    pr_id         INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    external_id   TEXT,
    reviewer_id   INTEGER REFERENCES identities(id),
    state         TEXT NOT NULL,
    submitted_at  TEXT NOT NULL,
    has_body      INTEGER NOT NULL DEFAULT 0,
    comment_count INTEGER NOT NULL DEFAULT 0          -- inline comments in this review
);
CREATE INDEX ix_reviews_reviewer ON reviews(reviewer_id, submitted_at);
CREATE INDEX ix_reviews_pr ON reviews(pr_id, submitted_at);

-- 💬 Comments. Bodies aren't stored, only their length.
CREATE TABLE pr_comments (
    id          INTEGER PRIMARY KEY,
    pr_id       INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    review_id   INTEGER REFERENCES reviews(id) ON DELETE CASCADE,
    external_id TEXT,
    author_id   INTEGER REFERENCES identities(id),
    kind        TEXT NOT NULL CHECK (kind IN ('inline', 'conversation')),
    thread_id   TEXT,
    is_reply    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    body_len    INTEGER
);
CREATE INDEX ix_pr_comments_author ON pr_comments(author_id, created_at);
CREATE INDEX ix_pr_comments_pr ON pr_comments(pr_id);

-- PR → work item links. target_key matches work_items.key, but the item may not be pulled
-- (yet), so this isn't a foreign key. kind: closes · mentions (AB#123) · linked (ADO).
CREATE TABLE pr_links (
    pr_id      INTEGER NOT NULL REFERENCES pull_requests(id) ON DELETE CASCADE,
    target_key TEXT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('closes', 'mentions', 'linked')),
    PRIMARY KEY (pr_id, target_key, kind)
);
CREATE INDEX ix_pr_links_target ON pr_links(target_key);

-- Commits on the default branch -------------------------------------------------------------

CREATE TABLE commits (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL CHECK (source IN ('gh', 'ado')),
    repo_id      INTEGER NOT NULL REFERENCES repos(id),
    sha          TEXT NOT NULL,
    author_id    INTEGER REFERENCES identities(id),   -- NULL when the email isn't linked to a login
    author_email TEXT,
    author_name  TEXT,
    authored_at  TEXT NOT NULL,
    committed_at TEXT,
    additions    INTEGER,
    deletions    INTEGER,
    pr_number    INTEGER,
    UNIQUE (repo_id, sha)
);
CREATE INDEX ix_commits_author ON commits(author_id, authored_at);
CREATE INDEX ix_commits_repo ON commits(repo_id, authored_at);

-- 📋 Work items: GitHub issues and ADO work items -------------------------------------------

CREATE TABLE work_items (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL CHECK (source IN ('gh', 'ado')),
    key           TEXT NOT NULL,         -- gh:acme/repo#12 · ado:12345
    repo_id       INTEGER REFERENCES repos(id),   -- gh issues
    project       TEXT,                           -- ado project
    number        INTEGER NOT NULL,
    type          TEXT,                  -- gh issue type (or 'Issue') · ado Bug / User Story / Task …
    title         TEXT,
    url           TEXT,
    state         TEXT,                  -- platform state as-is
    is_closed     INTEGER NOT NULL DEFAULT 0,
    created_by_id INTEGER REFERENCES identities(id),
    assignee_id   INTEGER REFERENCES identities(id),  -- current (first) assignee
    created_at    TEXT NOT NULL,
    activated_at  TEXT,                  -- ado: first → Active · gh: first assigned (approximation)
    closed_at     TEXT,
    closed_by_id  INTEGER REFERENCES identities(id),
    updated_at    TEXT,
    fetched_at    TEXT NOT NULL,
    UNIQUE (source, key)
);
CREATE INDEX ix_work_items_created ON work_items(created_by_id, created_at);
CREATE INDEX ix_work_items_closed ON work_items(closed_by_id, closed_at);
