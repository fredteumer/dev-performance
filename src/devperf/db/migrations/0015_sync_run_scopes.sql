-- 🗄️ 0015 — 🔁 per-scope progress of a pull (`devperf data progress`). A backfill/sync plans one
-- row per scope (gh repo · ado project) as `pending`, marks it `running` when it starts, updates
-- its counts in the same transaction as each data commit, and closes it `ok` or `failed`.
CREATE TABLE sync_run_scopes (
    run_id      INTEGER NOT NULL REFERENCES sync_runs(id) ON DELETE CASCADE,
    scope       TEXT NOT NULL,               -- gh repo full_name · ado project
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'ok', 'failed')),
    started_at  TEXT,
    finished_at TEXT,
    updated_at  TEXT,
    detail      TEXT,                        -- JSON counts so far: prs, issues/work_items, commits…
    PRIMARY KEY (run_id, scope)
);
