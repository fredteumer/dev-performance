# Roster 👥

Back to the [README](../README.md).

The roster lives in `<data home>/roster.csv` (🔒 gitignored; override with `DEVPERF_ROSTER` or
pass a path to `devperf roster import`; template in `roster/roster.example.csv`). Multi-valued cells are `;`-separated:

| Column | Meaning |
| --- | --- |
| `handle`, `name` | unique short handle, display name |
| `gh_login` | GitHub login(s) |
| `ado_email` | ADO UPN(s), including `-ALTERNATE` admin accounts |
| `alt_emails` | extra commit emails (personal address, `+work` alias) |
| `team` | team name, used by the `--team` filter |
| `title`, `level` | job title and level ordinal (1 = most junior) |
| `employment` | `fte · contractor · intern`, kept with the title/level history (a conversion is a new period) |
| `status`, `effective_from` | `active · ooo · leave · departed`, from this date (default `DEVPERF_BACKFILL_SINCE`) |

`devperf roster import` is idempotent. It links each account to the person, attributes commits by
ADO UPN or extra email, and records a dated status/role period only when something changed.
It never moves an account or an extra email that already belongs to someone else; it warns
instead (so does `devperf roster add`). Later
changes go through `devperf roster status` / `devperf roster role` (or edit the CSV with a new
`effective_from` and re-import), so history is kept for "as of" reports.

`devperf roster ooo HANDLE --from DATE --to DATE [--leave]` records time off for `[from, to)` (`--to`
is the first day back), past or future and in any order: overlapping status periods are trimmed
or split around it. It feeds 🌴 availability in the rank, along with calendar OOO (see [calendars.md](calendars.md)).

`devperf roster target LEVEL SCORE [--from DATE]` sets the 🎯 expected rank score for a level
(seeded 1 → 0.90, 2 → 1.00, 3 → 1.10) and keeps the old value as history; `devperf roster targets`
lists them.

`devperf roster unmatched` lists the busiest accounts not on the roster; `--emails` lists commit
emails nobody owns (service accounts such as a `ci-bot` account stay there and never count for anyone).
