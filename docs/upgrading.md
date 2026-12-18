# Upgrading ⚠️

Changes that move numbers or defaults when you upgrade, and what to do about each. Upgrade a
release binary by running `install.sh` again, a source install with `git pull` and `make install`.
Migrations apply on their own. Back to the [README](../README.md).

## Upgrading to the config file

Releases before the config file had three built-in defaults that it changed: `tracking_start`
is now unset, `backfill_since` is now Jan 1 of the current year, and `work_tz` is now this
machine's time zone (UTC if it has none). To keep the old behaviour, set them once to the values
you used before:

```sh
devperf setup config set tracking_start YYYY-MM-DD
devperf setup config set backfill_since YYYY-MM-DD
devperf setup config set work_tz Area/City
```

If you don't:

- `--period baseline` and `--period tracked` exit 2 and say how to set a tracking start. The
  default window (`--period all`) doesn't need one.
- A database that already has a full backfill keeps its history: reports, undated roster rows and
  undated repos start at its earliest full backfill. Only a first backfill into a new database
  starts at Jan 1 of the current year.
- 🌴 Working hours, focus time and calendar days are worked out in this machine's zone. If that
  isn't the zone you used before, the next `devperf data calendar` re-derives `calendar_days` in
  it, which shifts calendar hours, 🌴 availability and so the rank.

`DEVPERF_*` variables you already export keep working and still override the file.
`devperf setup doctor` warns while a database that has pulls has `tracking_start` or `work_tz`
unset.

## Upgrading to squash credit

Squash credit changes GitHub commit counts. Before, GitHub counted only
direct pushes, because `pr_number` (the commit's associated PR) was set on every commit that
came through a PR. Now it counts all landed commits, including the commits of merge-commit
and rebase-merged PRs, plus squash-merged PRs' own commits. GitHub PRs pulled before the
upgrade have no merge commit recorded and keep the old rule, so:

- run `devperf data backfill --source gh` once after upgrading (and `devperf data backfill
  --source ado` to pick up squash-merged ADO PRs' commits for history);
- until then, `report rank-over-time` and other reports over time mix the old and new rules;
- 🌿 commits is a rank input, so compare baselines from before and after with care, and
  recalibrate `level_targets` (`devperf roster target`) if scores shift.

## Quality inputs in the rank (⏪ and 🔁 at weight 2)

Adding ⏪ and 🔁 at weight 2 moved every score, for past periods too (rank is recomputed from
the views each time). Re-check the 🎯 level targets with `devperf report rank --levels` and
`devperf report curve`, and reset any that are now off with `devperf roster target`.

## Commit-to-merge speed, early PR opening, and draft-safe reviews

The stack rank and `report merge-time` now measure end-to-end delivery time from a PR's first
commit (`pull_requests.first_commit_at`) instead of `live→merge`, add `⏱️ commit→PR` (weight 1)
and a light `📝 draft PRs` boost (weight 0.5), weight `⏱️ commit→merge` at 2 (matching `⏪` and
`🔁`), exclude draft-phase blocking reviews from `🔁 push-back/PR`, and start GitHub/ADO
draft-phase review-speed clocks when the PR is next marked ready:

- migration `0018_pr_first_commit.sql` backfills `first_commit_at` where `pr_commits` is already
  stored (squash-merged PRs); other historical PRs fall back to `created_at` for `commit→merge`
  and stay out of `commit→PR` until re-pulled;
- run `devperf data backfill` once to populate `first_commit_at` across older GitHub and ADO PRs;
- scores shift for past periods too: re-check `devperf report rank --levels` and
  `devperf report curve`, and adjust `level_targets` with `devperf roster target` if needed.

## Renamed GitHub repos (📋 duplicate issues)

Renaming a GitHub repo used to store its issues again under the new name, so each issue counted
once per name the repo had in 📋 closed and 🧹 triaged, and PR links written under an old name
stopped matching. Renames now carry over (see [pulling](pulling.md)), and a migration that runs on
its own cleans up the database: it deletes the duplicate issue rows, keys the rest by the repo's
current name, moves PR → issue links and watermarks to it, and drops GitHub watermarks for names
no repo has any more. If you had renamed repos:

- 📋 closed and 🧹 triaged go down for the people who closed issues in them, in past periods too,
  and 📋 ticket → PR can gain rows whose links resolve again;
- 📋 closed is a rank input (🧹 triaged counts as closed), so scores move: re-check the 🎯 level
  targets as above.

To keep a copy from before, back up the database before upgrading:
`sqlite3 devperf.db ".backup 'devperf.db.bak'"` in your data home.
