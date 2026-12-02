"""🔧 Settings: env var > config.toml > default (flags beat all), the file, and `setup config`."""

import os
import sys
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devperf import config
from devperf.cli import app
from devperf.commands import setup
from devperf.metrics import Filters, Period

runner = CliRunner()

# key: (a value for the file, a value for the env var, what each resolves to)
SAMPLES = {
    "db": ('"/f/devperf.db"', "/e/devperf.db", Path("/f/devperf.db"), Path("/e/devperf.db")),
    "raw_dir": ('"/f/raw"', "/e/raw", Path("/f/raw"), Path("/e/raw")),
    "roster": ('"/f/roster.csv"', "/e/r.csv", Path("/f/roster.csv"), Path("/e/r.csv")),
    "repos_file": ('"/f/repos.txt"', "/e/repos.txt", Path("/f/repos.txt"), Path("/e/repos.txt")),
    "notes": ('"/f/1x1"', "/e/1x1", Path("/f/1x1"), Path("/e/1x1")),
    "outlook_logs": ('"/f/Osa"', "/e/Osa", Path("/f/Osa"), Path("/e/Osa")),
    "gh_org": ('"acme"', "example", "acme", "example"),
    "ado_org_url": (
        '"https://dev.azure.com/acme"',
        "https://dev.azure.com/example",
        "https://dev.azure.com/acme",
        "https://dev.azure.com/example",
    ),
    "backfill_since": ("2025-06-01", "2025-07-01", "2025-06-01", "2025-07-01"),
    "tracking_start": ('"2026-03-01"', "2026-04-01", "2026-03-01", "2026-04-01"),
    "dormant_days": ("30", "90", 30, 90),
    "score_spread": ("0.2", "0.1", 0.2, 0.1),
    "rate_prior_n": ("0", "2.5", 0.0, 2.5),
    "min_availability": ("0.5", "0", 0.5, 0.0),
    "work_hours": ('"08:00-16:00"', "mon-thu 09:00-17:00", "08:00-16:00", "mon-thu 09:00-17:00"),
    "work_tz": ('"Europe/Berlin"', "Asia/Kolkata", "Europe/Berlin", "Asia/Kolkata"),
    "focus_min_h": ("1.5", "3", 1.5, 3.0),
    "verbose": ("true", "0", True, False),
    "onboard_skipped": ('"scope"', "scope,schedule", "scope", "scope,schedule"),
}


@pytest.fixture
def cfg(tmp_path, monkeypatch) -> Path:
    """The config file in use (not written yet), with no setting from the environment."""
    path = tmp_path / "settings" / "config.toml"
    for s in config.SETTINGS.values():
        monkeypatch.delenv(s.env, raising=False)
    return path


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    config.reload()


def test_every_setting_has_a_sample():
    assert set(SAMPLES) == set(config.SETTINGS)


@pytest.mark.parametrize("key", list(SAMPLES))
def test_each_setting_resolves_env_over_file_over_default(cfg, monkeypatch, key):
    in_file, in_env, from_file, from_env = SAMPLES[key]
    s = config.SETTINGS[key]
    assert config.resolve(key).source == "default"
    write(cfg, f"{key} = {in_file}\n")
    r = config.resolve(key)
    assert (r.value, r.source, r.where) == (from_file, "file", str(cfg))
    monkeypatch.setenv(s.env, in_env)
    r = config.resolve(key)
    assert (r.value, r.source, r.shadowed) == (from_env, "env", True)
    assert config.get(key) == from_env
    monkeypatch.setenv(s.env, "")  # an empty variable counts as unset
    assert config.get(key) == from_file


def test_named_accessors_read_the_same_settings(cfg):
    write(cfg, 'db = "/f/x.db"\nnotes = "/f/n"\nroster = "/f/r.csv"\nraw_dir = "/f/raw"\n')
    assert config.db_path() == Path("/f/x.db")
    assert config.notes_dir() == Path("/f/n")
    assert config.roster_csv() == Path("/f/r.csv")
    assert config.raw_dir() == Path("/f/raw")


