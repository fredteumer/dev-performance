"""🌴 Outlook free/busy → calendar_owners / calendar_fetches / calendar_blocks (/ calendar_days)."""

import calendar
import csv
import json
import sqlite3
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from typing import TextIO
from zoneinfo import ZoneInfo

from devperf import config
from devperf import workhours as wh
from devperf.sources.outlook import Appointment, Schedule

Span = tuple[datetime, datetime]
SYNC_HORIZON = timedelta(days=365)  # how far ahead recurring series are expanded


def store(conn: sqlite3.Connection, s: Schedule) -> bool:
    """Record one fetched window for an owner. A newer fetch of a window replaces its blocks.

    Returns False when we already hold this window from the same or a later fetch.
    """
    conn.execute(
        "INSERT INTO calendar_owners (token, first_seen_at, last_seen_at) VALUES (?, ?, ?)"
        " ON CONFLICT (token) DO UPDATE SET"
        " first_seen_at = MIN(first_seen_at, excluded.first_seen_at),"
        " last_seen_at = MAX(last_seen_at, excluded.last_seen_at)",
        (s.token, s.fetched_at, s.fetched_at),
    )
    if s.work_start_min is not None:
        conn.execute(
            "UPDATE calendar_owners SET work_start_min = ?, work_end_min = ?, work_days = ?"
            " WHERE token = ? AND last_seen_at = ?",
            (s.work_start_min, s.work_end_min, s.work_days, s.token, s.fetched_at),
        )
    if conn.execute(
        "SELECT sync_since FROM calendar_owners WHERE token = ?", (s.token,)
    ).fetchone()[0]:
        return False  # this calendar comes from the sync instead (rebuild_synced)
    prev = conn.execute(
        "SELECT fetched_at FROM calendar_fetches WHERE token = ? AND window_start = ?"
        " AND window_end = ?",
        (s.token, s.window_start, s.window_end),
    ).fetchone()
    if prev and prev[0] >= s.fetched_at:
        return False
    # Blocks spanning the window edge come back in this response too, so it's safe to drop them.
    conn.execute(
        "DELETE FROM calendar_blocks WHERE token = ? AND start_at < ? AND end_at > ?",
        (s.token, s.window_end, s.window_start),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO calendar_blocks (token, start_at, end_at, show_as)"
        " VALUES (?, ?, ?, ?)",
        [(s.token, a, b, kind) for a, b, kind in s.blocks],
    )
    conn.execute(
        "INSERT INTO calendar_fetches (token, window_start, window_end, fetched_at)"
        " VALUES (?, ?, ?, ?) ON CONFLICT (token, window_start, window_end)"
        " DO UPDATE SET fetched_at = excluded.fetched_at",
        (s.token, s.window_start, s.window_end, s.fetched_at),
    )
    return True


def store_event(conn: sqlite3.Connection, a: Appointment) -> bool:
    """Record one synced item (or its deletion) unless we hold a newer version of it."""
    conn.execute(
        "INSERT INTO calendar_owners (token, first_seen_at, last_seen_at, sync_since, synced_at)"
        " VALUES (?, ?, ?, ?, ?) ON CONFLICT (token) DO UPDATE SET"
        " first_seen_at = MIN(first_seen_at, excluded.first_seen_at),"
        " last_seen_at = MAX(last_seen_at, excluded.last_seen_at),"
        " sync_since = MIN(COALESCE(sync_since, excluded.sync_since), excluded.sync_since),"
        " synced_at = MAX(COALESCE(synced_at, ''), excluded.synced_at)",
        (a.token, a.received_at, a.received_at, a.since, a.received_at),
    )
    rec = None
    if a.pattern or a.moved or a.skips:
        rec = json.dumps({"pattern": a.pattern, "skips": a.skips, "moved": _moved(conn, a)})
    before = conn.total_changes
    conn.execute(
        "INSERT INTO calendar_events (token, item_id, received_at, deleted, start_at, end_at, tz,"
        " all_day, show_as, cancelled, recurrence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (token, item_id) DO UPDATE SET received_at = excluded.received_at,"
        " deleted = excluded.deleted, start_at = excluded.start_at, end_at = excluded.end_at,"
        " tz = excluded.tz, all_day = excluded.all_day, show_as = excluded.show_as,"
        " cancelled = excluded.cancelled, recurrence = excluded.recurrence"
        " WHERE excluded.received_at > calendar_events.received_at",
        (
            a.token,
            a.item_id,
            a.received_at,
            int(a.deleted),
            a.start_at,
            a.end_at,
            a.tz,
            int(a.all_day),
            a.show_as,
            int(a.cancelled),
            rec,
        ),
    )
    return conn.total_changes > before


