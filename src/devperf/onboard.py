"""🌱 `devperf onboard`: the setup steps in order, each with a status read from real state.

There is no progress file: a step is done when what it sets up is there (tools found and logged
in, orgs saved and reachable, the database migrated, roster people with accounts, a scope file,
the settings in the config file, a full backfill, the daily job, linked calendars). So a rerun
shows where things stand and resumes at the first step that isn't done.

Every step reuses the command that does the job by hand (`setup deps`, `db init`, `roster
import`'s linking, `repos scope --from-roster`, `data backfill`, `setup schedule`, `data
calendar`, `roster link-calendar`); settings go through `config.set_value`. Prompts go through
an `IO` object so tests can script the answers. Nothing is written without a yes, and no token
is ever stored: gh and az keep their own logins.
"""

import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.prompt import Confirm, Prompt
from rich.table import Table

from devperf import config, db, deps
from devperf import roster as r
from devperf import scope as scoping
from devperf.commands import data as data_cmd
from devperf.commands import db as db_cmd
from devperf.commands import repos as repos_cmd
from devperf.commands import roster as roster_cmd
from devperf.commands import setup
from devperf.http import HttpError
from devperf.ingest import calendar as cal
from devperf.models import TeamMember
from devperf.sources import ado, github
from devperf.ui import ORG_KEY, Source, console, open_db

DONE, TODO, NA, SKIPPED = "done", "to do", "n/a", "skipped"
# Steps you can mark as not wanted (the onboard_skipped setting), and what that means.
CAN_SKIP = {"scope": "pull every repo", "schedule": "no daily job"}
EMOJI = {"gh": "🐙", "ado": "🔷"}
READ_ORG = "gh auth refresh -s read:org"
HHMM = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


# ---------------------------------------------------------------------------------------------
# Prompts


class IO:
    """🖥️ Questions, asked with Rich. Text passed in is plain (escaped here). Ctrl-C raises
    KeyboardInterrupt and a closed stdin EOFError; the command turns both into exit 130."""

    def ask(self, question: str, default: str = "") -> str:
        if default:
            return Prompt.ask(escape(question), console=console, default=default)
        return Prompt.ask(escape(question), console=console, default="", show_default=False)

    def confirm(self, question: str, default: bool = True) -> bool:
        return Confirm.ask(escape(question), console=console, default=default)

    def choose(self, question: str, choices: list[str], default: str | None = None) -> str:
        if default is None:
            return Prompt.ask(escape(question), console=console, choices=choices)
        return Prompt.ask(escape(question), console=console, choices=choices, default=default)

    def edit(self, path: Path) -> None:
        """Open `path` in $VISUAL / $EDITOR, else nano or vi, and wait for it to close; with no
        editor at all, say where the file is."""
        chosen = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        found = next((e for e in ("nano", "vi") if shutil.which(e)), None)
        cmd = shlex.split(chosen) if chosen else [found] if found else []
        if cmd:
            try:
                subprocess.run([*cmd, str(path)])
                return
            except FileNotFoundError:
                pass
        console.print(f"💡 no editor found (set $EDITOR): edit {path} yourself", soft_wrap=True)


def interactive() -> bool:
    """Prompts need a terminal on both ends."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _call(command: Callable[..., Any], **kwargs: Any) -> bool:
    """Run a CLI command's function; False if it exited with an error (it printed why)."""
    try:
        command(**kwargs)
    except typer.Exit as e:
        return not e.exit_code
    return True


def _pick(io: IO, what: str, names: list[str]) -> int | None:
    """Number the names and ask for one (by number or name); None for a blank answer."""
    for i, name in enumerate(names, 1):
        console.print(f"  {i:>3}. {escape(name)}")
    while True:
        answer = io.ask(f"{what} (number or name, blank to go back)").strip()
        if not answer:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(names):
            return int(answer) - 1
        hits = [i for i, n in enumerate(names) if n.lower() == answer.lower()]
        if hits:
            return hits[0]
        console.print(f"❌ no {what.lower()} {escape(answer)!r}")


def _save(key: str, raw: str) -> bool:
    """🔧 Write one setting with `config.set_value` (validated, comments kept)."""
    try:
        value = config.set_value(key, raw)
    except config.ConfigError as e:
        console.print(f"❌ 🔧 {escape(str(e))}")
        return False
    console.print(f"✅ 🔧 {key} = {escape(config.show(value))} in {config.config_file()}")
    env = config.SETTINGS[key].env
    if os.environ.get(env):
        console.print(f"⚠️ {env} is set and overrides the file: {escape(os.environ[env])!r}")
    return True


# ---------------------------------------------------------------------------------------------
# Reading state


@dataclass
class Status:
    state: str  # done · to do · n/a
    detail: str

    @property
    def done(self) -> bool:
        return self.state != TODO


def _platforms() -> list[str]:
    """The platforms with an org set."""
    return [src for src, key in ORG_KEY.items() if config.get(key)]


def _ro() -> sqlite3.Connection | None:
    """A read-only connection when the database exists and is fully migrated, else None."""
    path = config.db_path()
    if not path.exists():
        return None
    conn = db.connect_ro(path)
    try:
        done = {v for (v,) in conn.execute("SELECT version FROM schema_migrations")}
    except sqlite3.Error:
        conn.close()
        return None
    if any(v not in done for v, _ in db._migrations()):
        conn.close()
        return None
    return conn


def _migrated() -> bool:
    conn = _ro()
    if conn is None:
        return False
    conn.close()
    return True


def _query(sql: str, params: Any = ()) -> list[sqlite3.Row] | None:
    """Rows from the database, None when it isn't there (or migrated) yet."""
    conn = _ro()
    if conn is None:
        return None
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _dep_statuses() -> list[deps.Status]:
    return deps.check(**setup._orgs(), source=config.checkout() is not None)


