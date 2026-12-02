# 📊 devperf

devperf is a command-line tool for engineering managers. It pulls a team's pull requests, reviews,
commits and work items from a **🐙 GitHub** org and/or an **🔷 Azure DevOps** organization into a
local SQLite database, then reports by **person**, **repo** and **time**: who is waiting on whom,
where a PR's time to merge went, how fast reviews clear, and what each person shipped between two
1:1s. Everything runs on your machine with the `gh` and `az` logins you already have. Nothing goes
to a hosted service, and devperf keeps no copy of your tokens.

## What it is, and what it isn't

devperf **is**:

- a way to see the work behind a team's numbers, cut by person, repo and time, with history that
  is never overwritten (status, roles, repo state), so any report can be run "as of" a date;
- a way to prepare a 1:1: `devperf report person` puts what someone shipped next to your notes,
  meeting by meeting;
- local and plain: SQLite, SQL views for every metric definition, and CSV or markdown output when
  you need it somewhere else.

devperf **isn't** a verdict. Metrics start a conversation; they don't end one. Every number comes
with its cause: time to merge is split into the phases a PR waited in (draft, waiting for review,
on the author, CI…) and who each wait belongs to; a rank shows the inputs behind it. Counts are
easy to game and blind to the work that doesn't leave a trace in a PR, so read them next to what
you know about the work. It also isn't a hosted dashboard, a code-quality analyzer (no code or
diffs are pulled), or a tool for watching people: calendar data is free/busy only, and 1:1 notes
are never stored or scored.

## A quick look

Sample output from a database seeded with fictional data (an `acme` org, a `platform` team of five).

Contributions per person, both platforms summed:

```text
$ devperf report contributions --team platform --since 2026-09-01 --until 2026-11-15
📊 contributions · 2026-09-01 → 2026-11-15
┏━━━┳━━━━━━━━┳━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━┓
┃ # ┃ person ┃ src ┃ 🌿 commits ┃ 🔀 opened ┃ 🔀 merged ┃ 👀 reviews ┃ 📋 closed ┃ 🧹 triaged ┃ 📋 created ┃ Σ total ┃
┡━━━╇━━━━━━━━╇━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━┩
│ 1 │ jdoe   │ gh  │         51 │        21 │        21 │         26 │        15 │          3 │          9 │     146 │
│ 2 │ asmith │ gh  │         57 │        22 │        22 │         17 │        11 │          2 │          9 │     140 │
│ 3 │ lpark  │ gh  │         35 │        14 │        14 │         26 │        10 │          2 │         15 │     116 │
│ 4 │ mchen  │ gh  │         34 │        15 │        15 │         27 │         7 │          1 │          8 │     107 │
│ 5 │ rkhan  │ gh  │         31 │        12 │        12 │         15 │         7 │          1 │         11 │      89 │
└───┴────────┴─────┴────────────┴───────────┴───────────┴────────────┴───────────┴────────────┴────────────┴─────────┘
💡 commits = landed commits excluding PR merge/squash commits (credited as merged PRs); a squash-merged PR's own commits
count instead
💡 reviews exclude self-approvals · items closed credited to the assignee
💡 🧹 triaged = items closed as not planned / duplicate (🔷 Removed), credited to whoever closed them
```

Time to merge, and where it went. Each phase belongs to someone (author, reviewer, pipeline,
process), so a slow number comes with its cause:

```text
$ devperf report merge-time --team platform --since 2026-09-01 --until 2026-11-15 --by total --format md
```

**⏱️ time to merge · % of total time per phase (2026-09-01 → 2026-11-15)**

