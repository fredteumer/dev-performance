import io
from datetime import UTC, datetime
from pathlib import Path

import pytest

from devperf import db
from devperf import roster as r
from devperf import workhours as wh
from devperf.ingest import calendar as cal
from devperf.sources import outlook

OWNER = "pii:0123456789ABCDEF;ud"
TWO = "pii:00000000000000B2;ud"  # a second calendar for the same person


@pytest.fixture(autouse=True)
def eastern_zone(monkeypatch):
    """🌴 These fixtures' UTC times are written for working hours in a US Eastern zone, across its
    daylight-saving change, so the calendar tests pin that zone (conftest's default is another)."""
    monkeypatch.setenv("DEVPERF_WORK_TZ", "America/New_York")


def req(start: str, end: str) -> bytes:
    return (
        f"<request><GetSchedule><StartTime>{start}T00:00:00.000Z</StartTime>"
        f"<EndTime>{end}T00:00:00.000Z</EndTime><Attendees>pii:0123456789ABCDEF</Attendees>"
        "</GetSchedule></request>"
    ).encode()


def res(fetched: str, *events: tuple[str, str, str], owner: str = OWNER) -> bytes:
    evs = "".join(
        f"<CalendarEvents><StartTime>{a}.000Z</StartTime><EndTime>{b}.000Z</EndTime>"
        f"<TimeZone>pii:61F1</TimeZone><EventLocation /><EventSubject /><BusyType>{t}</BusyType>"
        "</CalendarEvents>"
        for a, b, t in events
    )
    return (
        f"<response><ReceiveTime>{fetched}.000Z</ReceiveTime><StatusCode>Success</StatusCode>"
        f"<GetSchedule><FreeBusyResponses><MergedFreeBusy /><SmtpAddress>{owner}</SmtpAddress>{evs}"
        "<WorkHours><StartTimeInMinutes>480</StartTimeInMinutes>"
        "<EndTimeInMinutes>1020</EndTimeInMinutes>"
        "<DaysOfWeekCollection>Monday (2)</DaysOfWeekCollection>"
        "<DaysOfWeekCollection>Thursday (16)</DaysOfWeekCollection>"
        "<WorkingHoursTimeZoneId>pii:9D33</WorkingHoursTimeZoneId></WorkHours>"
        "</FreeBusyResponses></GetSchedule></response>"
    ).encode()


# Thursday 2026-11-19, 8–17 ET = 13:00–22:00Z: busy 13:00–19:30 runs into OOO 19:00–22:00.
NOV = req("2026-11-01", "2026-12-01")
BUSY = ("2026-11-19T13:00:00", "2026-11-19T19:30:00", "Busy (2)")
OOF = ("2026-11-19T19:00:00", "2026-11-19T22:00:00", "Oof (3)")
TENT = ("2026-11-19T12:00:00", "2026-11-19T14:00:00", "Tentative (1)")


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    c.execute("INSERT INTO people (id, handle, name, created_at) VALUES (1, 'rd', 'R', 'x')")
    return c


def test_parse_keeps_owner_window_times_show_as_and_working_hours():
    [s] = outlook.parse(NOV, res("2026-11-20T20:40:39", BUSY, OOF))
    assert (s.token, s.window_start, s.fetched_at) == (
        "0123456789ABCDEF",
        "2026-11-01T00:00:00Z",
        "2026-11-20T20:40:39Z",
    )
    assert s.blocks[1] == ("2026-11-19T19:00:00Z", "2026-11-19T22:00:00Z", "oof")
    assert (s.work_start_min, s.work_end_min, s.work_days) == (480, 1020, "14")


def test_newer_fetch_replaces_a_window_and_older_ones_are_ignored(conn):
    first = outlook.parse(NOV, res("2026-11-18T10:00:00", BUSY))[0]
    moved = outlook.parse(NOV, res("2026-11-20T10:00:00", OOF))[0]
    assert cal.store(conn, first) and cal.store(conn, moved)
    assert not cal.store(conn, first)  # re-reading an older log changes nothing
    kinds = [b[0] for b in conn.execute("SELECT show_as FROM calendar_blocks")]
    assert kinds == ["oof"]


