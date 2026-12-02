# Manager guide 👥

How a manager picks up `devperf` and keeps it current: one-time setup, adding each person, and the
routines after that. Details behind each step are in the [README](../README.md) and the docs next
to this one; this is the order to do them in.

> 🔒 Everything you add (roster, status, time off, calendars, 1:1 notes) stays on your machine.
> Don't commit it, export it to shared drives or paste it into tickets.
>
> 📊 Numbers start a conversation; they aren't a verdict. Every report shows what's behind a
> number (which phase a PR waited in, who it waited on). Use that, not just the total.

## Start here: `devperf onboard` 🌱

1. Install `devperf` (section 1 below: the dependencies, then a release or `make install`) and
   open a new shell.
2. Run **`devperf onboard`**. It goes through nine steps in order, each with its status (✅ done,
   to do, skipped, n/a) read from what's actually set up. Each step asks before it does anything,
   and can be skipped:

   1. 🔧 **Dependencies and logins:** the `make deps` list (offering installs, asking per tool),
      `gh auth status`, `az account show` and the `azure-devops` extension, with the command to
      fix each.
   2. 🔧 **Orgs:** the GitHub org and/or the Azure DevOps organization (a name like `my-org` is
      enough), each checked live with your login, then saved to `config.toml`. If one can't be
      reached it says why (wrong name, not logged in, no access) and lets you retry or skip.
   3. 🔧 **Settings:** backfill start, tracking start (optional), working hours and time zone,
      saved to `config.toml`. They come before the roster because people are dated from the
      backfill start. Moving it earlier later on offers to move the people who start at the old
      date (as active) back with it: only the periods that began then move.
   4. 🗄️ **Database:** `devperf db init`.
   5. 👥 **Roster:** each time, pick how: import a roster CSV, pick people from a 🐙 GitHub team or
      a 🔷 ADO team (names, logins, UPNs and public emails filled in, the handle suggested and
      editable), or type them in. Every person is confirmed before it's saved, with the date they
      joined the team (default: the backfill start during the first setup, today after it).
      Someone who looks like a person already on the roster (an email, the handle or the name)
      is shown next to that person and can be linked to them instead (the default only when an
      email or UPN matches), so picking a GitHub team and then an ADO team gives each person both
      accounts. An email that already belongs to someone else stays theirs, with a warning. Saving links accounts and commits as `roster import` does. GitHub
      teams need the `read:org` scope (`gh auth refresh -s read:org`); an org with SSO needs gh's
      token authorized for it, and the wizard says which.
   6. 📚 **Repo scope:** `repos scope --from-roster`'s preview, then accept, edit (it writes the
      repos and opens the file in `$EDITOR`) or skip (pull every repo).
   7. 🔁 **First backfill:** how many repos (and ADO projects) it covers, then run it now or later.
      A full `devperf data sync` counts too.
   8. 🔁 **Daily job:** `devperf setup schedule` at a time you pick. It counts as done only while
      launchd or systemd has it loaded and it runs with this data home and config file.
   9. 🌴 **Calendars** (macOS with the Outlook desktop app): `devperf data calendar`, then each
      person's calendar, added in Outlook one at a time and linked.

   Without a terminal (piped, in a script) it prints the checklist and the commands for the steps
   left, and exits 0. Ctrl-C at any prompt stops it; whatever was saved stays. Tokens are never
   stored: gh and az keep their own logins.

3. Stopped half way (Ctrl-C at any prompt, or skipped a step)? Run `devperf onboard` again: it
   shows each step as ✅ done or to do, worked out from what's set up rather than from notes it
   keeps, and picks up at the first one that isn't done. `devperf onboard --status` only prints
   that list; `devperf onboard --step roster` reruns one step (say, for a new hire).
   Don't want a repo scope or the daily job? Say so when you skip it and it shows as skipped
   from then on (the `onboard_skipped` setting), so a rerun can reach "all set";
   `devperf onboard --step scope` (or `schedule`) sets it up after all. `--step NAME` runs one
   step whether or not it's done.

Picking people from a GitHub team needs the `read:org` scope on your gh login; if it's missing
the wizard says so: `gh auth refresh -s read:org`. Tokens stay with gh and az; devperf never
writes them anywhere.

The rest of this guide is the same setup by hand, for reference (and for what a step needs
outside devperf, like Full Disk Access), then the routines after it.

## 1. One-time setup ✅