| person | 🔀 merged | ⏱️ median | p75 | draft | →req | wait rev | on author | re-rev | CI | policy | →merge | appr→merge | no rev | most time in |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| asmith | 22 | 12.5h | 19.7h | 13% | 6% | 28% | 30% | 3% | 0% | 0% | 0% | 20% | 0% | on author (author) |
| jdoe | 21 | 13.5h | 16.9h | 20% | 4% | 34% | 16% | 4% | 0% | 0% | 0% | 22% | 0% | wait rev (reviewer) |
| lpark | 14 | 11.5h | 18.8h | 8% | 4% | 36% | 23% | 8% | 0% | 0% | 0% | 20% | 0% | wait rev (reviewer) |
| mchen | 15 | 8.7h | 24.5h | 44% | 6% | 18% | 10% | 1% | 0% | 0% | 0% | 20% | 1% | draft (author) |
| rkhan | 12 | 14.6h | 23.7h | 18% | 4% | 24% | 25% | 8% | 0% | 0% | 0% | 21% | 0% | on author (author) |

_phases: draft · →req (ready → review requested) · wait rev (→ first review) · on author (changes requested → next push) · re-rev (→ final approval) · no rev (merged without anyone else reviewing)_

_approved → merged: 🔷 CI (required PR pipeline running or pending) · policy (other required policies pending) · →merge (nothing pending, not completed yet); appr→merge = the same wait unsplit (🐙 GitHub, 🔷 PRs pulled before pipelines)_

`--prs N` lists the slowest PRs and the phase each one stalled in:

```text
$ devperf report merge-time --person asmith --prs 3 --since 2026-09-01 --until 2026-11-15 --format md
```

**⏱️ slowest 3 merged PRs (2026-09-01 → 2026-11-15)**

| person | PR | title | ⏱️ total | draft | →req | wait rev | on author | re-rev | CI | policy | →merge | appr→merge | no rev | stalled in |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| asmith | acme/web#140 | Paginate invoice list | 31.0h | 0.0h | 1.0h | 5.8h | 17.9h | 1.5h | 0.0h | 0.0h | 0.0h | 4.7h | 0.0h | on_author |
| asmith | acme/api#145 | Fix date picker in Safari | 28.9h | 11.9h | 0.9h | 10.6h | 0.0h | 0.0h | 0.0h | 0.0h | 0.0h | 5.4h | 0.0h | draft |
| asmith | acme/api#120 | Add audit log export | 28.2h | 10.9h | 0.6h | 4.7h | 6.0h | 0.5h | 0.0h | 0.0h | 0.0h | 5.6h | 0.0h | draft |

Review clearance: when someone is asked to review, how fast do they get to it?

```text
$ devperf report review-speed --team platform --since 2026-09-01 --until 2026-11-15
⏱️ reviewer clearance speed · 2026-09-01 → 2026-11-15
┏━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┳━━━━━━┳━━━━━━┳━━━━━━━━━━━━━━━━┓
┃ person ┃ 👀 requests ┃ % answered ┃ ⏱️ to first review ┃  avg ┃  p75 ┃ ⏱️ to decision ┃
┡━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━╇━━━━━━╇━━━━━━╇━━━━━━━━━━━━━━━━┩
│ asmith │          11 │       100% │               2.5h │ 3.8h │ 5.8h │           2.5h │
│ jdoe   │          20 │       100% │               1.8h │ 2.4h │ 2.8h │           1.8h │
│ lpark  │          20 │       100% │               5.0h │ 4.8h │ 7.2h │           5.0h │
│ mchen  │          21 │       100% │               5.8h │ 6.7h │ 8.9h │           5.8h │
│ rkhan  │          11 │       100% │               2.6h │ 2.8h │ 3.9h │           2.6h │
└────────┴─────────────┴────────────┴────────────────────┴──────┴──────┴────────────────┘
💡 requests = individual review requests (not self-added reviewers; 🔷 reviewers a branch policy added count only once
they vote)
💡 first review = median of answered requests; avg is skewed by a few stale requests
```

The 1:1 view starts with a summary, then a chart per day, per-repo numbers, the previous window
for comparison, merged PRs, open PRs, reviews waiting on them and your 📓 notes (first lines shown):

