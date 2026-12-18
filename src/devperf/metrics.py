"""📊 Report engine: filter + bucket the metric views (db/views.sql) and aggregate them.

Metrics are *defined* in SQL. This module only selects rows (person / team / repo / source /
date window), assigns a time bucket and a group, and applies generic aggregates (count, share,
median, p75). Reports declare their columns so rendering stays format-agnostic.
"""

import csv
import math
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import StrEnum
from typing import NamedTuple, TextIO

from devperf import config
from devperf import workhours as wh


class Period(StrEnum):
    all = "all"
    baseline = "baseline"
    tracked = "tracked"


class GroupBy(StrEnum):
    person = "person"
    team = "team"
    repo = "repo"
    all = "all"


BUCKET = {
    "day": "date(v.at)",
    "week": "date(v.at, 'weekday 0', '-6 days')",  # Monday of the ISO week
    "month": "strftime('%Y-%m', v.at)",
    "year": "strftime('%Y', v.at)",
    "total": "'total'",
}
GROUP = {
    "person": "p.handle",
    "team": "COALESCE(p.team, '—')",
    "repo": "v.scope",
    "all": "'everyone'",
}


def _emp_at(at: str) -> str:
    """👥 SQL: person p had employment :emp on the day of `at` (role history is dated)."""
    return (
        "EXISTS (SELECT 1 FROM person_role er WHERE er.person_id = p.id"
        " AND er.employment = :emp"
        f" AND er.effective_from <= substr({at}, 1, 10)"
        f" AND (er.effective_to IS NULL OR er.effective_to > substr({at}, 1, 10)))"
    )


@dataclass
class Filters:
    people: list[str] = field(default_factory=list)
    team: str | None = None
    employment: str | None = None
    repo: str | None = None
    source: str | None = None
    since: str | None = None
    until: str | None = None
    period: Period = Period.all
    # 📅 where history starts with no --since (`db.history_start`), set once the DB is open;
    # None = the backfill_since setting
    start: str | None = None

    def window(self) -> tuple[str, str | None]:
        """Explicit --since/--until win; otherwise the period decides. ValueError for
        --period baseline/tracked when no tracking start is configured."""
        first = self.start or config.get("backfill_since")
        if self.period == Period.all:
            return self.since or first, self.until
        start = config.get("tracking_start")
        if start is None:
            raise ValueError(
                f"--period {self.period} needs a tracking start: run"
                " `devperf setup config set tracking_start YYYY-MM-DD` (or set"
                " DEVPERF_TRACKING_START); until then use --since/--until"
            )
        if self.period == Period.tracked:
            return self.since or start, self.until
        return self.since or first, self.until or start


@dataclass
class Col:
    name: str
    # text · list · int · num (1 decimal) · pct · dur (hours) · score · delta
    # · norm (1.00-centered) · ndelta
    kind: str = "int"


@dataclass
class Report:
    title: str
    cols: list[Col]
    rows: list[list]
    notes: list[str] = field(default_factory=list)
    default_sort: str | None = None  # `--sort` spec applied when the user gives none


SRC_ICON = {"gh": "🐙", "ado": "🔷"}


def fmt_cell(value, kind: str, raw: bool) -> str:
    if kind == "list":  # one item per line on screen, `; `-joined in CSV
        return "; ".join(value) if raw else "\n".join(value)
    if value is None:
        return "" if raw else "—"
    if kind == "pct":
        return f"{value:.3f}" if raw else f"{value:.0%}"
    if kind == "score":
        return f"{value:.1f}" if raw else f"{value:.0f}"
    if kind == "norm":
        return f"{value:.3f}" if raw else f"{value:.2f}"
    if kind == "ndelta":
        return f"{value:.3f}" if raw else f"{value:+.2f}"
    if kind == "delta":
        return f"{value:.1f}" if raw else f"{value:+.0f}"
    if kind == "num":
        return f"{value:.2f}" if raw else f"{value:.1f}"
    if kind == "dur":
        if raw:
            return f"{value:.2f}"
        return f"{value:.1f}h" if value < 48 else f"{value / 24:.1f}d"
    if isinstance(value, float):
        return f"{value:g}" if value.is_integer() else f"{value:.1f}"
    return str(value)


def squeeze(rep: Report) -> Report:
    """Drop the period column when everything is one 'total' bucket."""
    if rep.rows and rep.cols[0].name == "period" and all(r[0] == "total" for r in rep.rows):
        return replace(rep, cols=rep.cols[1:], rows=[r[1:] for r in rep.rows])
    return rep


LAST_UNITS = {"d": 1, "w": 7, "m": 30}


def last_since(spec: str, today: date | None = None) -> str:
    """`7d` / `2w` / `1m` (30 days) → the ISO date that many days before today."""
    n, unit = spec[:-1], spec[-1:].lower()
    if not n.isdigit() or unit not in LAST_UNITS or int(n) < 1:
        raise ValueError(f"--last wants N followed by d, w or m (e.g. 7d, 2w, 1m), got {spec!r}")
    return ((today or date.today()) - timedelta(days=int(n) * LAST_UNITS[unit])).isoformat()


def _plain(name: str) -> str:
    return "".join(ch for ch in name if ch.isascii()).strip().lower()


def sort_report(rep: Report, spec: str) -> Report:
    """`--sort merged` → rows ordered by that column (highest first; text A→Z) within each
    period, with a `#` position column. `merged:asc` flips it. Matches names minus emoji."""
    key, _, order = spec.partition(":")
    key = key.strip().lower()
    if order not in ("", "asc", "desc"):
        raise ValueError(f"sort order must be asc or desc, got {order!r}")
    plain = [_plain(c.name) for c in rep.cols]
    hits = [i for i, n in enumerate(plain) if n == key] or [
        i for i, n in enumerate(plain) if key in n
    ]
    if len(hits) != 1:
        choices = ", ".join(n for n in plain if n not in ("#", "period"))
        what = "matches several columns" if hits else "matches no column"
        raise ValueError(f"--sort {key!r} {what}; pick one of: {choices}")
    i = hits[0]
    text = rep.cols[i].kind == "text"
    desc = order == "desc" or (not order and not text)
    present = [r for r in rep.rows if r[i] is not None]
    missing = [r for r in rep.rows if r[i] is None]
    rows = sorted(present, key=lambda r: r[i], reverse=desc) + missing
    cols = list(rep.cols)
    has_period = bool(cols) and cols[0].name == "period"
    if has_period:  # stable sort: keep periods in order, value order inside each
        rows.sort(key=lambda r: r[0])
    if "#" in [c.name for c in cols]:
        j = [c.name for c in cols].index("#")
        cols.pop(j)
        rows = [r[:j] + r[j + 1 :] for r in rows]
    at = 1 if has_period else 0
    numbered, last, n = [], object(), 0
    for r in rows:
        n = 1 if has_period and r[0] != last else n + 1
        last = r[0]
        numbered.append([*r[:at], n, *r[at:]])
    cols.insert(at, Col("#"))
    return replace(rep, cols=cols, rows=numbered)


def write_csv(rep: Report, out: TextIO) -> None:
    w = csv.writer(out)
    w.writerow([c.name for c in rep.cols])
    w.writerows(
        [fmt_cell(v, c.kind, True) for v, c in zip(row, rep.cols, strict=True)] for row in rep.rows
    )