def test_the_db_flag_beats_env_and_file(cfg, monkeypatch, tmp_path):
    write(cfg, 'db = "/f/file.db"\n')
    monkeypatch.setenv("DEVPERF_DB", "/e/env.db")
    assert config.db_path() == Path("/e/env.db")
    runner.invoke(app, ["-V"])  # --db reads DEVPERF_DB too: that's still the env var
    assert config.resolve("db").source == "env"
    runner.invoke(app, ["--db", str(tmp_path / "flag.db"), "-V"])
    r = config.resolve("db")
    assert (r.value, r.source, r.where) == (tmp_path / "flag.db", "flag", "--db")
    assert dict((k, src) for k, _, src, _ in config.rows())["db"] == "flag --db"


def test_verbose_takes_any_value_from_the_environment(cfg, monkeypatch):
    for value, on in [("1", True), ("yes", True), ("whatever", True), ("0", False), ("off", False)]:
        monkeypatch.setenv("DEVPERF_VERBOSE", value)
        assert config.get("verbose") is on


def test_relative_paths_in_the_file_are_relative_to_its_folder(cfg):
    write(cfg, 'db = "sub/x.db"\nnotes = "~/notes"\n')
    assert config.db_path() == cfg.parent / "sub" / "x.db"
    assert config.notes_dir() == Path.home() / "notes"


def test_a_toml_date_works_like_a_string(cfg):
    write(cfg, "tracking_start = 2026-03-01\nbackfill_since = '2025-01-01'\n")
    assert config.get("tracking_start") == "2026-03-01"
    assert config.get("backfill_since") == "2025-01-01"


def test_the_file_is_read_once_per_process(cfg):
    write(cfg, 'gh_org = "acme"\n')
    assert config.get("gh_org") == "acme"
    cfg.write_text('gh_org = "example"\n')
    assert config.get("gh_org") == "acme"
    config.reload()
    assert config.get("gh_org") == "example"


def test_the_file_lives_in_the_data_home_unless_devperf_config_says(monkeypatch, tmp_path):
    monkeypatch.delenv("DEVPERF_CONFIG")
    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home"))
    assert config.config_file() == tmp_path / "home" / "config.toml"
    monkeypatch.setenv("DEVPERF_CONFIG", str(tmp_path / "elsewhere.toml"))
    assert config.config_file() == tmp_path / "elsewhere.toml"


def test_the_data_home_never_comes_from_the_file(monkeypatch, tmp_path):
    monkeypatch.delenv("DEVPERF_CONFIG")
    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home"))
    write(tmp_path / "home" / "config.toml", f'home = "{tmp_path / "other"}"\n')
    assert config.data_home() == tmp_path / "home"
    assert config.db_path() == tmp_path / "home" / "devperf.db"
    assert config.unknown_keys() == [f"home: {config.NOT_IN_FILE['home']}"]
    with pytest.raises(config.ConfigError, match="DEVPERF_HOME"):
        config.set_value("home", str(tmp_path / "other"))


@pytest.mark.parametrize(
    ("line", "says"),
    [
        ("dormant_days = 'soon'", "must be a whole number ≥ 1"),
        ("dormant_days = 0", "must be a whole number ≥ 1"),
        ("dormant_days = 2.5", "must be a whole number ≥ 1"),
        ("score_spread = 0", "must be a number > 0"),
        ("rate_prior_n = -1", "must be a number ≥ 0"),
        ("rate_prior_n = 'nan'", "must be a number ≥ 0"),
        ("min_availability = 1.5", "must be a number between 0 and 1"),
        ("focus_min_h = true", "must be a number ≥ 0"),
        ("backfill_since = '2026-13-01'", "must be a date, YYYY-MM-DD"),
        ("tracking_start = 'next monday'", "must be a date, YYYY-MM-DD"),
        ("work_tz = 'Mars/Base'", "must be an IANA time zone"),
        ("work_hours = '9-5'", "must be working hours"),
        ("ado_org_url = 'dev.azure.com/acme'", "must be a URL"),
        ("gh_org = 42", "must be a string"),
        ("db = ''", "must be a path"),
        ("verbose = 2", "must be true or false"),
        ('gh_org = "ac\\u007fme"', "must not contain control characters"),
    ],
)
def test_a_bad_value_in_the_file_names_the_key_and_the_file(cfg, line, says):
    write(cfg, f"# settings\n{line}\n")
    key = line.split()[0]
    with pytest.raises(config.ConfigError) as e:
        config.get(key)
    assert str(e.value).startswith(f"{key} in {cfg} {says}")
    assert str(e.value).count(", got ") == 1
    assert config.problems() == [str(e.value)]