```text
$ devperf report person jdoe --since 2026-10-19 --until 2026-11-02
👥 Jane Doe (@jdoe) · Senior Software Engineer (lvl 3) · fte · platform  2026-10-19 → 2026-11-02
🏆 rank #1 of 5 (↑1 from #2) · score 1.17 (🎯 1.10, +0.07) · pctl 62 · strongest 👀 reviews p100 · weakest 📋 closed p25
📊 21 contributions (-7 vs previous): 8 🌿 commits · 2 🔀 opened · 2 🔀 merged · 6 👀 reviews · 1 📋 closed · 2 📋 created (+ 💬 13 comments on others' PRs)
🔀 2 merged · +277/−213 lines, 245 per PR
👀 1.5 reviews by 1.0 reviewers per reviewed PR · 0% merged unreviewed
⏱️ median time to merge 11.6h · time went to: on author 36% (author) · wait rev 33% (reviewer) · appr→merge 18% (pipeline)
🌴 calendar: none linked for this window (devperf roster calendars)
```

The stack rank (`devperf report rank`) scores ten inputs, with reverts and review push-back
weighted double, against level targets you set. It's the easiest report to over-read; see
[docs/reports.md](docs/reports.md) for how it's built and its limits. Every report is
described there.

## Requirements

- **macOS** or **Linux**. Release binaries cover macOS on Apple silicon and Linux x86_64 (glibc
  2.35+: Ubuntu 22.04, Debian 12 or newer); anything else installs from source.
