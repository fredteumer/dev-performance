"""🌴 Outlook for Mac free/busy from its local service logs (see docs/outlook-calendar.md).

Read-only. Yields one `Schedule` per GetSchedule response (anyone's free/busy) and one
`Appointment` per item in a SyncAppointmentHeader response (your own calendar's delta sync),
carrying only owner tokens, times, show-as, recurrence and working hours. Subjects, locations and
attendees are never read.
"""

import gzip
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from devperf import config

FILE_RE = re.compile(r"_dc03_\w+\.GetSchedule\.(\d+)\.(req|res)\.xmlgz$")
SYNC_RE = re.compile(r"_dc03_\w+\.SyncAppointmentHeader\.(\d+)\.(req|res)\.xmlgz$")
TOKEN_RE = re.compile(r"pii:([0-9A-Fa-f]+)")
SHOW_AS = {"0": "free", "1": "tentative", "2": "busy", "3": "oof", "4": "elsewhere"}
WEEKDAYS = {
    "Monday": 1,
    "Tuesday": 2,
    "Wednesday": 3,
    "Thursday": 4,
    "Friday": 5,
    "Saturday": 6,
    "Sunday": 7,
}

# Exchange's time zone names → IANA; anything else falls back to DEVPERF_WORK_TZ.
WINDOWS_TZ = {
    "UTC": "UTC",
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "US Mountain Standard Time": "America/Phoenix",
    "Pacific Standard Time": "America/Los_Angeles",
    "GMT Standard Time": "Europe/London",
    "India Standard Time": "Asia/Kolkata",
}
PATTERNS = {
    "Daily": "daily",
    "Weekly": "weekly",
    "AbsoluteMonthly": "absolute_monthly",
    "RelativeMonthly": "relative_monthly",
}


@dataclass
class Appointment:
    """One item from your own calendar's sync. `deleted` items carry only their id."""

    token: str
    item_id: str
    received_at: str
    since: str  # the sync's window start; Outlook syncs everything from here on
    deleted: bool = False
    start_at: str | None = None
    end_at: str | None = None
    tz: str | None = None  # IANA
    all_day: bool = False
    show_as: str = "busy"
    cancelled: bool = False
    pattern: dict | None = None  # recurring series only
    skips: list[str] = field(default_factory=list)  # UTC starts of moved/cancelled occurrences
    # Changed occurrences by original local date; None = cancelled. A newer version of a series
    # lists every exception's original start but only re-sends the ones that changed.
    moved: dict[str, tuple[str, str, str] | None] = field(default_factory=dict)


@dataclass
class Schedule:
    token: str
    fetched_at: str
    window_start: str
    window_end: str
    work_start_min: int | None = None
    work_end_min: int | None = None
    work_days: str | None = None
    blocks: list[tuple[str, str, str]] = field(default_factory=list)  # (start, end, show_as)


def utc(ts: str) -> str:
    """'2026-11-19T19:00:00.000Z' → '2026-11-19T19:00:00Z'."""
    return ts.strip()[:19] + "Z"


def token(value: str) -> str | None:
    m = TOKEN_RE.search(value or "")
    return m.group(1).upper() if m else None


def show_as(value: str) -> str:
    """'Oof (3)' → 'oof'; unknown kinds become 'other'."""
    m = re.search(r"\((\d+)\)", value or "")
    return SHOW_AS.get(m.group(1), "other") if m else "other"


def _text(el: ET.Element | None, tag: str) -> str:
    found = el.find(tag) if el is not None else None
    return (found.text or "").strip() if found is not None else ""


def parse(req: bytes, res: bytes) -> list[Schedule]:
    """One GetSchedule request/response pair → a Schedule per owner in the response."""
    q = ET.fromstring(req).find("GetSchedule")
    r = ET.fromstring(res)
    body = r.find("GetSchedule")
    if q is None or body is None or _text(r, "StatusCode") != "Success":
        return []
    start, end = _text(q, "StartTime"), _text(q, "EndTime")
    fetched = _text(r, "ReceiveTime") or _text(r, "LogTime")
    if not (start and end and fetched):
        return []
    out = []
    for fb in body.iter("FreeBusyResponses"):
        owner = token(_text(fb, "SmtpAddress"))
        if not owner:
            continue
        s = Schedule(owner, utc(fetched), utc(start), utc(end))
        for ev in fb.findall("CalendarEvents"):
            a, b = _text(ev, "StartTime"), _text(ev, "EndTime")
            if a and b:
                s.blocks.append((utc(a), utc(b), show_as(_text(ev, "BusyType"))))
        wh = fb.find("WorkHours")
        if wh is not None and _text(wh, "StartTimeInMinutes"):
            s.work_start_min = int(_text(wh, "StartTimeInMinutes"))
            s.work_end_min = int(_text(wh, "EndTimeInMinutes"))
            days = sorted(
                WEEKDAYS[d.text.split()[0]]
                for d in wh.findall("DaysOfWeekCollection")
                if d.text and d.text.split()[0] in WEEKDAYS
            )
            s.work_days = "".join(map(str, days)) or None
        out.append(s)
    return out


def _num(value: str) -> int:
    """'Tuesday (4)' → 4; '20 (20)' → 20."""
    m = re.search(r"\((\d+)\)", value or "")
    return int(m.group(1)) if m else 0


