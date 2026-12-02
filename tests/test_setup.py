"""🔧 setup drawer: OS detection, the daily job on launchd / systemd, doctor rows.

Nothing here runs launchctl or systemctl: subprocess.run is replaced, and HOME points at tmp.
"""

import os
import plistlib
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devperf.cli import app
from devperf.commands import setup

runner = CliRunner()


HERE = Path(__file__)
MISSING = HERE.parent / "no-such-path"


def fake_host(
    monkeypatch,
    system: str,
    tools: tuple[str, ...],
    booted: bool = True,
    bin_launchctl: bool = False,
) -> None:
    """Pretend to be `system` with only `tools` (plus devperf) on PATH.

    `booted`: /run/systemd/system exists. `bin_launchctl`: /bin/launchctl exists.
    """
    found = {t: f"/usr/bin/{t}" for t in tools} | {"devperf": "/opt/dp/bin/devperf"}
    monkeypatch.setattr(setup.platform, "system", lambda: system)
    monkeypatch.setattr(setup.shutil, "which", lambda name, *a, **kw: found.get(name))
    monkeypatch.setattr(setup, "SYSTEMD_RUNTIME", HERE.parent if booted else MISSING)
    monkeypatch.setattr(setup, "LAUNCHCTL", HERE if bin_launchctl else MISSING)


@pytest.fixture
def calls(monkeypatch, tmp_path) -> list[list[str]]:
    """Record every subprocess.run instead of running it; HOME and XDG dirs go to tmp."""
    seen: list[list[str]] = []

    def run(cmd, *a, **kw):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(setup.subprocess, "run", run)
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(var, raising=False)
    return seen


@pytest.mark.parametrize(
    ("system", "tools", "kw", "expected"),
    [
        ("Darwin", ("launchctl",), {}, ("macOS", "launchd")),
        ("Darwin", (), {"bin_launchctl": True}, ("macOS", "launchd")),  # PATH without /bin
        ("Linux", ("systemctl",), {}, ("Linux", "systemd")),
        ("Linux", (), {}, ("Linux", None)),
        ("Linux", ("systemctl",), {"booted": False}, ("Linux", None)),  # WSL, a container
        ("Darwin", ("systemctl",), {}, ("macOS", None)),
        ("Windows", ("launchctl", "systemctl"), {}, ("Windows", None)),
        ("", (), {}, ("unknown OS", None)),
    ],
)
def test_host_picks_launchd_on_macos_and_systemd_on_linux(monkeypatch, system, tools, kw, expected):
    fake_host(monkeypatch, system, tools, **kw)
    assert setup.host() == expected


def test_xdg_dirs_ignore_relative_values(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for value in ("", "rel/state", "~/state"):
        monkeypatch.setenv("XDG_STATE_HOME", value)
        assert setup._xdg("XDG_STATE_HOME", ".local/state") == tmp_path / ".local/state"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "abs"))
    assert setup._xdg("XDG_STATE_HOME", ".local/state") == tmp_path / "abs"


def test_units_run_daily_catch_up_and_carry_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("DEVPERF_DB", '/x 100% "y".db')
    monkeypatch.setenv("UNRELATED", "nope")
    service, timer = setup._units("/home/bin/devperf", 7, 5, tmp_path / "d.log")
    assert "OnCalendar=*-*-* 07:05:00\n" in timer
    assert "Persistent=true\n" in timer
    assert "Unit=devperf-daily.service\n" in timer
    assert "WantedBy=timers.target" in timer
    assert "Type=oneshot\n" in service
    assert 'Environment="PATH=/home/bin:/usr/bin"\n' in service
    assert 'Environment="DEVPERF_DB=/x 100%% \\"y\\".db"\n' in service  # systemd escapes
    assert "UNRELATED" not in service
    assert 'Environment="DEVPERF_CONFIG=' in service  # the same config file as this shell
    assert (
        'ExecStart=/bin/sh -c \'echo "🚀 $$(date)"; devperf data sync; devperf data calendar;'
        in service
    )
    assert f"StandardOutput=append:{tmp_path / 'd.log'}\n" in service


def test_schedule_on_linux_installs_a_systemd_timer_and_off_removes_it(
    monkeypatch, tmp_path, calls
):
    fake_host(monkeypatch, "Linux", ("systemctl",))
    result = runner.invoke(app, ["setup", "schedule", "--at", "06:30"])
    assert result.exit_code == 0, result.output
    units = tmp_path / ".config/systemd/user"
    assert "OnCalendar=*-*-* 06:30:00" in (units / "devperf-daily.timer").read_text()
    assert "devperf data sync" in (units / "devperf-daily.service").read_text()
    assert (tmp_path / ".local/state/devperf").is_dir()
    assert calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "devperf-daily.timer"],
        ["systemctl", "--user", "restart", "devperf-daily.timer"],
        ["systemctl", "--user", "start", "--no-block", "devperf-daily.service"],  # once now
    ]
    assert not any(c[0] == "launchctl" for c in calls)

    calls.clear()
    result = runner.invoke(app, ["setup", "schedule", "--off"])
    assert result.exit_code == 0, result.output
    assert not list(units.iterdir())
    assert calls == [
        ["systemctl", "--user", "disable", "--now", "devperf-daily.timer"],
        ["systemctl", "--user", "daemon-reload"],
    ]