def test_day_hours_count_overlaps_once_with_ooo_over_busy_over_tentative(conn):
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", BUSY, OOF, TENT))[0])
    assert cal.rebuild_days(conn) == 9  # 5 Mondays + 4 Thursdays in Nov (work days "14")
    day = conn.execute("SELECT * FROM calendar_days WHERE day = '2026-11-19'").fetchone()
    # 8–17 = 9h; OOO 3h; busy 6h outside OOO; tentative 12–14Z overlaps busy from 13:00
    assert (day["work_h"], day["ooo_h"], day["meeting_h"]) == (9, 3, 6)
    assert day["tentative_h"] == 0  # the part inside working hours is all under busy


def test_calendar_links_by_unique_prefix_and_history_follows(conn):
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", OOF))[0])
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", OOF, owner="pii:01C0;ud"))[0])
    with pytest.raises(r.RosterError):
        r.calendar_token(conn, "01")  # ambiguous
    r.link_calendar(conn, 1, r.calendar_token(conn, "0123"))
    assert [o["handle"] for o in cal.owners(conn)] == [None, "rd"]


def test_calendar_ooo_and_override_feed_m_calendar_and_availability(conn):
    from devperf import metrics

    conn.execute(
        "INSERT INTO person_status (person_id, status, effective_from)"
        " VALUES (1, 'active', '2026-01-01')"
    )
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", BUSY, OOF))[0])
    cal.rebuild_days(conn)
    assert metrics.availability(conn, ["rd"], "2026-11-19", "2026-11-20") == {"rd": 1.0}  # unlinked
    r.link_calendar(conn, 1, "0123456789ABCDEF")
    day = conn.execute("SELECT * FROM m_calendar WHERE at = '2026-11-19'").fetchone()
    assert (day["work_h"], day["ooo_h"], day["meeting_h"], day["free_h"]) == (9, 3, 6, 0)
    # hours-weighted: Thu 6 of 9h available; Fri has no calendar row, so DEVPERF_WORK_HOURS' 8h
    assert metrics.availability(conn, ["rd"], "2026-11-19", "2026-11-21") == {
        "rd": pytest.approx(14 / 17)
    }
    # the person's own schedule beats Outlook's: Fri becomes a 4h calendar day (all free)
    r.set_period(
        conn, "person_hours", 1, {"schedule": "mon-thu 08:00-17:00, fri 08:00-12:00"}, "2026-01-01"
    )
    cal.rebuild_days(conn)
    assert metrics.availability(conn, ["rd"], "2026-11-19", "2026-11-21") == {
        "rd": pytest.approx(10 / 13)
    }
    r.set_period(conn, "person_hours", 1, {"schedule": "thu 15:00-18:00"}, "2026-01-01")
    cal.rebuild_days(conn)  # 15–18 ET = 20:00–23:00Z: all OOO until 22:00, then free
    days = conn.execute("SELECT * FROM m_calendar").fetchall()
    assert [
        (d["at"], d["work_h"], d["ooo_h"], d["free_h"]) for d in days if d["at"] >= "2026-11-19"
    ][:2] == [
        ("2026-11-19", 3, 2, 1),
        ("2026-11-26", 3, 0, 3),
    ]


def test_schedule_parse_and_canonical_text():
    w = wh.parse("Mon-Thu 08:00-17:00; fri 8:00-12:00")
    assert wh.fmt(w) == "mon-thu 08:00-17:00, fri 08:00-12:00"
    assert (
        wh.weekly_h(w) == 40 and wh.day_h(w, "2026-11-20") == 4 and wh.day_h(w, "2026-11-21") == 0
    )
    assert wh.fmt(wh.parse("09:30-18:30")) == "mon-fri 09:30-18:30"
    for bad in (
        "fri 9-5",
        "fri-mon 09:00-17:00",
        "09:00-17:00, mon 08:00-12:00",
        "xyz 09:00-17:00",
    ):
        with pytest.raises(ValueError):
            wh.parse(bad)