def _pattern(p: ET.Element) -> dict:
    bits = _num(_text(p, "DaysOfWeek"))  # Sunday 1, Monday 2, … Saturday 64
    first = _text(p, "FirstDayOfWeek").split(" ")[0]
    return {
        "type": PATTERNS.get(_text(p, "PatternType").split(" ")[0], "other"),
        "interval": int(_text(p, "Interval") or 1),
        "days": [7 if b == 0 else b for b in range(7) if bits & (1 << b)],  # ISO weekdays
        "week_index": int(_text(p, "WeekIndex") or 0) or None,  # 1–4, 5 = last
        "day_of_month": int(_text(p, "DayOfMonth") or 0) or None,
        "first_day": WEEKDAYS.get(first, 7),
        "start": _text(p, "StartDate")[:10],
        "end": _text(p, "EndDate")[:10] or None,
        "count": int(_text(p, "NumberOfOccurrences") or 0) or None,
    }


def _original_date(imm_id: str, fallback: str) -> str:
    """An exception's ImmId embeds its original date as .NET ticks (hex chars 12–28)."""
    try:
        ticks = int(imm_id[12:28], 16)
        return (datetime(1, 1, 1) + timedelta(microseconds=ticks // 10)).date().isoformat()
    except (ValueError, OverflowError):
        return fallback[:10]


def _appointment(h: ET.Element, owner: str, received: str, since: str) -> Appointment | None:
    v = h.find("ViewItem")
    if v is None or not _text(v, "ImmId") or not _text(v, "StartTime"):
        return None
    a = Appointment(
        owner,
        _text(v, "ImmId"),
        received,
        since,
        start_at=utc(_text(v, "StartTime")),
        end_at=utc(_text(v, "EndTime")),
        tz=WINDOWS_TZ.get(_text(v, "StartTimeZoneId")),
        all_day=_text(v, "IsAllDay") == "1",
        show_as=show_as(_text(v, "FreeBusyStatus")),
        cancelled=_text(v, "IsCancelled") == "1",
    )
    p = v.find("Pattern")
    if p is not None:
        a.pattern = _pattern(p)
    for tag in (
        "ExceptionalOccurrenceOriginalStartDates_Substrate",
        "CancelledOccurrenceStartDates_Substrate",
    ):
        a.skips += [utc(d.text) for d in h.findall(tag) if d.text]
    for x in h.findall("ExceptionalOccurrence"):
        if not _text(x, "StartTime"):
            continue
        start = utc(_text(x, "StartTime"))
        a.moved[_original_date(_text(x, "ImmId"), start)] = (
            None
            if _text(x, "IsCancelled") == "1"
            else (start, utc(_text(x, "EndTime")), show_as(_text(x, "FreeBusyStatus")))
        )
    return a


def parse_sync(req: bytes, res: bytes) -> list[Appointment]:
    """One SyncAppointmentHeader request/response pair → its changed and deleted items."""
    q = ET.fromstring(req)
    r = ET.fromstring(res)
    body = r.find("SyncAppointmentHeader")
    owner = token(_text(q, "Username"))
    since = _text(q.find("SyncAppointmentHeader"), "StartTime")
    received = _text(r, "ReceiveTime") or _text(r, "LogTime")
    if body is None or not (owner and since and received) or _text(r, "StatusCode") != "Success":
        return []
    received, since = utc(received), utc(since)
    out = [
        a
        for h in body.findall("AppointmentHeader")
        if (a := _appointment(h, owner, received, since))
    ]
    out += [
        Appointment(owner, d.text.strip(), received, since, deleted=True)
        for d in body.findall("DeletedAppointmentId")
        if d.text
    ]
    return out


def _read(path: Path) -> bytes:
    with gzip.open(path) as f:
        return f.read()


def _pairs(root: Path, command: str, pattern: re.Pattern) -> Iterator[tuple[bytes, bytes]]:
    """(request, response) bytes for each logged call; half-rotated pairs are skipped."""
    pairs: dict[tuple[Path, str], dict[str, Path]] = {}
    for p in root.glob(f"OutlookServiceApiLogs_*/*{command}*.xmlgz"):
        if m := pattern.search(p.name):
            pairs.setdefault((p.parent, m.group(1)), {})[m.group(2)] = p
    for files in pairs.values():
        if "req" in files and "res" in files:
            try:
                yield _read(files["req"]), _read(files["res"])
            except (OSError, EOFError):
                continue


def iter_schedules(root: Path | None = None) -> Iterator[Schedule]:
    """Every GetSchedule response under the Osa log folder, oldest fetch first."""
    found: list[Schedule] = []
    for req, res in _pairs(root or config.outlook_logs(), "GetSchedule", FILE_RE):
        try:
            found += parse(req, res)
        except ET.ParseError:
            continue
    yield from sorted(found, key=lambda s: s.fetched_at)


def iter_calendar_adds(root: Path | None = None) -> list[str]:
    """UTC times you added someone's calendar (successful AddSharedCalendarBySmtp calls)."""
    out = []
    for p in (root or config.outlook_logs()).glob(
        "OutlookServiceApiLogs_*/*AddSharedCalendarBySmtp*.res.xmlgz"
    ):
        try:
            r = ET.fromstring(_read(p))
        except (OSError, EOFError, ET.ParseError):
            continue
        if _text(r, "StatusCode") == "Success" and _text(r, "ReceiveTime"):
            out.append(utc(_text(r, "ReceiveTime")))
    return sorted(out)


def iter_appointments(root: Path | None = None) -> Iterator[Appointment]:
    """Every item from your own calendar's sync responses, oldest first."""
    found: list[Appointment] = []
    for req, res in _pairs(root or config.outlook_logs(), "SyncAppointmentHeader", SYNC_RE):
        try:
            found += parse_sync(req, res)
        except ET.ParseError:
            continue
    yield from sorted(found, key=lambda a: a.received_at)