def test_a_bad_env_value_names_the_variable(cfg, monkeypatch):
    monkeypatch.setenv("DEVPERF_DORMANT_DAYS", "lots")
    with pytest.raises(config.ConfigError, match="^DEVPERF_DORMANT_DAYS must be a whole number"):
        config.get("dormant_days")
    write(cfg, "dormant_days = 'also bad'\n")
    monkeypatch.setenv("DEVPERF_DORMANT_DAYS", "30")
    assert config.get("dormant_days") == 30  # env wins, so the file's value isn't used


def test_a_file_that_isnt_toml_names_the_file(cfg):
    write(cfg, "gh_org = acme\n")
    with pytest.raises(config.ConfigError, match=f"config file {cfg} isn't valid TOML"):
        config.get("gh_org")
    assert len(config.problems()) == 1


def test_a_bad_setting_stops_a_command_with_a_message_not_a_traceback(cfg, monkeypatch, capsys):
    write(cfg, "db = 5\n")
    monkeypatch.setattr(sys, "argv", ["devperf", "db", "migrate"])
    from devperf.cli import run

    with pytest.raises(SystemExit) as e:
        run()
    assert e.value.code == 2
    assert f"❌ 🔧 db in {cfg} must be a string, got 5" in capsys.readouterr().err.replace("\n", "")


# --- neutral defaults ---------------------------------------------------------------------------


def test_defaults_are_neutral(cfg, monkeypatch):
    assert config.get("tracking_start") is None
    assert config.get("backfill_since") == f"{date.today().year}-01-01"
    assert config.get("gh_org") == config.get("ado_org_url") == ""
    monkeypatch.setattr(config, "system_zone", lambda: "Asia/Kolkata")
    assert config.get("work_tz") == "Asia/Kolkata"
    monkeypatch.setattr(config, "system_zone", lambda: None)
    assert config.get("work_tz") == "UTC"
    assert dict((k, src) for k, _, src, _ in config.rows())["work_tz"].endswith(
        "(no system zone found)"
    )


@pytest.fixture
def zone_files(tmp_path, monkeypatch):
    """A fake /etc/localtime and /etc/timezone under tmp_path, and no TZ."""
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(config, "LOCALTIME", tmp_path / "etc" / "localtime")
    monkeypatch.setattr(config, "TIMEZONE_FILE", tmp_path / "etc" / "timezone")
    (tmp_path / "etc").mkdir()
    config.system_zone.cache_clear()
    yield tmp_path
    config.system_zone.cache_clear()


def _zone_file(root: Path, rel: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"TZif")
    return path


def test_the_system_zone_on_linux(zone_files):
    _zone_file(zone_files, "usr/share/zoneinfo/Europe/Berlin")
    os.symlink("../usr/share/zoneinfo/Europe/Berlin", zone_files / "etc" / "localtime")
    assert config.system_zone() == "Europe/Berlin"


def test_the_system_zone_on_macos_through_zoneinfo_default(zone_files):
    # /etc/localtime → /var/db/timezone/zoneinfo/Australia/Sydney, and that folder is itself a
    # link to /usr/share/zoneinfo.default, so the final target's folder isn't named zoneinfo
    real = zone_files / "usr" / "share" / "zoneinfo.default"
    _zone_file(real, "Australia/Sydney")
    (zone_files / "var" / "db" / "timezone").mkdir(parents=True)
    os.symlink(real, zone_files / "var" / "db" / "timezone" / "zoneinfo")
    link = zone_files / "var" / "db" / "timezone" / "zoneinfo" / "Australia" / "Sydney"
    os.symlink(link, zone_files / "etc" / "localtime")
    assert os.path.realpath(zone_files / "etc" / "localtime").endswith(
        "zoneinfo.default/Australia/Sydney"
    )
    assert config.system_zone() == "Australia/Sydney"
    (zone_files / "etc" / "localtime").unlink()  # linked straight to zoneinfo.default/…
    os.symlink(real / "Australia" / "Sydney", zone_files / "etc" / "localtime")
    config.system_zone.cache_clear()
    assert config.system_zone() == "Australia/Sydney"


