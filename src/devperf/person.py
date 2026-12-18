"""👥 One person's report for a 1:1: rank, contributions, per-repo detail and a stacked chart.

Reads the m_* views (through metrics.select) and the stack rank; it defines no metric itself.
"""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from devperf import metrics
from devperf.metrics import SRC_ICON, Col, Filters, Report, mean, median


class PersonError(Exception):
    pass


# m_contributions kind → (label, plotext color, Rich color, marker when there's no color)
KINDS = {
    "commit": ("🌿 commits", "green", "green", "█"),
    "pr_opened": ("🔀 opened", "blue", "blue", "▓"),
    "pr_merged": ("🔀 merged", "cyan", "cyan", "▒"),
    "review": ("👀 reviews", "magenta", "magenta", "░"),
    "item_closed": ("📋 closed", "yellow", "yellow", "#"),
    "item_triaged": ("🧹 triaged", "gray", "grey62", "x"),
    "item_created": ("📋 created", "orange", "dark_orange", "+"),
}
REPO_KINDS = ("commit", "pr_opened", "pr_merged", "review")
ITEM_KINDS = ("item_closed", "item_triaged")


@dataclass
class Who:
    handle: str
    name: str
    team: str | None
    title: str | None
    level: int | None
    employment: str | None = None


@dataclass
class Chart:
    grain: str
    buckets: list[str]
    series: dict[str, list[int]]  # kind → count per bucket (kinds with no activity left out)

    def labels(self) -> list[str]:
        cut = {"day": slice(5, None), "week": slice(5, None)}.get(self.grain, slice(None))
        return [b[cut] for b in self.buckets]


@dataclass
class Headline:
    """The summary numbers for one window (the report's, or the one before it)."""

    window: tuple[str, str]
    rank: metrics.Ranked | None
    cohort: int
    counts: dict[str, int]
    comments: int
    merged: int  # merged PRs (m_review_rounds / m_pr_size rows)
    sized: int  # merged PRs with a line count (🐙 only)
    added: int
    deleted: int
    avg_lines: float | None
    avg_reviews: float | None
    avg_reviewers: float | None
    unreviewed: float | None
    merge_median: float | None
    waits: list[tuple[str, str, float]]  # (phase label, who it waited on, share of time)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


@dataclass
class Profile:
    who: Who
    window: tuple[str, str | None]
    now: Headline
    prior: Headline
    context: list[str]
    chart: Chart
    sections: list[Report] = field(default_factory=list)
    calendar: dict | None = None  # 🌴 metrics.calendar totals, None = no linked calendar data


def who(conn, handle: str, at: str) -> Who:
    p = conn.execute("SELECT id, handle, name, team FROM people WHERE handle = ?", (handle,))
    row = p.fetchone()
    if not row:
        raise PersonError(
            f"no one on the roster with handle {handle!r} (see `devperf roster list`)"
        )
    role = conn.execute(
        "SELECT title, level, employment FROM person_role"
        " WHERE person_id = ? AND effective_from < ?"
        " ORDER BY effective_from DESC LIMIT 1",
        (row["id"], at),
    ).fetchone()
    return Who(row["handle"], row["name"], row["team"], *(role or (None, None, None)))


def chart(conn, f: Filters, grain: str) -> Chart:
    since, until = f.window()
    last = (date.fromisoformat(until) - timedelta(days=1)).isoformat() if until else None
    buckets = metrics.buckets_between(grain, since, last or date.today().isoformat())
    at = {b: i for i, b in enumerate(buckets)}
    series = {k: [0] * len(buckets) for k in KINDS}
    for r in metrics.select(conn, "m_contributions", f, grain, "person"):
        if r["bucket"] in at:
            series[r["kind"]][at[r["bucket"]]] += 1
    return Chart(grain, buckets, {k: v for k, v in series.items() if any(v)})