def test_calendar_report_splits_hours_and_counts_units_on_covered_days(conn):
    from devperf import metrics

    conn.executescript(
        """
        INSERT INTO repos (id, source, org, name, full_name, external_id, first_seen_at,
                           last_seen_at) VALUES (1, 'gh', 'o', 'r', 'o/r', 'R1', 'x', 'x');
        INSERT INTO identities (id, person_id, source, external_id, is_bot)
        VALUES (11, 1, 'gh', 'rd', 0);
        INSERT INTO commits (source, repo_id, sha, author_id, authored_at) VALUES
            ('gh', 1, 'a', 11, '2026-11-19T15:00:00Z'),
            ('gh', 1, 'b', 11, '2026-11-20T15:00:00Z');  -- Friday: not a work day, no row
        """
    )
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", BUSY))[0])
    r.link_calendar(conn, 1, "0123456789ABCDEF")
    cal.rebuild_days(conn)
    f = metrics.Filters(since="2026-11-19", until="2026-11-21")
    [row] = metrics.calendar(conn, f, "total", "person").rows
    # work 9 · meeting 6.5 · OOO 0 · free 2.5 (one block, so all focus) · 1 commit → 16 per 40h
    assert row[2:] == [
        1,
        1,
        9,
        6.5,
        pytest.approx(6.5 / 9),
        0,
        0,
        2.5,
        pytest.approx(2.5 / 9),
        2.5,
        pytest.approx(2.5 / 9),
        1,
        16,
    ]
    from devperf import person

    line = next(x for x in person.summary(person.profile(conn, "rd", f, "day")) if "🌴" in x)
    assert "free 28% · focus 2.5h · 1 units" in line


def _focus_day(conn, *blocks: tuple[str, str, str], day: str = "2026-11-19") -> float:
    """Focus hours on a Thursday (8–17 ET) with these blocks; times are local ET in November."""
    utc = [(f"{day}T{a}:00", f"{day}T{b}:00", t) for a, b, t in blocks]
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", *utc))[0])
    cal.rebuild_days(conn)
    return conn.execute("SELECT focus_h FROM calendar_days WHERE day = ?", (day,)).fetchone()[0]


@pytest.mark.parametrize(
    ("blocks", "focus"),
    [
        ([], 9),  # 13:00–22:00Z, one 9h block
        # meetings split the day: 8–10 free (2h), 10–11 busy, 11–12:59 (1h59) free, 12:59–17 busy
        ([("15:00", "16:00", "Busy (2)"), ("17:59", "22:00", "Busy (2)")], 2),
        # OOO breaks a block too: 8–9:30 (1.5h) · OOO · 11–17 (6h)
        ([("14:30", "16:00", "Oof (3)")], 6),
        # tentative and working elsewhere don't: still one 9h block
        ([("14:00", "16:00", "Tentative (1)"), ("13:00", "22:00", "WorkingElsewhere (4)")], 9),
        # a meeting 6:00–9:00 ET leaves 9–17 (8h); one 16:00–19:00 ET leaves 8–16 (8h)
        ([("11:00", "14:00", "Busy (2)")], 8),
        ([("21:00", "23:59", "Busy (2)")], 8),
        # free 7:00–10:00 ET is a 3h block, but only 8–10 (2h) is in working hours: still focus;
        # free 15:01–18:00 ET is 2h59, of which 15:01–17 (1h59) is in hours: not focus
        ([("15:00", "20:01", "Busy (2)")], 2),
        # a zero-length busy block (start == end) doesn't split 8–11 (3h) in two
        ([("16:00", "22:00", "Busy (2)"), ("14:30", "14:30", "Busy (2)")], 3),
    ],
)
def test_focus_is_free_time_in_blocks_of_two_hours_within_working_hours(conn, blocks, focus):
    assert _focus_day(conn, *blocks) == pytest.approx(focus)


def test_focus_threshold_comes_from_config(conn, monkeypatch):

    monkeypatch.setenv("DEVPERF_FOCUS_MIN_H", "1.5")
    assert _focus_day(conn, ("14:30", "16:00", "Oof (3)")) == pytest.approx(7.5)


def test_focus_follows_local_working_hours_across_dst_and_days(conn):
    # Thursdays 8–17 local: 12:00–21:00Z on Oct 29 (EDT), 13:00–22:00Z on Nov 5 (EST)
    busy = [
        ("2026-10-29T15:00:00", "2026-10-29T16:00:00", "Busy (2)"),  # EDT 11–12: 3h + 5h
        ("2026-11-05T15:00:00", "2026-11-05T16:00:00", "Busy (2)"),  # EST 10–11: 2h + 6h
        ("2026-11-05T20:30:00", "2026-11-09T14:30:00", "Busy (2)"),  # Thu 15:30 → Mon 9:30
    ]
    cal.store(
        conn, outlook.parse(req("2026-10-01", "2026-12-01"), res("2026-11-20T10:00:00", *busy))[0]
    )
    cal.rebuild_days(conn)
    got = dict(conn.execute("SELECT day, focus_h FROM calendar_days").fetchall())
    # Nov 5: 8–10 (2h) counts, 11–15:30 (4.5h) counts; Mon Nov 9 9:30–17 (7.5h) counts
    assert (got["2026-10-29"], got["2026-11-05"], got["2026-11-09"]) == (8, 6.5, 7.5)
    r.link_calendar(conn, 1, "0123456789ABCDEF")
    days = conn.execute("SELECT at, free_h, focus_h FROM m_calendar").fetchall()
    assert all(d["focus_h"] <= d["free_h"] for d in days)


