import os
import sys
from enum import StrEnum
from itertools import groupby
from typing import Annotated

import typer
from rich.cells import cell_len
from rich.console import Group as Stack
from rich.measure import Measurement
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from devperf import db, metrics, notes, person
from devperf.metrics import Filters, GroupBy, Period, Report, fmt_cell, squeeze, write_csv
from devperf.roster import RosterError, check_date
from devperf.ui import Employment, Fmt, Grain, Source, console, drawer, err, open_db, standalone

app = drawer("📊 Metrics cut by person, team, repo and time. Every metric is a SQL view.")

People = Annotated[
    list[str] | None, typer.Option("--person", metavar="HANDLE", help="Person (repeatable).")
]
Team = Annotated[str | None, typer.Option(help="Only this team.")]
Emp = Annotated[
    Employment | None, typer.Option(help="Only fte · contractor · intern (as of each day).")
]
Repo = Annotated[str | None, typer.Option(help="Repo / ADO project (substring match).")]
Src = Annotated[Source, typer.Option("--source", help="Platform.")]
Since = Annotated[str | None, typer.Option(metavar="DATE", help="From DATE (inclusive).")]
Until = Annotated[str | None, typer.Option(metavar="DATE", help="To DATE (exclusive).")]
Per = Annotated[
    Period,
    typer.Option(
        "--period", help="baseline = before the tracking start (tracking_start), tracked = after."
    ),
]
By = Annotated[Grain, typer.Option(help="Time bucket.")]
# Reports that rank/compare people: one bucket for an explicit window, so a 30-day window that
# spans two months doesn't print two leaderboards.
ByWin = Annotated[
    Grain | None,
    typer.Option(
        "--by", help="Time bucket (default month; total when --last/--since sets the window)."
    ),
]


def _grain(by: Grain | None, since: str | None, last: str | None) -> str:
    if by:
        return by.value
    return Grain.total.value if since or last else Grain.month.value


Group = Annotated[GroupBy, typer.Option("--group", help="One row per …")]
Format = Annotated[Fmt, typer.Option("--format", help="Output format.")]
Last = Annotated[
    str | None,
    typer.Option(
        metavar="7d|2w|1m", help="Relative window ending now (m = 30 days); not with --since."
    ),
]
Sort = Annotated[
    str | None,
    typer.Option(metavar="COL[:asc]", help="Order rows by a column (e.g. merged), highest first."),
]


TEXT_MIN = 28  # a text/list column wraps, but never below this width


def render(rep: Report, fmt: Fmt, f: Filters, stamp: bool = True) -> None:
    rep = squeeze(rep)
    raw = fmt == Fmt.csv
    names = [c.name for c in rep.cols]
    cells = [
        [fmt_cell(v, c.kind, raw) for v, c in zip(row, rep.cols, strict=True)] for row in rep.rows
    ]
    since, until = f.window()
    if fmt == Fmt.csv:
        write_csv(rep, sys.stdout)
        return
    if fmt == Fmt.md:
        print(f"### {rep.title}" + (f" ({since} → {until or 'now'})" if stamp else "") + "\n")
        print("| " + " | ".join(names) + " |")
        print("|" + "|".join("---:" if c.kind != "text" else "---" for c in rep.cols) + "|")
        for row in cells:
            print("| " + " | ".join(c.replace("\n", "<br>") for c in row) + " |")
        for n in rep.notes:
            print(f"\n_{n}_")
        return
    t = Table(
        title=rep.title + (f" · {since} → {until or 'now'}" if stamp else ""),
        title_justify="left",
        show_lines=any(c.kind == "list" for c in rep.cols),  # separate the tall rows
    )
    for i, c in enumerate(rep.cols):
        wraps = c.kind in ("text", "list")
        longest = max((cell_len(line) for r in cells for line in r[i].split("\n")), default=0)
        t.add_column(
            c.name,
            justify="left" if wraps else "right",
            no_wrap=not wraps,
            overflow="fold" if wraps else "ellipsis",
            # Numbers keep their full header; text may wrap, but not narrower than this.
            min_width=min(longest, TEXT_MIN) if wraps else max(cell_len(c.name), longest),
        )
    for row in cells:
        t.add_row(*row)
    # Text columns wrap to fit the terminal; only widen past it when the numeric (no-wrap)
    # columns can't fit, rather than squeezing them into ellipses.
    # If it overflows regardless, print it at natural width so text doesn't wrap for nothing.
    m = Measurement.get(console, console.options.update_width(1000), t)
    width = console.width
    if m.minimum > width:
        console.width = m.maximum  # print(width=) is clamped to the console width
    try:
        console.print(t)
    finally:
        console.width = width
    for n in rep.notes:
        console.print(f"💡 {n}", style="dim")


