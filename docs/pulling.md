# Pulling data 🔁

How backfill and sync read GitHub and Azure DevOps, what's stored, and the daily job. Back to the [README](../README.md).

`devperf data backfill` (or `make backfill`) runs `repos discover` first, then pulls each
non-deleted repo since `--since`. Without `--since` it reuses the start date of the last
successful full backfill for that source (recorded in `sync_runs.since`), falling back to the
`backfill_since` setting (default: Jan 1 of the current year).

📚 **Scoping pulls to a repo list.** Without a scope file, every repo in the GitHub org and every
project and repo in the ADO organization is pulled. On a large ADO organization that's far more
than one team needs, so `<data home>/repos.txt` (`DEVPERF_REPOS_FILE` overrides the path; 🔒
gitignored; template in `roster/repos.example.txt`) limits `repos discover`, `data backfill` and
`data sync` to the repos it matches:

```text
# one pattern per line, matched against full names, ignoring case
acme/api              # 🐙 owner/name
acme/web-*            # globs: * ? [abc]  (* also matches /)
Platform/*            # 🔷 Project/repo
!Platform/sandbox-*   # ! excludes, applied after every include
gh:acme/tools         # gh: or ado: limits a line to one platform (none = both)
```

A repo is in scope when an include line matches it and no `!` line does; like `.gitignore`, a
file with only `!` lines means every repo except those. A file with no patterns at all (say, the
template's comments only) makes `discover`, `backfill` and `sync` exit 1 with a ❌, so a scheduled
sync can't quietly pull nothing; delete the file to pull every repo. Malformed lines are
skipped with a ⚠️ naming the line, and after `discover`, `backfill` or `sync` a pattern that
matched no listed repo gets a ⚠️ too (a likely typo), once its platforms were listed (an
unprefixed one needs both). With a scope file:

- `repos discover` still lists each platform in one call, but records and updates only matching
  repos; 🔷 only they get the per-repo last-push call. Repos already in the database that fall
  out of scope are left as they were: their **state is no longer updated** (never marked dormant
  or deleted), and their pulled data stays, so reports are unchanged. `repos list` marks them
  `out of scope · state frozen since <date>` (the last time discover listed them in scope).
- `backfill` and `sync` pull only matching repos. 🔷 A project with no matching repo isn't listed
  at all; in the others, project-wide listings (PRs, PR pipeline runs) keep only matching repos,
  and work items are still pulled per project.
- A scoped pull is a full pull of the scope, so it moves watermarks and counts as the last full
  backfill. (A `--repo` pull doesn't count as one; on 🔷 ADO it moves only that repo's `commits`
  watermark, not its `pulls`/`builds` ones nor the project's `work_items`, which it skips.) 🔷 PR and PR-pipeline watermarks are per repo even though the
  listings are per project, so a repo **added to the scope later** is pulled on the next `sync`
  from the **earliest** full backfill's `--since` (a narrow `backfill --since 2026-11-01` doesn't
  cut its January–October), while the rest of its project re-reads only what moved since their
  own watermarks. A repo that was pulled before, left the scope and came back carries on from its
  own watermark (or, from before per-repo watermarks, its project's), not from the start. (A
  project with no per-repo watermarks yet keeps using its old project-level one.)

🔁 **Renaming a repo** carries over. Discovery, which every pull runs first, knows the repo by its
platform ID, and moves what is keyed by its name to the new one: its watermarks and, on 🐙 GitHub,
its issue keys (`gh:<name>#<n>`) and PR links to those issues. The next pull carries on where the
last one stopped, and each issue stays one row. A repo renamed out of the scope keeps its old name
in the database until it's rediscovered in scope.

`devperf repos scope` shows the file in use and how many known repos it matches (`repos list` and
`setup doctor` say the same). `devperf repos scope --from-roster [--since DATE] [--source]
[--dry-run]` fills it from the repos the roster's people actually touch, since `--since`
(default: the earliest full backfill's start), using list-level calls only. It looks at roster
people who were on the team at some point since that date (a status other than `departed`, or
no status history); people who had left before it are skipped.

- 🔷 per project, the list of PRs created since the date: repos where a roster account (ADO UPN,
  or any email linked to the person) created one or **voted** on one. A reviewer who never voted
  doesn't count (branch policies add whole groups). The PR list doesn't carry commits, so
  🔷 commits aren't looked at.
- 🐙 one GraphQL `contributionsCollection` query per person (per year of the range), filtered to
  the org: repos they opened PRs in, reviewed PRs in, or committed to (default-branch commits
  GitHub counts as their contributions). GitHub returns at most 100 repos of each kind; more
  gets a ⚠️. So do contributions in repos your token can't see
  (`restrictedContributionsCount`), which GitHub counts but doesn't name. This query can come
  back empty for people whose work is plainly there, which is why pulled data counts too (next
  item). A login GitHub doesn't know gets a ⚠️, except for people departed as of today, whose
  accounts are often removed: they're counted in one dim note.
- 👥 both platforms: data already pulled. Repos where those people opened a PR, reviewed one or
  committed since the date (a commit through any of the person's linked identities; 🐙 only the
  configured org's repos; repos marked deleted left out), merged with what the platform said.
  The count line says how many came only from pulled data.

New repos are appended as `gh:owner/name` or `ado:Project/repo` lines (de-duplicated per platform)
under a dated `# added by devperf repos scope --from-roster …` comment.
Existing lines are never removed or reordered, repos an include already covers aren't repeated,
and a repo a `!` line excludes is never re-added. The file is replaced atomically and keeps its
permissions. With only `!` lines (everything else already in scope) nothing is added, since an
include would narrow the scope. `--dry-run` prints what it would add. People
must be imported first (`devperf roster import`); it says so if nobody has an account on a
platform.

⚠️ Once the file has any include line, a platform no include line names (no unprefixed line and
none with its prefix) has **every** repo out of scope, so nothing from it is pulled. After
`--from-roster` writes the file (or, with `--dry-run`, would), whenever `devperf repos scope`
shows it, and in `devperf onboard` (whose scope step stays to do), a configured platform in that
state gets a ⚠️. Add `gh:*/*` or `ado:*/*` to keep all of that platform's repos (a bare
`gh:*` is malformed: a pattern needs the slash).

| | 🐙 GitHub (GraphQL) | 🔷 Azure DevOps (REST, per project) |
| --- | --- | --- |
| 🔀 PRs | updated since the date | created or closed since the date, plus every active PR |
| Timeline | draft toggles, review requests, assignments, commits, force pushes, merge/close | system threads: reviewer added/removed, votes, draft toggles, pushes, auto-complete, status |
| 👀 Reviews | review objects | each non-zero **vote** is a review; the reviewer's comments since their previous vote count towards it. Reviewers present at creation count as requested at publish time |
| 💬 Comments | inline + conversation | human threads (inline if they have a file context) |
| Links | closing references, `AB#123` | linked work items, `AB#123` |
| ⏪ Reverts | `Reverts owner/repo#N` in the PR body (the revert button), `Revert "<title>"` PR titles, `This reverts commit <sha>.` in commit messages | `Revert "<title>"` PR titles (the revert button), `This reverts commit <sha>.` in commit messages |
| ⏱️ Checks | not pulled | each completed PR's branch-policy evaluations (latest per policy), and pipeline runs triggered by PRs (`reasonFilter=pullRequest`) that finished since the date: queued/started/finished and result, no logs |
| 📋 Items | issues; "went active" = first assignment | work items changed since the date; `ActivatedDate` / `ClosedDate`, state category from the process |

🌿 **Landed commits** are counted on both platforms: commits on the default branch **plus
every branch that merged PRs targeted** (say, `dev` or a release branch),
de-duplicated by SHA. PR merge and squash commits don't count: that work counts as a merged PR.
🔷 They carry `pr_number` ("Merged PR N"). 🐙 A PR's `mergeCommit` names its merge commit (two
parents) or squash commit. ADO commit emails are linked to ADO accounts by UPN.

🌿 **Squash merges** would otherwise leave one commit, by whoever merged, for a whole branch.
Decision: a squash-merged PR's
**own commits** are counted instead of its squash commit, credited to
their authors (login, else email, like any commit), once per SHA, and not if they also landed
(say, on `dev` before a release PR was squashed into `main`). Teams that squash and teams that
merge then compare fairly on `commits`. Spotting a squash:

- 🔷 the PR's completion merge strategy (`completionOptions.mergeStrategy`) is `squash`. Every
  completed PR gets a `pullRequests/{id}/commits` call for its earliest commit date
  (`first_commit_at`), and squash-merged PRs also store those commits in `pr_commits` for commit
  credit.
- 🐙 GitHub doesn't record the merge method, so a merged PR counts as squashed when it has
  **more than one commit**, its merge commit has **one parent** and **isn't one of the PR's own
  commits**, and **no other landed commit belongs to the PR**. A rebase merge also lands
  single-parent commits, but it lands every rewritten commit, and those already count; a
  one-commit PR lands one commit whichever way it merged. The PR's commits come with the PR
  query (first 100; more count as *truncated*). It's assumed, not yet checked on live data, that
  GitHub links rebased commits to their PR (`associatedPullRequests`). If it doesn't, a
  rebase-merged PR looks squashed and its commits count twice (rewritten and original). To
  check, take a PR you know was rebase-merged and list the landed commits in the raw pulls:
  `zcat "<data home>/raw/gh/OWNER__REPO"/run-*/commits-main-*.json.gz | jq -r
  '.repository.ref.target.history.nodes[] | [.oid, .associatedPullRequests.nodes[0].number] | @tsv'`.
  Its rewritten commits should show its number.

⏪ **Reverts** are resolved while pulling and only the link is kept (`pull_requests.reverts_pr`,
`commits.reverts_sha`), never the body or message. A `Revert "<title>"` PR links the PR a
merge commit subject names (`Merge pull request #7 from …`, `Merged PR 7: …`), else the latest
merged PR in the same repo with that title (merged before the revert was opened), else the PR
a squash subject's trailing `(#7)` names. A retitled PR is re-matched on its next pull.
ADO lists truncate commit messages, so commits whose subject starts with `Revert` are re-read
in full. Data pulled before this existed gets its title matches on the next `sync`; commit
and 🐙 body links need a re-pull (`devperf data backfill`).

Each PR/item is upserted and its child rows replaced, so re-running never duplicates.
`devperf data sync` pulls from each scope's watermark minus 10 minutes, and anything without a
watermark from the earliest `--since` of any successful full backfill (else
`DEVPERF_BACKFILL_SINCE`). That makes **`sync` the way to resume a crashed backfill**:
finished projects/repos are skipped. Raw API responses are kept gzipped under `<data home>/raw/`
(gitignored when it's the repo's `data/`). When stdout isn't a terminal, progress prints as timestamped lines every 15s,
so `devperf data backfill > data/backfill.log 2>&1` can be followed with `tail -f`.

🔁 **Watching a pull from another terminal:** `devperf data progress` shows each running
`sync_runs` row with its per-source totals and a line per repo (🐙) or project (🔷): status,
🔀 PRs, 📋 issues/items, commits and time taken, plus how many are done and pending. A pull
records each scope it plans as `pending` in `sync_run_scopes`, and writes the scope's counts in the
same transaction as each data commit, so the numbers never run ahead of the rows (a 🐙 repo
updates after its PRs, issues and commits; a 🔷 project every 250 PRs and after each phase).
A scope that fails keeps the counts of its last commit, since the rest was rolled back. If a
pull crashes or is stopped with Ctrl-C, the scope it was on is closed as `failed` and the ones it
never reached stay `pending` ("never finished").
It opens the database **read-only** and doesn't migrate, so it never waits on or blocks the
backfill: the database is in WAL mode, so reads see the last commit while a write transaction is
open. If the database is locked anyway, it retries for a few seconds and then says so instead of
crashing; a database it can't use (no schema yet, not SQLite, or a WAL file it can't create)
gets a one-line ❌ instead of a traceback. `--watch` refreshes every `--every` seconds (default 5) until Ctrl-C, and `--all` lists
every finished scope instead of the last 10. With nothing running it says so and shows each
source's last backfill or sync. A run whose process was killed outright stays `running` in the
database; once it has had no update for 2 hours it's shown as **stale (process likely gone)**
and doesn't count as in progress (`progress` never writes, so the row stays as it is). The next
`devperf data sync` resumes its work.