You need a **Mac** or a **Linux** machine, and read access to the GitHub org and/or Azure DevOps
organization you report on. The 🌴 calendar import reads the Outlook desktop app's files, so it
only works on a Mac; on Linux everything else works and the calendar steps are skipped. You tell
devperf which orgs to read once it's installed (below); settings go in a config file, not your
shell profile.

- [ ] 🔧 Dependencies first: devperf pulls with `gh` (GitHub) and `az` plus its `azure-devops`
      extension (Azure DevOps); `uv` builds from source and `sqlite3` (optional) feeds tab
      completion. In a checkout, run `make deps`: it lists what's there and, for the rest, the
      install command for your OS (`brew` on macOS, `apt`/`dnf`/`pacman` on Linux).
      `make deps INSTALL=1` offers to run each one, asking first. Without a checkout, install
      `gh` first (`brew install gh` on macOS, your package manager on Linux): it downloads the
      release, whose installer lists anything else missing; `devperf setup deps --install` then
      offers to install it.
- [ ] 🌴 macOS: install the **Outlook desktop app** (new Outlook for Mac) and sign in. The calendar
      import reads the free/busy Outlook already caches on your Mac for calendars you've added
      (devperf asks Microsoft for nothing itself), so Outlook on the web isn't enough.
- [ ] 🩺 Log in: `gh auth login` and `az login`.
- [ ] 📦 Install `devperf`, either way:
  - **From a release** (Mac with Apple silicon, or Linux x86_64; nothing to build):
    `gh release download -R fredteumer/dev-performance -p install.sh --clobber && sh install.sh`.
    It checks the download against the release's `SHA256SUMS`.
  - **From source** (to change the code; needs `uv`, `brew install uv`): clone this repo and run
    `make install`.

  Both print the OS and shell they found, put `devperf` in `~/.local/bin` (that must be on your
  `PATH`; if it isn't, they name the file to add it to: `~/.zshrc` for zsh, `~/.bash_profile`
  for bash on macOS, `~/.bashrc` on Linux; fish: `fish_add_path ~/.local/bin`) and, if your shell is zsh or bash, write tab
  completion; open a new shell after. **From here, `devperf onboard` does the rest** (see
  above); the steps below are the same by hand.
