from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from rich.table import Table

from devperf import config, db
from devperf import roster as r
from devperf import workhours as wh
from devperf.ingest import calendar as cal
from devperf.ui import Employment, PersonStatus, Source, console, drawer, err, open_db

LEVEL_HELP = "Level as an ordinal (1 = most junior)."
STATUS_STYLE = {"active": "green", "ooo": "yellow", "leave": "yellow", "departed": "red"}

app = drawer("👥 People, identities (GitHub ↔ ADO), status and title/level history. 🔒 local.")


def _date(value: str | None, flag: str = "--from") -> str:
    try:
        return r.check_date(value or date.today().isoformat(), flag)
    except r.RosterError as e:
        err.print(f"❌ {e}")
        raise typer.Exit(code=2) from None


def _pid(conn, handle: str) -> int:
    try:
        return r.person_id(conn, handle)
    except r.RosterError as e:
        err.print(f"❌ 👥 {e}")
        raise typer.Exit(code=1) from None


@app.command("list")
def list_(
    status: Annotated[PersonStatus | None, typer.Option(help="Only this status.")] = None,
    team: Annotated[str | None, typer.Option(help="Only this team.")] = None,
    as_of: Annotated[
        str | None, typer.Option("--as-of", metavar="DATE", help="Status as of DATE.")
    ] = None,
) -> None:
    """List people with status, title/level, accounts and activity counts."""
    conn = open_db()
    day = _date(as_of, "--as-of")
    rows = r.list_people(conn, day, team, status.value if status else None)
    if not rows:
        err.print("⚠️ 👥 nobody matches — import a roster: devperf roster import")
        raise typer.Exit(code=1)
    t = Table(title=f"👥 roster as of {day}", title_justify="left")
    for col in ("handle", "name", "team", "status", "title", "lvl", "emp", "🐙", "🔷"):
        t.add_column(col, no_wrap=col in ("handle", "status", "lvl", "emp"))
    for col in ("🔀 PRs", "👀 reviews", "🌿 commits"):
        t.add_column(col, justify="right")
    for p in rows:
        st = p["status"] or "—"
        t.add_row(
            p["handle"],
            p["name"],
            p["team"] or "",
            f"[{STATUS_STYLE.get(st, '')}]{st}[/]",
            p["title"] or "",
            str(p["level"] or ""),
            p["employment"] or "",
            p["gh"] or "",
            p["ado"] or "",
            str(p["prs"]),
            str(p["reviews"]),
            str(p["commits"]),
        )
    console.print(t)