- 🐙 [`gh`](https://cli.github.com) (2.17+) logged in, for a GitHub org and to download releases.
- 🔷 [`az`](https://learn.microsoft.com/cli/azure/install-azure-cli) with the `azure-devops`
  extension, logged in, for an Azure DevOps organization.
- 📦 [`uv`](https://docs.astral.sh/uv/) to install from source; `sqlite3` (optional) for tab
  completion of people and repos.
- Read access to the GitHub org and/or Azure DevOps organization you report on.
- 🌴 Optional, macOS only: the Outlook desktop app (new Outlook for Mac), for calendar time.

In a checkout, `make deps` checks all of them and prints the install command for your OS for
anything missing (`make deps INSTALL=1` offers to run each one, asking first). Once devperf is
installed, `devperf setup deps` does the same. Details: [docs/install.md](docs/install.md).

## Install

**📦 A release binary** (macOS on Apple silicon, Linux x86_64; no checkout, uv or Python needed).
The installer downloads with a logged-in `gh`, checks the release's `SHA256SUMS`, and installs to
`~/.local/bin/devperf`:

```sh
gh release download -R fredteumer/dev-performance -p install.sh --clobber
sh install.sh            # the latest release; sh install.sh v0.2.0 for a given one
```

In a checkout, `make install-release [VERSION=v0.2.0]` does the same.

**🔧 From source** (to change the code):

```sh
git clone https://github.com/fredteumer/dev-performance && cd dev-performance
make deps                # 🔧 gh, az (+ azure-devops), uv, sqlite3: found, or how to install them
make install             # 📦 `devperf` in ~/.local/bin (editable, deps pinned to uv.lock)
```

Both write tab completion for zsh or bash and tell you if `~/.local/bin` isn't on your `PATH`.
Installing by hand, completion and building a binary: [docs/install.md](docs/install.md).

## Quick start 🚀

```sh
devperf onboard          # 🌱 the setup, step by step; rerun it to pick up where you left off
```

`devperf onboard` walks through nine steps, each with a status read from what's actually set up,
so a rerun resumes at the first unfinished one. Every step asks before it changes anything, and
can be skipped:

1. 🔧 **Dependencies and logins:** the tools above, `gh auth status`, `az account show`.
2. 🔧 **Orgs:** your GitHub org and/or Azure DevOps organization, checked live with your login.
3. 🔧 **Settings:** backfill start, tracking start (optional), working hours and time zone.
4. 🗄️ **Database:** creates it and applies the schema.
5. 👥 **Roster:** import a CSV, pick people from a 🐙 GitHub or 🔷 ADO team, or type them in.
   Each person is confirmed before it's saved; someone on both platforms gets both accounts.
6. 📚 **Repo scope:** the repos your team works in, or every repo.
7. 🔁 **First backfill:** now or later. On a large ADO organization this takes a while.
8. 🔁 **Daily job:** a sync every morning (launchd on macOS, systemd on Linux).
9. 🌴 **Calendars** (macOS with Outlook): each person's calendar, added in Outlook and linked.

`devperf onboard --status` prints the checklist without asking anything, and
`devperf onboard --step roster` reruns one step (say, for a new hire). The
[manager guide](docs/manager-guide.md) covers each step by hand and the weekly and monthly
routines after setup.

Then:

```sh
devperf -h                                           # 📊 every drawer, command and flag
devperf report contributions --last 2w               # who shipped what
devperf report merge-time --last 1m --prs 10         # the slowest PRs and where they stalled
devperf report person jdoe                           # the 1:1 view
```

## Commands

`devperf <drawer> <command> [flags]`. `devperf -h` shows everything, `devperf <drawer> -h` shows full flag
help. 🚧 marks commands that aren't built yet.

| Drawer | Commands | Status |
| --- | --- | --- |
| 🌱 `onboard` | `devperf onboard [--status] [--step NAME]`: the guided setup (a command, not a drawer) | ✅ |
| 🩺 `setup` | `doctor` · `deps [--install] [--warn] [--release]` · `completion [--shell zsh\|bash]` · `schedule [--at HH:MM] [--off]` · `config [set KEY VALUE \| unset KEY]` | ✅ |
| 🗄️ `db` | `init` · `migrate` · `shell` | ✅ |
| 📚 `repos` | `discover` · `list [--state] [--source] [--as-of]` · `state <repo> <state> [--from]` · `scope [--from-roster] [--since] [--source] [--dry-run]` | ✅ |
| 👥 `roster` | `list [--status] [--team] [--as-of]` · `import [CSV]` · `add` · `status` · `role [--employment]` · `ooo HANDLE --from --to [--leave]` · `target LEVEL SCORE` · `targets [--history]` · `calendars` · `link-calendar HANDLE [ID] [--unlink]` · `hours [HANDLE SCHEDULE] [--from] [--clear]` · `unmatched [--emails]` | ✅ |
| 🔁 `data` | `backfill [--since] [--source] [--repo]` · `sync [--source] [--repo]` · `calendar [--logs]` · `export-calendar HANDLE [--from] [--days] [--format csv\|ics] [--out]` · `status` · `progress [--watch] [--every] [--all]` | ✅ |
| 📊 `report` | `contributions` · `reviews` · `review-speed` · `open-to-request` · `review-rounds` · `merge-time [--prs N]` · `ticket-to-pr` · `reverts` · `assignees` · `repo-activity [--counts]` · `touched [--summary]` · `calendar` · `rank [--values] [--levels]` · `rank-over-time` · `curve` · `person HANDLE` · reports take `--last`; tables also take `--sort` | ✅ |

`make help` lists the make targets: `deps setup install install-release completion uninstall doctor db-init backfill sync lint fmt test binary`.

## Configuration 🔧

Settings live in `<data home>/config.toml` (by default `~/.local/share/devperf/config.toml`).
`devperf onboard` writes the ones it asks about; `devperf setup config` lists every setting, its
value and where it came from, and `devperf setup config set KEY VALUE` changes one. Each setting
resolves as **CLI flag > `DEVPERF_*` environment variable > config file > default**.

```toml
gh_org = "my-org"
ado_org_url = "https://dev.azure.com/my-org"
tracking_start = "2027-01-04"   # example values
work_tz = "Europe/Berlin"
```

Defaults are neutral: no orgs, no tracking start, backfill from Jan 1 of the current year, and
your machine's time zone. Every setting, and where the data lives: [docs/configuration.md](docs/configuration.md).

## Privacy 🔒

devperf is built to keep data about people on the machine that runs it.

- **Stays local:** the database, the roster (names, accounts, status, title and level history),
  repo scope, raw API pages, calendar free/busy and 1:1 notes all live in the data home on your
  machine. In a checkout they're gitignored. devperf has no server and sends nothing anywhere;
  it only calls the GitHub and Azure DevOps APIs, with your logins.
- **Never stored:** the bodies of PRs, issues, comments and commit messages (only lengths and
  flags such as "has a comment" or "reverts #12"), code or diffs, calendar subjects, locations
  and attendees (times and show-as only), and the text of 1:1 notes. Notes are read from your
  notes folder when you run `devperf report person` and printed to a terminal only; piped or
  `--format md` output leaves them out.
- **Tokens** stay with `gh` and `az`: devperf asks them for one at runtime and never writes it to
  disk.
- **Calendars** come from the free/busy your own Outlook for Mac already caches locally for
  calendars you've added. devperf requests nothing from Microsoft's servers
  ([docs/outlook-calendar.md](docs/outlook-calendar.md)).

The raw API cache under `<data home>/raw/` does hold full responses, bodies included, so treat
the data home like any other sensitive folder.

## How it works

```mermaid
flowchart LR
    subgraph platforms[Platforms]
        GH[🐙 GitHub REST + GraphQL<br/>gh_org]
        ADO[🔷 Azure DevOps REST<br/>ado_org_url / all projects]
    end
    subgraph auth[Auth: reused CLI logins]
        GHCLI[gh auth token]
        AZCLI[az account get-access-token]
    end
    GHCLI -.-> GH
    AZCLI -.-> ADO
    GH --> SRC[sources/*.py<br/>normalise]
    ADO --> SRC
    SRC --> ING[ingest/*.py<br/>upsert + replace children]
    SRC -. gzip pages .-> RAW[🔒 data home/raw/]
    ING --> DB[(🗄️ data home/devperf.db<br/>SQLite)]
    ROSTER[👥 data home/roster.csv 🔒] --> DB
    SCOPE[📚 data home/repos.txt 🔒<br/>optional repo scope] -. only these repos .-> SRC
    DB --> VIEWS[📊 SQL views<br/>one per metric]
    VIEWS --> OUT[devperf report …<br/>box · csv · md]
    NOTES[📓 1x1/handle.md 🔒<br/>DEVPERF_NOTES] -. read for report person<br/>terminal only, never stored .-> OUT
```

`gh` and `az` provide tokens; `sources/` reads the APIs and `ingest/` writes each PR, review,
commit and work item into SQLite, idempotently, so a rerun never duplicates and `devperf data sync`
picks up where the last pull stopped. Every metric is defined once, as a SQL view
(`src/devperf/db/views.sql`); reports only filter, bucket and aggregate those views, so the
same definition feeds every report and the rank. People, their status and roles, and repo state
are dated periods, never overwritten.

More detail:

- [docs/pulling.md](docs/pulling.md): backfill, sync, repo scope, what's stored, known gaps, the daily job
- [docs/reports.md](docs/reports.md): every report and its columns, the 1:1 view, time to merge, stack rank
- [docs/data-model.md](docs/data-model.md): the ER diagram and repo lifecycle
- [docs/roster.md](docs/roster.md) and [docs/calendars.md](docs/calendars.md): people, working hours, calendar time

## Upgrading

Re-run `install.sh` for a release binary, or `git pull && make install` from source; database
migrations apply on their own. Changes that move numbers or defaults for an existing database are
in [docs/upgrading.md](docs/upgrading.md).

## Contributing

Issues and pull requests are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md); the
conventions behind the code are in [AGENTS.md](AGENTS.md). Planned work and ideas are
[GitHub issues](https://github.com/fredteumer/dev-performance/issues). To report a security
problem, see [SECURITY.md](SECURITY.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