def repos(conn, f: Filters) -> Report:
    """📚 Per repo: what they did there, the size of what they merged and the reviews it got."""
    acts: dict[tuple, dict] = defaultdict(lambda: defaultdict(int))
    last: dict[tuple, str] = {}

    def touch(r, kind: str) -> None:
        key = (r["source"], r["scope"])
        acts[key][kind] += 1
        last[key] = max(last.get(key, ""), r["at"][:10])

    for r in metrics.select(conn, "m_contributions", f, "total", "person"):
        if r["kind"] in (*REPO_KINDS, *ITEM_KINDS):
            touch(r, r["kind"])
    for r in metrics.select(conn, "m_review_comments", f, "total", "person"):
        touch(r, "comment")
    sizes: dict[tuple, list] = defaultdict(list)
    for r in metrics.select(conn, "m_pr_size", f, "total", "person"):
        sizes[(r["source"], r["scope"])].append(r)
    rounds: dict[tuple, list] = defaultdict(list)
    for r in metrics.select(conn, "m_review_rounds", f, "total", "person"):
        if r["reviews"]:  # unreviewed merges are a formality: left out of 👀/PR
            rounds[(r["source"], r["scope"])].append(r["reviews"])

    def row(src, scope, counts, prs, revs, seen):
        sized = [p for p in prs if p["lines"] is not None]
        add = sum(p["additions"] for p in sized) if sized else None
        dele = sum(p["deletions"] for p in sized) if sized else None
        kinds = (*REPO_KINDS, "comment", *ITEM_KINDS)
        return [src, scope, *(counts[k] for k in kinds), add, dele] + [
            round(mean(p["lines"] for p in sized)) if sized else None,
            mean(revs),
            seen,
        ]

    keys = sorted(acts, key=lambda k: (-sum(acts[k].values()), k))
    rows = [
        row(SRC_ICON[k[0]], k[1], acts[k], sizes.get(k, []), rounds.get(k, []), last[k])
        for k in keys
    ]
    if len(rows) > 1:
        total: dict[str, int] = defaultdict(int)
        for k in keys:
            for kind, n in acts[k].items():
                total[kind] += n
        all_prs = [p for v in sizes.values() for p in v]
        all_revs = [n for v in rounds.values() for n in v]
        rows.append(row("", "total", total, all_prs, all_revs, max(last.values())))
    cols = [Col("src", "text"), Col("repo", "text")]
    cols += [Col(KINDS[k][0]) for k in REPO_KINDS]
    cols += [Col("💬 comments")] + [Col(KINDS[k][0]) for k in ITEM_KINDS]
    cols += [Col("+ lines"), Col("− lines"), Col("lines/PR"), Col("👀/PR"), Col("last", "text")]
    return Report(
        "📚 per repo",
        cols,
        rows,
        [
            "lines = additions + deletions of PRs merged in the window · 🐙 GitHub only"
            " (🔷 ADO doesn't report line counts: —)",
            "👀/PR = reviews from others before merge, per reviewed merged PR"
            " (merged-unreviewed PRs are left out)",
            "📋 closed / 🧹 triaged show under the ADO project when the item isn't linked"
            " to a repo",
        ],
    )


