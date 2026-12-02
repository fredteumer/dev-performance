-- 🗄️ 0003 — 👥 title/level history, 🔁 what each run covered, 📋 work item state categories.

-- 👥 Title and level over time (promotions keep history). level is an ordinal (1 = most
-- junior) so people can be compared across levels and charted in order.
CREATE TABLE person_role (
    id             INTEGER PRIMARY KEY,
    person_id      INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    title          TEXT NOT NULL,
    level          INTEGER,
    effective_from TEXT NOT NULL,
    effective_to   TEXT,
    note           TEXT,
    recorded_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX ix_person_role ON person_role(person_id, effective_from);
CREATE UNIQUE INDEX ux_person_role_open ON person_role(person_id) WHERE effective_to IS NULL;

-- 🔁 What a run covered: since = the --since date used, scope = --repo filter (NULL = all).
-- `devperf data backfill` without --since reuses the last full backfill's since.
ALTER TABLE sync_runs ADD COLUMN since TEXT;
ALTER TABLE sync_runs ADD COLUMN scope TEXT;

-- 📋 Normalised state across platforms: proposed · in_progress · resolved · completed · removed.
ALTER TABLE work_items ADD COLUMN state_category TEXT;
ALTER TABLE work_items ADD COLUMN area_path TEXT;   -- ado area path (useful for team cuts)

UPDATE work_items SET state_category = CASE
    WHEN state = 'open' THEN 'proposed'
    WHEN state IN ('closed:not_planned', 'closed:duplicate') THEN 'removed'
    ELSE 'completed'
END
WHERE source = 'gh';
