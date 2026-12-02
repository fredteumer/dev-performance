# Configuration 🔧

Back to the [README](../README.md).

Settings live in **`<data home>/config.toml`**, a flat TOML file (`DEVPERF_CONFIG` overrides its
path). Each one resolves in this order: **CLI flag > environment variable > config file >
default**. An empty variable counts as unset.

```sh
devperf setup config                          # 🔧 every setting, its value and where it came from
devperf setup config set gh_org my-org        # validated, then written atomically
devperf setup config unset tracking_start     # back to the default
```

`devperf onboard` saves the orgs, backfill start, tracking start, working hours and time zone
through the same writer, after asking.

`set` checks the value (a bad one exits 2 and leaves the file alone), creates the file if needed
and keeps your comments (a comment at the end of the line it replaces too), other keys and their
order, and writes through a symlinked file to its target; it refuses to touch a value spread over
several lines, so edit that one by hand. Relative paths given to `set` are made absolute; relative
paths written in the file by hand are relative to the file's folder. A bad value in the file (or a
variable) stops the command that reads it with ❌ naming the key and the file (or the variable),
and `devperf setup doctor` lists them all with the file's path. Unknown keys are ignored with a ⚠️.
For example:

```toml
# <data home>/config.toml
gh_org = "my-org"
ado_org_url = "https://dev.azure.com/my-org"
tracking_start = "2027-01-04"    # example values
work_tz = "Europe/Berlin"
```

## Settings

| Config key | Variable | Default | Meaning |
| --- | --- | --- | --- |
| — | `DEVPERF_HOME` | see [below](#data-home) | data home: holds `config.toml`, `devperf.db`, `roster.csv`, `repos.txt` and `raw/`. Never read from the config file (the file lives there) |
| — | `DEVPERF_CONFIG` | `<data home>/config.toml` | the config file |
| `db` | `DEVPERF_DB` / `--db` | `<data home>/devperf.db` | database path |
| `raw_dir` | `DEVPERF_RAW_DIR` | `<data home>/raw` | raw API pages |
| `roster` | `DEVPERF_ROSTER` | `<data home>/roster.csv` | roster CSV for `devperf roster import` |
| `repos_file` | `DEVPERF_REPOS_FILE` | `<data home>/repos.txt` | 📚 repo scope file: only matching repos are discovered and pulled; no file = every repo (see [pulling.md](pulling.md)) |
| `notes` | `DEVPERF_NOTES` | `$DEVPERF_HOME/1x1` if that's set, else the checkout's `1x1/` if it exists, else `<data home>/1x1` | 📓 1:1 notes folder, one `<handle>.md` per person (read by `devperf report person`, never stored) |
| `gh_org` | `DEVPERF_GH_ORG` | none | GitHub org to pull; unset = GitHub is skipped |
| `ado_org_url` | `DEVPERF_ADO_ORG_URL` | none | ADO organisation URL (`https://dev.azure.com/<org>`); unset = ADO is skipped |
| `backfill_since` | `DEVPERF_BACKFILL_SINCE` | Jan 1 of the current year | first backfill start (later ones reuse the last full backfill's date). Unset, reports, undated roster rows, `roster hours` without `--from` and undated repos start at the earliest full backfill in the database, so the default window doesn't move on Jan 1 |
| `tracking_start` | `DEVPERF_TRACKING_START` | none | start of the tracked period (`--period tracked`); before it is the baseline. Unset = `--period baseline/tracked` exit 2 and say how to set it |
| `dormant_days` | `DEVPERF_DORMANT_DAYS` | `60` | days without a push before a repo is dormant (whole number ≥ 1) |
| `score_spread` | `DEVPERF_SCORE_SPREAD` | `0.15` | 🏆 rank score points per standard deviation around 1.00 (> 0) |
| `rate_prior_n` | `DEVPERF_RATE_PRIOR_N` | `5` | 🏆 PRs' worth of the cohort's rate added to each person's ⏪ / 🔁 rate before scoring (≥ 0; 0 = off) |
| `min_availability` | `DEVPERF_MIN_AVAILABILITY` | `0.20` | 🌴 share of a period's working hours someone must be available to be ranked (0–1) |
| `outlook_logs` | `DEVPERF_OUTLOOK_LOGS` | Outlook for Mac's `…/Main Identity/Osa` | 🌴 where `devperf data calendar` reads free/busy |
| `work_hours` | `DEVPERF_WORK_HOURS` | `09:00-17:00` | 🌴 working hours for people with no `devperf roster hours` or Outlook hours (`09:00-17:00` = Mon–Fri; per-day schedules work too) |
| `work_tz` | `DEVPERF_WORK_TZ` | the system's time zone (`TZ`, else `/etc/localtime`), else `UTC` | 🌴 IANA time zone working hours are in |
| `focus_min_h` | `DEVPERF_FOCUS_MIN_H` | `2` | 🌴 shortest unbroken free block (hours) that counts as focus time; applied on `devperf data calendar` |
| `verbose` | `DEVPERF_VERBOSE=1` | off | 🌐 log every HTTP request (`true`/`false` in the file; `0`, `false`, `no`, `off` or empty are off, anything else is on) |
| `onboard_skipped` | `DEVPERF_ONBOARD_SKIPPED` | none | 🌱 `devperf onboard` steps you chose to skip, comma-separated (`scope`: pull every repo; `schedule`: no daily job); `devperf onboard` sets it when you say so, `devperf setup config unset onboard_skipped` brings them back |
| — | `NO_COLOR=1` | off | plain output |

## Data home

🗄️ The data home is resolved in this order: `DEVPERF_HOME`; else the checkout's `data/` folder if
`devperf` is an editable install from a repo that already has one; else
`$XDG_DATA_HOME/devperf` (`~/.local/share/devperf`). So an existing checkout keeps its DB, and
a plain `uv tool install` or a release binary works from anywhere (a binary never looks for a
checkout). `devperf setup doctor` prints the path in use and the config file, and whether
`devperf` is a release binary or which checkout it runs from.