def _logins(statuses: list[deps.Status]) -> dict[str, bool | None]:
    """Whether gh / az are logged in; None when the tool itself is missing."""
    found = {s.dep.name: s.found for s in statuses}
    out: dict[str, bool | None] = {"gh": None, "ado": None}
    if found.get("gh"):
        out["gh"] = setup.gh_login()[0]
    if found.get("az") and found.get("azure-devops"):
        out["ado"] = setup.az_login()[0]
    return out


def deps_status() -> Status:
    statuses = _dep_statuses()
    bad = [s.dep.name for s in statuses if deps.failing(s)]
    if bad:
        return Status(TODO, f"missing or too old: {', '.join(bad)}")
    logins = _logins(statuses)
    wanted = _platforms()
    usable = [src for src, ok in logins.items() if ok]
    ready = " · ".join(f"{EMOJI[src]} logged in" for src in usable)
    if wanted:
        missing = [src for src in wanted if not logins[src]]
        if missing:
            tool = {"gh": "gh", "ado": "az"}
            return Status(TODO, "not logged in: " + ", ".join(tool[s] for s in missing))
        return Status(DONE, ready)
    if usable:
        return Status(DONE, ready)
    return Status(TODO, "neither gh nor az (+ azure-devops) is installed and logged in")


def _org_check(src: str, value: str) -> tuple[bool, str]:
    return setup.gh_org_check(value) if src == "gh" else setup.ado_org_check(value)


def orgs_status() -> Status:
    parts = []
    wanted = _platforms()
    if not wanted:
        return Status(TODO, "no GitHub org or Azure DevOps organization set")
    for src in wanted:
        value = config.get(ORG_KEY[src])
        ok, out = _org_check(src, value)
        if not ok:
            return Status(TODO, f"{value} isn't reachable: {out}")
        parts.append(f"{EMOJI[src]} {value}")
    return Status(DONE, " · ".join(parts))


def db_status() -> Status:
    path = config.db_path()
    if not path.exists():
        return Status(TODO, f"no database at {path}")
    if not _migrated():
        return Status(TODO, f"{path} has migrations to apply")
    return Status(DONE, str(path))


def roster_status() -> Status:
    rows = _query(
        "SELECT COUNT(*) AS people, (SELECT COUNT(DISTINCT person_id) FROM identities"
        " WHERE person_id IS NOT NULL) AS linked FROM people"
    )
    if rows is None:
        return Status(TODO, "needs the database")
    people, linked = rows[0]["people"], rows[0]["linked"]
    detail = f"{people} people, {linked} with a GitHub or ADO account"
    return Status(DONE if linked else TODO, detail if people else "nobody yet")


def scope_status() -> Status:
    path = config.repos_file()
    scope = scoping.load(path)
    if scope is None:
        return Status(TODO, f"no scope file ({path}): every repo would be pulled")
    if scope.empty:
        return Status(TODO, f"{path} has no patterns, so pulls refuse it: add repos or delete it")
    if missing := repos_cmd.unpulled_platforms(scope):
        lines = " or ".join(f"{s}:*/*" for s in missing)
        return Status(TODO, f"{path} leaves out every {' and '.join(missing)} repo: add {lines}")
    return Status(DONE, f"{path}: {len(scope.includes)} include · {len(scope.excludes)} exclude")


SETTINGS = (  # key, question, optional
    ("backfill_since", "Backfill from (YYYY-MM-DD)", False),
    (
        "tracking_start",
        "Tracking start for --period baseline/tracked (YYYY-MM-DD, blank: none)",
        True,
    ),
    (
        "work_hours",
        "Default working hours (09:00-17:00, or 'mon-thu 08:00-17:00, fri 08:00-12:00')",
        False,
    ),
    ("work_tz", "Time zone of working hours (IANA, like Europe/Berlin)", False),
)


def settings_status() -> Status:
    shown, unset = [], []
    for key, _, optional in SETTINGS:
        res = config.resolve(key)
        shown.append(f"{key} {config.show(res.value)}")
        if res.source == "default" and not optional:
            unset.append(key)
    if unset:
        return Status(TODO, f"not set yet: {', '.join(unset)}")
    return Status(DONE, " · ".join(shown))


FULL_PULL = (
    "SELECT status FROM sync_runs WHERE source = ? AND kind IN ('backfill', 'sync')"
    " AND scope IS NULL AND status IN ('ok', 'running') ORDER BY status = 'ok' DESC LIMIT 1"
)


def _full_pull(src: str) -> str | None:
    """🔁 'ok' when a full pull (a backfill, or a sync, which starts at the backfill date where
    nothing was pulled yet) finished for `src`, 'running' while one runs, else None."""
    rows = _query(FULL_PULL, (src,))
    return rows[0][0] if rows else None


def backfill_status() -> Status:
    wanted = _platforms()
    if not wanted:
        return Status(TODO, "needs an org")
    if not _migrated():
        return Status(TODO, "needs the database")
    state = {src: _full_pull(src) for src in wanted}
    missing = [src for src in wanted if not state[src]]
    if missing:
        return Status(TODO, "no full pull yet for " + " · ".join(EMOJI[s] for s in missing))
    if "running" in state.values():
        return Status(DONE, "a full pull is running: devperf data progress")
    return Status(DONE, "full pull done for " + " · ".join(EMOJI[s] for s in wanted))


def schedule_status() -> Status:
    os_name, backend = setup.host()
    if backend is None:
        return Status(NA, f"no launchd or systemd on {os_name}: run devperf data sync from cron")
    state, detail = setup.job_status()
    if state == "ok":
        return Status(DONE, detail)
    if state == "stale":
        return Status(TODO, f"{detail}: run devperf setup schedule again")
    return Status(TODO, detail)


def _calendars_apply() -> bool:
    os_name, _ = setup.host()
    return os_name == "macOS" and config.outlook_logs().is_dir()


