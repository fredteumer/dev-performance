from typer.testing import CliRunner

from devperf.cli import app
from devperf.metrics import REPORTS

runner = CliRunner()


def test_top_level_help_lists_every_drawer_and_command():
    for args in (["-h"], ["--help"], []):
        result = runner.invoke(app, args, env={"COLUMNS": "200"})
        assert result.exit_code == 0, result.output
        for drawer in ("setup", "db", "roster", "repos", "data", "report"):
            assert drawer in result.output
        for metric in REPORTS:
            assert metric in result.output
        assert "--as-of=DATE" in result.output


def test_report_drawer_hoists_shared_flags_once():
    result = runner.invoke(app, ["-h"], env={"COLUMNS": "200"})
    flags = result.output.split("│ flags", 1)[1]
    assert flags.count("[--period=all|baseline|tracked]") == 1
    assert (
        "[--period=all|baseline|tracked]"
        in result.output.split("│ rank-over-time", 1)[1].split("│ person", 1)[0]
    )


def test_report_rejects_bad_dates():
    assert runner.invoke(app, ["report", "-h"]).exit_code == 0
    result = runner.invoke(app, ["report", "merge-time", "--since", "2026-13-01"])
    assert result.exit_code == 2


def test_built_commands_are_not_flagged_wip_in_help():
    out = runner.invoke(app, ["-h"], env={"COLUMNS": "200"}).output
    for cmd in ("doctor", "merge-time", "rank"):
        line = next(line for line in out.splitlines() if cmd in line)
        assert "🚧" not in line, line


def test_bare_drawer_command_suggests_drawers():
    import typer

    from devperf.cli import _suggest, app

    root = typer.main.get_command(app)
    assert _suggest(root, "list") == ["devperf roster list", "devperf repos list"]
    assert set(_suggest(root, "status")) == {"devperf roster status", "devperf data status"}
    assert "devperf report rank" in _suggest(root, "rnak")


def test_window_without_by_gives_one_bucket():
    from devperf.commands.report import _grain
    from devperf.ui import Grain

    assert _grain(None, None, "30d") == "total"  # one leaderboard, not one per month
    assert _grain(None, "2026-10-01", None) == "total"
    assert _grain(None, None, None) == "month"
    assert _grain(Grain.week, None, "30d") == "week"


def test_rank_defaults_to_one_person_leaderboard_and_accepts_windows(monkeypatch):
    from datetime import date, timedelta

    from devperf.commands import report
    from devperf.metrics import Col, Report

    calls = []

    def rank(conn, filters, grain, values):
        calls.append((filters, grain))
        return Report("rank", [Col("person", "text")], [["ann"]])

    monkeypatch.setattr(report, "open_db", lambda: None)
    monkeypatch.setattr(report.metrics, "rank", rank)

    for args in ([], ["--last", "30d"], ["--by", "month"]):
        result = runner.invoke(app, ["report", "rank", *args])
        assert result.exit_code == 0, result.output
        assert "ann" in result.output

    assert calls[0][0].window() == (report.metrics.config.get("backfill_since"), None)
    assert calls[0][1] == "total"
    assert calls[1][0].since == (date.today() - timedelta(days=30)).isoformat()
    assert calls[1][1] == "total"
    assert calls[2][1] == "month"


def test_rank_over_time_accepts_time_windows_and_bucket_choices(monkeypatch):
    from datetime import date, timedelta

    from devperf.commands import report

    calls = []

    def timeline(conn, filters, grain):
        calls.append((filters, grain))
        return ["2026-03-02"], {"ann": [1]}

    monkeypatch.setattr(report, "open_db", lambda: None)
    monkeypatch.setattr(report.metrics, "rank_timeline", timeline)
    for args in ([], ["--last", "30d", "--by", "day"], ["--by", "month"]):
        result = runner.invoke(app, ["report", "rank-over-time", *args])
        assert result.exit_code == 0, result.output
    assert calls[0][0].window() == (report.metrics.config.get("backfill_since"), None)
    assert [grain for _, grain in calls] == ["week", "day", "month"]
    assert calls[1][0].since == (date.today() - timedelta(days=30)).isoformat()
    assert runner.invoke(app, ["report", "rank-over-time", "--by", "year"]).exit_code == 2
    assert (
        runner.invoke(
            app, ["report", "rank-over-time", "--since", "2026-03-01", "--last", "30d"]
        ).exit_code
        == 2
    )