def select(
    conn: sqlite3.Connection, view: str, f: Filters, grain: str, group: str
) -> list[sqlite3.Row]:
    """Rows of a metric view for rostered people, with `bucket` and `grp` columns added."""
    since, until = f.window()
    where = ["v.at >= :since"]
    args: dict = {"since": since, "until": until, "team": f.team, "src": f.source}
    if until:
        where.append("v.at < :until")
    if f.team:
        where.append("p.team = :team")
    if f.employment:
        where.append(_emp_at("v.at"))
        args["emp"] = f.employment
    if f.source:
        where.append("v.source = :src")
    if f.repo:
        where.append("v.scope LIKE :repo")
        args["repo"] = f"%{f.repo}%"
    if f.people:
        marks = ", ".join(f":p{i}" for i in range(len(f.people)))
        where.append(f"p.handle IN ({marks})")
        args |= {f"p{i}": h for i, h in enumerate(f.people)}
    sql = (
        f"SELECT {BUCKET[grain]} AS bucket, {GROUP[group]} AS grp, v.* "
        f"FROM {view} v JOIN people p ON p.id = v.person_id "
        f"WHERE {' AND '.join(where)}"
    )
    return conn.execute(sql, args).fetchall()


def quantile(values: Iterable[float | None], q: float) -> float | None:
    xs = sorted(x for x in values if x is not None)
    if not xs:
        return None
    pos = (len(xs) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def median(values: Iterable[float | None]) -> float | None:
    return quantile(values, 0.5)


def mean(values: Iterable[float | None]) -> float | None:
    xs = [x for x in values if x is not None]
    return sum(xs) / len(xs) if xs else None


def share(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def grouped(rows: list[sqlite3.Row], *extra: str) -> dict[tuple, list[sqlite3.Row]]:
    out: dict[tuple, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        out[(r["bucket"], r["grp"], *(r[k] for k in extra))].append(r)
    return dict(sorted(out.items()))


# 📊 Reports -------------------------------------------------------------------------------

CONTRIB_KINDS = [
    "commit",
    "pr_opened",
    "pr_merged",
    "review",
    "item_closed",
    "item_triaged",
    "item_created",
]


def contributions(conn, f: Filters, grain: str, group: str) -> Report:
    """One row per group; with no --source filter gh and ado are summed (src = `ado+gh`)."""
    rows = select(conn, "m_contributions", f, grain, group)
    out = []
    for (bucket, grp), rs in grouped(rows).items():
        counts = defaultdict(int)
        for r in rs:
            counts[r["kind"]] += 1
        src = "+".join(sorted({r["source"] for r in rs}))
        n = [counts[k] for k in CONTRIB_KINDS]
        out.append([bucket, grp, src, *n, sum(n)])
    cols = [Col("period", "text"), Col(group, "text"), Col("src", "text")]
    cols += [
        Col(n)
        for n in (
            "🌿 commits",
            "🔀 opened",
            "🔀 merged",
            "👀 reviews",
            "📋 closed",
            "🧹 triaged",
            "📋 created",
        )
    ]
    cols.append(Col("Σ total"))
    return Report(
        "📊 contributions",
        cols,
        out,
        [
            "commits = landed commits excluding PR merge/squash commits (credited as merged PRs);"
            " a squash-merged PR's own commits count instead",
            "reviews exclude self-approvals · items closed credited to the assignee",
            "🧹 triaged = items closed as not planned / duplicate (🔷 Removed), credited to"
            " whoever closed them",
        ],
        default_sort="total" if group == "person" else None,
    )


def reviews(conn, f: Filters, grain: str, group: str) -> Report:
    revs = grouped(select(conn, "m_reviews", f, grain, group))
    comments = grouped(select(conn, "m_review_comments", f, grain, group))
    out = []
    for key in sorted(set(revs) | set(comments)):
        rs, cs = revs.get(key, []), comments.get(key, [])
        with_c = sum(r["with_comments"] for r in rs)
        out.append(
            [
                *key,
                len(rs),
                with_c,
                share(with_c, len(rs)),
                len(cs),
                sum(1 for c in cs if not c["is_reply"]),
            ]
        )
    cols = [
        Col("period", "text"),
        Col(group, "text"),
        Col("👀 reviews"),
        Col("💬 with comments"),
        Col("% with comments", "pct"),
        Col("💬 comments on others' PRs"),
        Col("threads started"),
    ]
    return Report("👀 reviews with comments", cols, out)


def review_speed(conn, f: Filters, grain: str, group: str) -> Report:
    out = []
    for key, rs in grouped(select(conn, "m_review_speed", f, grain, group)).items():
        first = [r["first_review_h"] for r in rs]
        answered = sum(1 for x in first if x is not None)
        out.append(
            [
                *key,
                len(rs),
                share(answered, len(rs)),
                median(first),
                mean(first),
                quantile(first, 0.75),
                median(r["decision_h"] for r in rs),
            ]
        )
    cols = [
        Col("period", "text"),
        Col(group, "text"),
        Col("👀 requests"),
        Col("% answered", "pct"),
        Col("⏱️ to first review", "dur"),
        Col("avg", "dur"),
        Col("p75", "dur"),
        Col("⏱️ to decision", "dur"),
    ]
    return Report(
        "⏱️ reviewer clearance speed",
        cols,
        out,
        [
            "requests = individual review requests (not self-added reviewers; 🔷 reviewers a"
            " branch policy added count only once they vote)",
            "first review = median of answered requests; avg is skewed by a few stale requests",
        ],
    )


def open_to_request(conn, f: Filters, grain: str, group: str) -> Report:
    out = []
    for key, rs in grouped(select(conn, "m_open_to_request", f, grain, group)).items():
        hours = [r["hours"] for r in rs]
        requested = sum(1 for h in hours if h is not None)
        out.append(
            [
                *key,
                len(rs),
                sum(r["created_as_draft"] for r in rs),
                share(requested, len(rs)),
                median(hours),
                quantile(hours, 0.75),
            ]
        )
    cols = [
        Col("period", "text"),
        Col(group, "text"),
        Col("🔀 PRs"),
        Col("drafts"),
        Col("% requested", "pct"),
        Col("⏱️ open → request", "dur"),
        Col("p75", "dur"),
    ]
    return Report(
        "⏱️ PR opened → review requested",
        cols,
        out,
        [
            "🐙 opened → first review request (self-added reviewers aren't requests)",
            "🔷 ADO adds reviewers at publish, so it's draft → published there; non-drafts are 0",
            "🔷 most ADO PRs start non-draft, so median and even p75 are often 0h: compare drafts",
            "🔷 % requested on ADO = % published (a non-draft PR with no reviewers counts)",
        ],
    )


PHASES = [
    ("coding_h", "coding", "author"),
    ("draft_h", "draft", "author"),
    ("to_request_h", "→req", "author"),
    ("wait_review_h", "wait rev", "reviewer"),
    ("on_author_h", "on author", "author"),
    ("rereview_h", "re-rev", "reviewer"),
    ("ci_h", "CI", "pipeline"),
    ("policy_h", "policy", "process"),
    ("merge_wait_h", "→merge", "people"),
    ("approved_to_merge_h", "appr→merge", "pipeline"),
    ("no_review_h", "no rev", "process"),
]


def merge_time(conn, f: Filters, grain: str, group: str) -> Report:
    out = []
    for key, rs in grouped(select(conn, "m_merge_time", f, grain, group)).items():
        total = sum(r["total_h"] for r in rs)
        shares = [share(sum(r[c] for r in rs), total) for c, _, _ in PHASES]
        top = max(range(len(PHASES)), key=lambda i: shares[i] or 0)
        out.append(
            [
                *key,
                len(rs),
                median(r["total_h"] for r in rs),
                quantile((r["total_h"] for r in rs), 0.75),
                *shares,
                f"{PHASES[top][1]} ({PHASES[top][2]})" if total else "—",
            ]
        )
    cols = [
        Col("period", "text"),
        Col(group, "text"),
        Col("🔀 merged"),
        Col("⏱️ median", "dur"),
        Col("p75", "dur"),
    ]
    cols += [Col(label, "pct") for _, label, _ in PHASES]
    cols.append(Col("most time in", "text"))
    return Report(
        "⏱️ time to merge · % of total time per phase",
        cols,
        out,
        [
            "phases: coding (first commit → PR opened) · draft (created → ready) · →req"
            " (ready → review requested) · wait rev (→ first review)"
            " · on author (changes requested → next push) · re-rev (→ final approval)"
            " · no rev (merged without anyone else reviewing)",
            "approved → merged: 🔷 CI (required PR pipeline running or pending) · policy"
            " (other required policies pending) · →merge (nothing pending, not completed yet);"
            " appr→merge = the same wait unsplit (🐙 GitHub, 🔷 PRs pulled before pipelines)",
        ],
    )


def slowest_prs(conn, f: Filters, limit: int) -> Report:
    rows = select(conn, "m_merge_time", f, "total", "person")
    rows = sorted(rows, key=lambda r: r["total_h"], reverse=True)[:limit]
    ids = [r["pr_id"] for r in rows]
    meta = (
        {
            m["id"]: m
            for m in conn.execute(
                f"SELECT id, number, title FROM pull_requests WHERE id IN ({','.join('?' * len(ids))})",  # noqa: E501
                ids,
            )
        }
        if ids
        else {}
    )
    out = [
        [
            r["grp"],
            f"{r['scope']}#{meta[r['pr_id']]['number']}",
            (meta[r["pr_id"]]["title"] or "")[:50],
            r["total_h"],
            *(r[c] for c, _, _ in PHASES),
            r["stalled_in"],
        ]
        for r in rows
    ]
    cols = [
        Col("person", "text"),
        Col("PR", "text"),
        Col("title", "text"),
        Col("⏱️ total", "dur"),
    ] + [Col(label, "dur") for _, label, _ in PHASES]
    cols.append(Col("stalled in", "text"))
    return Report(f"⏱️ slowest {len(out)} merged PRs", cols, out)


def ticket_to_pr(conn, f: Filters, grain: str, group: str) -> Report:
    out = []
    for key, rs in grouped(select(conn, "m_ticket_to_pr", f, grain, group)).items():
        out.append(
            [
                *key,
                len(rs),
                median(r["from_created_h"] for r in rs),
                median(r["from_active_h"] for r in rs),
                sum(r["retro_linked"] for r in rs),
            ]
        )
    cols = [
        Col("period", "text"),
        Col(group, "text"),
        Col("📋 tickets"),
        Col("⏱️ created → PR", "dur"),
        Col("⏱️ active → PR", "dur"),
        Col("retro-linked"),
    ]
    return Report(
        "📋 ticket → first linked PR",
        cols,
        out,
        [
            "retro-linked = PR opened before the ticket existed (excluded from the medians)",
        ],
    )


def assignees(conn, f: Filters, grain: str, group: str) -> Report:
    out = []
    for key, rs in grouped(select(conn, "m_pr_assignees", f, grain, group)).items():
        merged = [r["to_merge_h"] for r in rs if r["state"] == "merged"]
        self_n = sum(r["is_self"] for r in rs)
        out.append(
            [
                *key,
                len(rs),
                self_n,
                len(rs) - self_n,
                len(merged),
                sum(r["state"] == "open" for r in rs),
                median(merged),
                quantile(merged, 0.75),
            ]
        )
    cols = [Col("period", "text"), Col(group, "text"), Col("🔀 assigned"), Col("🙋 own PRs")]
    cols += [Col("🤝 others' PRs"), Col("✅ merged"), Col("⏳ open")]
    cols += [Col("⏱️ to merge (median)", "dur"), Col("⏱️ p75", "dur")]
    return Report(
        "🔀 PR assignees",
        cols,
        out,
        [
            "🐙 GitHub only: ADO PRs have no assignees · bucketed by PR created date",
            "own PRs = assigned to the PR's opener; others' PRs = assigned to someone else's PR",
        ],
    )


def review_rounds(conn, f: Filters, grain: str, group: str) -> Report:
    out = []
    for key, rs in grouped(select(conn, "m_review_rounds", f, grain, group)).items():
        rev = [r for r in rs if r["reviews"]]
        out.append(
            [
                *key,
                len(rs),
                share(len(rs) - len(rev), len(rs)),
                mean(r["reviews"] for r in rev),
                median(r["reviews"] for r in rev),
                mean(r["reviewers"] for r in rev),
                mean(r["comments"] for r in rev),
                share(sum(1 for r in rev if r["pushback"]), len(rev)),
                mean(r["pushback"] for r in rev),
            ]
        )
    cols = [Col("period", "text"), Col(group, "text"), Col("🔀 merged"), Col("% unreviewed", "pct")]
    cols += [Col("👀 reviews avg"), Col("median"), Col("👥 reviewers avg")]
    cols += [Col("💬 comments avg"), Col("% pushed back", "pct"), Col("🔁 cycles avg")]
    return Report(
        "🔁 review rounds until merge, per PR author",
        cols,
        out,
        [
            "merged PRs per opener, by merge date; counts reviews/comments before merge only",
            "averages cover reviewed PRs only (unreviewed merges are the % unreviewed column)",
            "cycles = reviews that sent it back once live (changes requested, waiting for author,"
            " rejected); draft-phase reviews are excluded",
        ],
    )


def reverts(conn, f: Filters, grain: str, group: str) -> Report:
    """⏪ Reverted PRs and commits, credited to the author of the reverted work."""
    out = []
    for key, rs in grouped(select(conn, "m_reverts", f, grain, group)).items():
        hours = [r["to_revert_h"] for r in rs]
        prs = sum(r["kind"] == "pr" for r in rs)
        what = [
            f"{SRC_ICON[r['source']]} {r['scope']}"
            + (f"#{r['ref']}" if r["kind"] == "pr" else f"@{r['ref'][:7]}")
            for r in sorted(rs, key=lambda r: r["at"])
        ]
        out.append(
            [
                *key,
                len(rs),
                prs,
                len(rs) - prs,
                sum(r["is_self"] for r in rs),
                median(hours),
                quantile(hours, 0.75),
                what,
            ]
        )
    cols = [
        Col("period", "text"),
        Col(group, "text"),
        Col("⏪ reverted"),
        Col("🔀 PRs"),
        Col("🌿 commits"),
        Col("🙋 by self"),
        Col("⏱️ merge → revert", "dur"),
        Col("p75", "dur"),
        Col("what (oldest first)", "list"),
    ]
    return Report(
        "⏪ reverts, per author of the reverted work",
        cols,
        out,
        [
            "credited to whoever wrote the work that got reverted, bucketed by when the revert"
            " landed",
            "PR = merged PR undone by a revert PR, or by `git revert` of a commit it shipped"
            " (credited to the PR's author) · commit = a commit outside any PR, reverted",
            "⏱️ = original merge (commit: committed) → revert merged · only the first revert counts",
            "reverting a revert isn't counted, so work put back that way and reverted again"
            " isn't either (an undercount)",
        ],
        default_sort="reverted" if group == "person" else None,
    )


SPARK = "▁▂▃▄▅▆▇█"


def sparkline(counts: list[int]) -> str:
    top = max(counts, default=0)
    return "".join("·" if not n else SPARK[min(7, n * 8 // (top + 1))] for n in counts)


def buckets_between(grain: str, since: str, until: str) -> list[str]:
    """Every bucket label from since through until (inclusive), so quiet periods show as 0."""
    d, out = date.fromisoformat(since[:10]), []
    end = date.fromisoformat(until[:10]) + timedelta(days=1)
    if grain == "year":
        out = [str(y) for y in range(d.year, end.year + (end > date(end.year, 1, 1)))]
    elif grain == "month":
        d = d.replace(day=1)
        while d < end:
            out.append(d.strftime("%Y-%m"))
            d = date.fromisoformat(_next_month(d.strftime("%Y-%m")))
    elif grain in ("week", "day"):
        step = 7 if grain == "week" else 1
        d -= timedelta(days=d.weekday() if grain == "week" else 0)
        while d < end:
            out.append(d.isoformat())
            d += timedelta(days=step)
    return out


def trend(recent: float, average: float) -> str:
    if not recent:
        return "💤 quiet"
    if not average or recent >= 1.5 * average:
        return "📈 rising"
    return "📉 falling" if recent <= 0.5 * average else "➡️ steady"


def repo_activity(
    conn, f: Filters, grain: str, _group: str = "repo", counts: bool = False
) -> Report:
    """📚 Per repo: state history next to activity over time, to see when a repo falls off.
    Counts everyone's activity (not only the roster) unless --person / --team narrow it."""
    since, until = f.window()
    # Last day inside the window (--until is exclusive).
    end = (date.fromisoformat(until[:10]) - timedelta(days=1)).isoformat() if until else None
    end = end or date.today().isoformat()
    where, args = ["a.at >= :since"], {"since": since, "until": until}
    if until:
        where.append("a.at < :until")
    if f.source:
        where.append("a.source = :src")
        args["src"] = f.source
    if f.repo:
        where.append("a.scope LIKE :repo")
        args["repo"] = f"%{f.repo}%"
    if f.team:
        where.append("p.team = :team")
        args["team"] = f.team
    if f.employment:
        where.append(_emp_at("a.at"))
        args["emp"] = f.employment
    if f.people:
        marks = ", ".join(f":p{i}" for i in range(len(f.people)))
        where.append(f"p.handle IN ({marks})")
        args |= {f"p{i}": h for i, h in enumerate(f.people)}
    acts = conn.execute(
        f"SELECT a.repo_id, a.at, {BUCKET[grain].replace('v.at', 'a.at')} AS bucket, "
        "COALESCE('p' || a.person_id, 'i' || a.identity_id) AS who "
        "FROM m_repo_activity a LEFT JOIN people p ON p.id = a.person_id "
        f"WHERE {' AND '.join(where)}",
        args,
    ).fetchall()
    meta = {
        r["id"]: r
        for r in conn.execute(
            "SELECT r.id, r.source, r.full_name, s.state, s.effective_from FROM repos r "
            "LEFT JOIN repo_state s ON s.repo_id = r.id AND s.effective_to IS NULL"
        )
    }
    per: dict[int, list] = defaultdict(list)
    for a in acts:
        per[a["repo_id"]].append(a)
    labels = buckets_between(grain, since, end) if grain != "total" else []
    pivot = counts and grain != "total"
    days = max(1, (date.fromisoformat(end[:10]) - date.fromisoformat(since[:10])).days)
    recent_from = (date.fromisoformat(end[:10]) - timedelta(days=30)).isoformat()
    rows = []
    for repo_id, rs in per.items():
        m = meta[repo_id]
        per_bucket = defaultdict(int)
        for a in rs:
            per_bucket[a["bucket"]] += 1
        series = [per_bucket[b] for b in labels]
        last = max(a["at"] for a in rs)[:10]
        recent = sum(a["at"] >= recent_from for a in rs)
        rows.append(
            [
                m["full_name"],
                m["source"],
                f"{m['state']} since {m['effective_from'][:10]}" if m["state"] else "—",
                *(series if pivot else []),
                *([sparkline(series)] if labels else []),
                len(rs),
                len({a["who"] for a in rs}),
                last,
                (date.fromisoformat(end[:10]) - date.fromisoformat(last)).days,
                trend(recent, len(rs) * 30 / days),
            ]
        )
    rows.sort(key=lambda r: r[-5], reverse=True)  # busiest first
    cols = [Col("repo", "text"), Col("src", "text"), Col("📚 state", "text")]
    short = {"month": slice(2, None), "year": slice(None)}.get(grain, slice(5, None))
    cols += [Col(b[short]) for b in labels] if pivot else []
    if labels:
        cols.append(Col(f"per {grain} {labels[0][2:]}→{labels[-1][2:]}", "text"))
    cols += [Col("acts"), Col("👥 people"), Col("last act", "text"), Col("💤 days")]
    cols.append(Col("30d vs avg", "text"))
    silent = sum(1 for i in meta if i not in per)
    notes = [
        "acts = commits, PRs opened/merged, reviews, PR comments, repo-linked work items",
        f"{silent} repos had no activity in this window (see `devperf repos list`)",
        "state comes from `devperf repos discover` (dormant = no push for DEVPERF_DORMANT_DAYS)",
    ]
    return Report("📚 repo activity", cols, rows, notes)


TOUCH_KINDS = {
    "pr_opened": "🔀 opened",
    "pr_merged": "🔀 merged",
    "commit": "🌿 commits",
    "review": "👀 reviews",
    "comment": "💬 comments",
}


def touched(conn, f: Filters, grain: str, group: str, summary: bool = False) -> Report:
    """📚 Repos each person touched: PRs opened/merged, commits, reviews and PR comments.
    Work items are left out: their scope is often an ADO project, not a repo."""
    acts = [
        (r, r["kind"])
        for r in select(conn, "m_contributions", f, grain, group)
        if r["kind"] in TOUCH_KINDS
    ]
    acts += [(r, "comment") for r in select(conn, "m_review_comments", f, grain, group)]
    per: dict[tuple, dict] = defaultdict(lambda: defaultdict(int))
    last: dict[tuple, str] = {}
    for r, kind in acts:
        key = (r["bucket"], r["grp"], r["source"], r["scope"])
        per[key][kind] += 1
        last[key] = max(last.get(key, ""), r["at"][:10])
    notes = ["work items aren't counted (their scope is often an ADO project, not a repo)"]
    if summary:
        repos: dict[tuple, list] = defaultdict(list)
        for (bucket, grp, src, scope), counts in per.items():
            repos[(bucket, grp)].append((sum(counts.values()), f"{SRC_ICON[src]} {scope}"))
        rows = [
            [*k, len(v), sum(n for n, _ in v), [n for _, n in sorted(v, reverse=True)]]
            for k, v in sorted(repos.items())
        ]
        cols = [Col("period", "text"), Col(group, "text"), Col("📚 repos"), Col("acts")]
        cols.append(Col("repos (busiest first)", "list"))
        return Report("📚 repos touched", cols, rows, notes)
    rows = [
        [*k, *(counts[kind] for kind in TOUCH_KINDS), last[k]]
        for k, counts in sorted(per.items(), key=lambda kv: (kv[0][:2], -sum(kv[1].values())))
    ]
    cols = [Col("period", "text"), Col(group, "text"), Col("src", "text"), Col("repo", "text")]
    cols += [Col(n) for n in TOUCH_KINDS.values()] + [Col("last touched", "text")]
    return Report("📚 repos touched", cols, rows, notes)


CAL_UNITS = {"pr_merged", "review", "commit", "item_closed", "item_triaged"}  # rank counts


def calendar(conn, f: Filters, grain: str, group: str) -> Report:
    """🌴 Working time split into meetings / OOO / free (and focus), and units per 40 free hours."""
    since, until = f.window()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    # calendars belong to people, not repos/sources; future months are fetched but not worked yet
    cal_f = replace(f, source=None, repo=None, since=since, until=min(until or tomorrow, tomorrow))
    days = select(conn, "m_calendar", cal_f, grain, group)
    covered = {(r["person_id"], r["at"]) for r in days}
    units: dict[tuple, int] = defaultdict(int)
    for r in select(conn, "m_contributions", f, grain, group):
        if r["kind"] in CAL_UNITS and (r["person_id"], r["at"][:10]) in covered:
            units[(r["bucket"], r["grp"])] += 1
    out = []
    for key, rs in grouped(days).items():
        work, ooo, meet, free = (
            sum(r[c] for r in rs) for c in ("work_h", "ooo_h", "meeting_h", "free_h")
        )
        # days derived before migration 0016 have no focus yet: unknown, not 0
        focus = None if any(r["focus_h"] is None for r in rs) else sum(r["focus_h"] for r in rs)
        n = units.get(key, 0)
        out.append(
            [
                *key,
                len({r["person_id"] for r in rs}),
                len(rs),
                work,
                meet,
                share(meet, work),
                ooo,
                share(ooo, work),
                free,
                share(free, work),
                focus,
                share(focus, work) if focus is not None else None,
                n,
                n / free * 40 if free else None,
            ]
        )
    cols = [Col("period", "text"), Col(group, "text"), Col("people"), Col("days")]
    cols += [Col("⏱️ work h", "num"), Col("💬 meeting h", "num"), Col("meet %", "pct")]
    cols += [
        Col("🌴 OOO h", "num"),
        Col("OOO %", "pct"),
        Col("free h", "num"),
        Col("free %", "pct"),
        Col("focus h", "num"),
        Col("focus %", "pct"),
    ]
    cols += [Col("📊 units"), Col("units / 40h free", "norm")]
    return Report(
        "🌴 calendar time",
        cols,
        out,
        [
            "only linked calendars (devperf roster calendars) and working days up to today inside a"
            " fetched month; hours are within each person's working hours (devperf roster hours)",
            "meetings = busy (tentative counts as free) · free = work − OOO − meetings",
            "focus = free time inside working hours in unbroken blocks of DEVPERF_FOCUS_MIN_H"
            " (default 2h) or more, as of the last calendar import (busy and OOO break a block;"
            " tentative and working elsewhere don't)",
            "units = merged PRs + reviews + commits + items closed or triaged, on days with"
            " calendar data"
            " (by UTC date)",
        ],
        default_sort="units / 40h free" if group == "person" else None,
    )


REPORTS: dict[str, tuple[str, Callable[..., Report]]] = {
    "contributions": (
        "📊 Commits, PRs opened/merged, reviews, items closed/created (gh+ado summed).",
        contributions,
    ),
    "reviews": ("👀 Reviews and 💬 comments on others' PRs, per reviewer.", reviews),
    "review-speed": ("⏱️ Review requested → first review / decision, per reviewer.", review_speed),
    "open-to-request": (
        "⏱️ PR opened (incl. draft) → first review request, per author.",
        open_to_request,
    ),
    "merge-time": ("⏱️ Time to merge, split into phases and who/what it waited on.", merge_time),
    "review-rounds": (
        "🔁 Per PR author: reviews, reviewers, comments and pushback before merge.",
        review_rounds,
    ),
    "ticket-to-pr": ("📋 Ticket created / went Active → first linked PR.", ticket_to_pr),
    "reverts": (
        "⏪ Reverted PRs and commits per author of the reverted work, and merge → revert time.",
        reverts,
    ),
    "assignees": ("🔀 PRs per assignee (separate from the opener) · 🐙 GitHub only.", assignees),
    "repo-activity": (
        "📚 Activity per repo over time next to its state: when repos fall off.",
        repo_activity,
    ),
    "touched": ("📚 Repos each person touched (PRs, commits, reviews, comments).", touched),
    "calendar": (
        "🌴 Meeting / OOO / free / focus hours from Outlook, and work units per 40 free hours.",
        calendar,
    ),
}


# 🏆 Stack rank ------------------------------------------------------------------------------


class RankInput(NamedTuple):
    key: str
    label: str  # column label
    higher: bool  # higher is better
    # int = count: 🌴-prorated, 0 when there's no activity · dur = median hours: log-scaled,
    # None = no data · pct / num = rate (quality): not prorated, shrunk toward the cohort's pooled
    # rate (see shrink), None = nothing to rate
    kind: str
    weight: float  # in the weighted means behind score and pct_score


# Quality (⏪ reverts, 🔁 push-back) and end-to-end speed (⏱️ commit→merge) weigh 2 each;
# volume, review speed, ⏱️ commit→PR and ⏱️ ticket→PR weigh 1 each; 📝 draft PRs weighs 0.5
# as a light boost for building in the open.
RANK_INPUTS = [
    RankInput("merged_prs", "🔀 merged", True, "int", 1),
    RankInput("reviews_given", "👀 reviews", True, "int", 1),
    RankInput("reviews_with_comments", "💬 PRs w/ feedback", True, "int", 1),
    RankInput("review_speed", "⏱️ review", False, "dur", 1),
    RankInput("commit_to_merge", "⏱️ commit→merge", False, "dur", 2),
    RankInput("commit_to_pr", "⏱️ commit→PR", False, "dur", 1),
    RankInput("draft_rate", "📝 draft PRs", True, "pct", 0.5),
    RankInput("ticket_to_pr", "⏱️ ticket→PR", False, "dur", 1),
    RankInput("commits", "🌿 commits", True, "int", 1),
    RankInput("work_items_closed", "📋 closed", True, "int", 1),
    RankInput("revert_rate", "⏪ reverted", False, "pct", 2),
    RankInput("pushback_rate", "🔁 push-back/PR", False, "num", 2),
]
WEIGHTS = {i.key: i.weight for i in RANK_INPUTS}
RATES = ("pct", "num")  # rate kinds: scored shrunk (see shrink), shown raw
Z_CAP = 3.0
COUNTS = {
    "pr_merged": "merged_prs",
    "review": "reviews_given",
    "commit": "commits",
    "item_closed": "work_items_closed",
    "item_triaged": "work_items_closed",  # 🧹 backlog grooming counts as closing
}


def _next_month(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{y + m // 12}-{m % 12 + 1:02d}-01"


def bucket_bounds(grain: str, bucket: str, window: tuple[str, str | None]) -> tuple[str, str]:
    """[start, end) dates of a bucket, clipped to the report window."""
    since, until = window
    until = until or "9999-12-31"
    if grain == "total":
        start, end = since, until
    elif grain == "year":
        start, end = f"{bucket}-01-01", f"{int(bucket) + 1}-01-01"
    elif grain == "month":
        start, end = f"{bucket}-01", _next_month(bucket)
    else:
        days = 7 if grain == "week" else 1
        start = bucket
        end = (date.fromisoformat(bucket) + timedelta(days=days)).isoformat()
    return max(start, since), min(end, until)


def percentiles(values: dict[str, float | None], higher: bool) -> dict[str, float | None]:
    """0–100 mid-rank percentile within the cohort (ties share a rank). None stays None."""
    xs = {k: v for k, v in values.items() if v is not None}
    out: dict[str, float | None] = dict.fromkeys(values)
    for k, v in xs.items():
        better = sum(1 for o in xs.values() if (o < v if higher else o > v))
        ties = sum(1 for o in xs.values() if o == v) - 1
        out[k] = 100 * (better + ties / 2) / (len(xs) - 1) if len(xs) > 1 else 50.0
    return out


def zscores(values: dict[str, float | None], higher: bool, log: bool) -> dict[str, float | None]:
    """Standard scores within the cohort, signed so + is better and capped at ±Z_CAP.

    Durations are log-scaled first so one very slow PR can't swamp everyone else. None stays None.
    """
    xs = {k: math.log1p(v) if log else v for k, v in values.items() if v is not None}
    out: dict[str, float | None] = dict.fromkeys(values)
    if not xs:
        return out
    mu = sum(xs.values()) / len(xs)
    sd = math.sqrt(sum((x - mu) ** 2 for x in xs.values()) / len(xs))
    for k, x in xs.items():
        z = (x - mu) / sd if sd else 0.0
        out[k] = max(-Z_CAP, min(Z_CAP, z if higher else -z))
    return out


def wmean(values: dict[str, float | None], weights: dict[str, float]) -> float | None:
    """Weighted mean of the values that aren't None; the weights of the rest are renormalized."""
    xs = [(v, weights[k]) for k, v in values.items() if v is not None]
    total = sum(w for _, w in xs)
    return sum(v * w for v, w in xs) / total if total else None


def pooled(parts: dict[str, tuple[float, int]]) -> float:
    """The group's rate from (events, n) parts: Σevents / Σn (0 when nobody has any n)."""
    total = sum(n for _, n in parts.values())
    return sum(e for e, _ in parts.values()) / total if total else 0.0


def shrink(parts: dict[str, tuple[float, int]]) -> dict[str, float | None]:
    """Rates from (events, n), pulled toward the group's pooled rate p̄:
    (events + α·p̄) / (n + α), α = RATE_PRIOR_N. A few PRs barely move someone off p̄; many PRs
    leave the rate close to raw. n = 0 stays None (nothing to rate)."""
    p, a = pooled(parts), config.rate_prior_n()
    return {k: (e + a * p) / (n + a) if n else None for k, (e, n) in parts.items()}


def rate_zscores(parts: dict[str, tuple[float, int]], higher: bool) -> dict[str, float | None]:
    """⏪ 🔁 Rate inputs on a fixed scale: (shrunk − p̄) / SD of the raw rates, signed so + is
    better and capped at ±Z_CAP; SD 0 → 0. Re-standardizing the shrunk rates (zscores) would undo
    the shrink: with equal PR counts it's only a rescaling, and z-scores ignore scale."""
    raw = [e / n for e, n in parts.values() if n]
    out: dict[str, float | None] = dict.fromkeys(parts)
    if not raw:
        return out
    mu = sum(raw) / len(raw)
    sd = math.sqrt(sum((x - mu) ** 2 for x in raw) / len(raw))
    p = pooled(parts)
    for k, x in shrink(parts).items():
        if x is not None:
            z = (x - p) / sd if sd else 0.0
            out[k] = max(-Z_CAP, min(Z_CAP, z if higher else -z))
    return out


def normalize(raw: dict[str, float | None]) -> dict[str, float | None]:
    """Re-standardize composite scores: 1.00 = the cohort's center, ±SCORE_SPREAD per SD."""
    xs = [x for x in raw.values() if x is not None]
    mu = sum(xs) / len(xs) if xs else 0.0
    sd = math.sqrt(sum((x - mu) ** 2 for x in xs) / len(xs)) if xs else 0.0
    return {
        k: None if x is None else 1.0 + config.get("score_spread") * ((x - mu) / sd if sd else 0.0)
        for k, x in raw.items()
    }


def availability(conn, handles: Iterable[str], start: str, end: str) -> dict[str, float]:
    """🌴 Share of each person's scheduled working hours in [start, end) (up to today) they were
    available: (scheduled − out) / scheduled.

    Scheduled hours per day: the calendar's working hours where a linked calendar covers the day
    (`m_calendar.work_h`), else the person's `devperf roster hours`, else DEVPERF_WORK_HOURS. A day
    whose roster status isn't active is out entirely; otherwise its calendar OOO is out. A span
    with no scheduled hours is 1.0.
    """
    end = min(end, (date.today() + timedelta(days=1)).isoformat())
    d, stop, days = date.fromisoformat(start[:10]), date.fromisoformat(end[:10]), []
    while d < stop:
        days.append(d.isoformat())
        d += timedelta(days=1)
    spans: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for r in conn.execute(
        "SELECT p.handle, s.effective_from, s.effective_to FROM person_status s"
        " JOIN people p ON p.id = s.person_id WHERE s.status = 'active'"
        " AND s.effective_from < ? AND (s.effective_to IS NULL OR s.effective_to > ?)",
        (end, start),
    ):
        spans[r["handle"]].append((r["effective_from"], r["effective_to"] or "9999-12-31"))
    cal_days: dict[tuple[str, str], tuple[float, float]] = {
        (r["handle"], r["at"]): (r["work_h"], r["ooo_h"])
        for r in conn.execute(
            "SELECT p.handle, c.at, c.work_h, c.ooo_h FROM m_calendar c"
            " JOIN people p ON p.id = c.person_id WHERE c.at >= ? AND c.at < ?",
            (start[:10], end[:10]),
        )
    }
    pids = {r["handle"]: r["id"] for r in conn.execute("SELECT id, handle FROM people")}
    fallback = wh.default()
    out = {}
    for h in handles:
        mine = wh.periods(conn, pids[h]) if h in pids else []
        sched = avail = 0.0
        for x in days:
            work, ooo = cal_days.get((h, x)) or (wh.day_h(wh.on(mine, x) or fallback, x), 0.0)
            sched += work
            if any(f <= x < t for f, t in spans[h]):
                avail += max(work - ooo, 0.0)
        out[h] = avail / sched if sched else 1.0
    return out


def level_targets(conn, end: str) -> dict[int, float]:
    """🎯 Expected score per level in effect on the day before `end`."""
    rows = conn.execute(
        "SELECT level, target FROM level_targets WHERE effective_from < ? ORDER BY effective_from",
        (end,),
    )
    return {r["level"]: r["target"] for r in rows}


def rank_inputs(conn, f: Filters, grain: str) -> dict[tuple[str, str], dict[str, float | None]]:
    """Raw rank inputs per (bucket, handle) for everyone with activity in the filters."""
    acc: dict[tuple[str, str], dict] = defaultdict(lambda: defaultdict(list))
    for r in select(conn, "m_contributions", f, grain, "person"):
        if r["kind"] in COUNTS:
            acc[(r["bucket"], r["grp"])][COUNTS[r["kind"]]].append(1)
    feedback: dict[tuple, set] = defaultdict(set)
    for r in select(conn, "m_reviews", f, grain, "person"):
        if r["with_comments"]:
            feedback[(r["bucket"], r["grp"])].add(r["pr_id"])
    for r in select(conn, "m_review_comments", f, grain, "person"):
        feedback[(r["bucket"], r["grp"])].add(r["pr_id"])
    for key, prs in feedback.items():
        acc[key]["reviews_with_comments"] = [1] * len(prs)
    for r in select(conn, "m_review_speed", f, grain, "person"):
        acc[(r["bucket"], r["grp"])]["review_speed"].append(r["first_review_h"])
    for r in select(conn, "m_merge_time", f, grain, "person"):
        # End-to-end delivery time: first commit (else PR created) → merged.
        acc[(r["bucket"], r["grp"])]["commit_to_merge"].append(r["total_h"])
        if r["has_first_commit"]:
            acc[(r["bucket"], r["grp"])]["commit_to_pr"].append(r["coding_h"])
    for r in select(conn, "m_pr_drafts", f, grain, "person"):
        acc[(r["bucket"], r["grp"])]["drafted"].append(r["used_draft"])
    for r in select(conn, "m_ticket_to_pr", f, grain, "person"):
        h = r["from_active_h"] if r["from_active_h"] is not None else r["from_created_h"]
        acc[(r["bucket"], r["grp"])]["ticket_to_pr"].append(h)
    for r in select(conn, "m_pr_reverted", f, grain, "person"):
        acc[(r["bucket"], r["grp"])]["reverted"].append(r["reverted"])
    for r in select(conn, "m_review_rounds", f, grain, "person"):
        if r["reviews"]:  # unreviewed merges can't be pushed back: they'd only flatter the rate
            acc[(r["bucket"], r["grp"])]["pushback"].append(r["pushback"])
    out = {}
    for key, m in acc.items():
        out[key] = {
            i.key: median(m[i.key]) if i.kind == "dur" else len(m[i.key])
            for i in RANK_INPUTS
            if i.kind in ("int", "dur")
        }
        # 📝 share of merged non-revert PRs that used draft; ⏪ share reverted (same rows, so in
        # [0, 1]); 🔁 push-back reviews per reviewed merged PR (draft-phase reviews excluded). Raw
        # rates, plus the parts stack_rank shrinks them from. No PR = nothing to rate: None, not 0.
        for k, xs in (
            ("draft_rate", m["drafted"]),
            ("revert_rate", m["reverted"]),
            ("pushback_rate", m["pushback"]),
        ):
            out[key] |= {k: mean(xs), f"{k}:events": sum(xs), f"{k}:n": len(xs)}
    return out


def _role_then(col: str) -> str:
    return (
        f"(SELECT r.{col} FROM person_role r WHERE r.person_id = p.id"
        " AND r.effective_from < :e ORDER BY r.effective_from DESC LIMIT 1)"
    )


def cohort(conn, f: Filters, start: str, end: str) -> dict[str, tuple[int | None, str | None]]:
    """Rostered people active at some point in [start, end) → (level, employment) then."""
    where, args = [], {"s": start, "e": end, "team": f.team, "emp": f.employment}
    if f.team:
        where.append("p.team = :team")
    if f.employment:
        where.append(f"{_role_then('employment')} = :emp")
    if f.people:
        where.append(f"p.handle IN ({', '.join(f':p{i}' for i in range(len(f.people)))})")
        args |= {f"p{i}": h for i, h in enumerate(f.people)}
    sql = f"""
        SELECT p.handle, {_role_then("level")} AS level, {_role_then("employment")} AS emp
        FROM people p
        WHERE EXISTS (SELECT 1 FROM person_status s WHERE s.person_id = p.id
                        AND s.status = 'active' AND s.effective_from < :e
                        AND (s.effective_to IS NULL OR s.effective_to > :s))
        {"".join(" AND " + w for w in where)}
        ORDER BY p.handle"""
    return {r["handle"]: (r["level"], r["emp"]) for r in conn.execute(sql, args)}


@dataclass
class Ranked:
    bucket: str
    handle: str
    level: int | None
    values: dict[str, float | None]
    pcts: dict[str, float | None]
    zs: dict[str, float | None] = field(default_factory=dict)
    score: float | None = None  # 1.00 = cohort center (z-based); what rank sorts by
    pct_score: float | None = None  # weighted mean input percentile, 0–100
    rank: int = 0
    target: float | None = None  # 🎯 expected score for the level
    employment: str | None = None
    avail: float = 1.0  # 🌴 share of the period's weekdays they were active

    @property
    def vs_target(self) -> float | None:
        return None if self.score is None or self.target is None else self.score - self.target


def stack_rank(conn, f: Filters, grain: str) -> list[Ranked]:
    """Per bucket: each active cohort member's z-score and percentile per input.

    score = weighted mean (RankInput.weight) of the input z-scores, re-standardized to 1.00 ±
    SCORE_SPREAD per SD; pct_score = weighted mean of the input percentiles. People without
    usable rank inputs, or available (🌴) for under MIN_AVAILABILITY of the weekdays, are
    excluded. Count inputs are divided by availability before scoring (values stay raw); rates
    aren't, since time off shrinks their numerator and denominator alike, but are shrunk toward
    the cohort's pooled rate (`shrink`; values stay raw). Missing count inputs
    are 0; ⏱️ and rate inputs with no data are left out of the means (their weight with them)
    rather than scored.
    """
    inputs = rank_inputs(conn, f, grain)
    window = f.window()
    out: list[Ranked] = []
    for bucket in sorted({b for b, _ in inputs}):
        start, end = bucket_bounds(grain, bucket, window)
        members = {
            h: role
            for h, role in cohort(conn, f, start, end).items()
            if (bucket, h) in inputs
            and any(
                bool(inputs[(bucket, h)][i.key])
                if i.kind == "int"
                else inputs[(bucket, h)][i.key] is not None
                for i in RANK_INPUTS
            )
        }
        avail = availability(conn, members, start, end)
        members = {h: m for h, m in members.items() if avail[h] >= config.get("min_availability")}
        if not members:
            continue
        vals = {h: inputs[(bucket, h)] for h in members}
        pcts, zs = {}, {}
        for i in RANK_INPUTS:
            if i.kind in RATES:  # shrunk rates, z on the raw rates' scale (rate_zscores)
                n, ev = f"{i.key}:n", f"{i.key}:events"
                parts = {h: (vals[h].get(ev, 0), vals[h].get(n, 0)) for h in members}
                pcts[i.key] = percentiles(shrink(parts), i.higher)
                zs[i.key] = rate_zscores(parts, i.higher)
                continue
            if i.kind == "int":
                col = {h: vals[h][i.key] / avail[h] for h in members}
            else:
                col = {h: vals[h][i.key] for h in members}
            pcts[i.key] = percentiles(col, i.higher)
            zs[i.key] = zscores(col, i.higher, i.kind == "dur")
        targets = level_targets(conn, end)
        rows = []
        for h, (lvl, emp) in members.items():
            p = {i.key: pcts[i.key][h] for i in RANK_INPUTS}
            z = {i.key: zs[i.key][h] for i in RANK_INPUTS}
            rows.append(
                Ranked(
                    bucket,
                    h,
                    lvl,
                    vals[h],
                    p,
                    z,
                    pct_score=wmean(p, WEIGHTS),
                    target=targets.get(lvl),
                    employment=emp,
                    avail=avail[h],
                )
            )
        norm = normalize({r.handle: wmean(r.zs, WEIGHTS) for r in rows})
        for r in rows:
            r.score = norm[r.handle]
        rows.sort(key=lambda r: (-(r.score if r.score is not None else -math.inf), r.handle))
        for i, r in enumerate(rows, 1):
            r.rank = i
        out += rows
    return out


def rank_timeline(
    conn, f: Filters, grain: str, today: date | None = None
) -> tuple[list[str], dict[str, list[int | None]]]:
    """Rank positions by bucket; missing periods stay empty and people filters only hide lines."""
    since, until = f.window()
    last = (date.fromisoformat(until) - timedelta(days=1)) if until else (today or date.today())
    if date.fromisoformat(since) > last:
        return [], {}
    buckets = buckets_between(grain, since, last.isoformat())
    at = {bucket: i for i, bucket in enumerate(buckets)}
    series: dict[str, list[int | None]] = {}
    for row in stack_rank(conn, replace(f, people=[]), grain):
        if row.bucket not in at or (f.people and row.handle not in f.people):
            continue
        series.setdefault(row.handle, [None] * len(buckets))[at[row.bucket]] = row.rank
    return buckets, dict(sorted(series.items()))


@dataclass
class Curve:
    """🔔 One window's scores on the bell curve, plus per-level target vs actual."""

    rows: list[Ranked]  # whole window, best first (only --person rows when given)
    monthly: dict[str, float | None]  # each person's mean score across the window's months
    levels: dict[int, tuple[float | None, float | None, int]]  # level → (target, mean, n)


def curve(conn, f: Filters) -> Curve:
    """Everyone's whole-window score; --person picks the points, the cohort stays whole."""
    cohort_f = replace(f, people=[])
    rows = stack_rank(conn, cohort_f, "total")
    by_month: dict[str, list] = defaultdict(list)
    for r in stack_rank(conn, cohort_f, "month"):
        by_month[r.handle].append(r.score)
    by_level: dict[int, list[Ranked]] = defaultdict(list)
    for r in rows:
        if r.level is not None:
            by_level[r.level].append(r)
    levels = {
        lvl: (rs[0].target, mean(r.score for r in rs), len(rs))
        for lvl, rs in sorted(by_level.items())
    }
    shown = [r for r in rows if not f.people or r.handle in f.people]
    return Curve(shown, {h: mean(v) for h, v in by_month.items()}, levels)


def curve_report(c: Curve) -> Report:
    spread = config.get("score_spread")
    cols = [Col("", "text"), Col("#"), Col("person", "text"), Col("lvl"), Col("emp", "text")]
    cols += [Col("🏆 score", "norm"), Col("σ", "ndelta"), Col("🎯 target", "norm")]
    cols += [Col("vs 🎯", "ndelta"), Col("avg/mo", "norm"), Col("pctl", "score")]
    cols += [Col("🌴 avail", "pct")]
    out = [
        [
            CURVE_MARKERS[i % len(CURVE_MARKERS)],
            r.rank,
            r.handle,
            r.level,
            r.employment or "—",
            r.score,
            None if r.score is None else (r.score - 1) / spread,
            r.target,
            r.vs_target,
            c.monthly.get(r.handle),
            r.pct_score,
            r.avail,
        ]
        for i, r in enumerate(c.rows)
    ]
    lv = " · ".join(
        f"lvl {lvl}: 🎯 {t:.2f} vs avg {m:.2f} ({m - t:+.2f}, n={n})"
        if t is not None and m is not None
        else f"lvl {lvl}: avg {m:.2f} (no 🎯, n={n})"
        for lvl, (t, m, n) in c.levels.items()
        if m is not None
    )
    return Report(
        "🏆 scores on the curve",
        cols,
        out,
        [
            f"σ = standard deviations from the 1.00 center (±{spread:.2f} each);"
            " avg/mo = mean of their monthly scores in this window",
            lv,
        ],
    )


CURVE_MARKERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _weights_note() -> str:
    heavy = [f"{i.label} ×{i.weight:g}" for i in RANK_INPUTS if i.weight != 1]
    return " · ".join([*heavy, "the rest ×1"])


def rank(conn, f: Filters, grain: str, values: bool = False) -> Report:
    # --person picks which rows to show; they're still ranked against the whole cohort.
    rows = stack_rank(conn, replace(f, people=[]), grain)
    if f.people:
        rows = [r for r in rows if r.handle in f.people]
    prior = config.rate_prior_n()
    cols = [
        Col("period", "text"),
        Col("#"),
        Col("person", "text"),
        Col("lvl"),
        Col("emp", "text"),
        Col("🏆 score", "norm"),
        Col("🎯 target", "norm"),
        Col("vs 🎯", "ndelta"),
        Col("pctl", "score"),
        Col("🌴 avail", "pct"),
    ]
    cols += [Col(i.label, i.kind if values else "score") for i in RANK_INPUTS]
    out = [
        [
            r.bucket,
            r.rank,
            r.handle,
            r.level,
            r.employment or "—",
            r.score,
            r.target,
            r.vs_target,
            r.pct_score,
            r.avail,
            *((r.values if values else r.pcts)[i.key] for i in RANK_INPUTS),
        ]
        for r in rows
    ]
    return Report(
        f"🏆 stack rank · {'raw values' if values else 'team percentile per input'}",
        cols,
        out,
        [
            f"🏆 score: 1.00 = the cohort's center, ±{config.get('score_spread'):.2f} per standard"
            " deviation (weighted mean of the input z-scores; ⏱️ log-scaled, capped"
            f" ±{Z_CAP:g})",
            "weights: " + _weights_note(),
            "pctl = weighted mean of the input percentiles (0 = last, 100 = first)."
            " ⏱️, ⏪ and 🔁 inputs: lower is better; — = no data, left out of the means",
            "🎯 target = expected score for the level (devperf roster targets);"
            " vs 🎯 = score − target",
            "🌴 avail = share of scheduled working hours (devperf roster hours) not OOO/leave;"
            " count inputs are scaled by it before scoring (--values shows raw counts);"
            f" under {config.get('min_availability'):.0%} = unranked."
            " Roster OOO takes out whole days, calendar OOO its hours",
            "people without usable rank inputs in the period are excluded from the cohort",
            "⏱️ commit→merge = median hours from a PR's first commit (else PR opened) to merged;"
            " ⏱️ commit→PR = median hours from first commit to PR opened (PRs with commit dates"
            " recorded); ⏱️ inputs are medians",
            "📝 draft PRs = share of merged non-revert PRs that used draft (higher is better,"
            " light boost for building in the open)",
            "⏪ reverted = share of their merged PRs (revert PRs aside) reverted so far, self-"
            "reverts included, in the period each merged: a later revert moves a past period."
            " Reverted direct commits are in report reverts only",
            "🔁 push-back/PR = reviews that sent a merged PR back once live (changes requested,"
            " waiting for author, rejected; draft-phase reviews excluded) per reviewed merged PR."
            " Rates aren't scaled by 🌴 avail",
            f"📝, ⏪ and 🔁 are scored as (events + {prior:g} × the cohort's rate) ÷"
            f" (PRs + {prior:g}), so a few PRs can't make 0% or 100%, and their z = (that − the"
            " cohort's rate) ÷ the SD of the raw rates (not re-standardized, which would undo it);"
            " --values shows the raw rate",
            "Small cohorts and short periods are noisy: read with the raw values (--values)",
        ],
    )


def levels(conn, f: Filters, grain: str) -> Report:
    """Per bucket and level: mean score and median raw input; is it smooth across levels?"""
    rows = [
        r
        for r in stack_rank(conn, replace(f, people=[]), grain)
        if r.handle in (f.people or [r.handle])
    ]
    groups: dict[tuple, list[Ranked]] = defaultdict(list)
    for r in rows:
        groups[(r.bucket, r.level)].append(r)
    out = []
    for (bucket, lvl), rs in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0)):
        out.append(
            [
                bucket,
                lvl,
                len(rs),
                rs[0].target,
                mean(r.score for r in rs),
                None if rs[0].target is None else mean(r.score for r in rs) - rs[0].target,
                mean(r.pct_score for r in rs),
                *(median(r.values[i.key] for r in rs) for i in RANK_INPUTS),
            ]
        )
    smooth = []
    buckets = sorted({b for b, _ in groups})
    for i, inp in enumerate(RANK_INPUTS):
        ok = n = 0
        for b in buckets:
            meds = [row[7 + i] for row in out if row[0] == b and row[1] is not None]
            meds = [m for m in meds if m is not None]
            if len(meds) < 2:
                continue
            n += 1
            pairs = list(zip(meds, meds[1:], strict=False))
            better = all((y >= x) if inp.higher else (y <= x) for x, y in pairs)
            ok += better and meds[0] != meds[-1]
        smooth.append(f"{inp.label} {ok}/{n}")
    cols = [Col("period", "text"), Col("lvl"), Col("👥 people"), Col("🎯 target", "norm")]
    cols += [Col("🏆 mean score", "norm"), Col("vs 🎯", "ndelta"), Col("pctl", "score")]
    cols += [Col(i.label, i.kind) for i in RANK_INPUTS]
    return Report(
        "🏆 by level · target vs actual mean score, median raw input per level",
        cols,
        out,
        [
            "vs 🎯 = the level's mean score − its target: a level far off target means the target"
            " (or someone's level) needs a look",
            "📈 periods where the median gets better with level (never worse at a step up): "
            + " · ".join(smooth),
        ],
    )