def headline(conn, handle: str, f: Filters) -> Headline:
    counts: dict[str, int] = defaultdict(int)
    for r in metrics.select(conn, "m_contributions", f, "total", "person"):
        counts[r["kind"]] += 1
    comments = len(metrics.select(conn, "m_review_comments", f, "total", "person"))
    sized = [
        r for r in metrics.select(conn, "m_pr_size", f, "total", "person") if r["lines"] is not None
    ]
    rounds = metrics.select(conn, "m_review_rounds", f, "total", "person")
    reviewed = [r for r in rounds if r["reviews"]]  # unreviewed merges stay out of the averages
    merges = metrics.select(conn, "m_merge_time", f, "total", "person")
    spent = sum(r["total_h"] for r in merges)
    waits = sorted(
        (
            (label, whom, sum(r[c] for r in merges) / spent)
            for c, label, whom in metrics.PHASES
            if spent and sum(r[c] for r in merges)
        ),
        key=lambda w: -w[2],
    )
    # Ranked against the active cohort with rank data, with the same repo/source filters.
    ranked = metrics.stack_rank(conn, replace(f, people=[]), "total")
    since, until = f.window()
    return Headline(
        window=(since, until or date.today().isoformat()),
        rank=next((r for r in ranked if r.handle == handle), None),
        cohort=len(ranked),
        counts=dict(counts),
        comments=comments,
        merged=len(rounds),
        sized=len(sized),
        added=sum(r["additions"] for r in sized),
        deleted=sum(r["deletions"] for r in sized),
        avg_lines=mean(r["lines"] for r in sized),
        avg_reviews=mean(r["reviews"] for r in reviewed),
        avg_reviewers=mean(r["reviewers"] for r in reviewed),
        unreviewed=metrics.share(sum(1 for r in rounds if not r["reviews"]), len(rounds)),
        merge_median=median(r["total_h"] for r in merges),
        waits=waits,
    )


def prior_window(f: Filters) -> Filters:
    """The window of the same length just before this one."""
    since, until = f.window()
    start = date.fromisoformat(since[:10])
    end = date.fromisoformat(until[:10]) if until else date.today() + timedelta(days=1)
    return replace(f, since=(start - (end - start)).isoformat(), until=start.isoformat())


def versus(now: Headline, prior: Headline) -> Report:
    """📈 This window next to the one before it."""
    rows: list[list] = []

    def add(name: str, a, b) -> None:
        rows.append([name, b, a, a - b if a is not None and b is not None else None])

    rank = lambda h: h.rank.rank if h.rank else None  # noqa: E731
    score = lambda h: h.rank.score if h.rank else None  # noqa: E731
    rows.append(
        ["🏆 rank (+ = climbed)", rank(prior), rank(now)]
        + [rank(prior) - rank(now) if rank(now) and rank(prior) else None]
    )
    add("🏆 score (1.00 = center)", score(now), score(prior))
    pctl = lambda h: h.rank.pct_score if h.rank else None  # noqa: E731
    add("🏆 percentile score", pctl(now), pctl(prior))
    add("📊 contributions", now.total, prior.total)
    for k in KINDS:
        if now.counts.get(k) or prior.counts.get(k):
            add(KINDS[k][0], now.counts.get(k, 0), prior.counts.get(k, 0))
    add("💬 comments", now.comments, prior.comments)
    add("lines/PR (🐙)", now.avg_lines, prior.avg_lines)
    add("👀 reviews/reviewed PR", now.avg_reviews, prior.avg_reviews)
    pct = lambda x: None if x is None else round(100 * x)  # noqa: E731
    add("% merged unreviewed", pct(now.unreviewed), pct(prior.unreviewed))
    add("⏱️ median merge (h)", now.merge_median, prior.merge_median)
    rows = [r for r in rows if r[1] is not None or r[2] is not None]
    cols = [Col("", "text"), Col(f"{prior.window[0][5:]}→{prior.window[1][5:]}")]
    cols += [Col(f"{now.window[0][5:]}→{now.window[1][5:]}"), Col("change")]
    for r in rows:  # durations/averages read better rounded; the 1.00-centered score needs 2dp
        for i in (1, 2, 3):
            if isinstance(r[i], float) and r[0].startswith("🏆 score"):
                r[i] = f"{r[i]:+.2f}" if i == 3 else f"{r[i]:.2f}"
            elif isinstance(r[i], float):
                r[i] = round(r[i], 1)
    return Report(
        "📈 vs the previous period",
        cols,
        rows,
        ["the window of the same length just before this one · lines/PR 🐙 only"],
    )