@pytest.mark.parametrize(
    ("a", "b", "focus"),
    [
        # B is free only 9:30–11 (1.5h), so the day's free is 1.5h: no 2h+ block → 0, not 1.5
        ([], [("13:00", "14:30", "Busy (2)"), ("16:00", "22:00", "Busy (2)")], 0),
        # A OOO 8–11 and B busy 14–17 each leave 6h of focus, but only 3h free together → 0
        ([("13:00", "16:00", "Oof (3)")], [("19:00", "22:00", "Busy (2)")], 0),
        # B busy 15–17 leaves 8–15 (7h) of focus, which fits in the day's 7h free
        ([], [("20:00", "22:00", "Busy (2)")], 7),
    ],
)
def test_two_calendars_on_a_day_give_one_calendars_focus_within_free(conn, a, b, focus):
    def blocks(xs):
        return [(f"2026-11-19T{x}:00", f"2026-11-19T{y}:00", t) for x, y, t in xs]

    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", *blocks(a)))[0])
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", *blocks(b), owner=TWO))[0])
    r.link_calendar(conn, 1, "0123456789ABCDEF")
    r.link_calendar(conn, 1, "00000000000000B2")
    cal.rebuild_days(conn)
    day = conn.execute("SELECT * FROM m_calendar WHERE at = '2026-11-19'").fetchone()
    assert day["focus_h"] == pytest.approx(focus) and day["focus_h"] <= day["free_h"]


def test_focus_is_unknown_until_days_are_re_derived(conn):
    from devperf import metrics

    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", BUSY))[0])
    r.link_calendar(conn, 1, "0123456789ABCDEF")
    cal.rebuild_days(conn)
    conn.execute("UPDATE calendar_days SET focus_h = NULL")  # as left by migration 0016
    f = metrics.Filters(since="2026-11-19", until="2026-11-20")
    [row] = metrics.calendar(conn, f, "total", "person").rows
    assert row[11:13] == [None, None]


def test_export_returns_blocks_in_range_and_the_days_no_fetch_covers(conn):
    cal.store(conn, outlook.parse(NOV, res("2026-11-20T10:00:00", BUSY, OOF))[0])
    r.link_calendar(conn, 1, "0123456789ABCDEF")
    lo, hi = datetime(2026, 11, 19, tzinfo=UTC), datetime(2026, 12, 3, tzinfo=UTC)
    rows, gaps = cal.export(conn, 1, lo, hi)
    assert [x["show_as"] for x in rows] == ["busy", "oof"]
    assert gaps == [(datetime(2026, 12, 1, tzinfo=UTC), hi)]
    out = io.StringIO()
    cal.write_ics(rows, out, "rd")
    assert out.getvalue().count("BEGIN:VEVENT") == 2 and "BUSYSTATUS:OOF" in out.getvalue()


ME = "pii:FEDCBA9876543210;ud"
SERIES = "0009002E00000000001D8403SERIES0000"
# .NET ticks for 2026-11-23 embedded in an exception's ImmId (hex chars 12–28)
EXC = "00090139000808DF48F4B7A280002E00SERIES000010"


def sync_req() -> bytes:
    return (
        f"<request><Username>{ME}</Username><SyncAppointmentHeader>"
        "<StartTime>2026-11-01T00:00:00.000Z</StartTime></SyncAppointmentHeader></request>"
    ).encode()


def sync_res(at: str, *items: str) -> bytes:
    return (
        f"<response><ReceiveTime>{at}.000Z</ReceiveTime><StatusCode>Success</StatusCode>"
        f"<SyncAppointmentHeader>{''.join(items)}</SyncAppointmentHeader></response>"
    ).encode()


