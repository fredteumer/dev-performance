-- 🗄️ 0008 — 🌴 working hours per person, as dated history (`devperf roster hours`).
-- They beat the calendar's Outlook setting and DEVPERF_WORK_HOURS, and are the denominator for
-- calendar shares and availability. `schedule` is canonical text from `workhours.fmt`, e.g.
-- 'mon-thu 08:00-17:00, fri 08:00-12:00' (unlisted days are off).

CREATE TABLE person_hours (
    id             INTEGER PRIMARY KEY,
    person_id      INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    schedule       TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to   TEXT,
    note           TEXT,
    recorded_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX ix_person_hours ON person_hours(person_id, effective_from);
CREATE UNIQUE INDEX ux_person_hours_open ON person_hours(person_id) WHERE effective_to IS NULL;

-- Per-calendar overrides (never used) are replaced by person_hours.
ALTER TABLE calendar_owners DROP COLUMN hours_override;