ACTIVE_UNLINKED = """
    SELECT p.handle, p.name FROM people p
    JOIN person_status s ON s.person_id = p.id AND s.effective_to IS NULL AND s.status = 'active'
    WHERE NOT EXISTS (SELECT 1 FROM calendar_owners o WHERE o.person_id = p.id)
    ORDER BY p.handle
"""


def calendars_status() -> Status:
    if not _calendars_apply():
        return Status(NA, "macOS with the Outlook desktop app only")
    left = _query(ACTIVE_UNLINKED)
    if left is None:
        return Status(TODO, "needs the database")
    people = _query("SELECT COUNT(*) FROM people") or [[0]]
    if not people[0][0]:
        return Status(TODO, "needs roster people")
    if left:
        return Status(TODO, f"{len(left)} active people without a linked calendar")
    return Status(DONE, "every active person has a linked calendar")


def skipped_steps() -> list[str]:
    """🌱 Steps marked as not wanted (the onboard_skipped setting)."""
    return [k.strip() for k in (config.get("onboard_skipped") or "").split(",") if k.strip()]


def _mark_skipped(key: str, on: bool) -> None:
    keys = skipped_steps()
    if on == (key in keys):
        return
    keys = [*keys, key] if on else [k for k in keys if k != key]
    if keys:
        _save("onboard_skipped", ",".join(keys))
    elif config.unset_value("onboard_skipped"):
        console.print(f"✅ 🔧 removed onboard_skipped from {config.config_file()}")


def _offer_skip(io: IO, key: str) -> None:
    """Offer to remember a skip (scope, schedule), so a rerun can reach "all set"."""
    if key in CAN_SKIP and key not in skipped_steps():
        why = CAN_SKIP[key]
        if io.confirm(f"Keep it that way ({why}), so reruns stop asking?", default=False):
            _mark_skipped(key, True)


# ---------------------------------------------------------------------------------------------
# The steps


def run_deps(io: IO) -> None:
    """🔧 The `make deps` list, then the gh / az logins, with what to run for each."""
    offered = False
    while True:
        statuses = _dep_statuses()
        deps.report(statuses)
        logins = _logins(statuses)
        for src, fix in (("gh", "gh auth login"), ("ado", "az login")):
            tool = "gh" if src == "gh" else "az"
            if logins[src] is True:
                console.print(f"✅ {EMOJI[src]} {tool} is logged in")
            elif logins[src] is False:
                console.print(f"❌ {EMOJI[src]} {tool} isn't logged in: run [bold]{fix}[/]")
        missing = any(not s.found and s.command for s in statuses)
        if (
            missing
            and not offered
            and io.confirm(
                "Offer to install the missing tools, one at a time (each command shown first)?",
                default=False,
            )
        ):

            def ask(question: str) -> str:
                plain = question.removesuffix(" [y/N] ").rstrip("?")
                return "y" if io.confirm(plain + "?", default=False) else "n"

            offered = True
            deps.install(statuses, ask=ask)
            continue
        if deps_status().done:
            console.print("✅ 🔧 tools and logins ready")
            return
        if not io.confirm("Check again (after running the commands above)?", default=True):
            return


def normalize_ado(value: str) -> str:
    """🔷 'acme' → https://dev.azure.com/acme; a URL keeps its host, gains https:// if bare."""
    value = value.strip().rstrip("/")
    if not value or "://" in value:
        return value
    if "." in value.split("/")[0]:
        return f"https://{value}"
    return f"https://dev.azure.com/{value}"


def _why_unreachable(src: str, value: str, out: str) -> None:
    console.print(f"❌ {EMOJI[src]} can't reach {escape(value)}: {escape(out or 'no answer')}")
    if src == "gh":
        if not setup.gh_login()[0]:
            console.print("   💡 gh isn't logged in: run [bold]gh auth login[/], then retry")
            return
        console.print(
            "   💡 check the name (the part after github.com/), and that your login can see the"
            " org: you're a member, and with SSO the token is authorized (gh auth refresh)"
        )
    else:
        if not setup.az_login()[0]:
            console.print("   💡 az isn't logged in: run [bold]az login[/], then retry")
            return
        console.print(
            "   💡 check the name (https://dev.azure.com/<org>), and that this az login has"
            " access to it (another tenant? az login --tenant <id>)"
        )


def run_orgs(io: IO) -> None:
    """🔧 The GitHub org and the ADO organization, each checked live and then saved."""
    labels = {
        "gh": "GitHub org (the name after github.com/)",
        "ado": "Azure DevOps organization (name or https://dev.azure.com/<org>)",
    }
    for src in ("gh", "ado"):
        key = ORG_KEY[src]
        res = config.resolve(key)
        default = res.value or ""
        while True:
            value = io.ask(f"{EMOJI[src]} {labels[src]}, blank to skip", default=default).strip()
            if src == "ado":
                value = normalize_ado(value)
            if not value:
                console.print(f"💡 {EMOJI[src]} skipped")
                break
            with console.status(f"{EMOJI[src]} checking {escape(value)}…"):
                ok, out = _org_check(src, value)
            if ok:
                console.print(f"✅ {EMOJI[src]} {escape(value)} is reachable")
                if res.source == "file" and value == res.value:
                    break
                if io.confirm(f"Save {key} = {value} to {config.config_file()}?", default=True):
                    _save(key, value)
                break
            _why_unreachable(src, value, out)
            question = "Retry (another name, or after fixing the login) or skip?"
            if io.choose(question, ["retry", "skip"], "retry") == "skip":
                break
            default = value


def run_db(io: IO) -> None:
    """🗄️ `devperf db init`: create the database or apply pending migrations."""
    path = config.db_path()
    what = "Apply pending migrations to" if path.exists() else "Create the database at"
    if io.confirm(f"{what} {path}?", default=True):
        _call(db_cmd.init)


def _linked(conn: sqlite3.Connection) -> dict[tuple[str, str], str]:
    rows = conn.execute(
        "SELECT i.source, lower(i.external_id) AS ext, p.handle FROM identities i"
        " JOIN people p ON p.id = i.person_id"
    )
    return {(x["source"], x["ext"]): x["handle"] for x in rows}


