"""🌱 `devperf onboard`: scripted answers, fake gh / az / GitHub / ADO, a temp data home.

Nothing here runs gh, az, launchctl or systemctl, installs anything or calls an API: the
probes, logins, org checks, API clients, the daily job and the pulls are all fakes, and
every prompt is answered from a script that also checks the question it answers.
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from test_teams import ADO_MEMBERS, ADO_PROJECTS, ADO_TEAMS, GH_MEMBERS, GH_TEAMS, GH_USERS
from test_teams import FakeClient as TeamsClient
from typer.testing import CliRunner

from devperf import config, db, deps
from devperf import onboard as wizard
from devperf.cli import app
from devperf.commands import data as data_cmd
from devperf.commands import repos as repos_cmd
from devperf.commands import setup
from devperf.http import HttpError
from devperf.sources import ado, github

runner = CliRunner()
WIDE = {"COLUMNS": "200"}
CTRL_C = object()
ADO_URL = "https://dev.azure.com/acme"
ADO_TEAM = "66df9be7-3586-467b-9c5f-425b29afedfd"


class ScriptedIO:
    """Answers each prompt in order. Each answer is (a fragment the question must contain,
    the answer): "" takes the default, a callable is called for the answer (to change the fake
    world mid-run), CTRL_C raises KeyboardInterrupt. Running out of answers is EOF."""

    def __init__(self, *script):
        self.script = list(script)
        self.asked: list[str] = []
        self.edited: list[Path] = []

    def _next(self, question: str):
        self.asked.append(question)
        if not self.script:
            raise EOFError
        fragment, answer = self.script.pop(0)
        assert fragment in question, f"expected a question about {fragment!r}, got {question!r}"
        if answer is CTRL_C:
            raise KeyboardInterrupt
        return answer() if callable(answer) else answer

    def ask(self, question, default=""):
        return self._next(question) or default

    def confirm(self, question, default=True):
        answer = self._next(question)
        return default if answer == "" else answer in ("y", "yes")

    def choose(self, question, choices, default=None):
        answer = self._next(question) or default
        assert answer in choices, f"{answer!r} isn't one of {choices}"
        return answer

    def edit(self, path):
        self.edited.append(path)


@dataclass
class World:
    """The fake machine: tools on PATH, logins, reachable orgs, the daily job, pulls."""

    tools: set[str] = field(
        default_factory=lambda: {"gh", "az", "azure-devops", "uv", "sqlite3", "apt"}
    )
    logins: dict[str, bool] = field(default_factory=lambda: {"gh": True, "az": True})
    gh_orgs: set[str] = field(default_factory=lambda: {"acme"})
    ado_orgs: set[str] = field(default_factory=lambda: {ADO_URL})
    host: tuple[str, str | None] = ("Linux", "systemd")
    job: Path | None = None
    installed: list[str] = field(default_factory=list)
    scheduled_at: list[str] = field(default_factory=list)
    backfills: int = 0
    gh: TeamsClient | None = None
    ado: TeamsClient | None = None
    found: dict = field(default_factory=dict)  # repos scope --from-roster's answer

    def login(self, tool: str, answer: str = "retry") -> Callable[[], str]:
        def go() -> str:
            self.logins[tool] = True
            return answer

        return go


def _run(world: World):
    def run(cmd, timeout=30):
        if cmd[:3] == ["gh", "auth", "status"]:
            return world.logins["gh"], "" if world.logins["gh"] else "not logged in"
        if cmd[:3] == ["az", "account", "show"]:
            return world.logins["az"], "jdoe@example.org" if world.logins["az"] else "az login"
        raise AssertionError(cmd)

    return run


def gh_repo(name: str) -> dict:
    return {
        "name": name,
        "full_name": f"acme/{name}",
        "node_id": f"R_{name}",
        "default_branch": "main",
        "html_url": f"https://github.com/acme/{name}",
        "created_at": "2025-01-01T00:00:00Z",
        "pushed_at": "2026-11-01T00:00:00Z",
        "archived": False,
    }


def ado_repo(project: str, name: str) -> dict:
    return {
        "id": f"{project}-{name}",
        "name": name,
        "project": {"id": f"p-{project}", "name": project},
        "defaultBranch": "refs/heads/main",
        "webUrl": f"https://dev.azure.com/acme/{project}/_git/{name}",
    }


@pytest.fixture
def world(monkeypatch, tmp_path) -> World:
    """A temp data home with no settings, and every outside call faked."""
    w = World()
    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DEVPERF_CONFIG", str(tmp_path / "home" / "config.toml"))
    for var in ("DEVPERF_WORK_TZ", "DEVPERF_BACKFILL_SINCE"):
        monkeypatch.delenv(var, raising=False)
    config.reload()

    def probe(dep):
        return (dep.name in w.tools, "2.60.0" if dep.name in w.tools else "not on PATH", False)

    def install(cmd, *a, **kw):  # deps.install runs ["sh", "-c", command]
        w.installed.append(cmd[-1])
        w.tools.add("azure-devops")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(deps, "probe", probe)
    monkeypatch.setattr(
        deps.shutil, "which", lambda n, *a, **k: f"/usr/bin/{n}" if n in w.tools else None
    )
    monkeypatch.setattr(deps.subprocess, "run", install)
    monkeypatch.setattr(setup, "_run", _run(w))
    monkeypatch.setattr(
        setup, "gh_org_check", lambda org: (org in w.gh_orgs, "HTTP 404: Not Found")
    )
    monkeypatch.setattr(
        setup, "ado_org_check", lambda url: (url in w.ado_orgs, "TF400813: not authorized")
    )
    monkeypatch.setattr(setup, "host", lambda: w.host)
    monkeypatch.setattr(
        setup,
        "job_status",
        lambda: ("ok", str(w.job)) if w.job else ("missing", f"no daily job ({w.host[1]})"),
    )

    def schedule(at="07:00", off=False):
        w.scheduled_at.append(at)
        w.job = tmp_path / "devperf-daily.timer"

    monkeypatch.setattr(setup, "schedule", schedule)

    def backfill(since=None, source=None, repo=None):
        conn = db.connect()
        for src in wizard._platforms():
            run = db.start_run(conn, src, "backfill", since=config.get("backfill_since"))
            db.finish_run(conn, run, "ok", {})
        w.backfills += 1

    monkeypatch.setattr(data_cmd, "backfill", backfill)
    monkeypatch.setattr(repos_cmd, "roster_repos", lambda conn, source, since: (w.found, False))
    w.gh = TeamsClient(
        {
            "orgs/acme/teams": GH_TEAMS,
            "orgs/acme/teams/platform/members": GH_MEMBERS,
            **GH_USERS,
            "orgs/acme/repos": [gh_repo("api"), gh_repo("web"), gh_repo("old")],
        }
    )
    w.ado = TeamsClient(
        {
            "_apis/projects": ADO_PROJECTS,
            "_apis/projects/Platform/teams": ADO_TEAMS,
            f"_apis/projects/Platform/teams/{ADO_TEAM}/members": ADO_MEMBERS,
            "_apis/git/repositories": {
                "value": [
                    ado_repo("Platform", "web"),
                    ado_repo("Platform", "ops"),
                    ado_repo("apps", "x"),
                ]
            },
        }
    )
    monkeypatch.setattr(github, "client", lambda: w.gh)
    monkeypatch.setattr(ado, "client", lambda: w.ado)
    return w


def statuses() -> dict[str, str]:
    return {s.key: wizard._check(s).state for s in wizard.STEPS}


def people(conn) -> dict[str, tuple]:
    rows = conn.execute(
        "SELECT p.handle, p.name, p.team, group_concat(i.source || ':' || i.external_id, ' ')"
        " FROM people p LEFT JOIN identities i ON i.person_id = p.id GROUP BY p.id"
    ).fetchall()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def interactive(monkeypatch, io: ScriptedIO) -> None:
    """`devperf onboard` as if in a terminal, prompting through `io`."""
    monkeypatch.setattr(wizard, "interactive", lambda: True)
    monkeypatch.setattr(wizard, "IO", lambda: io)


# The whole run ---------------------------------------------------------------------------------


def test_a_scripted_run_sets_up_every_step(world, tmp_path, monkeypatch):
    world.tools.discard("azure-devops")  # az without its extension
    world.logins["gh"] = False
    world.found = {("gh", "acme/api"): {"opened"}, ("ado", "Platform/web"): {"reviewed"}}
    home = tmp_path / "home"
    home.mkdir()
    (home / "roster.csv").write_text(
        "handle,name,gh_login,team\nmchen,Mo Chen,mchen-acme,Platform\n"
    )
    io = ScriptedIO(
        # 1. deps: nothing usable yet; install the az extension
        ("dependencies and logins now?", ""),
        ("Offer to install the missing tools", "y"),
        ("install azure-devops with `az extension add --name azure-devops`", "y"),
        # 2. orgs: a typo while gh isn't logged in, then the right name; the ADO short name
        ("Set up GitHub org", ""),
        ("GitHub org", "acmee"),
        ("Retry", world.login("gh")),
        ("GitHub org", "acme"),
        ("Save gh_org = acme", ""),
        ("Azure DevOps organization", "acme"),
        (f"Save ado_org_url = {ADO_URL}", ""),
        # 3. settings, before anyone is dated from them: a bad date first
        ("Set up backfill start", ""),
        ("Backfill from", "2025-07-01"),
        ("Tracking start", "2026-13-01"),
        ("Tracking start", "2026-03-01"),
        ("working hours", ""),
        ("Time zone", "Europe/Berlin"),
        ("Save these to", ""),
        # 4. database
        ("Set up database now?", ""),
        ("Create the database at", ""),
        # 5. roster: a GitHub team, then an ADO team (jdoe's ADO account joins jdoe), by hand,
        # a CSV; each new person's start date asked (default: the history start)
        ("Set up roster now?", ""),
        ("Add people from", "github"),
        ("Team", "Platform"),
        ("Roster team name", ""),
        ("Add Jane Doe", ""),
        ("Handle", ""),
        ("Name", ""),
        ("On the team since", ""),
        ("Add asmith-acme", "n"),
        ("Add people from", "ado"),
        ("Project", "2"),
        ("Team", "Platform Team"),
        ("Roster team name", "Platform"),
        ("Looks like jdoe: link", "link"),  # by handle and name: "new" is the default
        ("Add Alex Smith", ""),
        ("Handle", "jdoe"),  # taken: link to jdoe, or another handle
        ("jdoe is on the roster", "other"),
        ("Handle", ""),
        ("Name", ""),
        ("On the team since", "2026-02-30"),
        ("On the team since", "2026-02-01"),
        ("Add people from", "hand"),
        ("Handle", "lpark"),
        ("Name", "Lee Park"),
        ("GitHub login", "lpark-acme"),
        ("ADO sign-in", "LPark@example.org"),
        ("Other commit emails", "lee@home.example"),
        ("Team", ""),
        ("On the team since", ""),
        ("Save lpark?", ""),
        ("Add another person by hand?", ""),
        ("Add people from", "csv"),
        ("Roster CSV", ""),
        ("Import all 1", "each"),
        ("Import mchen", "y"),
        ("Add people from", ""),  # done
        # 6. repo scope: write and edit
        ("Set up repo scope now?", ""),
        ("Look up the repos", ""),
        ("Scope file", "edit"),
        # 7. backfill
        ("Set up first backfill now?", ""),
        ("Run the backfill now?", ""),
        # 8. daily job: a bad time first
        ("Set up daily job now?", ""),
        ("Daily run time", "7:75"),
        ("Daily run time", "06:30"),
        ("Install the daily job (systemd)", ""),
    )
    interactive(monkeypatch, io)
    result = runner.invoke(app, ["onboard"], env=WIDE)
    assert result.exit_code == 0, result.output
    assert io.script == [], f"unanswered: {io.script}"
    out = result.output

    assert world.installed == ["az extension add --name azure-devops"]
    assert "gh isn't logged in: run gh auth login" in out
    assert "can't reach acmee: HTTP 404: Not Found" in out
    text = (home / "config.toml").read_text()
    for line in (
        'gh_org = "acme"',
        f'ado_org_url = "{ADO_URL}"',
        'backfill_since = "2025-07-01"',
        'tracking_start = "2026-03-01"',
        'work_hours = "09:00-17:00"',
        'work_tz = "Europe/Berlin"',
    ):
        assert line in text
    assert "token" not in text.lower()

    conn = db.connect(home / "devperf.db")
    assert people(conn) == {
        "jdoe": ("Jane Doe", "Platform", "gh:jdoe ado:jdoe@example.org"),
        "asmith": ("Alex Smith", "Platform", "ado:asmith@example.org"),
        "lpark": ("Lee Park", None, "gh:lpark-acme ado:lpark@example.org"),
        "mchen": ("Mo Chen", "Platform", "gh:mchen-acme"),
    }
    # Everyone's history starts where the backfill does, set before they were added (the CSV
    # row has no date), except asmith, who was given one.
    starts = dict(
        conn.execute(
            "SELECT p.handle, MIN(s.effective_from) FROM people p"
            " JOIN person_status s ON s.person_id = p.id GROUP BY p.id"
        ).fetchall()
    )
    assert starts == {
        "jdoe": "2025-07-01",
        "asmith": "2026-02-01",
        "lpark": "2025-07-01",
        "mchen": "2025-07-01",
    }
    assert conn.execute("SELECT email FROM person_emails").fetchall()[0][0] == "jane@example.org"

    scope = config.repos_file().read_text()
    assert "gh:acme/api\nado:Platform/web\n" in scope
    assert io.edited == [config.repos_file()]
    assert "🐙 3 repos in scope" not in out  # the estimate counts what the scope matches
    assert "🐙 1 repos in scope" in out and "🔷 1 repos in 1 projects in scope" in out
    assert world.backfills == 1
    assert world.scheduled_at == ["06:30"]
    assert statuses() == dict.fromkeys(wizard.KEYS, "done") | {"calendars": "n/a"}
    assert "all set" in out


SET = (("backfill_since", "2026-01-01"), ("work_hours", "09:00-17:00"), ("work_tz", "UTC"))


def test_a_rerun_resumes_at_the_first_unfinished_step_and_ctrl_c_keeps_what_was_saved(
    world, monkeypatch
):
    config.set_value("gh_org", "acme")
    for key, value in SET:
        config.set_value(key, value)
    assert runner.invoke(app, ["db", "init"]).exit_code == 0
    io = ScriptedIO(("Set up roster now?", ""), ("Add people from", CTRL_C))
    interactive(monkeypatch, io)
    result = runner.invoke(app, ["onboard"], env=WIDE)
    assert result.exit_code == 130
    assert io.asked[0] == "Set up roster now?"  # deps, orgs, settings and the database were done
    assert "resuming at step 5: roster" in result.output
    assert "stopped: what was saved stays" in result.output
    assert config.get("gh_org") == "acme"
    assert statuses()["db"] == "done"

    # EOF at a prompt (stdin closed) stops the same way.
    interactive(monkeypatch, ScriptedIO(("Set up roster now?", "")))
    assert runner.invoke(app, ["onboard"]).exit_code == 130


def test_every_step_can_be_skipped(world, monkeypatch):
    world.logins = {"gh": False, "az": False}
    world.host = ("Linux", None)  # no systemd: the daily job is n/a, not asked
    script = []
    for step in wizard.STEPS:
        if step.key not in ("schedule", "calendars"):
            script.append((f"Set up {step.title} now?", "n"))
        if step.key == "scope":  # a step you may not want at all: asked whether to keep it so
            script.append(("Keep it that way (pull every repo)", ""))
    io = ScriptedIO(*script)
    interactive(monkeypatch, io)
    result = runner.invoke(app, ["onboard"], env=WIDE)
    assert result.exit_code == 0, result.output
    assert io.script == []
    assert result.output.count("💡 skipped; later: devperf onboard --step") == 7
    assert "7 steps to do" in result.output
    assert not config.config_file().exists() and not config.db_path().exists()


def test_without_a_terminal_it_prints_the_steps_and_their_commands(world, monkeypatch):
    monkeypatch.setattr(wizard, "IO", lambda: pytest.fail("no prompts without a terminal"))
    result = runner.invoke(app, ["onboard"], env=WIDE)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "no terminal to ask in" in out
    for line in (
        "devperf db init",
        "devperf setup config set gh_org <org>",
        "devperf data backfill",
    ):
        assert line in out
    assert "devperf setup deps --install" not in out  # deps are done: no commands for them

    status = runner.invoke(app, ["onboard", "--status"], env=WIDE)
    assert status.exit_code == 0
    assert "devperf db init" not in status.output and "to do" in status.output


def test_step_runs_one_step_even_when_it_is_done(world, monkeypatch):
    config.set_value("gh_org", "acme")
    io = ScriptedIO(("GitHub org", ""), ("Azure DevOps organization", ""))
    interactive(monkeypatch, io)
    result = runner.invoke(app, ["onboard", "--step", "orgs"], env=WIDE)
    assert result.exit_code == 0, result.output
    assert io.script == []
    assert "acme is reachable" in result.output and "🔷 skipped" in result.output


# Org checks -------------------------------------------------------------------------------------


def test_an_unreachable_ado_org_says_why_and_can_be_skipped_unsaved(world):
    world.ado_orgs = set()
    io = ScriptedIO(
        ("GitHub org", ""),
        ("Azure DevOps organization", "https://dev.azure.com/acme/"),
        ("Retry", "skip"),
    )
    wizard.run_orgs(io)
    assert not config.config_file().exists()
    world.logins["az"] = False
    io = ScriptedIO(
        ("GitHub org", ""),
        ("Azure DevOps organization", "acme.visualstudio.com"),
        ("Retry", "skip"),
    )
    wizard.run_orgs(io)
    assert config.get("ado_org_url") == ""


def test_org_failure_explanations(world, capsys):
    world.ado_orgs = set()
    wizard._why_unreachable("ado", ADO_URL, "TF400813")
    assert "check the name (https://dev.azure.com/<org>)" in capsys.readouterr().out
    world.logins["az"] = False
    wizard._why_unreachable("ado", ADO_URL, "")
    assert "az isn't logged in: run az login" in capsys.readouterr().out
    wizard._why_unreachable("gh", "acme", "HTTP 404")
    assert "the part after github.com/" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("typed", "url"),
    [
        ("acme", ADO_URL),
        ("https://dev.azure.com/acme/", ADO_URL),
        ("acme.visualstudio.com", "https://acme.visualstudio.com"),
        ("", ""),
    ],
)
def test_ado_names_become_urls(typed, url):
    assert wizard.normalize_ado(typed) == url


# The roster's team pickers ------------------------------------------------------------------------


@pytest.fixture
def roster_db(world):
    config.set_value("gh_org", "acme")
    config.set_value("ado_org_url", ADO_URL)
    assert runner.invoke(app, ["db", "init"]).exit_code == 0
    return db.connect()


def test_team_picker_skips_people_already_on_the_roster(world, roster_db):
    assert (
        runner.invoke(
            app, ["roster", "add", "asmith", "--name", "A Smith", "--gh", "ASmith-acme"]
        ).exit_code
        == 0
    )
    io = ScriptedIO(
        ("Add people from", "github"),
        ("Team", "1"),  # API crew, by number: GH_TEAMS sorted by name
        ("Roster team name", ""),
        ("Add Jane Doe", ""),
        ("Handle", "jane"),
        ("Name", "Jane D."),
        ("On the team since", ""),
        ("Add people from", "github"),
        ("Team", "platform"),
        ("Roster team name", ""),
        ("Add people from", "done"),
    )
    world.gh.routes["orgs/acme/teams/api-crew/members"] = GH_MEMBERS
    wizard.run_roster(io)
    assert io.script == []
    assert people(roster_db) == {
        "asmith": ("A Smith", None, "gh:ASmith-acme"),
        "jane": ("Jane D.", "API crew", "gh:jdoe"),
    }


def test_github_teams_without_read_org_say_how_to_add_it(world, roster_db, capsys):
    def forbidden(path, params=None):
        raise HttpError(
            "403 GET https://api.github.com/orgs/acme/teams: Resource not accessible", 403
        )

    world.gh.get = forbidden
    wizard.run_roster(ScriptedIO(("Add people from", "github"), ("Add people from", "done")))
    out = capsys.readouterr().out
    assert "can't list acme's teams" in out
    assert "gh auth refresh -s read:org" in out


def test_csv_import_is_confirmed_and_a_missing_file_is_explained(
    world, roster_db, tmp_path, capsys
):
    io = ScriptedIO(
        ("Add people from", "csv"),
        ("Roster CSV", str(tmp_path / "nope.csv")),
        ("Add people from", "csv"),
        ("Roster CSV", ""),
        ("Add people from", "done"),
    )
    csv = config.roster_csv()
    csv.write_text("handle,name\nmchen,Mo Chen\n")
    io.script.insert(4, ("Import all 1", "none"))
    wizard.run_roster(io)
    assert io.script == []
    assert "no file at" in capsys.readouterr().out
    assert people(roster_db) == {}


# Calendars (macOS + Outlook) ---------------------------------------------------------------------


def test_calendars_link_each_person_on_macos(world, roster_db, monkeypatch, tmp_path):
    world.host = ("macOS", "launchd")
    logs = tmp_path / "Osa"
    logs.mkdir()
    monkeypatch.setenv("DEVPERF_OUTLOOK_LOGS", str(logs))
    for handle in ("jdoe", "asmith"):
        assert (
            runner.invoke(app, ["roster", "add", handle, "--name", handle.title()]).exit_code == 0
        )
    assert statuses()["calendars"] == "to do"
    # The first import finds a calendar added earlier (unlinked); the next one, asmith's.
    added = iter([("aaaa1111bbbb2222", "10:00"), None, ("cccc3333dddd4444", "10:05")])

    def calendar(logs=None):  # what Outlook has fetched by now
        conn = db.connect()
        if got := next(added, None):
            token, at = got
            conn.execute(
                "INSERT INTO calendar_owners (token, first_seen_at, last_seen_at, added_at)"
                " VALUES (?, '2026-11-30T10:00:00Z', '2026-11-30T10:00:00Z', ?)",
                (token, f"2026-11-30T{at}:00Z"),
            )
            conn.commit()

    monkeypatch.setattr(data_cmd, "calendar", calendar)
    io = ScriptedIO(
        ("Import Outlook's calendars now", ""),
        ("Link asmith's calendar", "link"),  # nothing new yet: aaaa… was there before
        ("Link asmith's calendar", "link"),
        ("to asmith?", ""),
        ("Link jdoe's calendar", "skip"),
    )
    wizard.run_calendars(io)
    assert io.script == []
    linked = roster_db.execute(
        "SELECT o.token, p.handle FROM calendar_owners o JOIN people p ON p.id = o.person_id"
    ).fetchall()
    assert [tuple(x) for x in linked] == [("cccc3333dddd4444", "asmith")]
    assert statuses()["calendars"] == "to do"  # jdoe was skipped


def test_calendars_are_not_applicable_off_macos(world):
    assert wizard.calendars_status().state == "n/a"
    world.host = ("macOS", "launchd")  # but Outlook's folder isn't there
    assert wizard.calendars_status().state == "n/a"


def test_onboard_shows_in_help_and_completes_in_zsh():
    import typer

    from devperf.completion import zsh_script

    out = runner.invoke(app, ["-h"], env=WIDE).output
    assert "🌱 onboard" in out and "devperf onboard" in out and "[--status]" in out
    script = zsh_script(typer.main.get_command(app))
    assert "_devperf_onboard() {" in script and "'onboard:🌱 Guided setup" in script


def test_github_then_ado_teams_add_accounts_to_the_same_people(world, roster_db, capsys):
    world.gh.routes["users/asmith-acme"] = {"login": "asmith-acme", "name": "Alex Smith"}
    io = ScriptedIO(
        ("Add people from", "github"),
        ("Team", "Platform"),
        ("Roster team name", ""),
        ("Add Jane Doe", ""),
        ("Handle", ""),
        ("Name", ""),
        ("On the team since", ""),
        ("Add Alex Smith", ""),
        ("Handle", "asmith"),
        ("Name", ""),
        ("On the team since", ""),
        ("Add people from", "ado"),
        ("Project", "Platform"),
        ("Team", "Platform Team"),
        ("Roster team name", ""),
        ("Looks like jdoe: link", "link"),  # the handle and the name match
        ("Looks like asmith: link", "link"),
        ("Add people from", "hand"),  # an extra email for jdoe, by hand
        ("Handle", "jdoe"),
        ("jdoe is on the roster", "link"),
        ("GitHub login", ""),
        ("ADO sign-in", ""),
        ("Other commit emails", "jd@home.example;"),
        ("Save jdoe?", ""),
        ("Add another person by hand?", ""),
        ("Add people from", "done"),
    )
    wizard.run_roster(io)
    assert io.script == []
    assert people(roster_db) == {
        "jdoe": ("Jane Doe", "Platform", "gh:jdoe ado:jdoe@example.org"),
        "asmith": ("Alex Smith", "Platform", "gh:asmith-acme ado:asmith@example.org"),
    }
    emails = {e for (e,) in roster_db.execute("SELECT email FROM person_emails")}
    assert emails == {"jane@example.org", "jd@home.example"}
    # Linking kept their history: one status period each, from when they were added.
    periods = roster_db.execute("SELECT COUNT(*) FROM person_status").fetchone()[0]
    assert periods == 2


def test_after_the_first_pull_a_new_hire_starts_today(world, roster_db):
    from datetime import date

    world.found = {}
    config.set_value("backfill_since", "2026-01-01")
    run = db.start_run(roster_db, "gh", "backfill", since="2026-01-01")
    db.finish_run(roster_db, run, "ok", {})
    io = ScriptedIO(
        ("Handle", "newbie"),
        ("Name", "New Person"),
        ("GitHub login", "newbie-acme"),
        ("ADO sign-in", ""),
        ("Other commit emails", ""),
        ("Team", ""),
        ("On the team since", ""),
        ("Save newbie?", ""),
        ("Add another", ""),
    )
    wizard._by_hand(io, roster_db)
    start = roster_db.execute("SELECT effective_from FROM person_status").fetchone()[0]
    assert start == date.today().isoformat()


def test_moving_the_backfill_start_earlier_offers_to_move_the_roster_back(world, roster_db):
    config.set_value("backfill_since", "2026-01-01")
    for handle in ("jdoe", "asmith"):
        assert (
            runner.invoke(
                app, ["roster", "add", handle, "--name", "X", "--from", "2026-01-01"]
            ).exit_code
            == 0
        )
    assert (
        runner.invoke(
            app, ["roster", "add", "late", "--name", "L", "--from", "2026-06-01"]
        ).exit_code
        == 0
    )
    io = ScriptedIO(
        ("Backfill from", "2025-07-01"),
        ("Tracking start", ""),
        ("working hours", ""),
        ("Time zone", "UTC"),
        ("Save these to", ""),
        ("Move their start back to 2025-07-01", "each"),
        ("Move asmith back", "y"),
        ("Move jdoe back", "n"),
    )
    wizard.run_settings(io)
    assert io.script == []
    starts = dict(
        roster_db.execute(
            "SELECT p.handle, MIN(s.effective_from) FROM people p"
            " JOIN person_status s ON s.person_id = p.id GROUP BY p.id"
        ).fetchall()
    )
    assert starts == {"jdoe": "2026-01-01", "asmith": "2025-07-01", "late": "2026-06-01"}


def test_a_github_sso_refusal_says_to_authorize_the_token(world, roster_db, capsys):
    from email.message import Message

    headers = Message()
    headers["X-GitHub-SSO"] = (
        "required; url=https://github.com/orgs/acme/sso?authorization_request=x"
    )

    def sso(path, params=None):
        raise HttpError(
            "403 GET https://api.github.com/orgs/acme/teams: Resource protected by"
            " organization SAML enforcement",
            403,
            headers,
        )

    world.gh.get = sso
    wizard.run_roster(ScriptedIO(("Add people from", "github"), ("Add people from", "done")))
    out = capsys.readouterr().out
    assert "uses SSO" in out and "https://github.com/orgs/acme/sso" in out
    assert "read:org" not in out


def test_skips_you_mean_are_kept_so_a_rerun_reaches_all_set(world, roster_db, monkeypatch):
    for key, value in SET:
        config.set_value(key, value)
    assert (
        runner.invoke(app, ["roster", "add", "jdoe", "--name", "J", "--gh", "jdoe"]).exit_code == 0
    )
    data_cmd.backfill()
    io = ScriptedIO(
        ("Set up repo scope now?", "n"),
        ("Keep it that way (pull every repo)", "y"),
        ("Set up daily job now?", ""),
        ("Daily run time", ""),
        ("Install the daily job", "n"),
        ("Keep it that way (no daily job)", "y"),
    )
    interactive(monkeypatch, io)
    result = runner.invoke(app, ["onboard"], env=WIDE)
    assert result.exit_code == 0, result.output
    assert io.script == []
    assert config.get("onboard_skipped") == "scope,schedule"
    assert "all set" in result.output
    assert statuses()["scope"] == "skipped"
    assert "skipped" in runner.invoke(app, ["onboard", "--status"], env=WIDE).output
    scope = wizard._check(wizard.STEPS[wizard.KEYS.index("scope")])
    assert scope.detail == "you chose: pull every repo · undo: devperf onboard --step scope"

    # Setting it up after all clears the mark.
    world.found = {("gh", "acme/api"): {"opened"}, ("ado", "Alpha/api"): {"opened"}}
    io = ScriptedIO(("Look up the repos", ""), ("Scope file", "accept"))
    interactive(monkeypatch, io)
    assert runner.invoke(app, ["onboard", "--step", "scope"]).exit_code == 0
    assert config.get("onboard_skipped") == "schedule"


def test_a_scope_that_leaves_out_a_configured_platform_is_not_done(
    world, roster_db, monkeypatch, capsys
):
    for key, value in (("gh_org", "acme"), ("ado_org_url", "https://dev.azure.com/acme")):
        config.set_value(key, value)
    runner.invoke(app, ["roster", "add", "jdoe", "--name", "J", "--gh", "jdoe"])
    world.found = {("ado", "Alpha/api"): {"opened"}}  # GitHub found nothing
    wizard.run_scope(ScriptedIO(("Look up the repos", ""), ("Scope file", "accept")))
    said = capsys.readouterr()
    out = " ".join((said.out + said.err).split())
    assert "no line that can match 🐙 gh repos, so none are pulled; add a line `gh:*/*`" in out
    status = wizard.scope_status()
    assert status.state == "to do" and status.detail.endswith(
        "leaves out every gh repo: add gh:*/*"
    )
    config.repos_file().write_text(config.repos_file().read_text() + "gh:*/*\n")
    assert wizard.scope_status().state == "done"


def test_the_daily_job_warns_when_it_would_do_the_first_full_pull(world, capsys):
    config.set_value("gh_org", "acme")
    io = ScriptedIO(("Daily run time", ""), ("(the full first pull)?", ""))
    wizard.run_schedule(io)
    assert "no full pull yet" in capsys.readouterr().out
    assert world.scheduled_at == ["07:00"]


def test_statuses_for_an_empty_scope_a_stale_job_and_a_running_sync(world, roster_db, monkeypatch):
    config.repos_file().parent.mkdir(parents=True, exist_ok=True)
    config.repos_file().write_text("# nothing yet\n")
    assert wizard.scope_status().state == "to do"
    monkeypatch.setattr(
        setup, "job_status", lambda: ("stale", "x.timer runs with another data home")
    )
    assert (
        wizard.schedule_status().detail
        == "x.timer runs with another data home: run devperf setup schedule again"
    )
    db.start_run(roster_db, "gh", "sync")  # a sync from the backfill date, still running
    db.start_run(roster_db, "ado", "sync")
    st = wizard.backfill_status()
    assert st.done and "running" in st.detail


def test_edit_without_an_editor_says_where_the_file_is(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.setattr(wizard.shutil, "which", lambda name: None)
    wizard.IO().edit(tmp_path / "repos.txt")
    assert f"edit {tmp_path / 'repos.txt'} yourself" in capsys.readouterr().out
    monkeypatch.setenv("EDITOR", "no-such-editor-here --wait")
    wizard.IO().edit(tmp_path / "repos.txt")
    assert "no editor found" in capsys.readouterr().out


def test_linking_never_moves_an_email_or_touches_status(world, roster_db, capsys):
    for args in (
        ["roster", "add", "jdoe", "--name", "Jane Doe", "--gh", "jdoe"],
        ["roster", "add", "other", "--name", "Other", "--email", "jane@example.org"],
    ):
        assert runner.invoke(app, args).exit_code == 0
    roster_db.execute("DELETE FROM person_status WHERE person_id = 1")  # no open status
    roster_db.commit()
    wizard._save_people(
        roster_db,
        [wizard._link_row(roster_db, "jdoe", [], ["jdoe@example.org"], ["jane@example.org"])],
    )
    assert "jdoe: email jane@example.org already belongs to other" in capsys.readouterr().out
    owner = roster_db.execute(
        "SELECT p.handle FROM person_emails e JOIN people p ON p.id = e.person_id"
    ).fetchone()[0]
    assert owner == "other"
    assert people(roster_db)["jdoe"][2] == "gh:jdoe ado:jdoe@example.org"
    assert (
        roster_db.execute("SELECT COUNT(*) FROM person_status WHERE person_id = 1").fetchone()[0]
        == 0
    )


def test_a_match_by_email_defaults_to_link_and_by_name_to_new(world, roster_db, capsys):
    assert (
        runner.invoke(
            app, ["roster", "add", "jane", "--name", "J D", "--email", "jane@example.org"]
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["roster", "add", "asmith", "--name", "Someone Else"]).exit_code == 0
    world.gh.routes["users/asmith-acme"] = {"login": "asmith-acme", "name": "Someone Else"}
    io = ScriptedIO(
        ("Roster team name", ""),
        ("Looks like jane", ""),  # jdoe's public email is jane's: link
        ("Looks like asmith", ""),  # only the name matches: a new person
        ("Handle", "asmith2"),
        ("Name", ""),
        ("On the team since", "2999-01-01"),
        ("in the future", ""),  # no: asked again
        ("On the team since", ""),
    )
    wizard._add_members(
        io, roster_db, wizard.github.team_members(world.gh, "acme", "platform"), "Platform"
    )
    assert io.script == []
    out = capsys.readouterr().out
    assert "on the roster (same email): jane (J D) jane@example.org" in out
    assert "on the roster (same handle or name): asmith (Someone Else)" in out
    got = people(roster_db)
    assert got["jane"][2] == "gh:jdoe" and got["asmith2"][2] == "gh:asmith-acme"