@pytest.mark.parametrize("failing", ["daemon-reload", "enable"])
def test_schedule_on_linux_reports_a_systemctl_failure_and_leaves_no_units(
    monkeypatch, tmp_path, calls, failing
):
    fake_host(monkeypatch, "Linux", ("systemctl",))

    def run(cmd, *a, **kw):
        calls.append(list(cmd))
        code = 1 if cmd[2] == failing else 0
        return subprocess.CompletedProcess(
            cmd, code, stdout=b"", stderr=b"Failed to connect to bus"
        )

    monkeypatch.setattr(setup.subprocess, "run", run)
    result = runner.invoke(app, ["setup", "schedule"])
    assert result.exit_code == 1
    assert "❌" in result.output and "Failed to connect to bus" in result.output
    assert not list((tmp_path / ".config/systemd/user").iterdir())
    assert ["systemctl", "--user", "start", "--no-block", "devperf-daily.service"] not in calls


def test_schedule_on_macos_bootstraps_a_launch_agent_and_off_removes_it(
    monkeypatch, tmp_path, calls
):
    fake_host(monkeypatch, "Darwin", ("launchctl",))
    result = runner.invoke(app, ["setup", "schedule", "--at", "07:05"])
    assert result.exit_code == 0, result.output
    plist = tmp_path / "Library/LaunchAgents/com.devperf.daily.plist"
    assert plistlib.loads(plist.read_bytes())["StartCalendarInterval"] == {"Hour": 7, "Minute": 5}
    assert [c[:2] for c in calls] == [
        ["/usr/bin/launchctl", "bootout"],
        ["/usr/bin/launchctl", "bootstrap"],
    ]
    assert not (tmp_path / ".config").exists()

    result = runner.invoke(app, ["setup", "schedule", "--off"])
    assert result.exit_code == 0, result.output
    assert not plist.exists()


def test_schedule_on_macos_falls_back_to_bin_launchctl(monkeypatch, calls):
    fake_host(monkeypatch, "Darwin", (), bin_launchctl=True)
    result = runner.invoke(app, ["setup", "schedule"])
    assert result.exit_code == 0, result.output
    assert {c[0] for c in calls} == {str(HERE)}  # the stand-in for /bin/launchctl