def _handles(conn: sqlite3.Connection) -> set[str]:
    return {h for (h,) in conn.execute("SELECT handle FROM people")}


def suggest_handle(login: str) -> str:
    """👥 A handle from a login or a UPN's local part: lower case, letters, digits, . _ -."""
    local = login.split("@", 1)[0].lower()
    return re.sub(r"[^a-z0-9._-]", "", local) or "person"


def _ask_handle(io: IO, conn: sqlite3.Connection, default: str = "") -> tuple[str, bool]:
    """(a new handle, False), or (an existing one, True) when you choose to add the accounts to
    that person instead."""
    while True:
        handle = io.ask("Handle (short and unique: what every command takes)", default=default)
        handle = handle.strip()
        if not handle or any(c.isspace() for c in handle):
            console.print("❌ a handle is one word, like jdoe")
            continue
        if handle not in _handles(conn):
            return handle, False
        question = f"{handle} is on the roster: add the accounts to {handle}, or another handle?"
        if io.choose(question, ["link", "other"], "link") == "link":
            return handle, True
        default = "" if default == handle else default


def _pulled(conn: sqlite3.Connection) -> bool:
    """Whether a full pull has finished (for any platform)."""
    return bool(
        conn.execute(
            "SELECT 1 FROM sync_runs WHERE kind IN ('backfill', 'sync') AND scope IS NULL"
            " AND status = 'ok' LIMIT 1"
        ).fetchone()
    )


def _ask_start(io: IO, conn: sqlite3.Connection) -> str:
    """📅 When someone joined the team: during the first setup (nothing pulled yet) the start of
    history, so the whole backfill counts for them; after it, today (a new hire)."""
    default = date.today().isoformat() if _pulled(conn) else db.history_start(conn)
    while True:
        raw = io.ask("On the team since (YYYY-MM-DD)", default=default).strip()
        try:
            day = r.check_date(raw, "the date")
        except ValueError as e:
            console.print(f"❌ {escape(str(e))}")
            continue
        if day <= date.today().isoformat() or io.confirm(
            f"{day} is in the future: they'd count as off the team until then. Use it?",
            default=False,
        ):
            return day


def _link_row(
    conn: sqlite3.Connection, handle: str, gh: list[str], ado_upns: list[str], emails: list[str]
) -> r.RosterRow:
    """👥 A row that only adds accounts to someone already on the roster (as `roster add`
    would): their name is kept and their status history isn't touched (status=None)."""
    name = conn.execute("SELECT name FROM people WHERE handle = ?", (handle,)).fetchone()[0]
    return r.RosterRow(
        handle=handle,
        name=name,
        gh_logins=gh,
        ado_emails=[x.lower() for x in ado_upns],
        alt_emails=[x.lower() for x in emails],
        status=None,
        effective_from=date.today().isoformat(),
    )


def _match(conn: sqlite3.Connection, m: TeamMember) -> tuple[str, bool] | None:
    """👥 Someone on the roster this team member may be, and whether it's by email: one of
    their emails (or ADO UPN) is the member's (True), or the suggested handle or the name is
    the same (False: a weaker hint)."""
    keys = sorted({x.lower() for x in (m.email, m.login if m.source == "ado" else "") if x})
    if keys:
        q = ", ".join("?" for _ in keys)
        row = conn.execute(
            f"SELECT p.handle FROM people p WHERE EXISTS (SELECT 1 FROM person_emails e"
            f" WHERE e.person_id = p.id AND lower(e.email) IN ({q})) OR EXISTS (SELECT 1"
            f" FROM identities i WHERE i.person_id = p.id AND (lower(i.external_id) IN ({q})"
            f" OR lower(i.email) IN ({q}))) ORDER BY p.handle",
            (*keys, *keys, *keys),
        ).fetchone()
        if row:
            return row[0], True
    handle, name = suggest_handle(m.login), m.name.strip().lower()
    for p in conn.execute("SELECT handle, lower(name) AS name FROM people ORDER BY handle"):
        if p["handle"] == handle or (name and p["name"] == name):
            return p["handle"], False
    return None


def _person_line(conn: sqlite3.Connection, handle: str) -> str:
    """👥 Who's on the roster as `handle`: name, accounts and extra emails."""
    p = conn.execute("SELECT id, name, team FROM people WHERE handle = ?", (handle,)).fetchone()
    bits = [
        f"{EMOJI.get(x['source'], x['source'])} {x['external_id']}"
        for x in conn.execute(
            "SELECT source, external_id FROM identities WHERE person_id = ? ORDER BY source, 2",
            (p["id"],),
        )
    ]
    bits += [
        e
        for (e,) in conn.execute("SELECT email FROM person_emails WHERE person_id = ?", (p["id"],))
    ]
    team = f", team {p['team']}" if p["team"] else ""
    return f"{handle} ({p['name']}{team}) " + (" · ".join(bits) or "no accounts yet")


def _ask_name(io: IO, default: str = "") -> str:
    while not (name := io.ask("Name", default=default).strip()):
        console.print("❌ a name is required")
    return name


def _save_people(conn: sqlite3.Connection, rows: list[r.RosterRow]) -> None:
    """👥 `roster import`'s saving and linking: accounts, status, role, commits by email."""
    if not rows:
        return
    out = r.import_rows(conn, rows)
    for w in out["warnings"]:
        console.print(f"⚠️ 👥 {escape(w)}")
    console.print(
        f"✅ 👥 saved {', '.join(x.handle for x in rows)} · {out['identities']} accounts linked"
        f" · {out['commits_linked']} commits attributed by email"
    )