def context(conn, handle: str, window: tuple[str, str]) -> list[str]:
    """👥 Status and role periods that overlap the window: explains quiet days."""
    since, until = window
    out = []
    sql = """
        SELECT {what}, s.effective_from, s.effective_to, s.note FROM {table} s
        JOIN people p ON p.id = s.person_id
        WHERE p.handle = :h AND s.effective_from < :until
          AND (s.effective_to IS NULL OR s.effective_to > :since) {extra}
        ORDER BY s.effective_from"""
    args = {"h": handle, "since": since, "until": until}
    for r in conn.execute(
        sql.format(what="s.status", table="person_status", extra="AND s.status <> 'active'"), args
    ):
        end = r["effective_to"] or "now"
        note = f" ({r['note']})" if r["note"] else ""
        out.append(f"👥 {r['status']} {r['effective_from']} → {end}{note}")
    for r in conn.execute(
        sql.format(
            what="s.title, s.level",
            table="person_role",
            extra="AND s.effective_from >= :since",
        ),
        args,
    ):
        lvl = f" (lvl {r['level']})" if r["level"] else ""
        out.append(f"👥 became {r['title']}{lvl} on {r['effective_from']}")
    return out


def _pr_meta(conn, ids: list[int]) -> dict[int, sqlite3.Row]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    sql = f"SELECT id, number, title, url, is_draft FROM pull_requests WHERE id IN ({marks})"
    return {m["id"]: m for m in conn.execute(sql, ids)}


def _title(m: sqlite3.Row, width: int = 48) -> str:
    t = (m["title"] or "").strip()
    return t if len(t) <= width else t[: width - 1] + "…"


def _phase(stalled_in: str | None) -> str:
    hit = next((p for p in metrics.PHASES if p[0] == f"{stalled_in}_h"), None)
    return f"{hit[1]} ({hit[2]})" if hit else "—"


def merged_prs(conn, f: Filters) -> Report:
    """🔀 Each PR they merged in the window: size, review it got, and where it waited."""
    merges = sorted(
        metrics.select(conn, "m_merge_time", f, "total", "person"), key=lambda r: r["at"]
    )
    ids = [r["pr_id"] for r in merges]
    meta = _pr_meta(conn, ids)
    rounds = {r["pr_id"]: r for r in metrics.select(conn, "m_review_rounds", f, "total", "person")}
    sizes = {r["pr_id"]: r for r in metrics.select(conn, "m_pr_size", f, "total", "person")}
    rows = []
    for r in merges:
        m, rr, sz = meta[r["pr_id"]], rounds.get(r["pr_id"]), sizes.get(r["pr_id"])
        rows.append(
            [
                SRC_ICON[r["source"]],
                f"{r['scope'].rsplit('/', 1)[-1]}#{m['number']}",
                _title(m),
                r["at"][:10],
                sz["lines"] if sz else None,
                rr["reviews"] if rr else None,
                rr["comments"] if rr else None,
                rr["pushback"] if rr else None,
                r["total_h"],
                _phase(r["stalled_in"]),
            ]
        )
    cols = [Col("src", "text"), Col("PR", "text"), Col("title", "text"), Col("merged", "text")]
    cols += [Col("lines"), Col("👀"), Col("💬"), Col("🔁"), Col("⏱️ total", "dur")]
    cols.append(Col("most time in", "text"))
    return Report(
        "🔀 merged PRs",
        cols,
        rows,
        [
            "👀 reviews · 💬 comments · 🔁 pushback (changes requested / waiting for author /"
            " rejected once live; draft-phase reviews excluded), from others before merge ·"
            " lines 🐙 only",
        ],
    )