def _moved(conn: sqlite3.Connection, a: Appointment) -> dict:
    """This version's exceptions plus earlier ones it still lists but didn't re-send."""
    prev = conn.execute(
        "SELECT recurrence FROM calendar_events"
        " WHERE token = ? AND item_id = ? AND received_at < ?",
        (a.token, a.item_id, a.received_at),
    ).fetchone()
    zone = ZoneInfo(a.tz or config.get("work_tz"))
    listed = {_ts(x).astimezone(zone).date().isoformat() for x in a.skips}
    kept = (json.loads(prev[0]).get("moved") or {}) if prev and prev[0] else {}
    out = {d: v for d, v in kept.items() if d in listed} | a.moved
    return {d: v for d, v in out.items() if v}


def _dates(p: dict, first: date, until: date) -> list[date]:
    """Local dates a recurrence pattern lands on, from its start through `until` (inclusive)."""
    start = date.fromisoformat(p["start"]) if p.get("start") else first
    end = min(until, date.fromisoformat(p["end"])) if p.get("end") else until
    step, days, out = p.get("interval") or 1, sorted(p.get("days") or [first.isoweekday()]), []
    kind = p.get("type")
    if kind == "daily":
        d = start
        while d <= end:
            out.append(d)
            d += timedelta(days=step)
    elif kind == "weekly":
        week = start - timedelta(days=(start.isoweekday() - p.get("first_day", 7)) % 7)
        order = sorted(days, key=lambda x: (x - p.get("first_day", 7)) % 7)
        while week <= end:
            for wd in order:
                d = week + timedelta(days=(wd - p.get("first_day", 7)) % 7)
                if start <= d <= end:
                    out.append(d)
            week += timedelta(weeks=step)
    elif kind in ("absolute_monthly", "relative_monthly"):
        y, m = start.year, start.month
        while date(y, m, 1) <= end:
            last = calendar.monthrange(y, m)[1]
            if kind == "absolute_monthly":
                d = date(y, m, min(p.get("day_of_month") or start.day, last))
            else:
                hits = [
                    date(y, m, x)
                    for x in range(1, last + 1)
                    if date(y, m, x).isoweekday() == days[0]
                ]
                n = p.get("week_index") or 1
                d = hits[-1] if n >= 5 or n > len(hits) else hits[n - 1]
            if start <= d <= end:
                out.append(d)
            m += step
            y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    else:
        out.append(first)
    return out[: p["count"]] if p.get("count") else out