def _describe(row: r.RosterRow) -> str:
    bits = [*(f"🐙 {x}" for x in row.gh_logins), *(f"🔷 {x}" for x in row.ado_emails)]
    bits += row.alt_emails + ([f"team {row.team}"] if row.team else [])
    return f"{row.handle} ({row.name}) " + " · ".join(bits)


def _from_csv(io: IO, conn: sqlite3.Connection) -> None:
    path = Path(io.ask("Roster CSV", default=str(config.roster_csv()))).expanduser()
    if not path.is_file():
        console.print(
            f"❌ 👥 no file at {path}: copy the repo's roster/roster.example.csv there and fill"
            " it in, or pick people another way"
        )
        return
    try:
        rows = r.read_csv(path, db.history_start(conn))
    except (r.RosterError, OSError, UnicodeDecodeError) as e:
        console.print(f"❌ 👥 {escape(str(e))}")
        return
    for row in rows:
        console.print(f"  👥 {escape(_describe(row))}")
    how = io.choose(
        f"Import all {len(rows)}, choose each, or none?", ["all", "each", "none"], "all"
    )
    if how == "each":
        rows = [x for x in rows if io.confirm(f"Import {x.handle} ({x.name})?", default=True)]
    if how != "none":
        _save_people(conn, rows)


def _add_members(io: IO, conn: sqlite3.Connection, members: list[TeamMember], team: str) -> None:
    """👥 Offer each team member, one at a time: as a new person, or, when they look like
    someone already on the roster (an email, the handle or the name), as another account of
    that person. Accounts already on the roster are skipped."""
    if not members:
        console.print("⚠️ 👥 that team has no members this login can see")
        return
    team = io.ask("Roster team name for them", default=team).strip()
    linked = _linked(conn)
    for m in members:
        if owner := linked.get((m.source, m.login.lower())):
            console.print(f"  · {escape(m.login)}: already on the roster as {escape(owner)}")
            continue
        who = " · ".join(x for x in (m.login, m.name or "(no name)", m.email) if x)
        console.print(f"👥 {EMOJI[m.source]} {escape(who)}")
        gh = [m.login] if m.source == "gh" else []
        upns = [m.login] if m.source == "ado" else []
        emails = [m.email] if m.email else []
        default = suggest_handle(m.login)
        if found := _match(conn, m):
            match, by_email = found
            why = "same email" if by_email else "same handle or name"
            console.print(f"   on the roster ({why}): {escape(_person_line(conn, match))}")
            question = (
                f"Looks like {match}: link this account to {match}, add a new person, or skip?"
            )
            # An email is strong evidence; a shared handle or name could be someone else.
            how = io.choose(question, ["link", "new", "skip"], "link" if by_email else "new")
            if how == "skip":
                continue
            if how == "link":
                _save_people(conn, [_link_row(conn, match, gh, upns, emails)])
                linked[m.source, m.login.lower()] = match
                continue
            default = "" if default in _handles(conn) else default
        elif not io.confirm(f"Add {m.name or m.login} to the roster?", default=True):
            continue
        handle, existing = _ask_handle(io, conn, default)
        if existing:
            _save_people(conn, [_link_row(conn, handle, gh, upns, emails)])
        else:
            row = r.RosterRow(
                handle=handle,
                name=_ask_name(io, m.name or m.login),
                gh_logins=gh,
                ado_emails=[x.lower() for x in upns],
                alt_emails=[x.lower() for x in emails],
                team=team or None,
                effective_from=_ask_start(io, conn),
            )
            _save_people(conn, [row])
        linked[m.source, m.login.lower()] = handle


def _gh_access_hint(e: HttpError) -> str:
    """🐙 Why GitHub refused: an org with SSO that gh's token isn't authorized for, else the
    read:org scope that listing teams needs."""
    sso = (e.headers.get("X-GitHub-SSO") or "") if e.headers is not None else ""
    if sso or "SAML" in str(e) or "SSO" in str(e):
        url = sso.partition("url=")[2].strip()
        where = url or "github.com/settings/tokens → Configure SSO, or gh auth refresh"
        return f"the org uses SSO and gh's token isn't authorized for it: authorize it ({where})"
    return f"reading teams needs the read:org scope: run [bold]{READ_ORG}[/]"


def _from_github(io: IO, conn: sqlite3.Connection) -> None:
    org = config.get("gh_org")
    try:
        c = github.client()
        teams = github.teams(c, org)
    except HttpError as e:
        console.print(f"❌ 🐙 can't list {org}'s teams: {escape(str(e))[:200]}")
        if e.status in (401, 403, 404):
            console.print(f"   💡 {_gh_access_hint(e)}")
        return
    if not teams:
        console.print(f"⚠️ 🐙 no teams visible in {org}; if there are some, run [bold]{READ_ORG}[/]")
        return
    at = _pick(io, "Team", [t["name"] for t in teams])
    if at is None:
        return
    try:
        members = github.team_members(c, org, teams[at]["slug"])
    except HttpError as e:
        console.print(f"❌ 🐙 can't list the team's members: {escape(str(e))[:200]}")
        if e.status in (401, 403, 404):
            console.print(f"   💡 {_gh_access_hint(e)}")
        return
    _add_members(io, conn, members, teams[at]["name"])


def _from_ado(io: IO, conn: sqlite3.Connection) -> None:
    try:
        c = ado.client()
        projects = ado.project_names(c)
    except HttpError as e:
        console.print(f"❌ 🔷 can't list projects: {escape(str(e))[:200]}")
        return
    if not projects:
        console.print("⚠️ 🔷 no projects visible with this login")
        return
    at = 0 if len(projects) == 1 else _pick(io, "Project", projects)
    if at is None:
        return
    project = projects[at]
    try:
        teams = ado.teams(c, project)
    except HttpError as e:
        console.print(f"❌ 🔷 can't list {escape(project)}'s teams: {escape(str(e))[:200]}")
        return
    if not teams:
        console.print(f"⚠️ 🔷 no teams in {escape(project)}")
        return
    pick = _pick(io, "Team", [t["name"] for t in teams])
    if pick is None:
        return
    try:
        members = ado.team_members(c, project, teams[pick]["id"])
    except HttpError as e:
        console.print(f"❌ 🔷 can't list the team's members: {escape(str(e))[:200]}")
        return
    _add_members(io, conn, members, teams[pick]["name"])


