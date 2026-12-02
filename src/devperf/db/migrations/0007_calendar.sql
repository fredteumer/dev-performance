-- 🗄️ 0007 — 🌴 Outlook free/busy (docs/outlook-calendar.md). Times and show-as only, never subjects.
-- Blocks are keyed by Outlook's redacted owner id (`token`). `calendar_owners.person_id` points
-- the token at a person; it's resolved when reading, so linking later attributes all history.

CREATE TABLE calendar_owners (
    token          TEXT PRIMARY KEY,       -- 16-hex id from GetSchedule <SmtpAddress>pii:…;ud
    person_id      INTEGER REFERENCES people(id) ON DELETE SET NULL,
    work_start_min INTEGER,                -- the owner's Outlook working hours, local minutes
    work_end_min   INTEGER,
    work_days      TEXT,                   -- ISO weekdays, e.g. '12345'
    hours_override TEXT,                   -- 'HH:MM-HH:MM' from `devperf roster hours`; beats Outlook
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    linked_at      TEXT
);
CREATE INDEX ix_calendar_owners_person ON calendar_owners(person_id);

-- One row per owner × fetched window; a newer response for a window replaces its blocks.
CREATE TABLE calendar_fetches (
    token        TEXT NOT NULL REFERENCES calendar_owners(token) ON DELETE CASCADE,
    window_start TEXT NOT NULL,
    window_end   TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    PRIMARY KEY (token, window_start, window_end)
);

CREATE TABLE calendar_blocks (
    id       INTEGER PRIMARY KEY,
    token    TEXT NOT NULL REFERENCES calendar_owners(token) ON DELETE CASCADE,
    start_at TEXT NOT NULL,
    end_at   TEXT NOT NULL,
    show_as  TEXT NOT NULL
             CHECK (show_as IN ('free', 'tentative', 'busy', 'oof', 'elsewhere', 'other')),
    UNIQUE (token, start_at, end_at, show_as)
);
CREATE INDEX ix_calendar_blocks_span ON calendar_blocks(token, start_at, end_at);

-- Hours per owner per working day, derived from the blocks by `ingest.calendar.rebuild_days`
-- (time zones and overlap precedence can't be done in SQLite). Only days whose working hours
-- fall inside fetched windows get a row, so a missing day means "unknown", not "free".
CREATE TABLE calendar_days (
    token       TEXT NOT NULL REFERENCES calendar_owners(token) ON DELETE CASCADE,
    day         TEXT NOT NULL,
    work_h      REAL NOT NULL,
    ooo_h       REAL NOT NULL,
    meeting_h   REAL NOT NULL,             -- busy, outside OOO
    tentative_h REAL NOT NULL,             -- tentative, outside OOO and busy (counts as free)
    PRIMARY KEY (token, day)
);
