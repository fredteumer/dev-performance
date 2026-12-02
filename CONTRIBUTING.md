# Contributing to devperf

Thanks for helping. devperf handles data about people, so a few rules matter more here than in
most projects; they're under [Privacy](#privacy-rules-for-contributions-) below. The full
conventions (layout, database, metrics, CLI, emoji, definition of done) are in
[AGENTS.md](AGENTS.md), which is authoritative for humans and coding agents alike.

## Dev setup 🔧

You need macOS or Linux, `git` and [`uv`](https://docs.astral.sh/uv/). `gh` and `az` are only
needed to run devperf against a real org, never for the tests.

```sh
git clone https://github.com/fredteumer/dev-performance && cd dev-performance
make deps          # 🔧 checks gh, az (+ azure-devops), uv, sqlite3 and prints how to install what's missing
make setup         # 🔧 uv sync into .venv
make lint test     # 🧹 ruff check + format check, 🧪 pytest
```

`make fmt` fixes and formats. `make install` puts an editable `devperf` on your `PATH`, so your
edits are live. `make help` lists every target. CI runs `uv sync --locked`, `make lint` and
`make test` on every pull request; both must be green.

**Tests are offline.** pytest with in-memory SQLite and fixtures shaped like the real API
payloads. A test never calls GitHub, Azure DevOps or Microsoft Graph, never runs a backfill or sync
against a real org, and never installs a launchd or systemd job or writes to your home directory
(`tests/conftest.py` keeps your settings and repo scope out of the tests). Replace
`subprocess.run` or the HTTP client instead.

## Workflow: issue first 📋

1. **Search** open and closed [issues](https://github.com/fredteumer/dev-performance/issues)
   first. Add to an existing issue rather than opening a duplicate. Issues closed as not planned
   are ideas that were dropped; don't re-propose one without new information.
2. **Open an issue** with the template: a title that says what is true when it's done, led by one
   emoji from [the dictionary](AGENTS.md#emoji-dictionary-), a short summary and acceptance criteria
   someone else can check.
3. **Branch and commit in logical chunks.** One coherent change per commit (a feature, a fix, a
   refactor), each revertable on its own and passing `make lint test`. Commit messages are
   `<emoji> <what it does>` with one emoji from the dictionary, and a body line `Refs #N`.
4. **Open a pull request** with the template: what it does and `Closes #N` (or `Refs #N` when it
   covers only part of the issue), what you ran under Testing, and the Data section.

Before asking for review, check AGENTS.md's definition of done. In short:

- Schema changes are a **new** migration in `src/devperf/db/migrations/`; never edit one that has
  shipped. Update the ER diagram in [docs/data-model.md](docs/data-model.md).
- Metric definitions live only in `src/devperf/db/views.sql`; `metrics.py` only filters and
  aggregates.
- Ingest stays idempotent: upsert the parent, replace its children.
- A new setting is one row in `config.SETTINGS`, one row in
  [docs/configuration.md](docs/configuration.md) and a sample in `tests/test_config.py`.
- New commands get a one-line docstring, so `devperf -h` still reads well.
- Docs change with the code: the README's command table, the reference in `docs/`, the
  [manager guide](docs/manager-guide.md) and AGENTS.md. Anything that moves numbers or defaults
  for existing users gets a note in [docs/upgrading.md](docs/upgrading.md).

## Privacy rules for contributions 🔒

- **Fictional data only**, everywhere: code, tests, fixtures, docs, issues, pull requests and
  screenshots. Use people like `jdoe` and `asmith`, orgs like `acme`, and `example.org` emails.
- **Never paste real output.** No real names, handles, emails, org or repo names, roster or HR
  details, raw API pages, calendar data or 1:1 notes, even redacted. To show a report, seed a
  scratch database with fictional rows (`DEVPERF_HOME` and `DEVPERF_CONFIG` pointed at a temp
  folder) and run devperf against that.
- **Don't store bodies** of PRs, issues, comments or commit messages in the database: lengths
  and derived flags or links only. Calendar data is times and show-as only, never subjects,
  locations or attendees. 1:1 notes are never parsed into metrics or stored.
- **New output paths go in `.gitignore`** in the same change. Only code, SQL, docs and
  `*.example.*` templates are committed.
- **Tokens** come from `gh` and `az` at runtime and are never written to disk or logged.

Security problems go through [SECURITY.md](SECURITY.md), not public issues.

## Releases 📦

Maintainers cut releases by tagging; see [docs/install.md](docs/install.md#releases-).

## License

devperf is licensed under the [Apache License 2.0](LICENSE). By contributing, you agree that your
contributions are licensed under the same license.
