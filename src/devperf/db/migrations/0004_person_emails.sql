-- 🗄️ 0004 — 👥 extra commit emails per person (personal addresses, `+work` aliases…).
-- Commits whose email matches one are attributed to that person by `devperf roster import`.

CREATE TABLE person_emails (
    id        INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    email     TEXT NOT NULL COLLATE NOCASE UNIQUE
);
CREATE INDEX ix_person_emails_person ON person_emails(person_id);
CREATE INDEX ix_commits_author_email ON commits(author_email);
