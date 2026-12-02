"""🌴 Weekly working-hours schedules, e.g. 'mon-thu 08:00-17:00, fri 08:00-12:00'.

A person's schedule (`devperf roster hours`, dated history in `person_hours`) beats their calendar's
Outlook setting, which beats `DEVPERF_WORK_HOURS`. Scheduled hours are the denominator for calendar
shares and 🌴 availability.
"""

import re
import sqlite3
from datetime import date

from devperf import config

Week = dict[int, tuple[int, int]]  # ISO weekday (1 = Mon) → (start, end) in local minutes
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
SPAN_RE = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$")
FAR = "9999-12-31"


def parse_span(spec: str) -> tuple[int, int]:
    """'09:30-18:30' → (570, 1110)."""
    m = SPAN_RE.match(spec.strip())
    if not m:
        raise ValueError(f"working hours look like 09:00-17:00, got {spec!r}")
    a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    if not 0 <= a < b <= 24 * 60:
        raise ValueError(f"working hours must start before they end, within a day: {spec!r}")
    return a, b


def _days(spec: str) -> list[int]:
    lo, _, hi = spec.lower().partition("-")
    if lo not in DAYS or (hi and hi not in DAYS):
        raise ValueError(f"days look like mon, fri or mon-thu, got {spec!r}")
    a, b = DAYS.index(lo) + 1, DAYS.index(hi or lo) + 1
    if b < a:
        raise ValueError(f"day range runs backwards: {spec!r}")
    return list(range(a, b + 1))


def parse(spec: str) -> Week:
    """'09:30-18:30' (Mon–Fri) or 'mon-thu 08:00-17:00, fri 08:00-12:00'. Unlisted days are off."""
    week: Week = {}
    for part in filter(None, (p.strip() for p in re.split(r"[,;]", spec))):
        words = part.split()
        if len(words) == 1:
            days, span = list(range(1, 6)), words[0]
        elif len(words) == 2:
            days, span = _days(words[0]), words[1]
        else:
            raise ValueError(f"each part is [DAYS] HH:MM-HH:MM, got {part!r}")
        for d in days:
            if d in week:
                raise ValueError(f"{DAYS[d - 1]} is listed twice in {spec!r}")
            week[d] = parse_span(span)
    if not week:
        raise ValueError("give at least one day of working hours")
    return week


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def fmt(week: Week) -> str:
    """Canonical text: consecutive days with the same hours are grouped."""
    parts: list[tuple[int, int, tuple[int, int]]] = []
    for d in sorted(week):
        if parts and parts[-1][1] == d - 1 and parts[-1][2] == week[d]:
            parts[-1] = (parts[-1][0], d, week[d])
        else:
            parts.append((d, d, week[d]))
    return ", ".join(
        f"{DAYS[a - 1]}{'' if a == b else '-' + DAYS[b - 1]} {_hhmm(s)}-{_hhmm(e)}"
        for a, b, (s, e) in parts
    )


def weekly_h(week: Week) -> float:
    return sum(e - s for s, e in week.values()) / 60


def day_h(week: Week, day: str) -> float:
    s, e = week.get(date.fromisoformat(day).isoweekday(), (0, 0))
    return (e - s) / 60


def default() -> Week:
    return parse(config.get("work_hours"))


def from_outlook(start: int | None, end: int | None, days: str | None) -> Week | None:
    if start is None or end is None or end <= start:
        return None
    return {int(d): (start, end) for d in (days or "12345")}


def periods(conn: sqlite3.Connection, pid: int) -> list[tuple[str, str, Week]]:
    """A person's dated schedules: (from, to, week), `to` exclusive."""
    return [
        (r["effective_from"], r["effective_to"] or FAR, parse(r["schedule"]))
        for r in conn.execute(
            "SELECT schedule, effective_from, effective_to FROM person_hours"
            " WHERE person_id = ? ORDER BY effective_from",
            (pid,),
        )
    ]


def on(spans: list[tuple[str, str, Week]], day: str) -> Week | None:
    return next((w for f, t, w in spans if f <= day < t), None)
