# AGENTS.md

Authoritative instructions for humans and agents working in this repo.
`CLAUDE.md`, `CODEX.md` and `.github/copilot-instructions.md` only point here.

## What this is

A local, terminal-first toolkit for gauging team performance across a **GitHub** org (`DEVPERF_GH_ORG`)
and an **Azure DevOps** organization (`DEVPERF_ADO_ORG_URL`, all projects: Boards,
Repos, Pipelines). It pulls activity into a local SQLite database, keeps the team
roster and repo inventory there over time, and prints reports you can cut by **person**, **repo**
and **time**. Backfill starts at `backfill_since` (default: Jan 1 of the current year).

## Stack & layout 🔧

**Python (uv) + Typer/Rich** as the front door, **SQLite** as the store, **SQL views** for
metrics. Data is pulled with `gh api` / `az devops`. `make` wraps setup and the long jobs;
everything else is the `devperf` CLI.

```
Makefile                 make help · deps · setup · install · install-release · doctor · db-init · backfill · sync · lint · test · binary
pyproject.toml           distribution `dev-performance`, module `devperf`, console script `devperf`;
                         dependency group `release` pins PyInstaller (used only by `make binary`)
install.sh               📦 installs a release binary (gh download + SHA256SUMS check); also a release asset
scripts/smoke-binary.sh  🧪 runs a built binary away from the checkout: -h, completion (zsh, bash), doctor, db init
LICENSE, NOTICE          Apache-2.0
CONTRIBUTING.md          dev setup, issue-first workflow, privacy rules for contributions (points here)
SECURITY.md              report vulnerabilities privately (GitHub's Security tab); what's in scope
src/devperf/
  __main__.py            `python -m devperf`; the release binary's entry point
  cli.py                 root command + the "drawer" help (`devperf -h`)
  onboard.py             🌱 `devperf onboard`: the setup steps, each with a status read from real state (no
                         progress file), reusing the commands that do each job; prompts via an `IO`
                         object tests script
  deps.py                🔧 the one list of CLI dependencies (gh, az + azure-devops, uv, sqlite3): checks,
                         per-OS install hints, the asking installer; stdlib-only, Python 3.9 syntax
  config.py              🔧 settings: the SETTINGS table, env > <data home>/config.toml > default
                         (`config.get(key)`), data home, `setup config set/unset` file edits
  ui.py                  shared console, enums, drawer(), @wip, stub(), open_db()
  http.py                stdlib HTTP client: retries, rate limits, GitHub Link pagination
  models.py              platform-neutral dataclasses (RepoInfo, …)
  db/__init__.py         connect(), connect_ro(), migrate(), sync_runs + sync_run_scopes helpers
  db/migrations/NNNN_*.sql   🗃️ forward-only schema migrations
  db/views.sql           📊 metric fact views (m_*), dropped + re-created on every migrate
  metrics.py             📊 report engine: filter/bucket the m_* views, aggregate, REPORTS registry
  person.py              👥 one-person 1:1 report (`devperf report person`): composes metrics + rank
  notes.py               📓 reads `<notes dir>/<handle>.md` into dated meetings (display only)
  completion.py          ⌨️ zsh and bash scripts generated from the command tree (`devperf setup completion`)
  sources/github.py      🐙 GitHub REST + GraphQL (token from `gh auth token`); yields raw nodes
  sources/ado.py         🔷 ADO REST → models (token from `az account get-access-token`)
  sources/outlook.py     🌴 Outlook for Mac logs → Schedule (free/busy) + Appointment (own calendar sync)
  ingest/common.py       Identities cache, upsert/replace helpers, watermarks, raw sink, AB# parsing
  ingest/gh.py           🐙 GraphQL nodes → pull_requests, pr_events, reviews, comments, commits…
  ingest/ado.py          🔷 PR + threads/votes/policies, PR pipeline runs, commits, work items → the same tables
  ingest/calendar.py     🌴 free/busy windows → calendar_* tables; hours per working day
  repos.py               📚 repo state derivation + dated history
  scope.py               📚 repo scope file (`<data home>/repos.txt`): parse, match per platform
                         (optional gh:/ado: prefixes), append (--from-roster)
  roster.py              👥 roster CSV parsing, identity linking, status/role/hours periods
  workhours.py           🌴 weekly working-hours schedules (parse, canonical text, per-day hours)
  commands/<drawer>.py   one module per drawer: setup (doctor, deps, completion, daily schedule: launchd on macOS, systemd on Linux, config), db, roster, repos, data, report
  commands/onboard.py    🌱 the root command `devperf onboard` (not a drawer; registered in cli.py)
roster/                  roster.example.csv and repos.example.txt templates (+ README); the real roster.csv
                         and repos.txt live in the data home
data/                    🔒 devperf.db + roster.csv + repos.txt + raw pulls (gitignored; the data home when it exists)
1x1/                     🔒📓 one-on-one notes, one <handle>.md each (gitignored; see "1:1 notes")
docs/install.md          📦 requirements, both installs, platforms, tab completion
docs/configuration.md    🔧 the settings table (one row per `config.SETTINGS` entry) and the data home
docs/pulling.md          🔁 backfill/sync, repo scope, landed commits, reverts, what's stored, daily job
docs/roster.md           👥 the roster CSV and people history commands
docs/calendars.md        🌴 calendar import, working hours, focus time, export
docs/reports.md          📊 filters, every report's columns, the 1:1 view, merge-time phases, stack rank
docs/data-model.md       🗄️ ER diagram and repo lifecycle (mermaid)
docs/upgrading.md        ⚠️ upgrade notes: changes that move numbers or defaults
docs/outlook-calendar.md 🌴 where Outlook caches free/busy locally, its format and owner ids
docs/manager-guide.md    👥 manager onboarding: setup checklist, roster + calendar linking, routines
tests/                   pytest (in-memory SQLite, no network); conftest.py points the scope file at tmp
.github/                 issue and PR templates, copilot-instructions.md
.github/workflows/       🧪 ci.yml: lint + test on PRs and main · 📦 release.yml: binaries on a vX.Y.Z tag
dist/                    📦 build output of `make binary` (gitignored, never committed)
```