def in_flight(conn, f: Filters) -> Report:
    """🚧 Their PRs still open now, oldest first (any age, not just the window)."""
    rows = metrics.select(
        conn, "m_open_prs", replace(f, since="0000", until=None), "total", "person"
    )
    rows.sort(key=lambda r: r["at"])
    meta = _pr_meta(conn, [r["pr_id"] for r in rows])
    today = date.today()
    out = [
        [
            SRC_ICON[r["source"]],
            f"{r['scope'].rsplit('/', 1)[-1]}#{meta[r['pr_id']]['number']}",
            _title(meta[r["pr_id"]]),
            "draft" if r["is_draft"] else "open",
            (today - date.fromisoformat(r["at"][:10])).days,
            r["lines"],
            r["reviews"],
            r["last_review_at"][:10] if r["last_review_at"] else None,
        ]
        for r in rows
    ]
    cols = [Col("src", "text"), Col("PR", "text"), Col("title", "text"), Col("state", "text")]
    cols += [Col("age (d)"), Col("lines"), Col("👀"), Col("last review", "text")]
    return Report(
        "🚧 their open PRs (now, any age)",
        cols,
        out,
        ["open PRs that are weeks old are often abandoned: close them or get them reviewed"],
    )


STALE_DAYS = 60


def waiting_on_them(conn, f: Filters) -> Report:
    """👀 Review requests on open PRs they haven't answered, from the last STALE_DAYS days."""
    rows = metrics.select(
        conn, "m_review_speed", replace(f, since="0000", until=None), "total", "person"
    )
    rows = sorted(
        (r for r in rows if r["pr_state"] == "open" and r["first_review_h"] is None),
        key=lambda r: r["at"],
    )
    today = date.today()
    cutoff = (today - timedelta(days=STALE_DAYS)).isoformat()
    stale = sum(1 for r in rows if r["at"] < cutoff)
    rows = [r for r in rows if r["at"] >= cutoff]
    meta = _pr_meta(conn, [r["pr_id"] for r in rows])
    out = [
        [
            SRC_ICON[r["source"]],
            f"{r['scope'].rsplit('/', 1)[-1]}#{meta[r['pr_id']]['number']}",
            _title(meta[r["pr_id"]]),
            r["at"][:10],
            (today - date.fromisoformat(r["at"][:10])).days,
        ]
        for r in rows
    ]
    cols = [Col("src", "text"), Col("PR", "text"), Col("title", "text")]
    cols += [Col("requested", "text"), Col("waiting (d)")]
    notes = [
        "🔷 reviewers a branch policy added aren't listed; ones on the PR from the start are,"
        " and ADO can't say if the author or a policy picked them"
    ]
    if stale:
        notes.append(f"{stale} older requests (> {STALE_DAYS}d, PR still open) hidden as stale")
    return Report(
        f"👀 review requests waiting on them (open PRs, last {STALE_DAYS}d)", cols, out, notes
    )


def partners(conn, f: Filters, top: int = 8) -> Report:
    """🤝 Who they review most and who reviews them most, in the window."""
    tally: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    ident: dict[str, tuple] = {}
    for r in metrics.select(conn, "m_review_pairs", f, "total", "person"):
        tally[r["other_pkey"]][r["kind"]] += 1
        ident[r["other_pkey"]] = (r["other_person_id"], r["other_identity_id"])
    names = {}
    for key, (pid, iid) in ident.items():
        row = (
            conn.execute("SELECT handle FROM people WHERE id = ?", (pid,)).fetchone()
            if pid
            else conn.execute("SELECT external_id FROM identities WHERE id = ?", (iid,)).fetchone()
        )
        names[key] = row[0] if pid else f"{row[0]} (not on roster)"
    keys = sorted(tally, key=lambda k: (-(tally[k]["got"] + tally[k]["gave"]), names[k]))[:top]
    rows = [[names[k], tally[k]["got"], tally[k]["gave"]] for k in keys]
    cols = [Col("person", "text"), Col("👀 reviewed them"), Col("👀 they reviewed")]
    return Report(
        "🤝 review partners",
        cols,
        rows,
        [f"top {top} by reviews either way in the window (self-reviews excluded)"],
    )