def _filters(people, team, employment, repo, source, since, until, period, last=None) -> Filters:
    if last and since:
        err.print("❌ use --last or --since, not both")
        raise typer.Exit(code=2)
    try:
        if last:
            since = metrics.last_since(last)
        for flag, v in (("--since", since), ("--until", until)):
            if v:
                check_date(v, flag)
    except (RosterError, ValueError) as e:
        err.print(f"❌ {e}" if last else f"❌ bad date: {e}")
        raise typer.Exit(code=2) from None
    f = Filters(
        people=people or [],
        team=team,
        employment=employment.value if employment else None,
        repo=repo,
        source=None if source == Source.all else source.value,
        since=since,
        until=until,
        period=period,
    )
    try:
        f.window()  # 🔧 --period baseline/tracked needs a tracking start
    except ValueError as e:
        err.print(f"❌ 🔧 {e}")
        raise typer.Exit(code=2) from None
    return f


def _open(f: Filters):
    """Open the database and anchor the default window where its history starts."""
    conn = open_db()
    f.start = db.history_start(conn)
    return conn


def _rank_config() -> None:
    """🏆 Fail clearly on a bad rank setting before any rank is computed."""
    try:
        metrics.config.rate_prior_n()
    except ValueError as e:
        err.print(f"❌ 🔧 {e}")
        raise typer.Exit(code=2) from None


def _show(rep: Report, fmt: Fmt, f: Filters, sort: str | None = None) -> None:
    if not rep.rows:
        err.print("⚠️ 📊 no data for those filters (only people on the roster are reported)")
        raise typer.Exit(code=1)
    sort = sort or rep.default_sort
    if sort:
        try:
            rep = metrics.sort_report(squeeze(rep), sort)
        except ValueError as e:
            err.print(f"❌ {e}")
            raise typer.Exit(code=2) from None
    render(rep, fmt, f)


def _register(name: str, help_text: str, fn) -> None:
    def _cmd(
        person: People = None,
        team: Team = None,
        employment: Emp = None,
        repo: Repo = None,
        source: Src = Source.all,
        since: Since = None,
        last: Last = None,
        until: Until = None,
        period: Per = Period.all,
        by: ByWin = None,
        group: Group = GroupBy.person,
        fmt: Format = Fmt.box,
        sort: Sort = None,
    ) -> None:
        f = _filters(person, team, employment, repo, source, since, until, period, last)
        _show(fn(_open(f), f, _grain(by, since, last), group.value), fmt, f, sort)

    _cmd.__doc__ = help_text
    app.command(name)(_cmd)


for _name, (_help, _fn) in metrics.REPORTS.items():
    if _name not in ("merge-time", "touched", "repo-activity"):
        _register(_name, _help, _fn)


@app.command("merge-time")
def merge_time(
    person: People = None,
    team: Team = None,
    employment: Emp = None,
    repo: Repo = None,
    source: Src = Source.all,
    since: Since = None,
    last: Last = None,
    until: Until = None,
    period: Per = Period.all,
    by: ByWin = None,
    group: Group = GroupBy.person,
    fmt: Format = Fmt.box,
    sort: Sort = None,
    prs: Annotated[
        int, typer.Option(metavar="N", help="Instead, list the N slowest PRs with their phases.")
    ] = 0,
) -> None:
    """⏱️ Time to merge, split into phases and who/what it waited on."""
    f = _filters(person, team, employment, repo, source, since, until, period, last)
    conn = _open(f)
    rep = (
        metrics.slowest_prs(conn, f, prs)
        if prs
        else metrics.merge_time(conn, f, _grain(by, since, last), group.value)
    )
    _show(rep, fmt, f, sort)