**Install:** `make install` runs `uv tool install --editable .`, putting `devperf` in
`~/.local/bin` (that dir must be on `PATH`; when it isn't, `make install` (`make path-hint`),
`install.sh` and doctor (`setup.rc_file()`) name the file to add it to: `~/.zshrc` for zsh,
`~/.bash_profile` for bash on macOS, `~/.bashrc` for bash elsewhere; fish: `fish_add_path`). It's editable, so repo edits are live. It prints the
OS and login shell, writes tab completion when that shell is zsh or bash (`make completion`), and suggests
`devperf setup schedule` rather than installing the daily job itself. macOS and Linux are
supported: OS detection goes through `commands/setup.py: host()`, whose OS name comes from
`deps.os_name()` (tests monkeypatch `platform.system` / `shutil.which` and never run
`launchctl` / `systemctl`), and the
launchd plist and systemd units are pure functions (`_plist`, `_units`). 🌴 Outlook is
macOS-only: `devperf data calendar` skips with ⚠️ (exit 0) when its built-in default folder
doesn't exist; a missing `--logs` or `DEVPERF_OUTLOOK_LOGS` folder is an error.

🔧 **Dependencies** (`gh`, `az` + `azure-devops`, `uv`, `sqlite3`) are listed once, in
`deps.DEPS`, with a check command, what each is for, when it's required (gh with a GitHub org or
for a release install, az and the extension with an Azure DevOps org, uv from a checkout, sqlite3
never), a minimum version where one matters (gh 2.17.0, the first with `gh auth token`; older is
❌ too old) and an install command per package manager (brew; apt, dnf, pacman, else Homebrew
on Linux; else a URL). deps.py never reads devperf's settings: callers pass each org as
`(value, where it was set)`, from `config` in doctor and `setup deps`, so a config file only
changes the caller. `make deps` runs it as `python3 -I src/devperf/deps.py` before devperf is
installed, so it stays stdlib-only with Python 3.9 syntax (macOS's python3; a test parses it so),
reads env vars only and says so; `-I` keeps `src/devperf/http.py` from shadowing the stdlib.
`make install` runs it with `--warn` and ignores a crash. `install.sh` has no Python, so after
installing it runs the new binary's `devperf setup deps --warn --release` (smoke-binary.sh runs
it too, failing on a crash), and its one earlier check (gh, which it downloads with) uses the
same hints (`tests/test_deps.py` keeps them equal). `devperf setup doctor` reads the same list.
Installing only ever happens after a yes per tool, with the command shown first (`sudo`
included; apt installs add one `sudo apt-get update`, said in the question), and counts only if
a fresh probe then finds the tool, never by exit status. Tests replace `subprocess.run` and
never install anything.

`uv tool install` ignores `uv.lock`, so the target exports the lock as constraints first.
Otherwise the tool env drifts to newer deps (typer 0.29 dropped click param types and broke
`devperf -h`). Code that walks Typer params must duck-type (see `_value_hint` in `cli.py`).

**Release binary:** `make install-release [VERSION=vX.Y.Z]` (or `install.sh` on its own) installs a
prebuilt one-file binary instead: it downloads with `gh release download` (works whether the repo is public or private),
checks `SHA256SUMS`, runs the new binary's `--version` (so one this host can't run, say an older
glibc, leaves the old install alone), and only then replaces `~/.local/bin/devperf` by a rename.
A Rosetta shell on Apple silicon gets the arm64 binary (`sysctl hw.optional.arm64`). It writes
tab completion like `make install` (same shells, same paths); keep the two in step. In a binary, `config.FROZEN` is true
and `config.checkout()` is None, so data and notes go to `$XDG_DATA_HOME/devperf` (or
`DEVPERF_HOME`); anything that wants the checkout must go through `config.checkout()`, never
`REPO_ROOT` directly. Package data
(migrations, `views.sql`) must stay loadable through `importlib.resources`: PyInstaller bundles it
with `--collect-data devperf`, and `scripts/smoke-binary.sh` fails if it's missing.
`__version__` is hard-coded in `src/devperf/__init__.py` (a binary has no package metadata); a test
keeps it equal to `pyproject.toml`'s version.