def _by_hand(io: IO, conn: sqlite3.Connection) -> None:
    while True:
        handle, existing = _ask_handle(io, conn)
        name = "" if existing else _ask_name(io)
        gh = r._split(io.ask("GitHub login(s), ; between several, blank for none"))
        upns = r._split(io.ask("ADO sign-in(s) (UPN), ; between several, blank for none"))
        emails = r._split(io.ask("Other commit emails, ; between several, blank for none"))
        if existing:
            row = _link_row(conn, handle, gh, upns, emails)
        else:
            row = r.RosterRow(
                handle=handle,
                name=name,
                gh_logins=gh,
                ado_emails=[x.lower() for x in upns],
                alt_emails=[x.lower() for x in emails],
                team=io.ask("Team, blank for none").strip() or None,
                effective_from=_ask_start(io, conn),
            )
        console.print(f"  👥 {escape(_describe(row))}")
        if io.confirm(f"Save {handle}?", default=True):
            _save_people(conn, [row])
        if not io.confirm("Add another person by hand?", default=False):
            return


def run_roster(io: IO) -> None:
    """👥 Add people: from a CSV, a GitHub or ADO team, or by hand; each confirmed."""
    if not _migrated():
        console.print("❌ 🗄️ no database yet: do the database step first")
        return
    conn = open_db()
    platforms = _platforms()
    choices = [
        "csv",
        *(["github"] if "gh" in platforms else []),
        *(["ado"] if "ado" in platforms else []),
        "hand",
        "done",
    ]
    console.print(
        "👥 csv: import a roster CSV · github / ado: pick people from a team · hand: type them in"
    )
    while True:
        people = conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]
        console.print(f"👥 {people} people on the roster")
        if people:
            default = "done"
        elif config.roster_csv().is_file():
            default = "csv"
        else:
            default = "ado" if "ado" in platforms else "github" if "gh" in platforms else "hand"
        how = io.choose("Add people from", choices, default)
        if how == "done":
            return
        {"csv": _from_csv, "github": _from_github, "ado": _from_ado, "hand": _by_hand}[how](
            io, conn
        )


def run_scope(io: IO) -> None:
    """📚 `repos scope --from-roster`: preview the repos, then accept, edit or skip."""
    if roster_status().state != DONE:
        console.print("❌ 👥 add roster people with accounts first (the roster step)")
        return
    conn = open_db()
    path = config.repos_file()
    current = scoping.load(path)
    if current:
        console.print(repos_cmd.scope_line(conn, current), soft_wrap=True)
    console.print(
        "📚 a scope file limits pulls to the repos your team works in (worth it on a large org)"
    )
    if not io.confirm(
        "Look up the repos roster people opened or reviewed PRs in (PR lists only)?", default=True
    ):
        return
    try:
        found, failed = repos_cmd.roster_repos(conn, Source.all, None)
    except typer.Exit:
        return
    add, skipped, kept = repos_cmd.preview_additions(found, current)
    console.print(
        f"📚 {len(add)} repos to add to {path}{skipped} ({kept} already in scope)", soft_wrap=True
    )
    if failed:
        console.print("⚠️ a platform failed above: the list may be short")
    choices = (["accept"] if add else []) + (["edit"] if add or current else []) + ["skip"]
    if choices == ["skip"]:
        console.print("💡 📚 nothing to add: without a scope file every repo is pulled")
        _offer_skip(io, "scope")
        return
    console.print(
        "📚 accept: write them · edit: write them, then open the file · skip: pull every repo"
    )
    how = io.choose("Scope file", choices, choices[0])
    if how == "skip":
        _offer_skip(io, "scope")
        return
    if add:
        scoping.append(path, add, repos_cmd.scope_header(None))
        console.print(f"✅ 📚 added {len(add)} repos to {path}", soft_wrap=True)
    after = scoping.load(path)
    if how == "edit":
        io.edit(path)
        after = scoping.load(path)
        for w in after.warnings if after else []:
            console.print(f"⚠️ 📚 {escape(w)}")
        console.print(repos_cmd.scope_line(conn, after), soft_wrap=True)
    repos_cmd.warn_unpulled(after)


def run_settings(io: IO) -> None:
    """🔧 Backfill start, tracking start, working hours and time zone, saved to config.toml."""
    changes: dict[str, str] = {}
    for key, question, optional in SETTINGS:
        res = config.resolve(key)
        current = "" if res.value in (None, "") else config.show(res.value)
        while True:
            raw = io.ask(question, default=current).strip()
            if not raw:
                if optional and res.source == "file":
                    console.print(f"💡 keeping {key}; devperf setup config unset {key} removes it")
                break
            try:
                value = config.parse(config.SETTINGS[key], raw)
            except ValueError as e:
                console.print(f"❌ {key} {escape(str(e))}")
                continue
            if res.source != "file" or value != res.value:
                changes[key] = raw
            break
    if not changes:
        console.print("✅ 🔧 nothing to change")
        return
    for key, raw in changes.items():
        console.print(f"  🔧 {key} = {escape(raw)}")
    before = _history_start()
    if io.confirm(f"Save these to {config.config_file()}?", default=True):
        for key, raw in changes.items():
            _save(key, raw)
        after = _history_start()
        if before and after and after < before:
            _offer_move(io, before, after)


def _history_start() -> str | None:
    """📅 db.history_start, when there's a migrated database."""
    conn = _ro()
    if conn is None:
        return None
    try:
        return db.history_start(conn)
    finally:
        conn.close()