@app.command("rank")
def rank(
    person: People = None,
    team: Team = None,
    employment: Emp = None,
    repo: Repo = None,
    source: Src = Source.all,
    since: Since = None,
    last: Last = None,
    until: Until = None,
    period: Per = Period.all,
    by: By = Grain.total,
    fmt: Format = Fmt.box,
    sort: Sort = None,
    values: Annotated[
        bool, typer.Option("--values", help="Show raw inputs instead of percentiles.")
    ] = False,
    levels: Annotated[
        bool, typer.Option("--levels", help="Instead, summarise by level (is it smooth?).")
    ] = False,
) -> None:
    """🏆 Stack rank per period: score (1.00 = center), percentile, vs the level's 🎯 target."""
    f = _filters(person, team, employment, repo, source, since, until, period, last)
    _rank_config()
    conn = _open(f)
    rep = metrics.levels(conn, f, by.value) if levels else metrics.rank(conn, f, by.value, values)
    _show(rep, fmt, f, sort)


@app.command("touched")
def touched(
    person: People = None,
    team: Team = None,
    employment: Emp = None,
    repo: Repo = None,
    source: Src = Source.all,
    since: Since = None,
    last: Last = None,
    until: Until = None,
    period: Per = Period.all,
    by: By = Grain.total,
    group: Group = GroupBy.person,
    fmt: Format = Fmt.box,
    sort: Sort = None,
    summary: Annotated[
        bool, typer.Option("--summary", help="One row per person: repo count + list.")
    ] = False,
) -> None:
    """📚 Repos each person touched (PRs, commits, reviews, comments) across gh + ado."""
    f = _filters(person, team, employment, repo, source, since, until, period, last)
    _show(metrics.touched(_open(f), f, by.value, group.value, summary), fmt, f, sort)


@app.command("repo-activity")
def repo_activity(
    person: People = None,
    team: Team = None,
    employment: Emp = None,
    repo: Repo = None,
    source: Src = Source.all,
    since: Since = None,
    last: Last = None,
    until: Until = None,
    period: Per = Period.all,
    by: By = Grain.month,
    fmt: Format = Fmt.box,
    sort: Sort = None,
    counts: Annotated[
        bool, typer.Option("--counts", help="Also show a count column per time bucket.")
    ] = False,
) -> None:
    """📚 Activity per repo over time next to its state: when repos fall off."""
    f = _filters(person, team, employment, repo, source, since, until, period, last)
    _show(metrics.repo_activity(_open(f), f, by.value, counts=counts), fmt, f, sort)


class Cut(StrEnum):
    day = "day"
    week = "week"
    month = "month"
    year = "year"


class Doc(StrEnum):
    box = "box"
    md = "md"


class RankCut(StrEnum):
    day = "day"
    week = "week"
    month = "month"


RANK_MARKERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
RANK_COLORS = (39, 214, 46, 201, 196, 51, 135, 220, 82, 205, 208, 81)