## CI and releases 📦

- `.github/workflows/ci.yml` runs `uv sync --locked`, `make lint` and `make test` on every pull
  request and push to `main`, on Linux only. Actions are pinned by major tag, except
  `astral-sh/setup-uv`, which publishes only full version tags. CI stays Linux-only to keep it
  fast (macOS builds run only on release tags), and runner minutes cost money on a private
  repo: don't add jobs, OSes or Python versions to CI without a reason.
- `.github/workflows/release.yml` runs on a `v*` tag push. A `test` job (lint + tests, Linux) must
  pass first, so a tag on a red commit publishes nothing. It then builds with `make binary` on
  `macos-26` (arm64) and `ubuntu-22.04` (x86_64), with uv's own Python
  (`UV_PYTHON_PREFERENCE=only-managed`), each smoke-tested before upload; the Linux binary is
  smoke-tested again in a clean `ubuntu:22.04` container. PyInstaller bundles the build host's
  libs (libgcc_s…), so the Linux binary needs the build host's glibc or newer: 2.35, the
  documented floor. When GitHub retires `ubuntu-22.04`, build in a `manylinux_2_28` container
  rather than moving to a newer runner. Assets are named `devperf-<version>-<os>-<arch>` and
  published with `SHA256SUMS` and `install.sh` to the GitHub Release. Only the publish job has
  `contents: write`, and it doesn't run on a dry run. Checkouts don't persist the token, and
  `${{ }}` values reach `run:` steps through `env:`, never inline. A tag that differs from
  `pyproject.toml`'s version fails the build. `workflow_dispatch` (Actions → Release → Run
  workflow, from `main`) is a dry run: it tests and builds both binaries and publishes nothing.
- **Tag protection (recommended, a maintainer setting):** any `v*` tag publishes a release, so
  add a ruleset (Settings → Rules → Rulesets, target tags `v*`) that restricts who can create,
  update or delete them.
- **Cutting a release is the maintainer's step:** bump `version` in `pyproject.toml` and
  `src/devperf/__init__.py`, merge, then push the tag (`git tag v0.2.0 && git push origin v0.2.0`).
  Agents never push tags or create releases.

**CLI shape:** `devperf <drawer> <command> [flags]`. `devperf` / `devperf -h` prints every drawer with
its commands and arguments, generated from the command tree. `devperf <drawer> -h` gives full
flag help. A bare drawer command (`devperf list`) exits 2 and suggests the drawers that
have it (`devperf roster list`, `devperf repos list`). When adding a command: put it in its drawer module, give it a one-line
docstring (that line is what the drawer shows), and start a drawer's help with its emoji.
Mark unbuilt commands with `@wip` (shows 🚧) and remove it when the command works.

🌱 **`devperf onboard`** is the one root command outside a drawer (`devperf -h` lists it after the
drawers). Its steps (`onboard.STEPS`) each have a `check()` that reads real state (tools and
logins, `config`, the database read-only, the scope file, `setup.scheduled()`), never a progress
file (the one exception: steps you chose to skip, kept in the `onboard_skipped` setting), and a
`run(io)` that calls the existing command functions (`db init`, `data backfill`,
`setup schedule`, `data calendar`, `roster link-calendar`) or their shared helpers
(`roster.import_rows`, `repos.roster_repos`, `setup.gh_org_check`, `setup.job_status`,
`config.set_value`), so a fix there reaches the wizard too. Settings come before the database and
roster: people are dated from the history start, and `repos scope --from-roster` reads from it. Every write is asked for first; a rerun resumes at the first step
whose check isn't done. Prompts go through `onboard.IO` (Rich `Prompt`/`Confirm`); tests pass a
scripted one and fake the probes, logins, org checks and API clients. Without a TTY it prints the
checklist and the commands left (exit 0); Ctrl-C or EOF exits 130.

## Configuration conventions 🔧