def occurrences(e: sqlite3.Row | dict, until: date) -> list[tuple[str, str, str]]:
    """(start, end, show_as) for an item, its recurrence expanded through `until` (local date)."""
    a, b = _ts(e["start_at"]), _ts(e["end_at"])
    zone = ZoneInfo(config.get("work_tz") if e["all_day"] or not e["tz"] else e["tz"])
    if e["all_day"]:  # all-day items are floating local dates sent as midnight Z
        a = datetime.combine(a.date(), time(), zone)
        b = datetime.combine(b.date(), time(), zone)
    rec = json.loads(e["recurrence"]) if e["recurrence"] else {}
    p = rec.get("pattern")
    if not p:
        return [(_iso(a), _iso(b), e["show_as"])]
    local, length, skips = a.astimezone(zone), b - a, set(rec.get("skips") or [])
    out = []
    for d in _dates(p, local.date(), until):
        if e["all_day"]:
            s = datetime.combine(d, time(), zone)
            stop = datetime.combine(d + timedelta(days=length.days or 1), time(), zone)
        else:
            s = datetime.combine(d, local.time(), zone)
            stop = s + length
        if _iso(s) not in skips:
            out.append((_iso(s), _iso(stop), e["show_as"]))
    return out + [tuple(x) for x in (rec.get("moved") or {}).values()]


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def rebuild_synced(conn: sqlite3.Connection, today: date | None = None) -> int:
    """Expand synced items into calendar_blocks for each synced owner; returns blocks written.

    A synced calendar's blocks and coverage come only from here: [sync_since, today + horizon).
    """
    hi = datetime.combine((today or date.today()) + SYNC_HORIZON, time(), UTC)
    n = 0
    for o in conn.execute(
        "SELECT token, sync_since, synced_at FROM calendar_owners WHERE sync_since IS NOT NULL"
    ).fetchall():
        lo = _ts(o["sync_since"])
        conn.execute("DELETE FROM calendar_blocks WHERE token = ?", (o["token"],))
        conn.execute("DELETE FROM calendar_fetches WHERE token = ?", (o["token"],))
        conn.execute(
            "INSERT INTO calendar_fetches (token, window_start, window_end, fetched_at)"
            " VALUES (?, ?, ?, ?)",
            (o["token"], o["sync_since"], _iso(hi), o["synced_at"]),
        )
        rows = []
        for e in conn.execute(
            "SELECT * FROM calendar_events WHERE token = ? AND deleted = 0 AND cancelled = 0",
            (o["token"],),
        ):
            rows += [r for r in occurrences(e, hi.date()) if _ts(r[0]) < hi and _ts(r[1]) > lo]
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO calendar_blocks (token, start_at, end_at, show_as)"
            " VALUES (?, ?, ?, ?)",
            [(o["token"], *r) for r in rows],
        )
        n += conn.total_changes - before
    return n


ADD_PAIRING = timedelta(seconds=20)  # Outlook fetches an added calendar within ~5s


def match_adds(conn: sqlite3.Connection, adds: list[str], fetches: list[tuple[str, str]]) -> int:
    """Stamp `added_at` on the calendar fetched right after each add; returns calendars stamped.

    The add's own log redacts the person differently, so the pairing is by time: the token most
    fetched in the 20s after the add. A re-added calendar keeps its latest add time.
    """
    n = 0
    for t in adds:
        lo = _ts(t)
        hits = Counter(tok for at, tok in fetches if lo <= _ts(at) <= lo + ADD_PAIRING)
        if not hits:
            continue
        token = hits.most_common(1)[0][0]
        n += conn.execute(
            "UPDATE calendar_owners SET added_at = ? WHERE token = ?"
            " AND (added_at IS NULL OR added_at < ?)",
            (t, token, t),
        ).rowcount
    return n