- [ ] 🗄️ Pick where the data lives. By default it's `~/.local/share/devperf`; from a checkout you
      can keep it there instead (`mkdir data` first, it's gitignored), or set `DEVPERF_HOME`.
- [ ] 🔧 Tell devperf what to read: `devperf setup config set gh_org my-org` and/or
      `devperf setup config set ado_org_url https://dev.azure.com/my-org` (leave one unset to skip
      that platform). That writes `<data home>/config.toml`; `devperf setup config` lists every
      setting, its value and where it came from. A `DEVPERF_*` variable still overrides the file.
- [ ] 🩺 `devperf setup doctor`: every row should be ✅ (on Linux the 🌴 calendar source row is ⚠️;
      that's expected). It prints the OS, the data home and the config file in use, and
      any setting with a bad value.
- [ ] 🗄️ `devperf db init`.
- [ ] 📚 Optional, and worth it on a large ADO organization: limit pulls to the repos your team
      works in. Without a scope file every repo in the org(s) is pulled.
  1. Add your team first: section 2, "The roster" (copy the template, a row per person,
     `devperf roster import`). The calendar steps can wait.
  2. `devperf repos scope --from-roster --dry-run` lists the repos where roster people opened,
     reviewed or committed to PRs since the backfill start (`--since DATE` for another start).
     It reads PR lists only, so it's quick. Run it again without `--dry-run` to write them to
     `<data home>/repos.txt`.
  3. Review the file: delete what you don't want, add repos or globs (`Platform/*`), and use
     `!pattern` to keep a repo out for good. `roster/repos.example.txt` shows the syntax.
  4. `devperf repos scope` shows how many repos it matches; `devperf setup doctor` does too.
- [ ] 📚 `devperf repos discover` to record the GitHub and ADO repos (only the scope's, if you made
      one). A ⚠️ about a pattern that matches no repo is usually a typo in the file.
- [ ] 🔁 `devperf data backfill`: the full pull from Jan 1 of this year (`backfill_since`). A large ADO organization can take
      the better part of an hour. If it stops, `devperf data sync` resumes where it left off. To follow it from another
      terminal, run `devperf data progress --watch` (Ctrl-C to stop watching; the backfill carries on).
- [ ] 🔧 Different start date, or a tracked period? Before backfilling, set them with
      `devperf setup config set backfill_since YYYY-MM-DD` and
      `devperf setup config set tracking_start YYYY-MM-DD` ([configuration.md](configuration.md)). There's no
      default tracking start, so `--period baseline` / `--period tracked` only work once it's set.
      The time zone for working hours defaults to your machine's (`work_tz`).
      Already using devperf from before the config file? See [upgrading.md](upgrading.md) → ⚠️ Upgrading to the
      config file: three defaults changed, and `devperf setup doctor` warns until you've set them.

## 2. Add your team 👥

### The roster

- [ ] Copy `roster/roster.example.csv` to `<data home>/roster.csv`.
- [ ] One row per person. Use a short lowercase `handle` (it's what every command takes) and
      `;` to separate several values in a cell:
  - `gh_login`: their GitHub login(s).
  - `ado_email`: their ADO sign-in(s), including any `-ALTERNATE` admin account.
  - `alt_emails`: other addresses they commit from (personal, `+work` aliases).
  - `team`, `title`, `level` (1 = most junior), `employment` (`fte`, `contractor`, `intern`).
  - `status` (`active` for nearly everyone) and `effective_from` (blank = the backfill start).
- [ ] `devperf roster import`. It's safe to re-run whenever you edit the CSV.
- [ ] `devperf roster list`: everyone should show accounts and activity counts. Zero activity usually
      means a wrong login or email.
- [ ] `devperf roster unmatched` and `devperf roster unmatched --emails`: busy accounts and commit emails
      nobody owns. If one is your person's, add it to their row and import again.

### Their calendar 🌴

macOS only; on Linux skip to the next section. Outlook doesn't say whose calendar is whose, so you link each one once, right after adding it.
Do people **one at a time**:

- [ ] In the Outlook desktop app, go to **Calendar** and **add a calendar** for the person.
      Outlook fetches it within seconds.
- [ ] `devperf data calendar`.
- [ ] `devperf roster link-calendar HANDLE`. With no id it links the calendar you just added.
- [ ] Repeat for the next person.

Then:

- [ ] Your own calendar: `devperf roster calendars` lists it with no "added" time. Link it with
      `devperf roster link-calendar YOURHANDLE ID` (the first few characters of the id are enough
      to pick it out of the list).
- [ ] `devperf roster calendars`: nobody on your team should be `unlinked`. If a link looks wrong
      (their OOO days don't match), re-link with the right id; all history moves with it.
- [ ] Working hours: Outlook's are used by default. If someone works a different pattern, set
      it with `devperf roster hours HANDLE '09:30-18:30'` or
      `devperf roster hours HANDLE 'mon-thu 08:00-17:00, fri 08:00-12:00'`. `devperf roster hours` lists
      everyone's.

### Keep it updating

- [ ] `devperf setup schedule` runs `devperf data sync` and `devperf data calendar` every morning, and
      once right away. On macOS it's a launchd job that also runs at login; on Linux it's a systemd
      user timer that catches up a missed run at the next login. `--at 06:30` changes the time,
      `--off` removes it.
- [ ] macOS: give devperf **Full Disk Access** so the scheduled job can read Outlook's
      folder: System Settings → Privacy & Security → Full Disk Access → +, then ⌘⇧G and paste
      `~/.local/bin/devperf` for a release binary (again after each upgrade), or the output of
      `realpath ~/.local/share/uv/tools/dev-performance/bin/python` for a source install.
- [ ] Next morning, check the log (`~/Library/Logs/devperf/daily.log` on macOS,
      `~/.local/state/devperf/daily.log` on Linux) and `devperf data status`.

## 3. Using it 📊

| When | What |
| --- | --- |
| Before a 1:1 | `devperf report person HANDLE --last 1m` in a terminal: rank, contributions by type, where their PRs waited, open PRs and pending reviews, and the period before for comparison. At the end, 📓 each 1:1 in the window shows your notes next to what they shipped since the 1:1 before it (PRs merged, items closed, reviews), and a last box shows what they shipped since your most recent 1:1: that's today's agenda. Notes print to the terminal only; `--format md` or piping leaves them out. |
| After a 1:1 | Add the notes to `HANDLE.md` in your notes folder under a `# YYYY-MM-DD` heading (date only; `##` and lower inside; newest or oldest first). The folder is the `notes` setting (`DEVPERF_NOTES` or `devperf setup config set notes DIR`) if set, else `$DEVPERF_HOME/1x1` if that's set, else the checkout's `1x1/` if it exists, else `<data home>/1x1`; `devperf setup doctor` prints it. Notes are never fed into metrics or stored. |
| Weekly | `devperf report contributions --last 1w`, `devperf report review-speed --last 2w`, `devperf report merge-time --last 2w`: who's waiting on whom. On 🔷 ADO, merge-time splits approved → merged into CI, policy and →merge (people); ADO PRs pulled before that existed show it whole as `appr→merge` until one `devperf data backfill --source ado` re-reads them. `devperf report reverts --last 1m`: whose work got reverted, and how soon after merging. |
| Monthly | `devperf report rank --by month`, `devperf report rank --levels` and `devperf report curve`: scores against the 🎯 level targets. Rank weighs ⏪ reverts and 🔁 push-back (both per merged PR, pulled toward the team's rate when someone has few PRs) twice as much as each count; `--values` shows the raw inputs. A PR reverted today counts against the month it merged, so past months can move. |
| Any time | `devperf -h` lists every report. Most take `--person`, `--team`, `--repo`, `--source gh\|ado`, `--last 2w` or `--since/--until`, `--by day\|week\|month\|total` and `--sort`. |

## 4. When things change 🔁

Record changes as they happen, with the date they took effect. Reports "as of" any date stay
correct because history is never overwritten.

| Change | Command |
| --- | --- |
| New hire | `devperf onboard --step roster` (from their team, or by hand), or add a row to `roster.csv` → `devperf roster import`; then link their calendar (`devperf onboard --step calendars`, or section 2). Using a repo scope? `devperf repos scope --from-roster` adds the repos they work in; the next sync pulls the new ones from the earliest backfill start. |
| Pull another repo, or stop pulling one | Add or `!`-exclude it in `<data home>/repos.txt`. The next sync pulls a never-pulled repo from the earliest backfill start; a repo that was pulled before, left the scope and came back carries on from where it left off. An excluded repo's past data stays in reports, and its state stops updating. |
| Time off you know about | `devperf roster ooo HANDLE --from 2026-12-22 --to 2027-01-02` (`--to` is the first day back; `--leave` for leave). Calendar OOO is picked up on its own. |
| Promotion or title change | `devperf roster role HANDLE --title 'Senior Software Engineer' --level 3 --from DATE` |
| Contractor converts | `devperf roster role HANDLE --title ... --employment fte --from DATE` |
| Leaves the team | `devperf roster status HANDLE departed --from DATE`. They drop out of rank from that date. |
| New account or email | Add it to their row → `devperf roster import`. Past activity is re-attributed. |
| Different expectations per level | `devperf roster target LEVEL SCORE --from DATE`; `devperf roster targets` lists them. Re-check targets with `devperf report rank --levels` whenever the rank's inputs or weights change: every period's scores move. |
| A new devperf release | Release binary: `sh install.sh` again (download the new `install.sh` first). Source: `git pull`, then `make install`. Migrations apply on their own. |
| Repo retired or handed off | `devperf repos state OWNER/REPO archived --from DATE` (repos with no pushes go dormant on their own). |

## Troubleshooting 🩺

- **Someone's numbers look low:** `devperf roster unmatched` for an account or email that isn't
  linked yet.
- **A team that squash-merges shows few commits:** each squash-merged PR's own commits count,
  credited to their authors. Data pulled before that change needs one `devperf data backfill`
  to pick them up (and, on GitHub, to tell merge commits from the PR's own commits). GitHub
  commit counts go up after it, since they used to count direct pushes only: re-check rank
  baselines and `devperf roster targets` ([upgrading.md](upgrading.md) → "Upgrading to squash credit").
- **`devperf data calendar` can't read Outlook:** grant Full Disk Access to your terminal (or, for
  the scheduled job, to the release binary or devperf's Python).
- **Calendar missing months:** Outlook only fetches months you've looked at. Page through their
  calendar in Outlook, then `devperf data calendar`.
- **A sync failed or a job crashed:** `devperf data sync` again; it picks up where it stopped.
- **`devperf setup schedule` says there's no launchd or systemd:** run `devperf data sync` from cron
  (or by hand) instead.
- **Anything else:** `devperf setup doctor`.