def _rank_chart(buckets: list[str], series: dict[str, list[int | None]], mono: bool) -> str:
    import plotext as plt

    plt.clear_figure()
    plt.theme("clear" if mono else "pro")
    for i, values in enumerate(series.values()):
        points = [(x, -rank) for x, rank in enumerate(values) if rank is not None]
        # A separate line for each contiguous run prevents interpolation across missing ranks.
        for _, run in groupby(enumerate(points), key=lambda p: p[1][0] - p[0]):
            segment = [point for _, point in run]
            plt.plot(
                [x for x, _ in segment],
                [y for _, y in segment],
                marker=RANK_MARKERS[i % len(RANK_MARKERS)] if mono else "hd",
                color=None if mono else RANK_COLORS[i % len(RANK_COLORS)],
            )
    highest = max(rank for values in series.values() for rank in values if rank is not None)
    step = max(1, -(-highest // 10))
    ticks = sorted(set(range(1, highest + 1, step)) | {highest}, reverse=True)
    plt.yticks([-rank for rank in ticks], [str(rank) for rank in ticks])
    plt.ylim(-highest - 0.5, -0.5)
    plt.xlim(-0.5, len(buckets) - 0.5)
    xstep = max(1, -(-len(buckets) // 6))
    xs = sorted(set(range(0, len(buckets), xstep)) | {len(buckets) - 1})
    plt.xticks(xs, [buckets[x] for x in xs])
    plt.plotsize(min(console.width, 140), max(16, min(32, highest + 6)))
    return plt.build()


@app.command("rank-over-time")
@standalone
def rank_over_time(
    person: People = None,
    team: Team = None,
    employment: Emp = None,
    repo: Repo = None,
    source: Src = Source.all,
    since: Since = None,
    last: Last = None,
    until: Until = None,
    period: Per = Period.all,
    by: Annotated[RankCut, typer.Option("--by", help="Chart bucket.")] = RankCut.week,
) -> None:
    """🏆 Chart each person's rank over time against the active cohort."""
    f = _filters(person, team, employment, repo, source, since, until, period, last)
    _rank_config()
    buckets, series = metrics.rank_timeline(_open(f), f, by.value)
    if not series:
        err.print("⚠️ 📊 no rank data for those filters")
        raise typer.Exit(code=1)
    mono = (
        not console.is_terminal
        or console.no_color
        or console.color_system not in ("256", "truecolor")
    )
    since, until = f.window()
    console.print(f"🏆 rank per {by.value} · {since} → {until or 'now'} · #1 is best")
    console.print(Text.from_ansi(_rank_chart(buckets, series, mono)))
    key = Text()
    for i, handle in enumerate(series):
        if i:
            key.append("   ")
        key.append(
            RANK_MARKERS[i % len(RANK_MARKERS)] if mono else "━━",
            style=None if mono else f"color({RANK_COLORS[i % len(RANK_COLORS)]})",
        )
        key.append(f" {handle}")
    console.print(key)
    console.print(
        "💡 Gaps mean no rank; ranks are relative to active people with rank data in each period."
        " Short periods and small cohorts are noisy."
    )
    if len(series) > (len(RANK_MARKERS) if mono else len(RANK_COLORS)):
        console.print("⚠️ Chart styles repeat; narrow it with --person.")
    if len(buckets) > min(console.width, 140) - 8:
        console.print("⚠️ Chart is crowded; narrow it with --person or a shorter time window.")


LEVEL_COLORS = {1: 39, 2: 46, 3: 214, 4: 201, 5: 196}


def _curve_chart(c: metrics.Curve, mono: bool) -> str:
    import math

    import plotext as plt

    spread = metrics.config.get("score_spread")
    scores = [r.score for r in c.rows if r.score is not None]
    marks = [m for t, avg, _ in c.levels.values() for m in (t, avg) if m is not None]
    lo = min([1 - 3 * spread, *scores, *marks]) - spread / 4
    hi = max([1 + 3 * spread, *scores, *marks]) + spread / 4

    def pdf(x: float) -> float:
        return math.exp(-0.5 * ((x - 1) / spread) ** 2)  # peak = 1

    plt.clear_figure()
    plt.theme("clear" if mono else "pro")
    xs = [lo + (hi - lo) * i / 200 for i in range(201)]
    plt.plot(xs, [pdf(x) for x in xs], marker="braille", color=None if mono else 245)
    for lvl, (target, avg, _) in c.levels.items():
        color = None if mono else LEVEL_COLORS.get(lvl, 250)
        if target is not None:
            plt.vline(target, color)
            plt.text(f"T{lvl}", target, 1.12, color=color, alignment="center")
        if avg is not None:
            plt.vline(avg, color)
            plt.text(f"μ{lvl}", avg, 1.04, color=color, alignment="center")
    placed: list[float] = []
    for i, r in enumerate(c.rows):
        if r.score is None:
            continue
        # Stack near-equal scores upward so nobody hides under someone else's letter.
        near = sum(1 for x in placed if abs(x - r.score) < (hi - lo) / 80)
        placed.append(r.score)
        plt.scatter(
            [r.score],
            [pdf(r.score) + 0.07 * near],
            marker=metrics.CURVE_MARKERS[i % len(metrics.CURVE_MARKERS)],
            color=None if mono else LEVEL_COLORS.get(r.level, 250),
        )
    ticks = [1 + k * spread for k in range(-4, 5) if lo <= 1 + k * spread <= hi]
    plt.xticks(ticks, [f"{t:.2f}" for t in ticks])
    plt.yticks([])
    plt.xlim(lo, hi)
    plt.ylim(0, 1.18)
    plt.plotsize(min(console.width, 140), 22)
    return plt.build()


@app.command("curve")
@standalone
def curve(
    person: People = None,
    team: Team = None,
    employment: Emp = None,
    repo: Repo = None,
    source: Src = Source.all,
    since: Since = None,
    last: Last = None,
    until: Until = None,
    period: Per = Period.all,
) -> None:
    """🏆 Bell curve of scores (1.00 = center) with each level's 🎯 target and actual average."""
    f = _filters(person, team, employment, repo, source, since, until, period, last)
    _rank_config()
    c = metrics.curve(_open(f), f)
    if not c.rows:
        err.print("⚠️ 📊 no rank data for those filters")
        raise typer.Exit(code=1)
    mono = (
        not console.is_terminal
        or console.no_color
        or console.color_system not in ("256", "truecolor")
    )
    since, until = f.window()
    console.print(
        f"🏆 score distribution · {since} → {until or 'now'} · 1.00 = center,"
        f" ±{metrics.config.get('score_spread'):.2f} per σ"
    )
    console.print(Text.from_ansi(_curve_chart(c, mono)))
    key = Text("TN = level N 🎯 target · μN = level N actual average · letters = people, ")
    key.append("colored by level" if not mono else "see the table")
    console.print(key)
    render(metrics.curve_report(c), Fmt.box, f, stamp=False)


def _chart(c: person.Chart, mono: bool) -> str:
    import plotext as plt

    plt.clear_figure()
    kinds = list(c.series)
    heights = [c.series[k] for k in kinds]
    if mono:
        plt.theme("clear")
        plt.stacked_bar(c.labels(), heights, marker=[person.KINDS[k][3] for k in kinds], width=0.7)
    else:
        plt.theme("pro")
        plt.stacked_bar(c.labels(), heights, color=[person.KINDS[k][1] for k in kinds], width=0.7)
    top = max(map(sum, zip(*heights, strict=True)))
    plt.yticks(list(range(0, top + 1, max(1, -(-top // 6)))))
    plt.plotsize(min(console.width, 140), 16)
    return plt.build()


def _stdout_tty() -> bool:
    """Whether the real stdout is a terminal. Rich's `is_terminal` also says yes under
    FORCE_COLOR or TTY_COMPATIBLE, even when stdout is redirected to a file."""
    try:
        return os.isatty(sys.stdout.fileno())
    except (AttributeError, ValueError, OSError):
        return False


def _notes(conn, handle: str, f: Filters, md: bool) -> None:
    """📓 Each 1:1 in the window next to the work shipped before it. The note text only ever
    goes to a terminal: never to md output or a pipe, which can end up on disk."""
    plain = {"markup": False, "highlight": False, "soft_wrap": True}
    if twins := person.case_twins(conn, handle):
        err.print(
            f"⚠️ 📓 1:1 notes not shown: handle {handle} collides with {', '.join(twins)} on"
            " case-insensitive disks (one notes file for both); rename one in the roster",
            **plain,
        )
        return
    try:
        found = notes.read(handle)
    except notes.NotesError as e:
        err.print(f"⚠️ 📓 1:1 notes not shown: {e}", **plain)
        return
    for n, what in found.problems:  # line numbers and fixed texts only, never the notes
        err.print(f"⚠️ 📓 {found.path} line {n}: {what}", style="dim", **plain)
    stretches = person.between_meetings(conn, handle, f, [m.day for m in found.meetings])
    meetings = [s for s in stretches if s.meeting]
    if md or not (console.is_terminal and _stdout_tty()):
        if meetings:
            err.print(
                f"📓 1:1 notes not shown ({len(meetings)} in this window): note text prints only"
                " to a terminal, never to --format md or piped output",
                style="dim",
                highlight=False,
            )
        return
    console.print()
    if not meetings:
        quiet = {"style": "dim", "markup": False, "highlight": False}
        console.print(f"📓 no 1:1 notes in this window ({found.path})", **quiet)
        return
    console.print(
        f"📓 1:1 notes and the work shipped before each · {found.path}",
        style="bold",
        markup=False,
        highlight=False,
    )
    text = {m.day: m.text for m in found.meetings}
    for s in stretches:
        title = f"📓 {s.meeting}" if s.meeting else "📓 since the last 1:1"
        body: list = []
        if s.since != s.until:  # a 1:1 on the window's first day has no stretch in the window
            title += f" · shipped {s.since} → {s.until or 'now'}"
            parts = [f"{n} {person.KINDS[k][0]}" for k in person.KINDS if (n := s.counts.get(k))]
            body.append(Text("📊 " + (" · ".join(parts) if parts else "no contributions")))
            body += [Text(f"🔀 {pr}") for pr in s.prs] + [Text(f"📋 {it}") for it in s.items]
        if s.meeting and text[s.meeting]:
            body += [Rule(style="dim")] if body else []
            body.append(Text(text[s.meeting]))
        body = body or [Text("(no notes)", style="dim")]
        console.print(Panel(Stack(*body), title=Text(title), title_align="left"))
    console.print(
        "💡 notes are context, never a metric input · shipped A → B = from the day of the 1:1"
        " before (included) up to this 1:1's day (excluded)",
        style="dim",
        highlight=False,
    )


@app.command("person")
@standalone
def person_report(
    handle: Annotated[str, typer.Argument(metavar="HANDLE", help="Roster handle.")],
    repo: Repo = None,
    source: Src = Source.all,
    since: Since = None,
    last: Last = None,
    until: Until = None,
    by: Annotated[Cut, typer.Option("--by", help="Chart bucket.")] = Cut.day,
    doc: Annotated[Doc, typer.Option("--format", help="Output format.")] = Doc.box,
) -> None:
    """👥 One person for a 1:1: rank, contributions, per-repo detail, chart, 📓 1:1 notes."""
    fmt = Fmt(doc.value)
    if not (since or last):
        last = "2w"
    f = _filters(None, None, None, repo, source, since, until, Period.all, last)
    _rank_config()
    conn = _open(f)
    try:
        p = person.profile(conn, handle, f, by.value)
    except person.PersonError as e:
        err.print(f"❌ {e}")
        raise typer.Exit(code=2) from None
    since, until = p.window
    window = f"{since} → {until or 'now'}"
    lines = person.summary(p)
    md = fmt == Fmt.md
    if md:
        print(f"## {lines[0]}\n\n_{window}_\n")
        print("\n".join(f"- {line}" for line in lines[1:]))
    else:
        console.print(f"[bold]{lines[0]}[/]  [dim]{window}[/]")
        for line in lines[1:]:
            console.print(line, highlight=False)
    if p.chart.series:
        mono = md or not console.is_terminal or console.no_color
        drawing = _chart(p.chart, mono)
        legend = [
            (person.KINDS[k][0], person.KINDS[k][2], person.KINDS[k][3]) for k in p.chart.series
        ]
        if md:
            print(f"\n**📊 contributions per {by.value}**\n\n```")
            print(drawing)
            print("   " + "  ".join(f"{mark} {name}" for name, _, mark in legend))
            print("```\n")
        else:
            console.print(f"\n📊 contributions per {by.value}", style="bold")
            console.print(Text.from_ansi(drawing))
            key = Text("   ")
            for name, color, mark in legend:
                key.append("██ " if not mono else f"{mark * 2} ", style=None if mono else color)
                key.append(f"{name}   ")
            console.print(key)
    else:
        (print if md else console.print)("\n⚠️ 📊 no contributions in this window")
    for rep in p.sections:
        if not rep.rows:
            continue
        if not md:
            console.print()
        # "now" sections and the comparison carry their own time span in the title
        render(rep, fmt, f, stamp=rep.title.startswith(("📚", "🔀", "🤝")))
    _notes(conn, handle, f, md)