@pytest.mark.parametrize(("system", "tools"), [("Windows", ()), ("Linux", ())])
def test_schedule_without_launchd_or_systemd_exits_1_with_a_message(
    monkeypatch, tmp_path, calls, system, tools
):
    fake_host(monkeypatch, system, tools)
    for args in (["setup", "schedule"], ["setup", "schedule", "--off"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1
        assert "❌ no launchd (macOS) or systemd (Linux)" in result.output
        assert result.exception is None or isinstance(result.exception, SystemExit)
    assert calls == []
    assert not any(tmp_path.iterdir())


def test_schedule_rejects_a_bad_time_before_touching_anything(monkeypatch, tmp_path, calls):
    fake_host(monkeypatch, "Linux", ("systemctl",))
    result = runner.invoke(app, ["setup", "schedule", "--at", "25:00"])
    assert result.exit_code == 1
    assert calls == []


def rows() -> dict[str, tuple[str, str]]:
    return {name: (status, detail) for _, name, status, detail in setup._checks()}


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
def test_doctor_shows_the_os_and_whether_outlook_logs_exist(monkeypatch, tmp_path, calls, system):
    fake_host(monkeypatch, system, ("launchctl", "systemctl"))
    monkeypatch.delenv("DEVPERF_OUTLOOK_LOGS", raising=False)  # the default, under HOME=tmp
    got = rows()
    expected = ("macOS", "launchd") if system == "Darwin" else ("Linux", "systemd")
    assert got["os"] == ("✅", f"{expected[0]}, daily job via {expected[1]}")
    status, detail = got["calendar source"]
    assert status == "⚠️" and "data calendar skips" in detail
    assert ("not found at" in detail) == (system == "Darwin")
    assert ("brew" in got["gh"][1]) == (system == "Darwin")  # install hints follow the OS

    osa = tmp_path / setup.config.OUTLOOK_PROFILE
    osa.mkdir(parents=True)
    assert rows()["calendar source"] == ("✅", str(osa))


def test_doctor_fails_a_configured_outlook_folder_that_is_missing(monkeypatch, tmp_path, calls):
    fake_host(monkeypatch, "Linux", ("systemctl",))
    monkeypatch.setenv("DEVPERF_OUTLOOK_LOGS", str(tmp_path / "typo"))
    status, detail = rows()["calendar source"]
    assert status == "❌" and str(tmp_path / "typo") in detail and "macOS-only" not in detail


def test_doctor_warns_when_there_is_no_scheduler(monkeypatch, calls):
    fake_host(monkeypatch, "FreeBSD", ())
    status, detail = rows()["os"]
    assert status == "⚠️" and detail.startswith("FreeBSD: no launchd or systemd")


def test_doctor_in_a_release_binary_names_it_and_the_bundled_python(monkeypatch, calls):
    fake_host(monkeypatch, "Linux", ("systemctl",))
    monkeypatch.setattr(setup.config, "FROZEN", True)
    monkeypatch.setattr(setup.sys, "executable", "/opt/dp/bin/devperf")
    got = rows()
    assert got["devperf installed"] == ("✅", "release binary /opt/dp/bin/devperf")
    assert got["python"][1].endswith("(bundled in the binary)")

    monkeypatch.setattr(setup.sys, "executable", "/tmp/dl/devperf")  # run from the download
    status, detail = rows()["devperf installed"]
    assert status == "⚠️" and detail.endswith("but PATH finds /opt/dp/bin/devperf")


def test_doctor_says_whether_devperf_runs_from_a_checkout(monkeypatch, tmp_path, calls):
    fake_host(monkeypatch, "Linux", ("systemctl",))
    monkeypatch.setattr(setup.config, "REPO_ROOT", tmp_path / "site-packages")
    assert rows()["devperf installed"] == ("✅", "/opt/dp/bin/devperf (not from a checkout)")
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "pyproject.toml").touch()
    monkeypatch.setattr(setup.config, "REPO_ROOT", tmp_path / "repo")
    assert rows()["devperf installed"][1] == f"/opt/dp/bin/devperf (from {tmp_path / 'repo'})"


def test_schedule_without_devperf_on_path_names_both_installers(monkeypatch, calls):
    fake_host(monkeypatch, "Linux", ("systemctl",))
    monkeypatch.setattr(
        setup.shutil,
        "which",
        lambda name, *a, **kw: "/usr/bin/systemctl" if name == "systemctl" else None,
    )
    result = runner.invoke(app, ["setup", "schedule"])
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "sh install.sh (release) or make install (source)" in said
    assert calls == []


def test_doctor_checks_the_same_dependency_list(monkeypatch, calls):
    fake_host(monkeypatch, "Linux", ("systemctl", "gh", "az", "uv", "sqlite3"))
    got = rows()
    for dep in setup.deps.DEPS:
        assert got[dep.name][0] == "✅", dep.name
    assert list(setup.deps.DEPS[2].check) in calls  # the azure-devops extension
    assert ["gh", "auth", "status"] in calls
    assert ["az", "account", "show", "--query", "user.name", "-o", "tsv"] in calls


@pytest.mark.parametrize("configured", [False, True])
def test_doctor_fails_missing_tools_only_for_a_configured_platform(monkeypatch, calls, configured):
    fake_host(monkeypatch, "Linux", ("systemctl", "pacman"))
    monkeypatch.setenv("DEVPERF_GH_ORG", "acme" if configured else "")
    monkeypatch.setenv("DEVPERF_ADO_ORG_URL", "https://dev.azure.com/acme" if configured else "")
    got = rows()
    status = "❌" if configured else "⚠️"
    why = "GitHub org set in DEVPERF_GH_ORG" if configured else "only with a GitHub org set"
    assert got["gh"] == (status, f"sudo pacman -Syu --needed github-cli ({why})")  # this OS's
    assert got["az"][0] == got["azure-devops"][0] == status
    assert got["azure-devops"][1].startswith("az extension add --name azure-devops (")
    assert got["sqlite3"][0] == "⚠️"


def test_doctor_fails_a_gh_login_only_when_github_is_configured(monkeypatch, calls):
    fake_host(monkeypatch, "Linux", ("systemctl", "gh"))

    def run(cmd, *a, **kw):
        calls.append(list(cmd))
        failed = cmd[:3] == ["gh", "auth", "status"]
        return subprocess.CompletedProcess(cmd, int(failed), stdout="", stderr="")

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert rows()["gh auth"] == ("⚠️", "run: gh auth login")
    monkeypatch.setenv("DEVPERF_GH_ORG", "acme")
    assert rows()["gh auth"] == ("❌", "run: gh auth login")


def test_doctor_fails_a_gh_too_old_for_gh_auth_token(monkeypatch, calls):
    fake_host(monkeypatch, "Darwin", ("launchctl", "brew", "gh"))

    def run(cmd, *a, **kw):
        calls.append(list(cmd))
        old = list(cmd) == ["gh", "--version"]
        return subprocess.CompletedProcess(cmd, 0, stdout="gh version 2.4.0\n" if old else "")

    monkeypatch.setattr(setup.subprocess, "run", run)
    status, detail = rows()["gh"]
    assert status == "❌"
    assert detail == "brew install gh (2.4.0 is too old, needs 2.17.0+; only with a GitHub org set)"


@pytest.mark.parametrize(
    ("shell", "os_name", "rc"),
    [
        ("zsh", "macOS", "~/.zshrc"),
        ("zsh", "Linux", "~/.zshrc"),
        ("bash", "macOS", "~/.bash_profile"),
        ("bash", "Linux", "~/.bashrc"),
        ("fish", "Linux", "your shell's startup file"),
    ],
)
def test_the_path_hint_names_the_file_the_login_shell_reads(shell, os_name, rc):
    assert setup.rc_file(shell, os_name) == rc
    hint = setup.path_hint(shell, os_name)
    if shell == "fish":
        assert hint == "run once: fish_add_path ~/.local/bin"
    else:
        assert hint == f'add to {rc}: export PATH="$HOME/.local/bin:$PATH"'


def test_scheduled_finds_the_installed_job_file(monkeypatch, calls, tmp_path):
    fake_host(monkeypatch, "Linux", ("systemctl",))
    assert setup.scheduled() is None
    assert runner.invoke(app, ["setup", "schedule", "--at", "06:30"]).exit_code == 0
    assert setup.scheduled() == tmp_path / ".config/systemd/user/devperf-daily.timer"
    fake_host(monkeypatch, "Linux", ())  # no systemd: nothing to find
    assert setup.scheduled() is None
    fake_host(monkeypatch, "Darwin", ("launchctl",))
    assert setup.scheduled() is None
    assert runner.invoke(app, ["setup", "schedule"]).exit_code == 0
    assert setup.scheduled() == tmp_path / "Library/LaunchAgents/com.devperf.daily.plist"


@pytest.mark.parametrize(
    ("system", "tools"), [("Linux", ("systemctl",)), ("Darwin", ("launchctl",))]
)
def test_job_status_needs_the_job_loaded_and_pinned_to_this_data_home(
    monkeypatch, calls, tmp_path, system, tools
):
    fake_host(monkeypatch, system, tools)
    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home 100%"))
    assert setup.job_status()[0] == "missing"
    assert runner.invoke(app, ["setup", "schedule"]).exit_code == 0
    state, detail = setup.job_status()
    assert state == "ok", detail
    check = calls[-1]
    assert check[1:3] == (
        ["print", f"gui/{os.getuid()}/com.devperf.daily"]
        if system == "Darwin"
        else ["--user", "is-enabled"]
    )

    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "elsewhere"))
    assert setup.job_status() == (
        "stale",
        f"{setup.job_file(setup.host()[1])} runs with another data home or config file",
    )
    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home 100%"))

    def not_loaded(cmd, *a, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"")

    monkeypatch.setattr(setup.subprocess, "run", not_loaded)
    state, detail = setup.job_status()
    assert state == "stale" and "doesn't have it" in detail


def test_a_failed_launchctl_bootstrap_is_retried_once_then_leaves_no_plist(
    monkeypatch, tmp_path, calls
):
    fake_host(monkeypatch, "Darwin", ("launchctl",))
    monkeypatch.setattr(setup.time, "sleep", lambda s: calls.append(["sleep", str(s)]))
    failures = [5, 5]

    def run(cmd, *a, **kw):
        calls.append(list(cmd))
        code = failures.pop(0) if cmd[1] == "bootstrap" and failures else 0
        return subprocess.CompletedProcess(cmd, code, stdout=b"", stderr=b"Bootstrap failed: 5")

    monkeypatch.setattr(setup.subprocess, "run", run)
    result = runner.invoke(app, ["setup", "schedule"])
    assert result.exit_code == 1 and "bootstrap failed" in result.output
    assert "none is installed now" in result.output
    assert [c[1] for c in calls] == ["bootout", "bootstrap", "2", "bootstrap"]
    assert not (tmp_path / "Library/LaunchAgents/com.devperf.daily.plist").exists()

    calls.clear()
    failures[:] = [5]  # the race: the retry works
    result = runner.invoke(app, ["setup", "schedule"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "Library/LaunchAgents/com.devperf.daily.plist").exists()
