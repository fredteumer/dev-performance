# Reports 📊

Every report, its columns and how to read it. Back to the [README](../README.md).

Every report shares the same filters, and only people on the roster are reported (bots
never count):

| Flag | Meaning |
| --- | --- |
| `--person HANDLE` (repeatable) · `--team` · `--employment fte\|contractor\|intern` | who (employment as of each day of activity) |
| `--repo` | repo or ADO project, substring match (`--repo billing`) |
| `--source gh\|ado\|all` | platform |
| `--last 7d\|2w\|1m` | relative window ending now (`m` = 30 days); instead of `--since` |
| `--since` / `--until` · `--period all\|baseline\|tracked` | when. `baseline` = `backfill_since` → `tracking_start`, `tracked` = from `tracking_start` (see [configuration.md](configuration.md)). There's no default tracking start: until you set one, `baseline` and `tracked` exit 2 and say how |
| `--by day\|week\|month\|year\|total` | time bucket (weeks start Monday). Default `month`, but `total` when `--last`/`--since` sets the window; `rank` and `touched` default to `total`, `rank-over-time` to `week`, and `repo-activity` stays monthly for its sparkline |
| `--group person\|team\|repo\|all` | one row per … |
| `--format box\|csv\|md` | terminal table, CSV (raw hours/fractions) or markdown |
| `--sort COL[:asc]` | order rows by a column, highest first (text A→Z), within each period, and add a `#` column. `COL` is the column name without its emoji (`merged`, `reviews`); a unique substring works |

```sh
devperf report contributions --team platform --by month
devperf report merge-time --team platform --period baseline --by total
devperf report merge-time --person jdoe --prs 10         # slowest PRs and where they stalled
devperf report reviews --group team --format csv > reviews.csv
devperf report contributions --team platform --last 7d --sort merged   # PR leaderboard
devperf report touched --team platform --last 30d --summary   # repos per person, busiest first
devperf report touched --person jdoe --last 30d                  # per repo, with counts
devperf report calendar --last 30d                                 # meetings / OOO / free / focus, units per 40h free
devperf report reverts --team platform --by month                 # whose work got reverted, how fast
devperf data export-calendar asmith --format ics --out ~/asmith.ics   # next 90 days of free/busy
devperf report repo-activity --repo "Platform" --sort days    # which repos fell off, and when
devperf report repo-activity --team platform --last 90d --by week --counts
devperf report person jdoe                                      # 1:1 view, last 2 weeks, chart per day, 📓 notes
devperf report person jdoe --last 1m --by week --format md > ~/1on1-jdoe.md
```

