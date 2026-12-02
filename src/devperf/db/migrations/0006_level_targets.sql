-- 🗄️ 0006 — 🏆 expected rank score per level, as dated history (1.00 = the cohort's center).
-- Change with `devperf roster target LEVEL SCORE --from DATE`; reports use the target in effect.

CREATE TABLE level_targets (
    id             INTEGER PRIMARY KEY,
    level          INTEGER NOT NULL,
    target         REAL NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to   TEXT,
    note           TEXT,
    recorded_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE UNIQUE INDEX ux_level_targets_open ON level_targets(level) WHERE effective_to IS NULL;

INSERT INTO level_targets (level, target, effective_from, note) VALUES
    (1, 0.90, '2026-01-01', 'initial'),
    (2, 1.00, '2026-01-01', 'initial'),
    (3, 1.10, '2026-01-01', 'initial');