def _offer_move(io: IO, old: str, new: str) -> None:
    """📅 History now starts earlier: people dated from the old start would count as off the
    team before it (out of availability and the rank's cohort). Offer to move them back."""
    conn = open_db()
    # Their history starts at the old start, as active (an OOO or leave start stays put).
    rows = conn.execute(
        "SELECT p.id, p.handle FROM people p JOIN person_status s ON s.person_id = p.id"
        " AND s.effective_from = :old AND s.status = 'active'"
        " WHERE NOT EXISTS (SELECT 1 FROM person_status e WHERE e.person_id = p.id"
        " AND e.effective_from < :old) ORDER BY p.handle",
        {"old": old},
    ).fetchall()
    if not rows:
        return
    names = ", ".join(x["handle"] for x in rows)
    console.print(
        f"⚠️ 👥 history now starts {new}, but {len(rows)} people start {old} (the start then):"
        f" {escape(names)}. Before {old} they'd count as not on the team."
    )
    how = io.choose(
        f"Move their start back to {new}: all, each, or none?", ["all", "each", "none"], "all"
    )
    moved = [
        x["handle"]
        for x in rows
        if how == "all" or (how == "each" and io.confirm(f"Move {x['handle']} back to {new}?"))
    ]
    for x in rows:
        if x["handle"] in moved:
            r.move_start(conn, x["id"], old, new)
    conn.commit()
    if moved:
        console.print(f"✅ 👥 {', '.join(moved)} on the team from {new}")


def estimate() -> list[str]:
    """🔁 What a full backfill covers: repos (and ADO projects) in scope, from list calls."""
    scope = scoping.load()
    lines = []
    for src in _platforms():
        if src == "gh":
            infos = github.list_repos(github.client())
        else:
            infos = ado.list_repos(ado.client(), keep=lambda _name: False)  # no per-repo calls
        if scope:
            infos = [i for i in infos if scope.match(src, i.full_name)]
        line = f"{EMOJI[src]} {len(infos)} repos"
        if src == "ado":
            line += f" in {len({i.project for i in infos})} projects"
        lines.append(line + (" in scope" if scope else " (no scope file: all of them)"))
    return lines


def run_backfill(io: IO) -> None:
    """🔁 The first full pull, now (with what it covers) or later."""
    if not _migrated() or not _platforms():
        console.print("❌ needs the database and an org first")
        return
    conn = open_db()
    since = min(data_cmd.last_backfill_since(conn, src)[0] for src in _platforms())
    try:
        with console.status("📚 counting repos in scope…"):
            lines = estimate()
        console.print(
            f"🔁 a full backfill reads every PR, review, work item and commit since {since}:"
        )
        for line in lines:
            console.print(f"   {line}")
    except HttpError as e:
        console.print(f"⚠️ can't size it: {escape(str(e))[:200]}")
    console.print(
        "⏱️ minutes for a few repos, an hour or more for a large ADO org;"
        " devperf data progress --watch follows it from another terminal"
    )
    if not io.confirm("Run the backfill now?", default=True):
        console.print("💡 run it later: devperf data backfill")
        return
    if not _call(data_cmd.backfill, since=None, source=Source.all, repo=None):
        console.print(
            "⚠️ 🔁 the backfill didn't finish cleanly: devperf data status shows the errors,"
            " devperf data sync picks up where it stopped"
        )


def run_schedule(io: IO) -> None:
    """🔁 `devperf setup schedule --at HH:MM`."""
    os_name, backend = setup.host()
    if backend is None:
        console.print(f"⚠️ no launchd or systemd on {os_name}: run devperf data sync from cron")
        return
    while not HHMM.match(at := io.ask("Daily run time, HH:MM local", default="07:00").strip()):
        console.print("❌ a time like 07:00")
    now = "run it once now"
    if not backfill_status().done:
        console.print(
            "⚠️ 🔁 no full pull yet: the job's first run, right after installing, does the whole"
            f" first pull from {config.get('backfill_since')} in the background"
            " (devperf data progress follows it)"
        )
        now = "run it once now (the full first pull)"
    if io.confirm(
        f"Install the daily job ({backend}): devperf data sync and data calendar at {at},"
        f" and {now}?",
        default=True,
    ):
        _call(setup.schedule, at=at, off=False)
    else:
        _offer_skip(io, "schedule")


def run_calendars(io: IO) -> None:
    """🌴 `data calendar`, then each active person's calendar added in Outlook and linked."""
    if not _calendars_apply():
        console.print("💡 🌴 calendars come from the Outlook desktop app on macOS: skipped")
        return
    if not _migrated():
        console.print("❌ 🗄️ no database yet: do the database step first")
        return
    if not io.confirm("Import Outlook's calendars now (devperf data calendar)?", default=True):
        return
    if not _call(data_cmd.calendar, logs=None):
        return
    conn = open_db()
    for p in conn.execute(ACTIVE_UNLINKED).fetchall():
        handle, name = p["handle"], p["name"]
        # Only a calendar that shows up after this point can be theirs.
        seen = {t for (t,) in conn.execute("SELECT token FROM calendar_owners")}
        console.print(
            f"🌴 in Outlook: Calendar → add a calendar → {escape(name)}, then give it a few"
            " seconds to fetch"
        )
        while True:
            how = io.choose(
                f"Link {handle}'s calendar now, skip them, or stop?",
                ["link", "skip", "stop"],
                "link",
            )
            if how == "stop":
                return
            if how == "skip":
                break
            _call(data_cmd.calendar, logs=None)
            new = cal.newest_unlinked(conn)
            if not new or new["token"] in seen:
                console.print(
                    "⚠️ 🌴 no newly added calendar yet: Outlook may still be fetching it"
                    " (paging through their calendar in Outlook helps)"
                )
                continue
            added = (new["added_at"] or "")[:16].replace("T", " ")
            if io.confirm(
                f"Link calendar {new['token'][:8]} (added {added} UTC) to {handle}?", default=True
            ):
                _call(roster_cmd.link_calendar, handle=handle, calendar=new["token"], unlink=False)
            break
    console.print(
        "💡 🌴 your own calendar: devperf roster calendars lists it; link it with"
        " devperf roster link-calendar YOURHANDLE ID"
    )