def test_the_system_zone_from_tz_etc_timezone_or_none(zone_files, monkeypatch):
    assert config.system_zone() is None  # no link, no file: the default falls back to UTC
    (zone_files / "etc" / "timezone").write_text("Asia/Kolkata\n")
    config.system_zone.cache_clear()
    assert config.system_zone() == "Asia/Kolkata"
    monkeypatch.setenv("TZ", ":Europe/Berlin")
    config.system_zone.cache_clear()
    assert config.system_zone() == "Europe/Berlin"
    monkeypatch.setenv("TZ", "Not/AZone")  # not a zone: the next source wins
    config.system_zone.cache_clear()
    assert config.system_zone() == "Asia/Kolkata"


@pytest.mark.parametrize("period", [Period.tracked, Period.baseline])
def test_the_tracked_and_baseline_periods_say_how_to_set_a_tracking_start(cfg, period):
    with pytest.raises(ValueError, match="setup config set tracking_start YYYY-MM-DD"):
        Filters(period=period).window()
    assert Filters().window() == (config.get("backfill_since"), None)
    for cmd in (["contributions"], ["rank"], ["curve"], ["rank-over-time"]):
        result = runner.invoke(app, ["report", *cmd, "--period", period.value])
        assert result.exit_code == 2, cmd
        assert "needs a tracking start" in result.output
        assert "DEVPERF_TRACKING_START" in result.output
    write(cfg, "tracking_start = '2026-03-01'\n")
    assert Filters(period=period).window()[period == Period.baseline] == "2026-03-01"


# --- where history starts ---------------------------------------------------------------------


def _backfilled(since: str):
    from devperf import db

    conn = db.connect(Path(":memory:"))
    db.migrate(conn)
    db.finish_run(conn, db.start_run(conn, "ado", "backfill", since=since), "ok", {})
    db.finish_run(conn, db.start_run(conn, "gh", "backfill", since="2026-05-01"), "ok", {})
    db.finish_run(conn, db.start_run(conn, "gh", "backfill", "2025-01-01", "acme/x"), "ok", {})
    return conn


def test_history_starts_at_the_earliest_full_backfill_not_this_new_year(cfg, monkeypatch):
    from devperf import db

    monkeypatch.setattr(config, "today", lambda: date(2027, 1, 4))
    assert config.get("backfill_since") == "2027-01-01"  # the default for a first backfill
    conn = _backfilled("2026-01-01")
    assert db.history_start(conn) == "2026-01-01"  # a --repo backfill (scope set) doesn't count
    empty = _backfilled("2026-01-01")
    empty.execute("DELETE FROM sync_runs")
    assert db.history_start(empty) == "2027-01-01"  # nothing pulled yet
    monkeypatch.setenv("DEVPERF_BACKFILL_SINCE", "2026-03-01")  # set on purpose: it wins
    assert db.history_start(conn) == "2026-03-01"


def test_the_default_report_window_keeps_last_years_history(cfg, monkeypatch):
    from devperf.commands import report
    from devperf.metrics import Col, Report

    monkeypatch.setattr(config, "today", lambda: date(2027, 1, 4))
    conn = _backfilled("2026-01-01")
    calls = []

    def rank(conn, f, grain, values):
        calls.append(f.window())
        return Report("rank", [Col("person", "text")], [["ann"]])

    monkeypatch.setattr(report, "open_db", lambda: conn)
    monkeypatch.setattr(report.metrics, "rank", rank)
    result = runner.invoke(app, ["report", "rank"])
    assert result.exit_code == 0, result.output
    assert calls == [("2026-01-01", None)]
    assert "2026-01-01 → now" in " ".join(result.output.split())


def test_a_repo_with_no_dates_is_dated_from_where_history_starts(cfg, monkeypatch):
    from devperf import repos
    from devperf.models import RepoInfo

    monkeypatch.setattr(config, "today", lambda: date(2027, 1, 4))
    conn = _backfilled("2026-01-01")
    bare = RepoInfo(
        source="gh",
        org="acme",
        project=None,
        name="foo",
        full_name="acme/foo",
        external_id="R1",
        default_branch="main",
        url=None,
        created_at=None,
        pushed_at=None,
        is_archived=False,
    )
    repos.reconcile(conn, "gh", [bare], date(2027, 1, 4))
    row = conn.execute("SELECT state, effective_from FROM repo_state").fetchall()
    assert [tuple(r) for r in row] == [("dormant", "2026-01-01")]  # not 2027-01-01


