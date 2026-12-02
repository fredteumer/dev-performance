-- 🗄️ 0009 — 🌴 your own calendar from Outlook's delta sync (SyncAppointmentHeader). Times,
-- show-as and recurrence only, never titles. Latest version of each item wins; deletions are kept
-- so re-reading older logs can't bring an item back. `ingest.calendar.rebuild_synced` expands
-- the items into calendar_blocks, replacing that owner's GetSchedule blocks.

CREATE TABLE calendar_events (
    token       TEXT NOT NULL REFERENCES calendar_owners(token) ON DELETE CASCADE,
    item_id     TEXT NOT NULL,          -- Outlook ImmId
    received_at TEXT NOT NULL,
    deleted     INTEGER NOT NULL DEFAULT 0,
    start_at    TEXT,                   -- first occurrence, UTC (all-day: local midnight as Z)
    end_at      TEXT,
    tz          TEXT,                   -- IANA zone the series repeats in
    all_day     INTEGER NOT NULL DEFAULT 0,
    show_as     TEXT,
    cancelled   INTEGER NOT NULL DEFAULT 0,
    recurrence  TEXT,                   -- JSON {pattern, skips, moved}; NULL for single items
    PRIMARY KEY (token, item_id)
);

-- Set for owners whose calendar we sync: everything from `sync_since` on is known.
ALTER TABLE calendar_owners ADD COLUMN sync_since TEXT;
ALTER TABLE calendar_owners ADD COLUMN synced_at TEXT;