- Every setting is one `Setting` row in `config.SETTINGS`: the `config.toml` key, its type, a
  default (a function, so it's computed when read) and help. The env var is always
  `DEVPERF_<KEY>`. Add a setting there and nowhere else, plus a row in docs/configuration.md
  (with its config key) and a sample in `tests/test_config.py: SAMPLES` (a test fails without one).
- Read settings with `config.get("key")` (or the path helpers `db_path()`, `notes_dir()`…) where
  they're used, never into module-level constants or default arguments at import: values are
  resolved lazily, per call, as **CLI flag > env var > config file > default**. A flag is applied by
  its command (or, for `--db`, by setting `DEVPERF_DB`). An empty variable counts as unset.
- The config file is `<data home>/config.toml` (`DEVPERF_CONFIG` overrides the path), read with
  `tomllib` once per process (`config.reload()` forgets it). It's flat: one table, scalar values.
  The data home (`DEVPERF_HOME`) and the file's own path can't come from the file.
- Bad values raise `config.ConfigError` (a `ValueError`) naming the env var, or the key and the
  file, when first read; `cli.run()` turns an uncaught one into ❌ and exit 2. `setup doctor` and
  `setup config` list every problem (`config.problems()`), and unknown keys with ⚠️.
- Only `config.set_value` / `unset_value` write the file (`devperf setup config set/unset`, and
  `devperf onboard`): validated first, edited line by line so comments and other keys stay,
  checked by re-parsing, written atomically (temp file + rename, mode kept). A value they can't edit
  safely (spread over lines) is refused, not guessed.
- Defaults are neutral: no orgs, no tracking start (`--period baseline/tracked` exit 2 and say how
  to set one), backfill from Jan 1 of the current year, the machine's time zone (else UTC).
- 📅 Where history starts (the default report window, undated roster rows, `roster hours` without
  `--from`, repos with no dates) is `db.history_start(conn)`: `backfill_since` when it's set, else
  the earliest full backfill in the database, so it doesn't move on Jan 1. Don't read
  `backfill_since` for that; it's only the first backfill's default. Report commands open the
  database with `report._open(f)`, which sets `Filters.start`.
- The daily job gets `DEVPERF_HOME` and `DEVPERF_CONFIG` pinned (absolute) to the ones in use when
  it was scheduled, `DEVPERF_WORK_TZ` too while `work_tz` is the default (the job's TZ may
  differ), plus any `DEVPERF_*` variables set then (they still override the file).
- `--db` is a flag that also reads `DEVPERF_DB`; the root callback records it with
  `config.from_flag` only when it came from the command line, so `setup config` says `flag --db`.
- Tests never see this machine's settings: `tests/conftest.py` points `DEVPERF_CONFIG` at a missing
  file, clears every setting's variable and pins `work_tz` / `backfill_since` for the fixtures.
  Change a setting in a test with `monkeypatch.setenv`, or write a config file and
  `config.reload()`; don't monkeypatch module attributes.

## Docs 📚

- **README.md** is for someone finding the repo cold: what devperf is and isn't, install, quick
  start, the command table, the data-flow diagram and links to the reference docs. Keep it short;
  details go in `docs/`.
- **docs/*.md** hold the reference: report columns (`reports.md`), settings (`configuration.md`),
  pulling (`pulling.md`), the ER model and repo lifecycle (`data-model.md`, mermaid), calendars,
  roster, install and ⚠️ upgrade notes (`upgrading.md`: anything that moves numbers or defaults
  for existing users). Keep diagrams, the command table and these docs in sync with the code in
  the same change.
- **AGENTS.md** (this file) is for agent/contributor rules and conventions;
  **CONTRIBUTING.md** is the human front door to them and **SECURITY.md** says how to report a
  vulnerability. Keep CONTRIBUTING.md's summary in step when a rule here changes.
- **docs/manager-guide.md** is the manager's step-by-step setup and routine. Keep it in sync
  when setup, roster or calendar commands change.
- Sample output in the docs comes from devperf run against a scratch database seeded with
  fictional rows (`DEVPERF_HOME` / `DEVPERF_CONFIG` pointed at a temp folder), never a real org.
- `tests/test_docs.py` fails on a relative link or `#anchor` that doesn't resolve, so moving a
  section means fixing the links to it.

## Database conventions 🗄️

- Schema changes are **new** files in `src/devperf/db/migrations/` (`NNNN_name.sql`),
  applied in order by `devperf db migrate` (and automatically by any command that opens the DB).
  Never edit a migration that has been applied; add another one.
- Dates for periods are `YYYY-MM-DD`, periods are `[effective_from, effective_to)` and
  `effective_to IS NULL` is the current row (a partial unique index enforces one open row).
  Timestamps are ISO-8601 UTC strings.
- History tables only get *changes*. Close the open period and insert a new one (see
  `repos.set_state`); never update a past period's state.
- Platform calls go through `sources/*` and return `models` dataclasses; DB logic takes
  those plain objects so it's testable without the network.
- Ingest is **upsert the parent, delete + reinsert its children** (events, reviews,
  comments, links), keyed on `UNIQUE(source, external_id)`. That keeps re-pulls idempotent.
  Commit after each repo/entity so a failure loses at most one repo.
- Watermarks are per `(source, scope, entity)` (scope = GitHub repo, ADO repo for PRs, PR
  pipeline runs and commits, ADO project for work items) and set to the run's **start** time.
  `sync` re-reads from watermark − 10 min to cover clock skew and in-flight updates; scopes with
  no watermark start at the **earliest** full backfill's date (`earliest_backfill_since`), so
  `sync` also resumes a crashed backfill and a repo added to the scope after a narrow
  `backfill --since` still gets the whole history.
  🔷 PRs and PR pipeline runs are listed per project from the earliest of its repos' watermarks,
  and a repo's PRs are only re-read if they moved since its own (`_moved_since`), so a repo added
  to the scope starts at the backfill date without re-reading the rest of the project. A repo
  without its own `pulls`/`builds` mark falls back to its project's old one (`_project_mark`:
  those predate per-repo marks and covered every repo in the project) when the project has no
  per-repo marks yet, or when the repo already has pulled PRs, builds or commits.
- Every run is a `sync_runs` row. A crash must still close it as `failed` (see `_run`).
  A pull plans its scopes (gh repo · ado project) in `sync_run_scopes` (`db.plan_scopes`) and
  writes non-zero counts with `db.scope_progress` only in the same transaction as a data commit
  (`_checkpoint` in `commands/data.py`). The two other writes carry no new rows: marking a scope
  `running` with zero counts when it starts, and, after a failed scope's rollback, recording the
  counts of its last commit (`_scope_failed`). `db.finish_run` closes a scope left `running` as
  `failed`; `pending` scopes stay pending. `devperf data progress` reads them through
  `db.connect_ro` (read-only, no migrate), must keep working while a pull holds the database, and
  never writes: an open run silent for `STALE_AFTER` is shown as stale, not fixed.
  `backfill` without `--since` reuses the last `ok`, unscoped backfill's `since`.
- Commits are **landed commits**: default branch + every branch merged PRs targeted, de-duped
  by SHA, on both platforms. Don't count only the default branch. PR merge/squash commits are
  excluded (🐙 via `pull_requests.merge_sha` / `merge_parents`, 🔷 via `pr_number`). A
  squash-merged PR's own commits (`pr_commits`, pulled only for squash candidates) count
  instead, once per SHA and not if they landed; `v_squash_prs` in `views.sql` decides what was
  squashed. Commit attribution by email covers both `commits` and `pr_commits`.
- ⏱️ 🔷 PR pipeline runs (`pr_builds`) are pulled per project (watermark entity `builds`, by
  finish time) and point at their PR by `(repo_id, pr_number)`, so they aren't PR children and
  survive a PR re-pull. Branch-policy evaluations (`pr_policies`) are read for completed PRs
  only and replaced only when a read succeeds; a failed read is a run error and keeps what was
  stored. `pull_requests.checks_fetched` says whether a PR's policies were read; only then is
  its approved → merged phase split. Store times and results only, never logs.
- Both platforms map onto the same tables. ADO-specific meanings (votes → reviews, system
  threads → `pr_events`) live in `ingest/ado.py`. Keep event `kind`s shared across sources.
- Roles (title + level + employment: fte · contractor · intern) are dated history in
  `person_role`, like status. `level` is an
  integer ordinal (1 = most junior) so it can be sorted and charted.
- People are attributed through `identities.person_id`; never match people by display name
  in a metric. Commits without a platform account are attributed by `devperf roster import` via
  ADO UPN or `person_emails`. Use `roster.set_period` for any dated person history.
- 🌴 Calendar data is **times and show-as only**: never store subjects, locations or attendees.
  Blocks are keyed by Outlook's owner token; `calendar_owners.person_id` is the only link to a
  person and is resolved when reading. `calendar_days` is derived in Python
  (`ingest.calendar.rebuild_days`) because SQLite can't do time zones; it's re-derived on
  every import, and the metric definitions on top of it still live in `views.sql`. Focus time
  (`focus_h`: free time in unbroken blocks of `DEVPERF_FOCUS_MIN_H`+, clipped to working hours) is
  derived there too, since it needs the blocks; busy and OOO break a block, tentative and working
  elsewhere don't.
  Calendars are linked to people by pairing Outlook's "add calendar" log with the fetches that
  follow it (`ingest.calendar.match_adds`); the add log never names the person, so the link
  still needs a handle. `v_calendar` is the read-only view for outside tools.
- Long jobs must show progress whether or not stdout is a terminal (`_LineProgress`).
- Paths to the DB, roster, repo scope file, raw pulls and 1:1 notes come from `config.data_home()` /
  `db_path()` / `roster_csv()` / `repos_file()` / `raw_dir()` / `notes_dir()`;
  never build them from `REPO_ROOT`.
- 📚 The repo scope file (`scope.py`) is local state like the roster, never DB state. With one,
  `discover_source` records and updates only matching repos (the full listing is used only to
  flag patterns that match nothing), `data._repos` filters every pull, and repos already in the
  database that fall out of scope are left as they were (state frozen; `repos list` says so). A
  scoped pull is a full pull: it moves watermarks and counts as the last full backfill. A
  `--repo` pull is neither: it isn't a full backfill (`sync_runs.scope` is set), and on 🔷 ADO it
  doesn't move `pulls`/`builds`/`work_items` marks (work items are skipped) but does set the
  repo's `commits` mark, as before; on 🐙 GitHub its marks are per repo and move as usual.
  `repos scope --from-roster` makes list-level calls only (🔷 PR lists per project, 🐙 one
  `contributionsCollection` query per person and year), never per-PR ones, looks only at people
  on the team at some point since `--since` (`ON_TEAM`), and only ever appends to the file,
  keeping its permissions.
- 📚 A repo is one row per platform ID (`external_id`), so a rename updates `full_name` in place.
  What is keyed by the name (watermarks, 🐙 issue keys `gh:<name>#<n>`, PR links to them) moves
  with it in `repos.follow_rename`, in the same transaction; anything new keyed by a repo name
  goes there too. `ux_work_items_gh_issue` keeps one row per GitHub issue (`repo_id`, `number`).
- Raw API pages go to `<data home>/raw/<source>/<scope>/run-NNNNN/` (gzipped, gitignored).
  Don't store bodies of PRs, issues or comments in the DB; store lengths/flags only.
- Tokens come from the existing `gh` / `az` logins at runtime and are never written to disk.

## Metric conventions 📊

Planned work lives only in GitHub issues; the README keeps no roadmap or backlog list. Work
starts from an issue (templates in `.github/`), a PR says `Closes #N` (or
`Refs #N` for part of one), and issues closed as not planned are dropped ideas, so don't
re-propose them.

- Row-level metric definitions live **only** in `db/views.sql` as `m_*` views with common
  columns `source, scope, identity_id, person_id, at` (+ metric columns). Edit the view, not a
  migration; it's re-applied on every migrate. Times are hours (`*_h`).
- `metrics.py` only filters (person/team/repo/source/window), buckets and aggregates
  (count, share, median, p75). New report = a function + a `REPORTS` entry; the CLI command is
  generated. Don't put metric logic in `commands/report.py`.
- "Someone else" is decided by `v_ident.pkey` (person, else identity), so a person's alt
  accounts never review or approve their own PRs. Self-added ADO reviewers (`detail = 'joined'`)
  aren't review requests. Reviewers a branch policy added (`auto`: added by ADO's service
  identity, a group or no actor) count in `m_review_speed` only if they voted on the PR.
  `initial` reviewers (on the PR when it went up for review) stay normal requests: ADO can't tell
  author-picked or author-marked-required from policy-required ones there.
- Report columns declare a `Col.kind`: `text` and `list` wrap (a `list` cell is a Python list,
  shown one item per line, `; `-joined in CSV, `<br>`-joined in markdown); numeric kinds never
  wrap. `render()` lets text wrap to the terminal, and if the table can't fit anyway it prints
  at natural width rather than squeezing. `--sort` / `--last` are generic: don't re-add them
  per report.
- Merge-time phases must sum to `total_h` and never go negative (`tests/test_metrics.py`).
- The CLI is the only interface. There is no TUI (removed by choice); don't add one back.
- ⌨️ Tab completion is generated from the Typer tree, so new commands and flags complete with
  no extra work. Value completers are keyed by parameter name (`completion.DYNAMIC`): name a
  new `--person`/`--team`/`--repo` flag the same way, or add an entry. Enums complete
  automatically. Tab must never start Python, so DB values come from the `sqlite3` CLI
  (`PRAGMA query_only`). Shell helpers are named `__devperf_*` so they can't collide with the
  `_devperf_<drawer>` dispatchers. zsh and bash are rendered from one walk of the tree
  (`completion.tree()`) with the same `QUERIES`, so they can't drift: add a completer kind to
  both renderers or neither. The bash script must run on bash 3.2 (macOS `/bin/bash`): no
  associative arrays, `mapfile` or `${x,,}`, and `compopt` only where it exists. DB values are
  matched in shell code, never with `compgen -W`, which would expand `$(…)` in a value, and
  quoted to suit an open `'` or `"` (else `%q`). Words bash splits at `:` are joined again
  before anything reads them. zsh goes to `~/.zfunc/_devperf`; bash to
  `${XDG_DATA_HOME:-~/.local/share}/bash-completion/completions/devperf`, from both
  `make completion` and `install.sh`, which print a line to source it (from `~/.bash_profile`
  on macOS) when bash-completion can't load it: not installed, or bash older than 4.2.
- `devperf report person` is a multi-section report, so it lives in `person.py` rather than
  `REPORTS`; it only reads `m_*` views and `stack_rank`. Its chart uses `plotext` (pinned
  `<6`: 6.x renders empty bars). Commands outside a drawer's shared flags use `@standalone`.
- Stack rank (`metrics.stack_rank`) is built only from the same `m_*` views. Inputs live in
  `RANK_INPUTS` (`RankInput`: key, label, direction, kind, weight). Quality inputs (⏪ `revert_rate`
  from `m_pr_reverted`, 🔁 `pushback_rate` from `m_review_rounds`, excluding draft-phase blocking
  reviews) and end-to-end delivery speed (⏱️ `commit_to_merge` from `m_merge_time.total_h`) weigh 2
  each; volume, review speed, ⏱️ `commit_to_pr` (`m_merge_time.coding_h` where `has_first_commit = 1`)
  and ⏱️ `ticket_to_pr` weigh 1 each; 📝 `draft_rate` (from `m_pr_drafts`) weighs 0.5 as a light
  boost for building in the open. Keep rate inputs per piece of
  work, so shipping more isn't punished, with numerator and denominator on the **same rows**
  (one per merged PR, bucketed by its merge), so a rate can't leave [0, 1] or lose events: 📝 =
  share of merged non-revert PRs that used draft (higher is better); ⏪ =
  share of merged PRs (revert PRs aside) that got reverted, self-reverts included; 🔁 =
  live push-back reviews per *reviewed* merged PR (unreviewed merges would flatter it; draft-phase
  blocking reviews are excluded). Rates are
  scored shrunk toward the cohort's pooled rate (`metrics.shrink`: (events + α·p̄) / (n + α),
  α = `config.rate_prior_n()`, validated where rank runs), so `rank_inputs` keeps each rate's
  `:events` / `:n` parts; `--values` shows the raw rate. Never re-standardize a shrunk rate (it
  undoes the shrink): `metrics.rate_zscores` puts it on a fixed scale, (shrunk − p̄) / SD of the
  raw rates, signed, capped ±`Z_CAP`, 0 when that SD is 0. Percentiles follow the shrunk rates. Changing a
  weight shifts every period's scores; say so and point at the level targets. The cohort is
  people active in each period with usable rank data; people without it are neither ranked nor
  included in percentiles. Missing ⏱️ inputs, and rates with nothing to rate (no merged PR, no
  reviewed merged PR), are excluded from a person's weighted mean with their weight
  (`metrics.wmean`), never scored as 0 or 100; zero duration or a zero rate is valid data.
  Rank sorts by `score`: the weighted mean input z-score (⏱️ log-scaled, capped ±`Z_CAP`),
  re-standardized to 1.00 ± `SCORE_SPREAD` per SD. `pct_score` (weighted mean percentile) is
  kept alongside it. Expected scores per level are dated history in `level_targets`
  (`roster.set_period`, keyed by level).
  `devperf report curve` (`metrics.curve`) plots one window's scores against those targets.
  🌴 Availability (`metrics.availability`: (scheduled − out) / scheduled hours, where a day is
  all out if `person_status` isn't active, else its calendar OOO hours are) divides
  count inputs before scoring (never rates: time off shrinks their numerator and denominator
  alike); under `MIN_AVAILABILITY` a person isn't ranked that period. Time off goes in with
  `devperf roster ooo` (`roster.set_span`, which splits history around the span).
  Calendar OOO feeds that same function; don't add a second mechanism. Tentative is never OOO
  or meeting time. Working hours resolve in one order everywhere: `person_hours` (dated, set with
  `devperf roster hours`), else the calendar's Outlook hours, else `DEVPERF_WORK_HOURS` (`workhours.py`).
  `devperf report rank-over-time` charts those positions per day/week/month, with missing periods
  as gaps; person filters select lines without changing the comparison cohort.

## 1:1 notes 📓

`1x1/` (gitignored) holds the manager's one-on-one notes: **one file per person**
(`1x1/<handle>.md`, the roster handle), appended after each meeting. Code finds the folder with
`config.notes_dir()`: the `notes` setting (`DEVPERF_NOTES` or `config.toml`), else `$DEVPERF_HOME/1x1` when `DEVPERF_HOME` is set, else
the checkout's `1x1/` when it exists, else `<data home>/1x1`. Never build the path from `REPO_ROOT`.

- One H1 per meeting, the date only: `# YYYY-MM-DD`. Use `##` (and lower) subheaders inside a
  meeting as needed. Newest or oldest first is fine; tooling must not depend on the order.
- They are **soft, qualitative context**, never a metric input. Don't parse them into `m_*`
  views, rank inputs or scores, and don't copy their text into the DB, reports on disk or git.
- The goal is to read them **next to the work shipped** (PRs merged, items closed, reviews)
  for the same dates, so a conversation has both the numbers and what was said.
  `devperf report person` does this: `notes.read` parses the file, only the meeting **dates** go to
  `person.between_meetings` (which reuses `m_contributions` and `merged_prs`), and the command
  prints the text to a terminal only. `--format md` and piped output (which can land on disk)
  leave the text out and say so on stderr. Parsing follows CommonMark where it matters (H1s up to 3
  spaces in, fences closed by the same char at least as long); malformed headings are skipped, and
  warnings give line numbers, never note text.
- 💡 A voice agent that captures each 1:1 into the person's file in this format is
  [#3](https://github.com/fredteumer/dev-performance/issues/3). Not built; don't start it
  without sign-off.

## Golden rules 👑

1. 🔒 **Nothing sensitive is committed.** The roster, status history (active, OOO,
   departed, etc.), 1:1 notes, the database, raw API pulls and generated reports are all local-only and
   covered by `.gitignore`. Only code, SQL, docs and `*.example.*` templates go in git.
   If you add a new output path, add it to `.gitignore` in the same change.
2. 🗄️ **SQLite is the source of truth** for people, identities, status history, repos
   and repo state. Change it through the tooling, not by hand-editing exports.
3. ⏱️ **Everything is time-aware.** Status and repo state are stored as dated history
   (effective-from / effective-to), never overwritten, so any report can be run "as of" a date.
4. 🔁 **Pulls are idempotent and incremental.** Re-running a backfill or sync must not
   duplicate rows; each source keeps a watermark.
5. 📊 **Metrics are defined once**, as SQL, and every report reads from those
   definitions. Don't recompute a metric ad hoc in a script.
6. Metrics are a starting point for a conversation, not a verdict. Report the cause of a
   number (for example, which phase a PR stalled in) alongside the number itself.

## Metrics (v1 scope)

All metrics can be filtered by person, team, repo, source (`gh` / `ado`), date range and
period (baseline / tracked), and grouped by day, week, month or total.

| Metric | Definition |
| --- | --- |
| Contributions (GitHub / ADO) | Separate series: commits, PRs opened, PRs merged, reviews given, work items closed, 🧹 triaged (closed as not planned / duplicate / Removed, credited to the closer; counts as 📋 closed in the rank), issues/tickets created |
| Reviews with comments | Reviews (and review threads) left per reviewer that carry at least one comment |
| Reviewer clearance speed | Per reviewer: review requested → first review, and → approval/decision. "Who clears reviews fastest" |
| Open → review requested | PR created (draft or not) → first review request. Measures how long the author takes to put the PR up for review. 🔷 ADO adds reviewers at publish, so there it's draft → published (non-drafts are 0) |
| Time to merge (decomposed) | First commit (else PR created) → merged, split into phases: coding (first commit → PR opened) · draft · waiting for first review · waiting on author (changes requested / ADO "waiting for author") · re-review · approved but not merged, which 🔷 ADO splits into CI (required PR pipelines running / required build policy pending), policy (other required policies) and people (nothing pending); 🐙 GitHub keeps it whole. Each phase is attributed to author, reviewer, pipeline, process or people |
| Issue/ticket → PR | Linked work item → PR opened, measured from both ticket *created* and ticket *went Active* |
| ⏪ Reverts | PRs and commits that got reverted (`m_reverts`), credited to the author of the reverted work, with time from its merge to the revert's merge. Detected at ingest; only the link is stored |

**Attribution:** the PR **opener** is treated as the author. PR **assignees** are
tracked separately and can be reported on their own.
**Linking:** GitHub closing references, ADO PR ↔ work-item links, and `AB#123` mentions.

## Emoji dictionary 🎨

We use a **consistent emoji vocabulary** in logs, CLI/`make` output, commit messages and
code markers, so output is easy to scan. Use them for what they mean below, at most one leading emoji
per line. Don't invent new ones ad hoc; extend this table instead.

| Emoji | Meaning / where |
| --- | --- |
| 🚀 | start · run a command/job |
| ✅ | success · healthy · passed · done |
| ❌ | failure · error |
| ⚠️ | warning · degraded · partial data |
| 🗄️ | the SQLite database · schema |
| 🗃️ | migrations |
| 🔧 | setup · dependencies · configuration |
| 📦 | packaging · build · dependency install |
| 🧪 | tests |
| 🧹 | lint · format · cleanup |
| 🌱 | init · seed data · bootstrap |
| 🔁 | sync · backfill · incremental pulls |
| 🩺 | doctor · auth / tool health checks |
| 🔒 | secrets · sensitive data (roster, HR status) |
| 🐙 | GitHub (API, `gh`) |
| 🔷 | Azure DevOps (API, `az devops`) |
| 👥 | roster · people · identities · status changes |
| 📚 | repo inventory · repo state (active, dormant, archived) |
| 🔀 | pull requests |
| 📝 | drafts · draft PRs |
| 👀 | reviews · review requests |
| 💬 | comments · review threads |
| 📋 | work items · issues · tickets |
| 📓 | 1:1 notes · qualitative context |
| 🌴 | time off · OOO · availability |
| ⏱️ | timing · latency · durations |
| ⏪ | reverts (PRs and commits that undid earlier work) |
| 📊 | metrics · reports · exports |
| 🖥️ | TUI / interactive mode |
| ⌨️ | shell / tab completion |
| 🌿 | branches |
| 💡 | TODO · idea · note (in code: `# 💡 TODO: ...`) |
| 🚧 | WIP · out of scope · unimplemented stub |
| 🐛 | bug · FIXME |
| 🌐 | HTTP request / rate-limit log line |

**In code markers:** `# 💡 TODO: ...`, `# 🐛 FIXME: ...`, `# 🚧 out-of-scope: ...`.
**In output:** start the line with the emoji for the subsystem or outcome
(`🐙 pulled 412 PRs from acme/foo`, `⏱️ median time-to-merge 1.8d`, `✅ backfill done`).

## Definition of done

- [ ] `make lint` and `make test` green.
- [ ] New output paths are in `.gitignore`.
- [ ] `devperf -h` still reads well (new commands have a one-line docstring, `@wip` removed).
- [ ] Schema changes are a new migration; ER diagram in docs/data-model.md updated.
- [ ] This file updated if commands, layout or conventions changed.
