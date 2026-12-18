# Data model 🗄️

The SQLite schema and how repo state is tracked over time. Migrations live in `src/devperf/db/migrations/`, metric definitions in `src/devperf/db/views.sql`. Back to the [README](../README.md).

Status and repo state are **dated periods** `[effective_from, effective_to)`. They are never
overwritten, so any question can be asked "as of" a date.

```mermaid
erDiagram
    people ||--o{ identities : "has accounts"
    people ||--o{ person_status : "status over time"
    people ||--o{ person_role : "title, level, employment over time"
    people ||--o{ person_emails : "extra commit emails"
    person_role }o--o| level_targets : "expected score for the level"
    repos ||--o{ repo_state : "state over time"
    repos ||--o{ pull_requests : has
    repos ||--o{ commits : has
    repos ||--o{ work_items : has
    identities ||--o{ pull_requests : opens
    pull_requests ||--o{ pr_events : timeline
    pull_requests ||--o{ reviews : gets
    pull_requests ||--o{ pr_comments : gets
    pull_requests ||--o{ pr_assignees : has
    pull_requests ||--o{ pr_links : "closes / mentions"
    pull_requests ||--o{ pr_commits : "own commits (squash candidates)"
    pull_requests ||--o{ pr_policies : "ADO branch policies"
    pull_requests ||--o{ pr_builds : "ADO pipeline runs (repo_id + pr_number)"
    people |o--o{ calendar_owners : "linked Outlook calendar"
    calendar_owners ||--o{ calendar_fetches : "months fetched"
    calendar_owners ||--o{ calendar_blocks : "free/busy"
    calendar_owners ||--o{ calendar_days : "hours per working day"
    calendar_owners ||--o{ calendar_events : "your own calendar's sync"
    people ||--o{ person_hours : "working hours over time"
    sync_runs ||--o{ sync_run_scopes : "per repo / project"

    people {
        int id PK
        text handle UK
        text name
        text team
    }
    identities {
        int id PK
        int person_id FK "NULL = seen, not on roster"
        text source "gh | ado"
        text external_id "gh login | ado UPN"
    }
    person_status {
        int person_id FK
        text status "active | ooo | leave | departed"
        date effective_from
        date effective_to "NULL = current"
    }
    person_role {
        int person_id FK
        text title
        int level "ordinal, 1 = most junior"
        text employment "fte · contractor · intern"
        date effective_from
        date effective_to "NULL = current"
    }
    person_emails {
        int person_id FK
        text email UK "personal / +alias commit emails"
    }
    level_targets {
        int level "same ordinal as person_role.level"
        real target "expected rank score, 1.00 = center"
        date effective_from
        date effective_to "NULL = current"
    }
    calendar_owners {
        text token PK "Outlook's redacted owner id"
        int person_id FK "NULL = not linked yet"
        int work_start_min "Outlook working hours"
        int work_end_min
        text sync_since "set for your own calendar"
        text added_at "when you added it in Outlook"
    }
    calendar_events {
        text token FK
        text item_id "Outlook ImmId"
        text received_at "newest version wins"
        int deleted
        text start_at
        text end_at
        text show_as
        text recurrence "JSON pattern, skipped and moved occurrences"
    }
    person_hours {
        int person_id FK
        text schedule "mon-thu 08:00-17:00, fri 08:00-12:00"
        date effective_from
        date effective_to "NULL = current"
    }
    calendar_fetches {
        text token FK
        text window_start "a newer fetch replaces the window"
        text window_end
        text fetched_at
    }
    calendar_blocks {
        text token FK
        text start_at
        text end_at
        text show_as "free | tentative | busy | oof | elsewhere"
    }
    calendar_days {
        text token FK
        date day "working days inside fetched windows"
        real work_h
        real ooo_h
        real meeting_h "busy outside OOO"
        real tentative_h "counts as free"
        real focus_h "free in 2h+ blocks"
    }
    repos {
        int id PK
        text source "gh | ado"
        text full_name "org/x | Project/x"
        text external_id UK
        text pushed_at
        int is_archived
    }
    repo_state {
        int repo_id FK
        text state "active | dormant | archived | deleted"
        date effective_from
        date effective_to "NULL = current"
        text reason "auto: … | manual"
    }
    sync_runs {
        int id PK
        text source
        text kind "discover | backfill | sync"
        text status "running | ok | failed"
        date since "backfill start date"
        text scope "NULL = all repos, else --repo"
    }
    sync_run_scopes {
        int run_id PK
        text scope PK "gh repo | ado project"
        text status "pending | running | ok | failed"
        text detail "JSON counts so far"
    }
    watermarks {
        text source PK
        text scope PK "gh repo | ado project | ado repo"
        text entity PK "pulls | issues | commits | work_items | builds"
        text value "run start (UTC)"
    }
    pull_requests {
        int id PK
        text source
        int number
        int author_id FK "opener = author"
        text state "open | merged | closed"
        int created_as_draft
        text first_commit_at "⏱️ earliest commit authored_at on the PR"
        text created_at
        text merged_at
        int checks_fetched "1 = ADO policies pulled: approved → merged can be split"
        int reverts_pr "⏪ number of the PR it reverts (same repo)"
        text merge_sha "merge / squash / last rebased commit"
        int merge_parents "gh: 2 = merge commit, 1 = squash or rebase"
        text merge_strategy "ado: noFastForward | squash | rebase | rebaseMerge"
    }
    pr_commits {
        int pr_id FK
        text sha
        int author_id FK "NULL = email not linked"
        text author_email
        text authored_at
    }
    pr_policies {
        int pr_id FK
        text type "Build | Minimum number of reviewers | Status | …"
        int is_build "build validation = CI"
        int is_blocking "required and enabled"
        text status "queued | running | approved | rejected | notApplicable | broken"
        text started_at
        text completed_at "latest evaluation only"
        int definition_id "pipeline a build policy requires"
    }
    pr_builds {
        text external_id UK "ado build id"
        int repo_id FK
        int pr_number "the PR it built"
        text definition "pipeline name"
        text result "succeeded | failed | canceled | …"
        text queued_at
        text started_at
        text finished_at
    }
    pr_events {
        int pr_id FK
        text kind "review_requested | ready_for_review | committed | merged | …"
        text at
        int actor_id FK
        int subject_id FK "requested reviewer / assignee"
        text subject_team
    }
    reviews {
        int pr_id FK
        int reviewer_id FK
        text state "approved | changes_requested | commented | dismissed | approved_with_suggestions | waiting_for_author | rejected"
        int has_body
        int comment_count
    }
    pr_comments {
        int pr_id FK
        text kind "inline | conversation"
        text thread_id
        int is_reply
        int body_len "bodies aren't stored"
    }
    pr_links {
        int pr_id FK
        text target_key "gh:org/repo#12 | ado:123"
        text kind "closes | mentions | linked"
    }
    commits {
        int repo_id FK
        text sha
        int author_id FK "NULL = email not linked"
        text author_email
        text authored_at
        int pr_number "ado: PR merge/squash commit · gh: associated PR"
        text reverts_sha "⏪ sha of the commit it reverts"
    }
    work_items {
        int repo_id FK
        text key "gh:org/repo#12 (current name) | ado:123"
        text type
        text state
        text state_category "Proposed | InProgress | Resolved | Completed | Removed"
        text area_path "ADO only"
        text created_at
        text activated_at
        text closed_at
    }
```

## Repo lifecycle 📚

`devperf repos discover` works out each repo's state from the platform and records only the
changes. "Dormant" means no push for `DEVPERF_DORMANT_DAYS` (default 60), and the change is dated
from **when it fell off** (last push + 60d), not from when we noticed.

```mermaid
stateDiagram-v2
    [*] --> active: discovered
    active --> dormant: no push for 60d
    dormant --> active: new push
    active --> archived: archived (GitHub) / disabled (ADO)
    dormant --> archived
    active --> deleted: no longer listed
    dormant --> deleted
    archived --> deleted
    note right of dormant
        devperf repos state REPO STATE (manual) is sticky
        against active/dormant flips. Archived and
        deleted still override it.
    end note
```

Known gaps: ADO doesn't expose a repo creation date, so ADO history before the first push
we can see starts at the backfill date. Empty ADO repos show as dormant from that date.