@app.command("import")
def import_(
    csv: Annotated[
        Path | None,
        typer.Argument(
            help="Roster CSV (default: <data home>/roster.csv, or DEVPERF_ROSTER); "
            "template: roster/roster.example.csv.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Import or update people, accounts, status and title/level from a CSV (idempotent)."""
    csv = csv or config.roster_csv()
    if not csv.exists():
        err.print(f"❌ 👥 {csv} not found — copy roster/roster.example.csv there and fill it in")
        raise typer.Exit(code=1)
    conn = open_db()
    try:
        rows = r.read_csv(csv, db.history_start(conn))
    except r.RosterError as e:
        err.print(f"❌ 👥 {e}")
        raise typer.Exit(code=2) from None
    out = r.import_rows(conn, rows)
    for w in out["warnings"]:
        err.print(f"⚠️ 👥 {w}")
    console.print(
        f"✅ 👥 {out['people']} people · {out['identities']} accounts linked · "
        f"{out['status']} status / {out['roles']} role changes · "
        f"{out['commits_linked']} commits attributed by email"
    )


@app.command()
def add(
    handle: Annotated[str, typer.Argument(help="Short unique handle, e.g. jdoe.")],
    name: Annotated[str, typer.Option(help="Display name.")],
    gh: Annotated[list[str] | None, typer.Option(metavar="LOGIN", help="GitHub login.")] = None,
    ado: Annotated[list[str] | None, typer.Option(metavar="EMAIL", help="ADO UPN.")] = None,
    email: Annotated[
        list[str] | None, typer.Option(metavar="EMAIL", help="Extra commit email.")
    ] = None,
    team: Annotated[str | None, typer.Option(help="Team name.")] = None,
    title: Annotated[str | None, typer.Option(help="Job title.")] = None,
    level: Annotated[int | None, typer.Option(help=LEVEL_HELP)] = None,
    employment: Annotated[
        Employment | None, typer.Option(help="fte · contractor · intern (default: unchanged).")
    ] = None,
    from_: Annotated[
        str | None, typer.Option("--from", metavar="DATE", help="Start date (default today).")
    ] = None,
) -> None:
    """Add (or update) a person, their accounts, title, level and employment. Flags can repeat."""
    conn = open_db()
    known = conn.execute("SELECT id FROM people WHERE handle = ?", (handle,)).fetchone()
    emp = employment.value if employment else known and r.current_employment(conn, known[0])
    row = r.RosterRow(
        handle=handle,
        name=name,
        gh_logins=gh or [],
        ado_emails=[a.lower() for a in ado or []],
        alt_emails=[e.lower() for e in email or []],
        team=team,
        title=title,
        level=level,
        employment=emp,
        effective_from=_date(from_),
    )
    out = r.import_rows(conn, [row])
    for w in out["warnings"]:
        err.print(f"⚠️ 👥 {w}")
    console.print(
        f"✅ 👥 {handle}: {out['identities']} accounts linked · "
        f"{out['commits_linked']} commits attributed"
    )


@app.command()
def status(
    handle: Annotated[str, typer.Argument(help="Person handle.")],
    new_status: Annotated[PersonStatus, typer.Argument(metavar="STATUS", help="New status.")],
    from_: Annotated[
        str | None, typer.Option("--from", metavar="DATE", help="Effective date (default today).")
    ] = None,
    note: Annotated[str | None, typer.Option(help="Free-text note.")] = None,
) -> None:
    """Record a status change (closes the previous status period)."""
    conn = open_db()
    day = _date(from_)
    changed = r.set_period(
        conn, "person_status", _pid(conn, handle), {"status": new_status.value}, day, note
    )
    conn.commit()
    console.print(
        f"✅ 👥 {handle} → {new_status.value} from {day}"
        if changed
        else f"👥 {handle} is already {new_status.value}"
    )


@app.command()
def ooo(
    handle: Annotated[str, typer.Argument(help="Person handle.")],
    from_: Annotated[str, typer.Option("--from", metavar="DATE", help="First day out.")],
    to: Annotated[str, typer.Option("--to", metavar="DATE", help="First day back.")],
    leave: Annotated[bool, typer.Option("--leave", help="Record as leave, not ooo.")] = False,
    note: Annotated[str | None, typer.Option(help="Free-text note.")] = None,
) -> None:
    """🌴 Record time off for [--from, --to), past or future (history is split around it)."""
    conn = open_db()
    frm, back = _date(from_), _date(to, "--to")
    kind = "leave" if leave else "ooo"
    try:
        r.set_span(conn, _pid(conn, handle), kind, frm, back, note)
    except r.RosterError as e:
        err.print(f"❌ 🌴 {e}")
        raise typer.Exit(code=2) from None
    conn.commit()
    console.print(f"✅ 🌴 {handle} {kind} {frm} → back {back}")


@app.command()
def role(
    handle: Annotated[str, typer.Argument(help="Person handle.")],
    title: Annotated[str, typer.Option(help="New job title.")],
    level: Annotated[int | None, typer.Option(help=LEVEL_HELP)] = None,
    employment: Annotated[
        Employment | None, typer.Option(help="fte · contractor · intern (default: unchanged).")
    ] = None,
    from_: Annotated[
        str | None, typer.Option("--from", metavar="DATE", help="Effective date (default today).")
    ] = None,
) -> None:
    """Record a title/level/employment change, e.g. a promotion (keeps the old one as history)."""
    conn = open_db()
    day = _date(from_)
    pid = _pid(conn, handle)
    emp = employment.value if employment else r.current_employment(conn, pid)
    changed = r.set_period(
        conn, "person_role", pid, {"title": title, "level": level, "employment": emp}, day
    )
    conn.commit()
    lvl = f" (level {level})" if level else ""
    lvl += f" · {emp}" if emp else ""
    console.print(
        f"✅ 👥 {handle} → {title}{lvl} from {day}"
        if changed
        else f"👥 {handle} already has that title, level and employment"
    )


@app.command()
def target(
    level: Annotated[int, typer.Argument(help=LEVEL_HELP)],
    score: Annotated[float, typer.Argument(help="Expected 🏆 score (1.00 = the cohort's center).")],
    from_: Annotated[
        str | None, typer.Option("--from", metavar="DATE", help="Effective date (default today).")
    ] = None,
    note: Annotated[str | None, typer.Option(help="Why it changed.")] = None,
) -> None:
    """Set the expected 🏆 rank score for a level (keeps the old one as history)."""
    conn = open_db()
    day = _date(from_)
    changed = r.set_period(conn, "level_targets", level, {"target": score}, day, note)
    conn.commit()
    console.print(
        f"✅ 🎯 level {level} → {score:.2f} from {day}"
        if changed
        else f"🎯 level {level} is already {score:.2f}"
    )


@app.command()
def targets(
    history: Annotated[bool, typer.Option("--history", help="Include past targets.")] = False,
) -> None:
    """🎯 Expected rank score per level (1.00 = the cohort's center)."""
    conn = open_db()
    where = "" if history else "WHERE effective_to IS NULL"
    t = Table(title="🎯 level targets", title_justify="left")
    for col in ("lvl", "🎯 target", "from", "to", "note"):
        t.add_column(col, justify="right" if col in ("lvl", "🎯 target") else "left")
    for row in conn.execute(f"SELECT * FROM level_targets {where} ORDER BY level, effective_from"):
        t.add_row(
            str(row["level"]),
            f"{row['target']:.2f}",
            row["effective_from"],
            row["effective_to"] or "",
            row["note"] or "",
        )
    console.print(t)


def _hhmm(minutes: int | None) -> str:
    return "" if minutes is None else f"{minutes // 60}:{minutes % 60:02d}"


@app.command()
def calendars() -> None:
    """🌴 Outlook calendars seen by `devperf data calendar`, with who each is linked to."""
    conn = open_db()
    rows = cal.owners(conn)
    if not rows:
        err.print("⚠️ 🌴 no calendars yet — add them in Outlook, then: devperf data calendar")
        raise typer.Exit(code=1)
    t = Table(title="🌴 Outlook calendars", title_justify="left", box=None)
    cols = (
        "id",
        "person",
        "added",
        "Outlook hours",
        "first seen",
        "covers",
        "blocks",
        "recent OOO",
    )
    for col in cols:
        t.add_column(col, justify="right" if col == "blocks" else "left", no_wrap=True)
    for o in rows:
        hours = (
            f"{_hhmm(o['work_start_min'])}-{_hhmm(o['work_end_min'])}"
            if o["work_start_min"] is not None
            else "—"
        )
        days = "" if (o["work_days"] or "12345") == "12345" else f" ({o['work_days']})"
        t.add_row(
            o["token"][:8],
            o["handle"] or "[yellow]unlinked[/]",
            _local(o["added_at"]) if o["added_at"] else "—",
            hours + days,
            o["first_seen_at"][5:10],
            f"{(o['lo'] or '')[2:7]}→{(o['hi'] or '')[2:7]}",
            str(o["blocks"]),
            " ".join(dict.fromkeys(d[5:] for d in (o["recent_oof"] or "").split())),
        )
    console.print(t)
    console.print(
        "💡 link one with: devperf roster link-calendar HANDLE ID (a unique prefix is enough)"
    )


def _local(ts: str) -> str:
    """'2026-11-21T19:03:24Z' → '11-21 14:03' in DEVPERF_WORK_TZ."""
    t = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(
        ZoneInfo(config.get("work_tz"))
    )
    return t.strftime("%m-%d %H:%M")


@app.command("link-calendar")
def link_calendar(
    handle: Annotated[str, typer.Argument(help="Person handle.")],
    calendar: Annotated[
        str | None,
        typer.Argument(help="Calendar id (default: the one you added in Outlook most recently)."),
    ] = None,
    unlink: Annotated[bool, typer.Option("--unlink", help="Remove the link instead.")] = False,
) -> None:
    """🌴 Point an Outlook calendar at a person (all its history follows); default: newest added."""
    conn = open_db()
    pid = _pid(conn, handle)
    try:
        if calendar:
            token = r.calendar_token(conn, calendar)
        elif unlink:
            raise r.RosterError("--unlink needs the calendar id (see: devperf roster calendars)")
        elif new := cal.newest_unlinked(conn):
            token = new["token"]
            console.print(
                f"🌴 newest unlinked calendar: {token[:8]}, added {_local(new['added_at'])}"
            )
        else:
            raise r.RosterError(
                "no unlinked calendar with a known add time — add it in Outlook, run"
                " devperf data calendar, or pass its id (devperf roster calendars)"
            )
    except r.RosterError as e:
        err.print(f"❌ 🌴 {e}")
        raise typer.Exit(code=1) from None
    r.link_calendar(conn, None if unlink else pid, token)
    cal.rebuild_days(conn)  # the person's own working hours now apply
    conn.commit()
    console.print(f"✅ 🌴 {token} {'unlinked from' if unlink else '→'} {handle}")


@app.command()
def hours(
    handle: Annotated[
        str | None, typer.Argument(help="Person handle (omit to list everyone).")
    ] = None,
    schedule: Annotated[
        str | None,
        typer.Argument(
            metavar="SCHEDULE",
            help="'09:30-18:30' (Mon–Fri) or 'mon-thu 08:00-17:00, fri 08:00-12:00'.",
        ),
    ] = None,
    from_: Annotated[
        str | None,
        typer.Option("--from", metavar="DATE", help="Effective date (default the backfill start)."),
    ] = None,
    clear: Annotated[
        bool, typer.Option("--clear", help="Stop overriding (Outlook / default hours again).")
    ] = False,
    note: Annotated[str | None, typer.Option(help="Why it changed.")] = None,
) -> None:
    """🌴 Working hours per person: the denominator for calendar shares and availability."""
    conn = open_db()
    if not handle:
        _hours_table(conn)
        return
    pid = _pid(conn, handle)
    day = _date(from_) if from_ else db.history_start(conn)
    if clear:
        changed = r.end_period(conn, "person_hours", pid, day)
        what = "Outlook / default hours"
    else:
        if not schedule:
            err.print(
                "❌ 🌴 give a schedule (e.g. 'mon-thu 08:00-17:00, fri 08:00-12:00') or --clear"
            )
            raise typer.Exit(code=2)
        try:
            week = wh.parse(schedule)
        except ValueError as e:
            err.print(f"❌ 🌴 {e}")
            raise typer.Exit(code=2) from None
        what = f"{wh.fmt(week)} ({wh.weekly_h(week):g}h/week)"
        changed = r.set_period(conn, "person_hours", pid, {"schedule": wh.fmt(week)}, day, note)
    if not changed:
        console.print(f"🌴 {handle} already works {what}")
        return
    days = cal.rebuild_days(conn)
    conn.commit()
    console.print(f"✅ 🌴 {handle} works {what} from {day} · re-derived {days} calendar days")


def _hours_table(conn) -> None:
    outlook = {
        row["person_id"]: wh.from_outlook(
            row["work_start_min"], row["work_end_min"], row["work_days"]
        )
        for row in conn.execute("SELECT * FROM calendar_owners WHERE person_id IS NOT NULL")
    }
    t = Table(title="🌴 working hours", title_justify="left", box=None)
    for col in ("person", "schedule", "h/week", "from", "source"):
        t.add_column(col, justify="right" if col == "h/week" else "left", no_wrap=True)
    for p in conn.execute(
        "SELECT p.id, p.handle, h.schedule, h.effective_from FROM people p"
        " LEFT JOIN person_hours h ON h.person_id = p.id AND h.effective_to IS NULL"
        " ORDER BY p.handle"
    ):
        if p["schedule"]:
            week, src, since = wh.parse(p["schedule"]), "✍️ set", p["effective_from"]
        elif outlook.get(p["id"]):
            week, src, since = outlook[p["id"]], "🌴 Outlook", ""
        else:
            week, src, since = wh.default(), "default (DEVPERF_WORK_HOURS)", ""
        t.add_row(p["handle"], wh.fmt(week), f"{wh.weekly_h(week):g}", since, src)
    console.print(t)
    console.print(
        "💡 set one with: devperf roster hours HANDLE 'mon-thu 08:00-17:00, fri 08:00-12:00'"
    )


@app.command()
def unmatched(
    source: Annotated[Source, typer.Option(help="Which platform.")] = Source.all,
    limit: Annotated[int, typer.Option(help="How many to show.")] = 25,
    emails: Annotated[
        bool, typer.Option("--emails", help="Show unattributed commit emails instead.")
    ] = False,
) -> None:
    """Busiest accounts (or commit emails) that aren't on the roster."""
    conn = open_db()
    if emails:
        t = Table(title="🌿 commit emails not attributed to anyone", title_justify="left")
        for col in ("src", "email", "name", "commits"):
            t.add_column(col, justify="right" if col == "commits" else "left")
        for e in r.unlinked_commit_emails(conn, limit):
            t.add_row(e["source"], e["author_email"] or "", e["name"] or "", str(e["commits"]))
        console.print(t)
        console.print(
            "💡 add one to someone with: devperf roster add HANDLE --name … --email EMAIL"
        )
        return
    src = None if source == Source.all else source.value
    t = Table(title="👥 accounts not on the roster", title_justify="left")
    for col in ("src", "account", "name"):
        t.add_column(col)
    for col in ("🔀 PRs", "👀 reviews", "🌿 commits"):
        t.add_column(col, justify="right")
    for i in r.unmatched(conn, src, limit):
        t.add_row(
            i["source"],
            i["external_id"],
            i["display_name"] or "",
            str(i["prs"]),
            str(i["reviews"]),
            str(i["commits"]),
        )
    console.print(t)
