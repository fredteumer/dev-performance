-- 🗄️ 0001 — people, identities, status history, repos, repo state history, sync bookkeeping.
-- Dates (effective_from/effective_to) are 'YYYY-MM-DD'; periods are [from, to), to NULL = current.
-- Timestamps are ISO-8601 UTC ('YYYY-MM-DDTHH:MM:SSZ').

-- 👥 People -------------------------------------------------------------------------------

CREATE TABLE people (
    id          INTEGER PRIMARY KEY,
    handle      TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    team        TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- One row per account seen on a platform. person_id NULL = seen in data but not on the roster.
CREATE TABLE identities (
    id            INTEGER PRIMARY KEY,
    person_id     INTEGER REFERENCES people(id) ON DELETE SET NULL,
    source        TEXT NOT NULL CHECK (source IN ('gh', 'ado')),
    external_id   TEXT NOT NULL,          -- gh login · ado unique name (UPN/email)
    display_name  TEXT,
    email         TEXT,
    first_seen_at TEXT,
    last_seen_at  TEXT,
    UNIQUE (source, external_id)
);
CREATE INDEX ix_identities_person ON identities(person_id);

CREATE TABLE person_status (
    id             INTEGER PRIMARY KEY,
    person_id      INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    status         TEXT NOT NULL CHECK (status IN ('active', 'ooo', 'leave', 'departed')),
    effective_from TEXT NOT NULL,
    effective_to   TEXT,
    note           TEXT,
    recorded_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX ix_person_status ON person_status(person_id, effective_from);
CREATE UNIQUE INDEX ux_person_status_open ON person_status(person_id) WHERE effective_to IS NULL;

-- 📚 Repos --------------------------------------------------------------------------------

CREATE TABLE repos (
    id             INTEGER PRIMARY KEY,
    source         TEXT NOT NULL CHECK (source IN ('gh', 'ado')),
    org            TEXT NOT NULL,         -- gh org · ado organization
    project        TEXT,                  -- ado project; NULL on gh
    name           TEXT NOT NULL,
    full_name      TEXT NOT NULL,         -- acme/foo · Project/foo
    external_id    TEXT NOT NULL,         -- gh node_id · ado repo GUID
    default_branch TEXT,
    url            TEXT,
    created_at     TEXT,                  -- platform creation time (gh only)
    pushed_at      TEXT,                  -- last push seen on the platform
    is_archived    INTEGER NOT NULL DEFAULT 0,  -- gh archived · ado disabled
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX ix_repos_full_name ON repos(full_name COLLATE NOCASE);

CREATE TABLE repo_state (
    id             INTEGER PRIMARY KEY,
    repo_id        INTEGER NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    state          TEXT NOT NULL CHECK (state IN ('active', 'dormant', 'archived', 'deleted')),
    effective_from TEXT NOT NULL,
    effective_to   TEXT,
    reason         TEXT NOT NULL,          -- 'auto: …' or 'manual'
    recorded_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX ix_repo_state ON repo_state(repo_id, effective_from);
CREATE UNIQUE INDEX ux_repo_state_open ON repo_state(repo_id) WHERE effective_to IS NULL;

-- 🔁 Sync bookkeeping --------------------------------------------------------------------

CREATE TABLE sync_runs (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,             -- gh · ado · all
    kind        TEXT NOT NULL,             -- discover · backfill · sync
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    detail      TEXT                       -- JSON counts or error text
);

CREATE TABLE watermarks (
    source     TEXT NOT NULL,
    scope      TEXT NOT NULL,              -- repo full_name, project or 'org'
    entity     TEXT NOT NULL,              -- pulls · issues · work_items · …
    value      TEXT NOT NULL,              -- usually an updated_at timestamp
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source, scope, entity)
);

-- Current state per repo, for quick reads (as-of queries use repo_state directly).
CREATE VIEW v_repo_current AS
SELECT r.*, s.state, s.effective_from AS state_since, s.reason AS state_reason
FROM repos r
LEFT JOIN repo_state s ON s.repo_id = r.id AND s.effective_to IS NULL;