def test_rank_over_time_uses_colored_lines_with_monochrome_fallback(monkeypatch):
    from io import StringIO

    import plotext
    from rich.console import Console

    from devperf.commands import report

    monkeypatch.setattr(report, "open_db", lambda: None)
    monkeypatch.setattr(
        report.metrics,
        "rank_timeline",
        lambda conn, filters, grain: (
            ["2026-03-02", "2026-03-09", "2026-03-16", "2026-03-23"],
            {"ann": [1, 2, None, 1], "bob": [2, 1, None, 2]},
        ),
    )
    original_plot = plotext.plot
    calls = []

    def plot(x, y, **kwargs):
        calls.append((x, kwargs["marker"], kwargs["color"]))
        return original_plot(x, y, **kwargs)

    monkeypatch.setattr(plotext, "plot", plot)
    for color_system, no_color, mono in (
        ("256", False, False),
        ("256", True, True),
        ("standard", False, True),
        (None, False, True),
    ):
        stream = StringIO()
        monkeypatch.setattr(
            report,
            "console",
            Console(file=stream, force_terminal=True, color_system=color_system, no_color=no_color),
        )
        calls.clear()
        result = runner.invoke(app, ["report", "rank-over-time"])
        assert result.exit_code == 0, result.output
        assert [x for x, _, _ in calls] == [[0, 1], [3], [0, 1], [3]]
        if mono:
            assert [(marker, color) for _, marker, color in calls] == [
                ("A", None),
                ("A", None),
                ("B", None),
                ("B", None),
            ]
            assert "A ann" in stream.getvalue() and "B bob" in stream.getvalue()
        else:
            assert all(marker == "hd" for _, marker, _ in calls)
            assert calls[0][2] != calls[2][2]
            assert "━━" in stream.getvalue()
            assert f"\x1b[38;5;{calls[0][2]}m" in stream.getvalue()
            assert f"\x1b[38;5;{calls[2][2]}m" in stream.getvalue()