# --- set / unset ----------------------------------------------------------------------------------


def test_set_and_unset_round_trip_keeping_comments_and_unknown_keys(cfg):
    write(cfg, "# 🔧 my settings\ngh_org = 'o#ld'  # the org\nlater = 1\n\n[extra]\nx = 2\n")
    os.chmod(cfg, 0o600)
    config.set_value("gh_org", "acme")
    config.set_value("dormant_days", "30")
    config.set_value("work_tz", "Europe/Berlin")
    assert cfg.read_text() == (
        "# 🔧 my settings\n"
        'gh_org = "acme"  # the org\n'
        "later = 1\n"
        "\n"
        "dormant_days = 30\n"
        'work_tz = "Europe/Berlin"\n'
        "[extra]\n"
        "x = 2\n"
    )
    assert (config.get("gh_org"), config.get("dormant_days")) == ("acme", 30)
    assert cfg.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in cfg.parent.iterdir()] == ["config.toml"]  # no temp file left
    assert config.unset_value("dormant_days") is True
    assert config.unset_value("dormant_days") is False
    assert config.unset_value("later") is True  # unknown keys can be cleaned up
    assert config.get("dormant_days") == 60
    assert "dormant_days" not in cfg.read_text() and "later" not in cfg.read_text()
    assert "# 🔧 my settings" in cfg.read_text()