@dataclass(frozen=True)
class Step:
    key: str
    emoji: str
    title: str
    check: Callable[[], Status]
    run: Callable[[IO], None]
    commands: tuple[str, ...]  # what to run by hand (printed without a terminal)


STEPS = (
    Step(
        "deps",
        "🔧",
        "dependencies and logins",
        deps_status,
        run_deps,
        ("devperf setup deps --install", "gh auth login", "az login"),
    ),
    Step(
        "orgs",
        "🔧",
        "GitHub org / ADO organization",
        orgs_status,
        run_orgs,
        (
            "devperf setup config set gh_org <org>",
            "devperf setup config set ado_org_url https://dev.azure.com/<org>",
        ),
    ),
    Step(
        "settings",
        "🔧",
        "backfill start, tracking start, hours, time zone",
        settings_status,
        run_settings,
        tuple(f"devperf setup config set {key} …" for key, _, _ in SETTINGS),
    ),
    Step("db", "🗄️", "database", db_status, run_db, ("devperf db init",)),
    Step(
        "roster",
        "👥",
        "roster",
        roster_status,
        run_roster,
        (
            "devperf roster import [CSV]   (template: roster/roster.example.csv)",
            "devperf roster add HANDLE --name NAME --from DATE [--gh LOGIN] [--ado UPN]",
        ),
    ),
    Step(
        "scope",
        "📚",
        "repo scope",
        scope_status,
        run_scope,
        ("devperf repos scope --from-roster --dry-run", "devperf repos scope --from-roster"),
    ),
    Step(
        "backfill",
        "🔁",
        "first backfill",
        backfill_status,
        run_backfill,
        ("devperf data backfill",),
    ),
    Step(
        "schedule",
        "🔁",
        "daily job",
        schedule_status,
        run_schedule,
        ("devperf setup schedule --at 07:00",),
    ),
    Step(
        "calendars",
        "🌴",
        "calendars (macOS + Outlook)",
        calendars_status,
        run_calendars,
        ("devperf data calendar", "devperf roster link-calendar HANDLE"),
    ),
)
KEYS = [s.key for s in STEPS]


def _check(step: Step) -> Status:
    """A step's status; one that can't be read is to do, with why."""
    try:
        st = step.check()
        if st.state == TODO and step.key in skipped_steps():
            undo = f"undo: devperf onboard --step {step.key}"
            return Status(SKIPPED, f"you chose: {CAN_SKIP.get(step.key, 'skip it')} · {undo}")
        return st
    except (sqlite3.Error, OSError, UnicodeDecodeError, config.ConfigError) as e:
        return Status(TODO, f"can't tell: {e}")


MARKS = {DONE: "✅ done", TODO: "[yellow]to do[/]", NA: "[dim]n/a[/]", SKIPPED: "[dim]skipped[/]"}


def checklist(commands: bool = False) -> list[Status]:
    """Print every step with its status (and, with `commands`, what to run for the rest)."""
    with console.status("🩺 checking each step…"):
        statuses = [_check(s) for s in STEPS]
    table = Table(box=None, padding=(0, 1), show_header=False)
    for n, (step, st) in enumerate(zip(STEPS, statuses, strict=True), 1):
        mark = MARKS[st.state]
        table.add_row(
            f"{n}.", step.emoji, f"[bold]{step.key}[/]", mark, f"[dim]{escape(st.detail)}[/]"
        )
    console.print(table)
    if commands:
        left = [
            (n, s) for n, (s, st) in enumerate(zip(STEPS, statuses, strict=True), 1) if not st.done
        ]
        for n, step in left:
            console.print(f"{n}. {step.emoji} {step.title}:")
            for cmd in step.commands:
                console.print(f"     {escape(cmd)}", soft_wrap=True)
    return statuses


def run(io: IO, only: str | None = None) -> None:
    """🌱 Show the checklist, then walk the steps from the first unfinished one (or just `only`)."""
    console.print(
        "🌱 [bold]devperf onboard[/] [dim]— Ctrl-C stops at any prompt; what's saved stays[/]"
    )
    statuses = checklist()
    if only:
        n = KEYS.index(only)
        _step(io, n, statuses[n], ask=False)
    else:
        first = next((n for n, st in enumerate(statuses) if not st.done), None)
        if first is None:
            console.print("✅ 🌱 every step is done; change one with devperf onboard --step NAME")
            return
        console.print(f"🚀 resuming at step {first + 1}: {STEPS[first].title}")
        for n in range(first, len(STEPS)):
            st = statuses[n] if n == first else _check(STEPS[n])  # earlier steps change state
            _step(io, n, st, ask=True)
    console.print()
    after = checklist()
    left = sum(not st.done for st in after)
    console.print(
        f"💡 🌱 {left} steps to do: devperf onboard picks up at the first one"
        if left
        else "✅ 🌱 all set: devperf -h lists the reports"
    )


def _step(io: IO, n: int, st: Status, ask: bool) -> None:
    step = STEPS[n]
    if ask and st.done:
        mark = "✅" if st.state == DONE else f"[dim]{st.state}[/]"
        console.print(f"{mark} {n + 1}. {step.emoji} {step.title}: {escape(st.detail)}")
        return
    console.rule(f"{n + 1}. {step.emoji} {step.title}", align="left")
    console.print(f"[dim]{st.state}: {escape(st.detail)}[/]")
    if ask and not io.confirm(f"Set up {step.title} now?", default=True):
        console.print(f"💡 skipped; later: devperf onboard --step {step.key}")
        _offer_skip(io, step.key)
        return
    step.run(io)
    if step.key in skipped_steps() and _check(step).state == DONE:  # set up after all
        _mark_skipped(step.key, False)