def item(imm: str, start: str, end: str, fb: str = "Busy (2)", extra: str = "", **kw) -> str:
    pattern = kw.get("pattern", "")
    return (
        f"<AppointmentHeader><ViewItem><StartTime>{start}.000Z</StartTime>"
        "<StartTimeZoneId>Eastern Standard Time</StartTimeZoneId>"
        f"<EndTime>{end}.000Z</EndTime><ImmId>{imm}</ImmId><Title>pii:X</Title>{pattern}"
        f"<IsAllDay>{kw.get('all_day', 0)}</IsAllDay><FreeBusyStatus>{fb}</FreeBusyStatus>"
        f"<IsCancelled>0</IsCancelled></ViewItem>{extra}</AppointmentHeader>"
    )


# Every other Monday 11:00–11:30 ET from Nov 9; the Nov 23 one moved to 13:00.
BIWEEKLY = (
    "<Pattern><PatternType>Weekly (1)</PatternType><StartDate>2026-11-09T00:00:00.000Z</StartDate>"
    "<Interval>2</Interval><DaysOfWeek>Monday (2)</DaysOfWeek>"
    "<FirstDayOfWeek>Sunday (0)</FirstDayOfWeek></Pattern>"
)
MOVED = (
    "<ExceptionalOccurrenceOriginalStartDates_Substrate>2026-11-23T16:00:00.000Z"
    "</ExceptionalOccurrenceOriginalStartDates_Substrate>"
)
MOVED_BODY = (
    f"<ExceptionalOccurrence><StartTime>2026-11-23T18:00:00.000Z</StartTime>"
    f"<EndTime>2026-11-23T18:30:00.000Z</EndTime><ImmId>{EXC}</ImmId>"
    "<FreeBusyStatus>Busy (2)</FreeBusyStatus><IsCancelled>0</IsCancelled></ExceptionalOccurrence>"
)


def own_blocks(conn) -> list[tuple]:
    cal.rebuild_synced(conn, today=datetime(2026, 11, 1).date())
    return conn.execute(
        "SELECT start_at, show_as FROM calendar_blocks WHERE start_at < '2026-12-08' ORDER BY 1"
    ).fetchall()


def test_sync_expands_series_and_keeps_moved_occurrence_a_newer_version_omits(conn):
    first = sync_res(
        "2026-11-13T10:00:00",
        item(
            SERIES,
            "2026-11-09T16:00:00",
            "2026-11-09T16:30:00",
            pattern=BIWEEKLY,
            extra=MOVED_BODY + MOVED,
        ),
        item("ooo", "2026-11-26T00:00:00", "2026-11-28T00:00:00", "Oof (3)", all_day=1),
        item("gone", "2026-11-10T15:00:00", "2026-11-10T16:00:00"),
    )
    # Later: the series is re-sent listing the exception without its body; "gone" is deleted.
    later = sync_res(
        "2026-11-20T10:00:00",
        item(SERIES, "2026-11-09T16:00:00", "2026-11-09T16:30:00", pattern=BIWEEKLY, extra=MOVED),
        "<DeletedAppointmentId>gone</DeletedAppointmentId>",
    )
    for res_ in (first, later):
        for a in outlook.parse_sync(sync_req(), res_):
            cal.store_event(conn, a)
    assert [tuple(x) for x in own_blocks(conn)] == [
        ("2026-11-09T16:00:00Z", "busy"),
        ("2026-11-23T18:00:00Z", "busy"),  # moved, not dropped
        ("2026-11-26T05:00:00Z", "oof"),  # all-day: local midnight ET
        ("2026-12-07T16:00:00Z", "busy"),
    ]
    # Free/busy for a synced calendar is ignored; the sync is newer and complete.
    s = outlook.parse(NOV, res("2026-11-21T10:00:00", BUSY, owner=ME))[0]
    assert not cal.store(conn, s)


def test_an_add_stamps_the_calendar_fetched_right_after_it_and_it_becomes_newest_unlinked(conn):
    for token in ("AAAA", "BBBB"):
        conn.execute(
            "INSERT INTO calendar_owners (token, first_seen_at, last_seen_at) VALUES (?, 'x', 'x')",
            (token,),
        )
    fetches = [("2026-11-21T19:03:20Z", "AAAA")]  # before the add: a meeting lookup
    fetches += [(f"2026-11-21T19:03:{s}Z", "BBBB") for s in (27, 28, 30)]
    assert cal.match_adds(conn, ["2026-11-21T19:03:24Z", "2026-11-22T10:00:00Z"], fetches) == 1
    assert dict(cal.newest_unlinked(conn)) == {"token": "BBBB", "added_at": "2026-11-21T19:03:24Z"}