def newest_unlinked(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The most recently added calendar that isn't linked to anyone yet."""
    return conn.execute(
        "SELECT token, added_at FROM calendar_owners WHERE person_id IS NULL"
        " AND added_at IS NOT NULL ORDER BY added_at DESC LIMIT 1"
    ).fetchone()


def owners(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Each calendar owner: link, working hours, coverage and the OOO days nearest today."""
    return conn.execute(
        """
        SELECT o.token, p.handle, o.added_at, o.work_start_min, o.work_end_min, o.work_days,
               o.first_seen_at, o.last_seen_at,
               (SELECT MIN(window_start) FROM calendar_fetches f WHERE f.token = o.token) AS lo,
               (SELECT MAX(window_end) FROM calendar_fetches f WHERE f.token = o.token) AS hi,
               (SELECT COUNT(*) FROM calendar_blocks b WHERE b.token = o.token) AS blocks,
               (SELECT group_concat(d, ' ') FROM (
                   SELECT DISTINCT substr(start_at, 1, 10) AS d FROM calendar_blocks b
                   WHERE b.token = o.token AND show_as = 'oof'
                   ORDER BY abs(julianday(d) - julianday('now')) LIMIT 3)) AS recent_oof
        FROM calendar_owners o LEFT JOIN people p ON p.id = o.person_id
        ORDER BY p.handle IS NOT NULL, o.first_seen_at
        """
    ).fetchall()


def _ts(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def merge(spans: list[Span]) -> list[Span]:
    out: list[Span] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def hours(spans: list[Span]) -> float:
    return sum((b - a).total_seconds() for a, b in spans) / 3600


def overlap(xs: list[Span], ys: list[Span]) -> float:
    """Hours two merged (non-overlapping) span lists share."""
    return hours([(max(a, c), min(b, d)) for a, b in xs for c, d in ys if max(a, c) < min(b, d)])


def clip(spans: list[Span], lo: datetime, hi: datetime) -> list[Span]:
    """Spans cut to [lo, hi) and merged; empty ones (start ≥ end) are dropped."""
    return merge([(max(a, lo), min(b, hi)) for a, b in spans if a < b and a < hi and b > lo])


def gaps(spans: list[Span], lo: datetime, hi: datetime) -> list[Span]:
    """The parts of [lo, hi) that no span covers."""
    out, at = [], lo
    for a, b in clip(spans, lo, hi):
        if a > at:
            out.append((at, a))
        at = max(at, b)
    if at < hi:
        out.append((at, hi))
    return out


def focus(free: list[Span], min_h: float) -> float:
    """Hours of free time that come in unbroken blocks of at least `min_h` hours."""
    return hours([(a, b) for a, b in free if b - a >= timedelta(hours=min_h)])


def day_hours(blocks: dict[str, list[Span]], lo: datetime, hi: datetime) -> tuple[float, ...]:
    """(work, ooo, meeting, tentative, focus) hours in [lo, hi). OOO beats busy beats tentative.

    Focus is free time in blocks of at least DEVPERF_FOCUS_MIN_H: busy and OOO break a block;
    tentative and working elsewhere don't (tentative counts as free, elsewhere is still working).
    """
    ooo = clip(blocks.get("oof", []), lo, hi)
    busy = clip(blocks.get("busy", []), lo, hi)
    tent = clip(blocks.get("tentative", []), lo, hi)
    meeting = hours(busy) - overlap(busy, ooo)
    tentative = hours(tent) - overlap(tent, merge(ooo + busy))
    free = gaps(ooo + busy, lo, hi)
    return hours([(lo, hi)]), hours(ooo), meeting, tentative, focus(free, config.get("focus_min_h"))


def export(
    conn: sqlite3.Connection, pid: int, lo: datetime, hi: datetime
) -> tuple[list[sqlite3.Row], list[Span]]:
    """A person's blocks overlapping [lo, hi), and the parts of it no fetched window covers."""
    tokens = [
        t for (t,) in conn.execute("SELECT token FROM calendar_owners WHERE person_id = ?", (pid,))
    ]
    marks = ",".join("?" * len(tokens))
    a, b = lo.strftime("%Y-%m-%dT%H:%M:%SZ"), hi.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        f"SELECT DISTINCT start_at, end_at, show_as FROM calendar_blocks WHERE token IN ({marks})"
        " AND start_at < ? AND end_at > ? ORDER BY start_at, end_at",
        (*tokens, b, a),
    ).fetchall()
    seen = [
        (_ts(f["window_start"]), _ts(f["window_end"]))
        for f in conn.execute(
            f"SELECT window_start, window_end FROM calendar_fetches WHERE token IN ({marks})",
            tokens,
        )
    ]
    return rows, gaps(seen, lo, hi)


ICS_STATUS = {
    "free": "FREE",
    "tentative": "TENTATIVE",
    "busy": "BUSY",
    "oof": "OOF",
    "elsewhere": "WORKINGELSEWHERE",
}
ICS_TITLE = {
    "free": "Free",
    "tentative": "Tentative",
    "busy": "Busy",
    "oof": "Out of office",
    "elsewhere": "Working elsewhere",
}


def write_csv(rows: list[sqlite3.Row], out: TextIO) -> None:
    """start/end in UTC and in DEVPERF_WORK_TZ, show-as and hours; one line per block."""
    zone = ZoneInfo(config.get("work_tz"))
    w = csv.writer(out)
    w.writerow(["start_utc", "end_utc", "start_local", "end_local", "show_as", "hours"])
    for r in rows:
        a, b = _ts(r["start_at"]), _ts(r["end_at"])
        w.writerow(
            [
                r["start_at"],
                r["end_at"],
                a.astimezone(zone).strftime("%Y-%m-%d %H:%M"),
                b.astimezone(zone).strftime("%Y-%m-%d %H:%M"),
                r["show_as"],
                round(hours([(a, b)]), 2),
            ]
        )


def write_ics(rows: list[sqlite3.Row], out: TextIO, name: str) -> None:
    """An iCalendar file Outlook/Google/Apple can import: one event per block, titled by show-as."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    def utc(v: str) -> str:
        return _ts(v).strftime("%Y%m%dT%H%M%SZ")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//devperf//calendar export//EN",
        f"X-WR-CALNAME:{name} free/busy",
    ]
    for r in rows:
        kind = r["show_as"]
        lines += [
            "BEGIN:VEVENT",
            f"UID:{utc(r['start_at'])}-{utc(r['end_at'])}-{kind}@devperf",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{utc(r['start_at'])}",
            f"DTEND:{utc(r['end_at'])}",
            f"SUMMARY:{ICS_TITLE.get(kind, kind)}",
            f"TRANSP:{'TRANSPARENT' if kind in ('free', 'tentative') else 'OPAQUE'}",
            f"X-MICROSOFT-CDO-BUSYSTATUS:{ICS_STATUS.get(kind, 'BUSY')}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    out.write("\r\n".join(lines) + "\r\n")


def rebuild_days(conn: sqlite3.Connection) -> int:
    """Re-derive calendar_days from the blocks for every owner; returns rows written.

    Each day uses the linked person's schedule then (`devperf roster hours`), else the calendar's
    Outlook working hours, else DEVPERF_WORK_HOURS. Focus blocks stop at the working-hours edge.
    """
    zone = ZoneInfo(config.get("work_tz"))
    conn.execute("DELETE FROM calendar_days")
    n = 0
    for o in conn.execute("SELECT * FROM calendar_owners").fetchall():
        fallback = wh.from_outlook(o["work_start_min"], o["work_end_min"], o["work_days"])
        fallback = fallback or wh.default()
        mine = wh.periods(conn, o["person_id"]) if o["person_id"] else []
        windows = merge(
            [
                (_ts(f["window_start"]), _ts(f["window_end"]))
                for f in conn.execute(
                    "SELECT window_start, window_end FROM calendar_fetches WHERE token = ?",
                    (o["token"],),
                )
            ]
        )
        if not windows:
            continue
        blocks: dict[str, list[Span]] = {}
        for b in conn.execute(
            "SELECT start_at, end_at, show_as FROM calendar_blocks WHERE token = ?", (o["token"],)
        ):
            blocks.setdefault(b["show_as"], []).append((_ts(b["start_at"]), _ts(b["end_at"])))
        rows = []
        day: date = windows[0][0].astimezone(zone).date()
        last = windows[-1][1].astimezone(zone).date()
        while day <= last:
            week = wh.on(mine, day.isoformat()) or fallback
            if day.isoweekday() in week:
                start_min, end_min = week[day.isoweekday()]
                midnight = datetime.combine(day, time(), tzinfo=zone)
                lo = (midnight + timedelta(minutes=start_min)).astimezone(UTC)
                hi = (midnight + timedelta(minutes=end_min)).astimezone(UTC)
                if any(a <= lo and hi <= b for a, b in windows):
                    rows.append((o["token"], day.isoformat(), *day_hours(blocks, lo, hi)))
            day += timedelta(days=1)
        conn.executemany(
            "INSERT INTO calendar_days (token, day, work_h, ooo_h, meeting_h, tentative_h,"
            " focus_h) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        n += len(rows)
    return n