def calendar(conn, f: Filters) -> dict | None:
    """🌴 Their calendar totals for the window (the `devperf report calendar` row), if any."""
    rep = metrics.calendar(conn, f, "total", "person")
    return dict(zip([c.name for c in rep.cols], rep.rows[0], strict=True)) if rep.rows else None


def case_twins(conn, handle: str) -> list[str]:
    """Other roster handles that differ from this one only by case: on a case-insensitive disk
    (macOS's default) they'd share one notes file."""
    sql = "SELECT handle FROM people WHERE lower(handle) = lower(?) AND handle <> ? ORDER BY 1"
    return [r[0] for r in conn.execute(sql, (handle, handle))]


@dataclass
class Stretch:
    """📓 What shipped between two 1:1s: from `since` up to (not including) `until`."""

    meeting: str | None  # the 1:1 that closes the stretch; None = since the last one, up to now
    since: str
    until: str | None
    counts: dict[str, int]  # m_contributions kind → count
    prs: list[str]  # merged PRs (the 🔀 merged PRs rows)
    items: list[str]  # work items closed


def _items(conn, rows: list[sqlite3.Row]) -> list[str]:
    keys = [r["ref"] for r in sorted(rows, key=lambda r: r["at"])]
    if not keys:
        return []
    marks = ",".join("?" * len(keys))
    sql = f"SELECT key, title FROM work_items WHERE key IN ({marks})"
    titles = {k: t for k, t in conn.execute(sql, keys)}
    out = []
    for k in keys:
        src, ref = k.split(":", 1)
        ref = ref.rsplit("/", 1)[-1] if src == "gh" else f"AB#{ref}"
        t = (titles.get(k) or "").strip()
        out.append(f"{SRC_ICON[src]} {ref} {t if len(t) <= 48 else t[:47] + '…'}".rstrip())
    return out


def _stretch(conn, f: Filters, meeting: str | None, since: str, until: str | None) -> Stretch:
    w = replace(f, since=since, until=until)
    rows = metrics.select(conn, "m_contributions", w, "total", "person")
    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        counts[r["kind"]] += 1
    prs = [f"{src} {pr} {title}" for src, pr, title, *_ in merged_prs(conn, w).rows]
    items = _items(conn, [r for r in rows if r["kind"] == "item_closed"])
    return Stretch(meeting, since, until, dict(counts), prs, items)


def between_meetings(conn, handle: str, f: Filters, days: list[str]) -> list[Stretch]:
    """📓 Each 1:1 dated in the window with the work since the 1:1 before it, then the work
    since the last one. Only dates go in: the notes' text never reaches the database."""
    mine = replace(f, people=[handle], team=None)
    since, until = mine.window()
    end = until or (date.today() + timedelta(days=1)).isoformat()
    days = sorted(set(days))
    shown = [d for d in days if since <= d < end]
    out = []
    for d in shown:
        before = [x for x in days if x < d]
        out.append(_stretch(conn, mine, d, before[-1] if before else since, d))
    if shown:
        out.append(_stretch(conn, mine, None, shown[-1], until))
    return out


def profile(conn, handle: str, f: Filters, grain: str) -> Profile:
    since, until = f.window()
    person = who(conn, handle, until or date.today().isoformat())
    mine = replace(f, people=[handle], team=None)
    now = headline(conn, handle, mine)
    prior = headline(conn, handle, prior_window(mine))
    return Profile(
        who=person,
        window=(since, until),
        now=now,
        prior=prior,
        context=context(conn, handle, now.window),
        chart=chart(conn, mine, grain),
        calendar=calendar(conn, mine),
        sections=[
            versus(now, prior),
            repos(conn, mine),
            merged_prs(conn, mine),
            in_flight(conn, mine),
            waiting_on_them(conn, mine),
            partners(conn, mine),
        ],
    )