def test_set_creates_the_file_and_stores_typed_values(cfg, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert config.set_value("rate_prior_n", "2.5") == 2.5
    config.set_value("verbose", "yes")
    assert config.set_value("db", "rel/x.db") == tmp_path / "rel" / "x.db"  # stored absolute
    config.set_value("gh_org", 'we"ird\\')
    assert config.read_file() == {
        "rate_prior_n": 2.5,
        "verbose": True,
        "db": str(tmp_path / "rel" / "x.db"),
        "gh_org": 'we"ird\\',
    }


def test_set_validates_and_leaves_the_file_alone(cfg):
    write(cfg, "gh_org = 'acme'\n")
    for key, value, says in [
        ("dormant_days", "soon", "dormant_days must be a whole number ≥ 1, got 'soon'"),
        ("nope", "1", "unknown setting 'nope'"),
    ]:
        with pytest.raises(config.ConfigError, match=says):
            config.set_value(key, value)
    assert cfg.read_text() == "gh_org = 'acme'\n"
    write(cfg, "gh_org = acme\n")  # not TOML: refuse rather than guess
    with pytest.raises(config.ConfigError, match="isn't valid TOML"):
        config.set_value("dormant_days", "30")


def test_set_refuses_control_characters_and_writes_through_a_symlink(cfg, tmp_path):
    with pytest.raises(config.ConfigError, match="must not contain control characters"):
        config.set_value("gh_org", "ac\x7fme")
    result = runner.invoke(app, ["setup", "config", "set", "gh_org", "a\x00b"])
    assert result.exit_code == 2 and "❌ 🔧 gh_org must not contain control characters" in (
        result.output
    )
    real = tmp_path / "dotfiles" / "devperf.toml"
    write(real, "# kept\n")
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.symlink_to(real)
    config.set_value("gh_org", "acme")
    assert cfg.is_symlink() and real.read_text() == '# kept\ngh_org = "acme"\n'


def test_set_refuses_to_guess_at_a_multi_line_value(cfg):
    write(cfg, 'gh_org = """\nacme"""\n')
    with pytest.raises(config.ConfigError, match="edit the file by hand"):
        config.set_value("gh_org", "example")
    assert cfg.read_text() == 'gh_org = """\nacme"""\n'


# --- the commands -----------------------------------------------------------------------------


def test_setup_config_shows_each_value_and_where_it_comes_from(cfg, monkeypatch):
    write(cfg, "gh_org = 'acme'\ndormant_days = 30\nmystery = 1\n")
    monkeypatch.setenv("DEVPERF_DORMANT_DAYS", "45")
    rows = {key: (value, source) for key, value, source, _ in config.rows()}
    assert rows["home"][1].endswith("(never the file)")
    assert rows["gh_org"] == ("acme", "file")
    assert rows["dormant_days"] == ("45", "env DEVPERF_DORMANT_DAYS (overrides the file)")
    assert rows["tracking_start"] == ("none", "default")
    result = runner.invoke(app, ["setup", "config"])
    assert result.exit_code == 0, result.output
    assert result.output.count("\n gh_org ") == 1 and "DEVPERF_DORMANT_DAYS" in result.output
    assert "⚠️ mystery: not a devperf setting, ignored" in result.output
    assert str(cfg) in result.output


def test_setup_config_exits_1_on_a_bad_value_and_set_unset_edit_the_file(cfg, monkeypatch):
    result = runner.invoke(app, ["setup", "config", "set", "work_tz", "Mars/Base"])
    assert result.exit_code == 2 and "must be an IANA time zone" in result.output
    result = runner.invoke(app, ["setup", "config", "set", "gh_org", "acme"])
    assert result.exit_code == 0 and "✅ 🔧 gh_org = acme" in result.output
    monkeypatch.setenv("DEVPERF_GH_ORG", "")  # empty is unset: no warning
    result = runner.invoke(app, ["setup", "config", "set", "gh_org", "acme"])
    assert "overrides the file" not in result.output
    monkeypatch.setenv("DEVPERF_GH_ORG", "example")
    result = runner.invoke(app, ["setup", "config", "set", "gh_org", "acme"])
    assert "⚠️ DEVPERF_GH_ORG is set and overrides the file" in result.output
    monkeypatch.chdir(cfg.parent.parent)
    result = runner.invoke(app, ["setup", "config", "set", "notes", "rel/notes"])
    assert f"notes = {cfg.parent.parent / 'rel' / 'notes'}" in " ".join(result.output.split())
    result = runner.invoke(app, ["setup", "config", "unset", "gh_org"])
    assert result.exit_code == 0 and "removed gh_org" in result.output
    result = runner.invoke(app, ["setup", "config", "set", "gh_org"])
    assert result.exit_code == 2 and "usage: devperf setup config set KEY VALUE" in result.output
    write(cfg, "score_spread = -1\n")
    result = runner.invoke(app, ["setup", "config"])
    assert result.exit_code == 1 and "score_spread in" in result.output


def test_doctor_shows_the_config_file_and_bad_values(cfg, monkeypatch):
    rows = setup._config_rows()
    assert rows == [("🔧", "config", "✅", f"{cfg} (none yet: defaults and DEVPERF_* variables)")]
    write(cfg, "dormant_days = 'x'\nmystery = 1\n")
    rows = setup._config_rows()
    assert rows[0] == ("🔧", "config", "❌", str(cfg))
    assert rows[1][2] == "❌" and rows[1][3].startswith(f"dormant_days in {cfg}")
    assert rows[2] == ("🔧", "config", "⚠️", "mystery: not a devperf setting, ignored")
    write(cfg, "db = 5\n")  # a setting the other checks need: they're skipped, not a traceback
    monkeypatch.setattr(setup, "_run", lambda *a, **k: (True, "ok"))
    result = runner.invoke(app, ["setup", "doctor"])
    assert result.exit_code == 1
    assert "skipped until the settings above are fixed" in result.output


def test_doctor_warns_when_a_database_with_pulls_keeps_the_new_defaults(cfg, monkeypatch, tmp_path):
    from devperf import db

    monkeypatch.delenv("DEVPERF_WORK_TZ", raising=False)
    monkeypatch.setenv("DEVPERF_DB", str(tmp_path / "x.db"))
    assert setup._old_defaults() == []  # no database
    conn = db.connect(tmp_path / "x.db")
    db.migrate(conn)
    assert setup._old_defaults() == []  # a database, nothing pulled yet
    db.start_run(conn, "gh", "backfill", since="2026-01-01")
    conn.close()
    warn = [r for r in setup._config_rows() if r[1] == "upgrade"]
    assert warn == [
        (
            "🔧",
            "upgrade",
            "⚠️",
            "tracking_start and work_tz never set; their defaults changed, see"
            f" {setup.UPGRADE_NOTES}",
        )
    ]
    write(cfg, "tracking_start = 2026-03-01\n")
    assert setup._old_defaults() == ["work_tz"]
    monkeypatch.setenv("DEVPERF_WORK_TZ", "Europe/Berlin")
    assert setup._old_defaults() == []