What's stored: metadata, titles, timestamps, people and states. Bodies of PRs, issues,
comments and commit messages **aren't** stored in the DB (only lengths/flags); the raw
cache has the full responses. No code, diffs or attachments are pulled.

Known gaps:

- GitHub: reviews > 50, conversation comments > 100 or review comments > 50 on a single PR
  are counted as *truncated* (the backfill prints how many) and are lower bounds.
- ADO: lines added/deleted aren't available. `sync` misses comments added to PRs that were
  already closed before the watermark.
- Commits whose email isn't linked to an account keep the name/email and are matched via the
  roster.
- ADO keeps only the latest evaluation per branch policy, so a policy that passed, reset and
  passed again shows one pending span. Pipeline runs cover every run ADO still keeps, but
  retention deletes old runs (PR runs have their own, usually shorter, retention) and the
  builds list skips deleted ones. For older months a required build therefore falls back to
  its policy's span, first evaluation → last pass. Runs stored before ADO deleted them stay.
  GitHub check runs aren't pulled. ADO PRs pulled before policies were read keep `checks_fetched = 0` until a
  `devperf data backfill --source ado` re-reads them (`sync` only re-reads PRs that moved).

⏱️ **What a backfill's time depends on.** 🔷 ADO lists PRs, commits and work items in pages, but
each PR then gets its own calls (threads, linked work items, and once completed its branch-policy
evaluations and own commits), so a backfill's time grows with the number of
PRs in scope and ADO's rate limits. 🐙 GitHub pulls PRs with their timelines and reviews in
GraphQL batches, so the same number of PRs goes much faster there. A repo scope file is the
biggest lever on a large organization. The database and the gzipped raw cache grow with the
number of PRs, commits and work items pulled; neither holds code. Later `sync`s only read what
moved since the last one.