def summary(p: Profile) -> list[str]:
    """The headline lines, plain text with emoji (same for the terminal and markdown)."""
    w, h, b = p.who, p.now, p.prior
    title = w.title and w.title + (f" (lvl {w.level})" if w.level else "")
    head = (f"👥 {w.name} (@{w.handle})", title, w.employment, w.team)
    out = [" · ".join(x for x in head if x)]
    if h.rank and h.rank.score is not None:
        scored = {k: v for k, v in h.rank.pcts.items() if v is not None}
        label = {k: lbl for k, lbl, *_ in metrics.RANK_INPUTS}
        line = f"🏆 rank #{h.rank.rank} of {h.cohort}"
        if b.rank:
            moved = b.rank.rank - h.rank.rank
            line += f" ({'↑' if moved > 0 else '↓' if moved < 0 else '→'}{abs(moved) or ''}"
            line += f" from #{b.rank.rank})"
        line += f" · score {h.rank.score:.2f}"
        if h.rank.target is not None:
            line += f" (🎯 {h.rank.target:.2f}, {h.rank.vs_target:+.2f})"
        line += f" · pctl {h.rank.pct_score:.0f}"
        if h.rank.avail < 1:
            line += f" · 🌴 {h.rank.avail:.0%} available (counts scaled)"
        if scored:
            hi = max(scored, key=scored.get)
            lo = min(scored, key=scored.get)
            line += f" · strongest {label[hi]} p{scored[hi]:.0f}"
            line += f" · weakest {label[lo]} p{scored[lo]:.0f}"
        out.append(line)
    else:
        out.append("🏆 not ranked: not active or no usable rank data in this window")
    parts = [f"{h.counts[k]} {KINDS[k][0]}" for k in KINDS if h.counts.get(k)]
    line = f"📊 {h.total} contributions ({h.total - b.total:+} vs previous)"
    out.append(line + (": " + " · ".join(parts) if parts else ""))
    if h.comments:
        out[-1] += f" (+ 💬 {h.comments} comments on others' PRs)"
    if h.merged:
        loc = (
            f"+{h.added:,}/−{h.deleted:,} lines, {h.avg_lines:,.0f} per PR"
            + (
                f" (🐙 {h.sized} of {h.merged}; 🔷 ADO has no line counts)"
                if h.sized < h.merged
                else ""
            )
            if h.sized
            else "lines: — (🔷 ADO doesn't report line counts)"
        )
        out.append(f"🔀 {h.merged} merged · {loc}")
        out.append(
            f"👀 {h.avg_reviews:.1f} reviews by {h.avg_reviewers:.1f} reviewers per reviewed PR"
            f" · {h.unreviewed:.0%} merged unreviewed"
            if h.avg_reviews is not None
            else "👀 every merged PR went in unreviewed"
        )
    if h.merge_median is not None:
        spent = " · ".join(f"{lbl} {sh:.0%} ({whom})" for lbl, whom, sh in h.waits[:3])
        dur = metrics.fmt_cell(h.merge_median, "dur", False)
        out.append(f"⏱️ median time to merge {dur} · time went to: {spent}")
    c = p.calendar
    if c:
        per, focus = c["units / 40h free"], c["focus h"]
        focus_h = None if focus is None else f"{focus:.1f}".removesuffix(".0")  # 2.5h, 12h
        out.append(
            f"🌴 calendar ({c['days']} working days): {c['⏱️ work h']:.0f}h work ·"
            f" meetings {c['meet %']:.0%} · OOO {c['OOO %']:.0%} · free {c['free %']:.0%}"
            + (f" · focus {focus_h}h" if focus_h is not None else "")
            + f" · {c['📊 units']} units"
            + (f", {per:.1f} per 40h free" if per is not None else "")
        )
    else:
        out.append("🌴 calendar: none linked for this window (devperf roster calendars)")
    return out + p.context