| Report | What a row counts |
| --- | --- |
| `contributions` | one row per person (GitHub and ADO summed; `src` says which, e.g. `ado+gh`; use `--source` for one platform): landed commits (PR merge and squash commits excluded; that work counts as a merged PR; a squash-merged PR's own commits count instead, once per SHA), PRs opened/merged, reviews of other people's PRs, work items closed (credited to the assignee, else the closer), 🧹 triaged (issues closed as not planned / duplicate, ADO items moved to Removed; credited to whoever closed them) and created, plus `Σ total`; grouped by person it's sorted by `total` unless you pass `--sort` |
| `reviews` | reviews given, how many carried comments, and comments/threads left on other people's PRs |
| `review-speed` | per reviewer: individual review requests (self-added ADO reviewers excluded), % answered, time to first review (median, avg, p75) and to a decision. "When I'm tagged, how fast do I review?" Requests made while a PR is in draft start their clock when the PR is next marked ready (requests on PRs still in draft are omitted; an early review before ready counts as 0h). 🔷 Reviewers a branch policy added (the add was made by ADO's service identity, a group or nobody) count only if they voted on the PR; ones who never vote aren't unanswered requests. If someone re-adds them by hand it's a normal request, timed from that add. Reviewers already on the PR when it went up for review stay normal requests: ADO doesn't say whether the author or a policy put them there, nor tell author-marked from policy-required reviewers |
| `open-to-request` | per author: how long a PR took to go up for review. 🐙 GitHub: PR opened → first review request (self-added reviewers aren't requests). 🔷 ADO: draft → published, because ADO adds the reviewers when a PR is published, so "first request" would be ≈ 0; PRs created as non-drafts count as 0, drafts never published as never requested. Most ADO PRs start non-draft, so the median and even the p75 are often 0h; the spread among drafts (`--source ado`, the `drafts` column) is what to read. On ADO `% requested` means "% published": a non-draft PR with no reviewers counts as requested. `drafts` counts PRs created as drafts |
| `review-rounds` | per PR author, over merged PRs: % merged unreviewed, then for reviewed PRs the average and median reviews before merge, distinct reviewers, comments received, % pushed back and average push-back cycles (changes requested / waiting for author / rejected once live; draft-phase reviews are excluded). "How much review does my PR go through before it merges?" The cycles average is the 🔁 rank input |
| `merge-time` | per author: time to merge and the share spent in each phase (below). 🔷 ADO's approved → merged wait is split into `CI`, `policy` and `→merge` (people); 🐙 GitHub PRs, and ADO PRs pulled before pipelines were, keep it whole as `appr→merge`. `--prs N` lists the slowest PRs with hours per phase |
| `ticket-to-pr` | per PR author: ticket created / went Active → first linked PR. Retro-linked tickets (created after the PR) are counted but kept out of the medians |
| `reverts` | ⏪ per author of the work that got reverted (not the reverter): reverted PRs and commits, how many they reverted themselves, time from the original merge to the revert merge (median/p75), and what got reverted. A PR counts when a merged revert PR undid it, or a landed `git revert` of one of its commits (its merge or squash commit included) did; that's credited to the PR's author, not whoever made the merge commit. A commit counts when it shipped outside any PR and was reverted. Only the first revert counts. Reverting a revert isn't counted, so work put back that way and reverted again isn't counted either (an undercount). Bucketed by when the revert landed; sorted by `reverted` per person. The ⏪ rank input instead puts each reverted PR in the period it merged (`m_pr_reverted`) |
| `assignees` | per assignee (tracked apart from the opener): PRs assigned, own vs. someone else's, merged, open, time to merge (median/p75). 🐙 GitHub only: ADO PRs have no assignees. Bucketed by PR created date |
| `repo-activity` | per repo, everyone's activity (rostered or not; `--person`/`--team` narrow it): current state and since when, a sparkline per `--by` bucket (`--counts` adds the numbers), acts, people, last activity, days quiet and last 30 days vs. the window average (📈 rising · ➡️ steady · 📉 falling · 💤 quiet). Busiest first; `--sort days` puts the longest-quiet repos on top |
| `touched` | per person × repo (both platforms): PRs opened/merged, commits, reviews, PR comments, last touched date. `--summary` gives one row per person with the repo count and list. Work items aren't counted (their scope is often an ADO project, not a repo). Defaults to `--by total` |
| `calendar` | 🌴 per person: working, meeting, OOO, free and focus hours (and shares) from linked Outlook calendars, working days up to today only. Focus = free time within working hours in unbroken blocks of `DEVPERF_FOCUS_MIN_H` (default 2h) or more, as of the last `devperf data calendar`. 📊 units = merged PRs + reviews + commits + items closed or triaged on days with calendar data; `units / 40h free` is the work-units-per-uptime ratio. `devperf report person` shows the same as one line |

## One person 👥

`devperf report person HANDLE` is the 1:1 view (default `--last 2w`; `--since`/`--until`,
`--repo` and `--source` narrow it; `--format md` for a markdown copy, without the 📓 1:1 notes):

- **Summary:** name, title/level and team; 🏆 rank in the window against the whole active
  roster (same as `devperf report rank`, with their strongest and weakest input); contributions by
  type, each with the change vs the previous window; merged PRs with lines changed (+/−,
  average per PR); reviews/reviewers per **reviewed** PR (merges with no review are left out of
  both sides and counted as "merged unreviewed" instead, so trunk-style merges don't drag the
  average down); median time to merge and the phases that time went to; and any non-active
  status (OOO, leave…) or role change during the window.
- **📊 Chart:** contributions per `--by day|week|month|year` (default day), stacked by type.
  Colored in a terminal; pattern-filled (█ ▓ ▒ ░ # x +) for `md` or when piped.
- **📚 Per repo:** commits, PRs opened/merged, reviews, comments, items closed and triaged,
  lines +/−, lines per PR, reviews per reviewed PR and last activity, with a total row.
- **📈 vs the previous period:** the same numbers for the window of the same length just
  before this one, with the change.
- **🔀 Merged PRs:** every PR merged in the window with lines, reviews, comments, re-review
  rounds, time to merge and the phase it spent most time in (and who that phase belongs to).
- **🚧 Their open PRs:** anything still open, any age, with lines and reviews so far.
- **👀 Requests waiting on them:** open PRs where they were asked to review and haven't yet
  (last 60 days; older ones are counted in a note as stale).
- **🤝 Review partners:** who reviewed them and whom they reviewed, top 8.
- **📓 1:1 notes:** each `# YYYY-MM-DD` meeting in their notes file (`<notes folder>/HANDLE.md`,
  see `DEVPERF_NOTES`) dated in the window, in a box with what they shipped since the 1:1
  before it: contributions by type (👀 reviews included), each merged PR and each closed work
  item, then the meeting's notes. A last box shows the work since the most recent 1:1. A stretch
  runs from the day of the 1:1 before (included) to the meeting's day (excluded), with days cut
  in UTC like every report; the first one starts at the window when there's no earlier 1:1 (a
  1:1 on the window's first day shows just its notes). Headings that aren't a date are skipped, and
  each problem (bad heading, `#2026-03-05` with no space, a code fence never closed) is a
  warning naming the line, never its text; no file or no meetings in the window is one dim line.
  Two roster handles that differ only by case would share a file on macOS, so their notes aren't
  shown (with a ⚠️).
  🔒 The text prints **to a terminal only**: `--format md` and piped or redirected output
  leave it out (and say so on stderr), even under `FORCE_COLOR`, so it never lands in a file. Notes are context, never a metric input, and
  nothing from them is stored.

Lines of code are 🐙 GitHub only: 🔷 ADO doesn't report them, so ADO rows show `—` and stay
out of the averages.

## Time to merge ⏱️

Time to merge is split at these milestones, so the number comes with its cause:

```mermaid
flowchart LR
    S([first commit]) -->|coding · author| C([created])
    C -->|draft · author| R([ready])
    R -->|→req · author| Q([review requested])
    Q -->|wait rev · reviewer| F([first review<br/>by someone else])
    F -->|on author: changes requested → next push<br/>re-rev: the rest · reviewer| A([last approval])
    A -->|🔷 CI · pipeline: a required PR pipeline running / pending<br/>policy · process: other required policies pending<br/>→merge · people: nothing pending, not completed| M([merged])
    A -.->|appr→merge · pipeline: the same wait unsplit, 🐙 GitHub| M
    C -.->|no rev: merged without anyone else reviewing| M
```

Medians and p75 are computed in Python (SQLite has none); all row-level definitions live in
`src/devperf/db/views.sql`. Things to keep in mind when reading them:

- ADO publishes PRs with their reviewers already attached, so the merge-time `→req` phase is
  usually 0 there; the `open-to-request` report measures draft → published on ADO instead.
- 🔷 The approved → merged split takes the union of CI spans (every run of a pipeline a
  required build policy names, queued → finished, plus required build policies that didn't
  pass or whose run wasn't pulled), then other required policies outside those spans, then the
  rest as `→merge`. A required policy (build or not) still failing at merge was bypassed and
  counts as pending until then, whether or not its run was pulled. ADO keeps only each
  policy's latest evaluation, so a policy that passed, reset and passed again counts as
  pending from its first evaluation to its last pass. Runs of optional pipelines (no required
  build policy) don't block a merge, so they aren't CI.
- About half of ADO PRs merge without a review by anyone but the author (the `no rev`
  phase). ADO votes rarely carry a comment; written feedback shows up in "comments on
  others' PRs".
- Squash merges credit the work to the PR author as a merged PR, and the branch's commits to
  their authors as commits (see 🌿 Squash merges in [pulling.md](pulling.md)).

## Stack rank 🏆

`devperf report rank` ranks each person in the active roster over the whole window by default
(from where history starts to now: `backfill_since` if set, else the earliest full backfill). Use `--last 30d` for the last 30 days or `--by month`
for monthly rankings. It uses twelve weighted inputs (table below) shaped around **Quality > Speed > Open**:
two quality inputs (⏪ reverts and 🔁 push-back) and end-to-end delivery speed (⏱️ `commit→merge`) at weight 2 each,
eight volume/speed/openness inputs at weight 1, and 📝 `draft PRs` at weight 0.5 as a light boost for building in the open. Each person is scored two ways within each period's cohort:

- 🏆 **score** (what rank sorts by), IQ-style: each input becomes a z-score (⏱️ inputs are
  log-scaled; 📝, ⏪ and 🔁 use a fixed scale, see below; ⏱️, ⏪ and 🔁 are flipped so lower is
  better; capped at ±3), their weighted mean is
  re-standardized, and score = 1.00 + 0.15 × z. So 1.00 is the cohort's center and 1.15 is one standard deviation
  above it (`DEVPERF_SCORE_SPREAD`). Unlike percentiles, it keeps how far apart people are.
- **pctl**: the weighted mean of the 0–100 input percentiles (ties share a rank), same weights.
- 🎯 **target**: the expected score for the person's level then (`devperf roster targets`), and
  **vs 🎯** = score − target. `--levels` puts each level's actual mean score next to its target,
  so targets (or someone's level) can be adjusted over time.
- 🌴 **avail**: the share of the period's scheduled working hours (up to today, see
  `devperf roster hours`) the person was active, not OOO or on leave. Count inputs are divided by it before scoring, so someone out half the month is
  compared on a full-month pace (`--values` still shows raw counts); under 20%
  (`DEVPERF_MIN_AVAILABILITY`) they aren't ranked that period. Roster status (`devperf roster ooo` /
  `status`) takes a whole day out; calendar OOO takes out its share of that day's working hours.
  Work done on days marked out is scaled up too. The 📝, ⏪ and 🔁 rates aren't divided: they're
  already per piece of work, and time off shrinks their top and bottom alike.

| Input | Value | Better | Weight |
| --- | --- | --- | --- |
| 🔀 merged | PRs merged | more | 1 |
| 👀 reviews | reviews of other people's PRs | more | 1 |
| 💬 PRs w/ feedback | other people's PRs they reviewed with comments or commented on | more | 1 |
| ⏱️ review | median request → first review (draft-phase requests start when marked ready) | faster | 1 |
| ⏱️ commit→merge | median first commit (else PR opened) → merged, own PRs | faster | 2 |
| ⏱️ commit→PR | median first commit → PR opened, own merged PRs with commit dates recorded | faster | 1 |
| 📝 draft PRs | share of their merged non-revert PRs that used draft (started as draft or converted to draft) | more | 0.5 |
| ⏱️ ticket→PR | median ticket went Active (else created) → first PR | faster | 1 |
| 🌿 commits | landed commits (not PR merge/squash commits; a squash-merged PR's own commits instead) | more | 1 |
| 📋 closed | work items closed, including 🧹 triaged (closed as not planned / duplicate / Removed) | more | 1 |
| ⏪ reverted | share of their merged PRs that got reverted (`report reverts`), self-reverts included; PRs that are themselves reverts aren't counted. By when the PR merged | fewer | 2 |
| 🔁 push-back/PR | reviews that sent their merged PR back once live (changes requested / waiting for author / rejected; draft-phase reviews excluded) per merged PR that got reviewed (`report review-rounds`' cycles avg) | fewer | 2 |

The three rates are per piece of work so that shipping more doesn't mean ranking lower: someone who
merges 40 PRs and has 2 reverted (5%) beats someone who merges 4 and has 1 reverted (25%). 📝
(`m_pr_drafts`) and ⏪ (`m_pr_reverted`) share the same denominator: one row per merged non-revert
PR in the period it **merged**, so both rates stay between 0 and 1. ⏪
counts PRs only: 🌿 commits include PRs' own commits, so there's no clean "direct commits shipped"
to rate reverted direct commits against (they still show in `report reverts`). A revert that lands later changes that past period's rank: last month's
ranks can move when one of last month's PRs is reverted today. Reverting your own merged PR
counts: it's still your work undone. Revert PRs aren't counted as merged PRs, so reverting
something doesn't lower your rate. 🔁 is per merged PR too (`m_review_rounds`, push-back before
the merge, in the period it merged). 🔁 rates the author, not the reviewer: it counts only
live push-back (a reviewer saying "not ready" once the PR is out of draft), not draft feedback or
the number of reviews or comments, which say more
about how thorough the reviewers were. Unreviewed merges are left out of its denominator, so
merging without review can't earn a perfect score; skipped review shows up in `review-rounds`'
% unreviewed instead. Strict reviewers raise everyone they review, so compare within a team.

Small numbers are noisy: one reverted PR out of one is 100%, one clean PR is 0%. So the rank scores
all three rates **shrunk toward the cohort's rate** for that period: (events + 5 × p̄) / (PRs + 5), where
p̄ is everyone's events ÷ everyone's PRs. Someone with a couple of PRs lands near p̄; someone with
50 PRs keeps close to their own rate. The 5 is `DEVPERF_RATE_PRIOR_N` (a number ≥ 0; 0 turns the
shrinking off). These rate inputs aren't re-standardized like the others, because that would undo
the shrink (with everyone on the same number of PRs, shrinking only rescales, and z-scores ignore
scale). Their z is on a fixed scale instead: (shrunk rate − p̄) ÷ the SD of the cohort's raw rates,
signed so better is positive (higher for 📝, lower for ⏪ and 🔁) and capped at ±3; if the raw rates don't vary, it's 0 for everyone. So
with five people on one PR each and one of them reverted, that person's ⏪ z is −0.33, not −2.
Percentiles follow the shrunk rates. `--values` shows the raw rate (as in `report reverts` /
`review-rounds`). Nobody with zero PRs gets a rate: it stays `—`.

```sh
devperf report rank --team platform --by month --period baseline
devperf report rank --team platform --by total --values    # raw inputs instead of percentiles
devperf report rank --team platform --levels               # per level: target vs actual, medians
devperf roster target 2 1.05 --from 2027-01-01                  # raise the level-2 expectation
devperf report rank-over-time                                   # weekly ranks from backfill start
devperf report rank-over-time --by month --last 12m --person jdoe
devperf report rank-over-time --by day --last 30d
devperf report curve                                            # bell curve, whole window
devperf report curve --last 1m --team platform             # one time slice
```

- `curve` plots everyone's 🏆 score for one window on the normal curve (1.00 ± 0.15 per σ),
  lettered and colored by level, with vertical lines at each level's 🎯 target (`TN`) and
  actual average (`μN`). The table below gives σ from center, target, vs 🎯 and **avg/mo**
  (their mean monthly score in the window, a steadiness check). `--person` picks the points;
  the cohort, and so the curve and level averages, stays whole.

- `rank-over-time` charts rank position (#1 is best) per day, week or month; weeks start
  Monday. `--person` selects lines without changing the comparison cohort. A gap means
  no rank for that period; a bucket with no rank-input activity produces no ranks.
  The first and last buckets may be partial. For the underlying scores and inputs, use
  `devperf report rank --by week --values` with the same filters. Equal scores get distinct
  positions ordered by handle, as in `rank`. This terminal chart does not support table
  output formats or `--sort`. It uses colored lines in a 256-color terminal and letter
  markers for monochrome, limited-color or redirected output; colors repeat beyond 12 people.
- The cohort is everyone on the roster (after `--team` / `--employment`) whose status was
  `active` at some point in the period **and** who has at least one usable rank input in
  that period. People with no rank data are not ranked and do not affect others' rankings.
  Level and `emp` (employment) are as of the end of that period; `--employment contractor`
  ranks contractors against each other only.
- For people with rank data, count inputs with no activity are 0. ⏱️ inputs with no data,
  📝 and ⏪ when they merged no PR in the period, and 🔁 when none of their merged PRs got
  reviewed show `—` and are left out of that person's weighted mean with their weight
  (neither best nor worst); a measured duration of zero, or a rate of zero, is valid data.
- `vs lvl` = score − the mean score of the same level in that period. `--levels` shows the
  median of each raw input per level, and counts the periods where it gets better with
  every level step.
- Rank is relative and noisy for small cohorts and short periods. Read it next to
  `--values` and the per-metric reports, which show the cause.