## Daily auto-update

`devperf setup schedule [--at 07:00]` installs a daily job that runs
`devperf data sync; devperf data calendar` (the calendar step skips itself where Outlook for Mac
isn't installed). It picks the scheduler for the OS and passes along your `PATH`, your `DEVPERF_*`
variables (they still override the config file) and the data home and config file in use
(`DEVPERF_HOME`, `DEVPERF_CONFIG`, as absolute paths), so the job reads the same `config.toml`
you edit with `devperf setup config`. While `work_tz` is the default, the job also gets the zone
this shell resolved (`DEVPERF_WORK_TZ`), so it can't rebuild calendar days in another one; after
setting `work_tz`, run `devperf setup schedule` again; `devperf setup schedule --off` removes it. On anything else (no launchd, or systemd not
running as init, as in WSL or a container) it exits 1 and says so; run the same two commands from
cron instead.

- **macOS (launchd):** a LaunchAgent (`~/Library/LaunchAgents/com.devperf.daily.plist`) that runs
  every day, at each login (so after a reboot too) and once right away. If the Mac is asleep at
  the set time it runs on wake; if it's powered off it waits for the next login. Output goes to
  `~/Library/Logs/devperf/daily.log` (launchd can't open a log under `~/Documents` without a
  privacy grant). macOS won't let a background job read Outlook's folder until you give
  **devperf's Python** Full Disk Access (System Settings → Privacy & Security → Full Disk Access →
  +, ⌘⇧G, paste the path). The log names the exact binary if it's blocked; it's
  `realpath ~/.local/share/uv/tools/dev-performance/bin/python`, or `~/.local/bin/devperf` itself
  for a release binary (grant it again after an upgrade replaces the file).
- **Linux (systemd):** a user timer and service, `~/.config/systemd/user/devperf-daily.{timer,service}`,
  enabled and run once right away (if `systemctl --user` fails, say with no user session, the unit
  files are removed again). `Persistent=true` means a run missed while the machine was off
  happens at the next boot or login. User timers only run while you're logged in, unless you
  `loginctl enable-linger`. Output goes to `~/.local/state/devperf/daily.log`;
  `systemctl --user list-timers devperf-daily.timer` shows the next run.