def test_data_home_prefers_devperf_home_then_checkout_then_xdg(tmp_path, monkeypatch):
    from devperf import config

    for var in ("DEVPERF_HOME", "DEVPERF_DB", "DEVPERF_RAW_DIR", "DEVPERF_ROSTER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path / "site-packages")
    assert config.db_path() == tmp_path / "xdg" / "devperf" / "devperf.db"

    checkout = tmp_path / "repo"
    (checkout / "data").mkdir(parents=True)
    (checkout / "pyproject.toml").touch()
    monkeypatch.setattr(config, "REPO_ROOT", checkout)
    assert config.raw_dir() == checkout / "data" / "raw"
    assert config.roster_csv() == checkout / "data" / "roster.csv"

    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home"))
    assert config.db_path() == tmp_path / "home" / "devperf.db"
    monkeypatch.setenv("DEVPERF_DB", str(tmp_path / "x.db"))
    assert config.db_path() == tmp_path / "x.db"


def test_a_release_binary_never_uses_a_checkout_for_data_or_notes(tmp_path, monkeypatch):
    from devperf import config

    for var in ("DEVPERF_HOME", "DEVPERF_DB", "DEVPERF_NOTES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    # PyInstaller's extraction dir can sit next to anything; even a checkout-shaped one is ignored.
    extracted = tmp_path / "_MEI1234"
    for d in ("data", "1x1"):
        (extracted / d).mkdir(parents=True)
    (extracted / "pyproject.toml").touch()
    monkeypatch.setattr(config, "REPO_ROOT", extracted)
    assert config.checkout() == extracted
    monkeypatch.setattr(config, "FROZEN", True)
    assert config.checkout() is None
    assert config.db_path() == tmp_path / "xdg" / "devperf" / "devperf.db"
    assert config.notes_dir() == tmp_path / "xdg" / "devperf" / "1x1"


def test_version_matches_pyproject():
    import tomllib

    from devperf import __version__, config

    project = tomllib.loads((config.REPO_ROOT / "pyproject.toml").read_text())["project"]
    assert __version__ == project["version"]  # the release tag is checked against this too


def test_notes_dir_prefers_env_then_checkout_then_data_home(tmp_path, monkeypatch):
    from devperf import config

    for var in ("DEVPERF_NOTES", "DEVPERF_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    checkout = tmp_path / "repo"
    checkout.mkdir()
    (checkout / "pyproject.toml").touch()
    monkeypatch.setattr(config, "REPO_ROOT", checkout)
    assert config.notes_dir() == tmp_path / "xdg" / "devperf" / "1x1"  # no 1x1/ in the checkout
    (checkout / "1x1").mkdir()
    assert config.notes_dir() == checkout / "1x1"
    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home"))
    assert config.notes_dir() == tmp_path / "home" / "1x1"  # an explicit home beats the checkout
    monkeypatch.setenv("DEVPERF_NOTES", str(tmp_path / "notes"))
    assert config.notes_dir() == tmp_path / "notes"


def test_schedule_plist_runs_sync_and_calendar_daily_and_at_login(monkeypatch, tmp_path):
    import plistlib

    from devperf import config
    from devperf.commands.setup import _plist

    for var in ("DEVPERF_CONFIG", "DEVPERF_WORK_TZ", "DEVPERF_BACKFILL_SINCE"):
        monkeypatch.delenv(var)
    monkeypatch.setattr(config, "system_zone", lambda: "Europe/Berlin")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("DEVPERF_HOME", "home")  # relative: the job gets it absolute
    monkeypatch.setenv("DEVPERF_DB", "/x & y.db")
    p = plistlib.loads(_plist("/home/bin/devperf", 7, 5, tmp_path / "d.log").encode())
    assert p["StartCalendarInterval"] == {"Hour": 7, "Minute": 5}
    assert p["RunAtLoad"] is True
    assert "devperf data sync; devperf data calendar" in p["ProgramArguments"][2]
    # 🔧 the job reads the same config file as this shell, and DEVPERF_* variables still win
    assert p["EnvironmentVariables"] == {
        "PATH": "/home/bin:/usr/bin",
        "DEVPERF_DB": "/x & y.db",
        "DEVPERF_HOME": str(tmp_path / "home"),
        "DEVPERF_CONFIG": str(tmp_path / "home" / "config.toml"),
        "DEVPERF_WORK_TZ": "Europe/Berlin",  # the default zone, so the job's TZ can't change it
    }


def test_calendar_skips_without_outlook_but_a_chosen_folder_that_is_missing_is_an_error(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("HOME", str(tmp_path))  # the built-in default doesn't exist under it
    monkeypatch.delenv("DEVPERF_OUTLOOK_LOGS", raising=False)
    monkeypatch.setenv("DEVPERF_DB", str(tmp_path / "absent.db"))  # never opened when skipping
    result = runner.invoke(app, ["data", "calendar"])
    assert result.exit_code == 0, result.output
    assert "⚠️" in result.output and "skipped" in result.output
    assert not (tmp_path / "absent.db").exists()

    result = runner.invoke(app, ["data", "calendar", "--logs", str(tmp_path / "typo")])
    assert result.exit_code == 1
    monkeypatch.setenv("DEVPERF_OUTLOOK_LOGS", str(tmp_path / "typo"))
    result = runner.invoke(app, ["data", "calendar"])
    assert result.exit_code == 1
    assert "skipped" not in result.output
