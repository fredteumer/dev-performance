"""🔧 The dependency list: OS-aware hints, required-ness, the report, the asking installer, and
that `make deps` / install.sh run it (or agree with it) before devperf is installed.

Nothing is installed: PATH, `platform.system` and `subprocess.run` are fakes, and the scripts run
against stub binaries.
"""

import ast
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devperf import deps
from devperf.cli import app

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src" / "devperf" / "deps.py"
MANAGERS = ("brew", "apt", "dnf", "pacman", deps.OTHER)
VERSIONS = {
    "gh": "gh version 2.40.1 (2023-12-13)",
    "az": "2.67.0",
    "azure-devops": "1.0.1",
    "uv": "uv 0.5.11 (c4d0caa 2024-12-19)",
    "sqlite3": "3.45.1 2024-01-30 16:01:20 e876e51a0ed5c5b3126f52e532044363a014bc594cfefa87",
}
ALL = ("gh", "az", "uv", "sqlite3", "brew", "apt", "curl")
GH_ENV, ADO_ENV = "DEVPERF_GH_ORG", "DEVPERF_ADO_ORG_URL"
ACME, ACME_ADO = ("acme", GH_ENV), ("https://dev.azure.com/acme", ADO_ENV)
NO_ORGS = {"gh_org": ("", GH_ENV), "ado_org": ("", ADO_ENV)}

runner = CliRunner()


@pytest.fixture
def fake(monkeypatch):
    """(ran, setup): the commands subprocess.run was given, and setup(system, tools, ext, works)
    to pretend to be `system` with only `tools` on PATH (`ext`: the az extension is added;
    `works`: an install command puts its tool on PATH, else it does nothing)."""
    ran: list[list[str]] = []
    state = {"tools": set(ALL), "ext": True, "works": False, "versions": dict(VERSIONS)}

    def which(name, *a, **kw):
        return f"/usr/bin/{name}" if name in state["tools"] else None

    def run(cmd, *a, **kw):
        ran.append(list(cmd))
        dep = next((d for d in deps.DEPS if tuple(cmd) == d.check), None)
        if dep is None:  # an install: never really run
            installs = [d for d in deps.DEPS if cmd[-1] in d.install.values()]
            if state["works"] and installs:
                state["tools"].add(installs[0].check[0])
                state["ext"] |= installs[0].name == "azure-devops"
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if dep.name == "azure-devops" and not state["ext"]:
            err = "ERROR: The extension azure-devops is not installed. Please install it."
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=err)
        out = state["versions"][dep.name] + "\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    def setup(system="Linux", tools=ALL, ext=True, works=False, **versions):
        monkeypatch.setattr(deps.platform, "system", lambda: system)
        state.update(tools=set(tools), ext=ext, works=works, versions=VERSIONS | versions)

    monkeypatch.setattr(deps.shutil, "which", which)
    monkeypatch.setattr(deps.subprocess, "run", run)
    setup()
    return ran, setup


def by_name(statuses):
    return {s.dep.name: s for s in statuses}


def test_one_list_with_a_hint_for_every_package_manager():
    names = [d.name for d in deps.DEPS]
    assert names == ["gh", "az", "azure-devops", "uv", "sqlite3"]
    for dep in deps.DEPS:
        assert set(dep.install) == set(MANAGERS), dep.name
        assert dep.needed_for in ("gh", "ado", "source", "")
        pacman = dep.install["pacman"]
        assert pacman.startswith("sudo pacman -Syu --needed ") or dep.name == "azure-devops"
    assert {d.install["brew"] for d in deps.DEPS} >= {"brew install gh", "brew install azure-cli"}
    assert deps.DEPS[2].install["apt"] == "az extension add --name azure-devops"
    assert deps.DEPS[0].min_version == "2.17.0"  # `gh auth token`


def test_runs_on_macos_python_before_anything_is_installed():
    """Python 3.9 syntax (macOS's python3) and stdlib imports only, nothing from devperf."""
    tree = ast.parse(SCRIPT.read_text(), feature_version=(3, 9))
    imported = {
        (n.module if isinstance(n, ast.ImportFrom) else a.name).split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in n.names
    }
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, imported


@pytest.mark.parametrize(
    ("system", "tools", "expected"),
    [
        ("Darwin", (), "brew"),  # even before Homebrew itself is installed
        ("Linux", ("apt", "dnf", "brew"), "apt"),
        ("Linux", ("dnf", "pacman"), "dnf"),
        ("Linux", ("pacman", "brew"), "pacman"),
        ("Linux", ("brew",), "brew"),  # Homebrew on Linux, when there's no system manager
        ("Linux", (), deps.OTHER),
        ("FreeBSD", ("pacman",), deps.OTHER),
    ],
)
def test_the_package_manager_follows_the_os_and_path(fake, system, tools, expected):
    _, setup = fake
    setup(system, tools)
    assert deps.package_manager(deps.os_name()) == expected


@pytest.mark.parametrize(
    ("kw", "required"),
    [
        ({}, set()),
        ({"gh_org": ACME}, {"gh"}),
        ({"release": True}, {"gh"}),
        ({"ado_org": ACME_ADO}, {"az", "azure-devops"}),
        ({"source": True}, {"uv"}),
    ],
)
def test_gh_and_az_are_required_only_for_a_configured_platform(fake, kw, required):
    got = deps.check(**(NO_ORGS | kw))
    assert {s.dep.name for s in got if s.required} == required


def test_the_reason_names_where_the_org_was_set(fake):
    got = by_name(deps.check(gh_org=("acme", "config.toml"), ado_org=("", ADO_ENV)))
    assert got["gh"].why == "GitHub org set in config.toml"
    assert got["az"].why == "only with an Azure DevOps org set"


def test_found_tools_show_their_version_and_pass(fake, capsys):
    statuses = deps.check(gh_org=ACME, ado_org=ACME_ADO, source=True)
    assert {s.dep.name: s.detail for s in statuses} == {
        "gh": "2.40.1",
        "az": "2.67.0",
        "azure-devops": "1.0.1",
        "uv": "0.5.11",
        "sqlite3": "3.45.1",
    }
    assert deps.report(statuses) == 0
    out = capsys.readouterr().out
    assert out.startswith("🔧 dependencies on Linux (apt)\n✅ gh 2.40.1 · ")
    assert out.rstrip().endswith("✅ required dependencies found")


@pytest.mark.parametrize("required", [False, True])
def test_a_gh_without_auth_token_is_too_old(fake, capsys, required):
    _, setup = fake
    setup(gh="gh version 2.16.1 (2022-09-21)")
    gh = by_name(deps.check(**(NO_ORGS | ({"gh_org": ACME} if required else {}))))["gh"]
    assert (gh.found, gh.too_old) == (False, True)
    assert gh.detail == "2.16.1 is too old, needs 2.17.0+"
    assert deps.report([gh]) == 1  # too old fails even where gh is optional
    assert "❌ gh too old (2.16.1 is too old, needs 2.17.0+)" in capsys.readouterr().out
    setup(gh="gh version 2.17.0 (2022-10-11)")
    assert by_name(deps.check(**NO_ORGS))["gh"].found


def test_a_missing_required_tool_fails_with_its_install_command(fake, capsys):
    _, setup = fake
    setup("Linux", ("gh", "uv", "dnf"), ext=False)
    statuses = deps.check(gh_org=("", GH_ENV), ado_org=ACME_ADO)
    got = by_name(statuses)
    assert not got["az"].found and got["az"].detail == "not on PATH"
    assert got["azure-devops"].detail == "az not on PATH"
    assert deps.report(statuses, install_cmd="make deps INSTALL=1") == 1
    out = capsys.readouterr().out
    assert (
        "❌ az missing (not on PATH) · Azure DevOps data; required: Azure DevOps org set in"
        " DEVPERF_ADO_ORG_URL" in out
    )
    assert "     → sudo dnf install azure-cli" in out
    assert "⚠️  sqlite3 missing (not on PATH) · tab completion of people, teams and repos" in out
    assert "❌ 2 required missing or too old; make deps INSTALL=1 offers" in out


def test_apt_gets_gh_from_githubs_own_repo(fake, capsys):
    _, setup = fake
    setup("Linux", ("apt", "curl"))
    gh = by_name(deps.check(**NO_ORGS))["gh"]
    assert gh.hint == f"see {deps.GH_APT_GUIDE}"
    assert "https://cli.github.com/packages stable main" in gh.command
    assert gh.command.endswith("sudo apt install gh -y")
    deps.report([gh])
    out = capsys.readouterr().out
    assert f"→ see {deps.GH_APT_GUIDE}\n       (type -p wget" in out  # link, then the commands


def test_a_mac_without_homebrew_is_told_to_install_it_first(fake, capsys):
    _, setup = fake
    setup("Darwin", ())
    gh = by_name(deps.check(**NO_ORGS))["gh"]
    assert gh.hint == "install Homebrew first (https://brew.sh), then brew install gh"
    assert gh.command == ""
    deps.install([gh], ask=lambda p: pytest.fail("asked without brew"))
    assert "gh: nothing to install it with here; install Homebrew first" in (
        capsys.readouterr().out
    )


def test_a_missing_extension_says_why(fake):
    _, setup = fake
    setup(ext=False)
    ext = by_name(deps.check(**NO_ORGS))["azure-devops"]
    assert (ext.found, ext.required) == (False, False)
    assert ext.detail == "The extension azure-devops is not installed"


def test_optional_tools_missing_still_pass(fake, capsys):
    _, setup = fake
    setup("Darwin", ("uv", "brew"))
    assert deps.report(deps.check(**NO_ORGS, source=True), install_cmd="x") == 0
    out = capsys.readouterr().out
    assert "🔧 dependencies on macOS (brew)" in out and "→ brew install azure-cli" in out
    assert out.rstrip().endswith(
        "✅ required dependencies found; x offers to install them, asking first"
    )


def test_warn_lists_only_what_is_missing_and_never_fails(fake, capsys):
    _, setup = fake
    setup("Linux", ("gh",))
    assert deps.report(deps.check(**(NO_ORGS | {"gh_org": ACME}), source=True), warn=True) == 0
    out = capsys.readouterr().out
    assert "✅ gh" not in out and "🔧 dependencies on" not in out
    assert "❌ uv missing" in out and "https://docs.astral.sh/uv" in out
    assert out.rstrip().endswith("⚠️  🔧 missing: az, azure-devops, uv, sqlite3")
    setup()
    deps.report(deps.check(**NO_ORGS), warn=True)
    assert (
        capsys.readouterr().out == "✅ 🔧 dependencies found: gh, az, azure-devops, uv, sqlite3\n"
    )


def test_install_asks_before_each_and_runs_only_what_was_accepted(fake, capsys):
    ran, setup = fake
    setup("Darwin", ("brew", "az"), ext=False, works=True)
    statuses = deps.check(**NO_ORGS)
    asked = []
    answers = iter(["y", "", "n", "yes"])  # gh: yes · azure-devops: no · uv: no · sqlite3: yes

    def ask(prompt):
        asked.append(prompt)
        return next(answers)

    ran.clear()
    deps.install(statuses, ask=ask)
    assert asked == [
        "📦 install gh with `brew install gh`? [y/N] ",
        "📦 install azure-devops with `az extension add --name azure-devops`? [y/N] ",
        "📦 install uv with `brew install uv`? [y/N] ",
        "📦 install sqlite3 with `brew install sqlite`? [y/N] ",
    ]
    installs = [c for c in ran if c[0] == "sh"]
    assert installs == [["sh", "-c", "brew install gh"], ["sh", "-c", "brew install sqlite"]]
    out = capsys.readouterr().out
    assert "💡 skipped azure-devops" in out
    assert "✅ gh 2.40.1" in out and "✅ sqlite3 3.45.1" in out  # checked again, not assumed


def test_an_install_counts_only_if_the_tool_is_there_after(fake, capsys):
    """`curl … | sh` exits 0 when curl fails: success is a fresh probe, not the exit status."""
    _, setup = fake
    setup("Linux", ("apt", "curl"), works=False)
    uv = by_name(deps.check(**NO_ORGS))["uv"]
    deps.install([uv], ask=lambda p: "y")
    out = capsys.readouterr().out
    assert "🚀 curl -LsSf https://astral.sh/uv/install.sh | sh" in out
    assert "❌ uv still not usable: not on PATH" in out


def test_apt_installs_start_with_one_apt_get_update(fake, capsys):
    ran, setup = fake
    setup("Linux", ("apt", "apt-get", "curl"), works=True)
    statuses = deps.check(**NO_ORGS)
    asked = []
    ran.clear()
    deps.install(statuses, ask=lambda p: asked.append(p) or "y")
    assert asked[-1] == (
        "📦 install sqlite3 with `sudo apt-get install sqlite3` (after `sudo apt-get update`)?"
        " [y/N] "
    )
    installs = [c[-1] for c in ran if c[0] == "sh"]
    assert installs.count("sudo apt-get update") == 1
    assert installs[0] == "sudo apt-get update"
    assert installs[1:] == [s.command for s in statuses]  # gh's repo script, az, ext, uv, sqlite3
    assert "✅ azure-devops" in capsys.readouterr().out  # az installed first, then its extension


def test_install_skips_what_it_cannot_run(fake, capsys):
    ran, setup = fake
    setup("Linux", ("pacman",))  # no az for the extension
    statuses = deps.check(**NO_ORGS)
    asked = []
    ran.clear()
    deps.install(statuses, ask=lambda p: asked.append(p) or "n")
    assert "📦 install gh with `sudo pacman -Syu --needed github-cli`? [y/N] " in asked
    assert ran == []
    out = capsys.readouterr().out
    assert "⚠️  azure-devops: needs az first" in out

    setup("Linux", ())
    deps.install(deps.check(**NO_ORGS), ask=lambda p: pytest.fail("asked without a manager"))
    assert "nothing to install it with here; see https://cli.github.com" in (
        capsys.readouterr().out
    )
    assert ran == []


def test_end_of_input_counts_as_no(fake):
    ran, setup = fake
    setup("Darwin", ("brew",))

    def eof(prompt):
        raise EOFError

    ran.clear()
    deps.install(deps.check(**NO_ORGS), ask=eof)
    assert ran == []


def test_setup_deps_reports_and_offers_installs(fake, monkeypatch):
    ran, setup = fake

    monkeypatch.setenv("DEVPERF_ADO_ORG_URL", "https://dev.azure.com/acme")
    setup("Darwin", ("brew", "gh", "uv", "sqlite3"))
    result = runner.invoke(app, ["setup", "deps"])
    assert result.exit_code == 1
    assert "❌ az missing" in result.output and "set in DEVPERF_ADO_ORG_URL" in result.output
    assert "devperf setup deps --install offers" in result.output
    assert "reads env vars only" not in result.output  # that note is the script's
    assert runner.invoke(app, ["setup", "deps", "--warn"]).exit_code == 0

    ran.clear()
    result = runner.invoke(app, ["setup", "deps", "--install"], input="y\nn\n")
    assert ["sh", "-c", "brew install azure-cli"] in ran
    assert result.exit_code == 1  # the fake brew installed nothing; still missing after
    assert "offers to install" not in result.output.splitlines()[-1]


def _stub_bin(tmp_path: Path, present: tuple[str, ...]) -> Path:
    """A PATH dir holding only python3 (this one), basename and `present` as version stubs."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "python3").symlink_to(sys.executable)
    (bin_ / "basename").symlink_to(shutil.which("basename"))
    for name in present:
        stub = bin_ / name
        stub.write_text("#!/bin/sh\necho '9.9.9'\n")
        stub.chmod(0o755)
    return bin_


@pytest.mark.parametrize(("present", "code"), [(("gh", "uv"), 0), (("gh",), 1)])
def test_the_script_runs_from_the_source_tree(tmp_path, present, code):
    """`make deps` before install: no devperf, no third-party packages, only python3 -I."""
    env = {"PATH": str(_stub_bin(tmp_path, present)), "HOME": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--source"], env=env, capture_output=True, text=True
    )
    assert done.returncode == code, done.stderr
    assert done.stdout.startswith(
        "reads env vars only; `devperf setup deps` also reads your config file\n"
    )
    assert "✅ gh 9.9.9" in done.stdout and "see https://sqlite.org/download.html" in done.stdout
    assert ("❌ uv missing" in done.stdout) == (code == 1)


@pytest.mark.skipif(not shutil.which("make"), reason="needs make")
def test_make_deps_fails_on_a_missing_required_tool(tmp_path):
    env = {
        "PATH": str(_stub_bin(tmp_path, ("gh", "uv"))),
        "HOME": str(tmp_path),
        "DEVPERF_ADO_ORG_URL": "https://dev.azure.com/acme",
    }
    make = shutil.which("make")
    done = subprocess.run(
        [make, "-s", "-C", str(ROOT), "deps"], env=env, capture_output=True, text=True
    )
    assert done.returncode != 0
    assert "❌ 2 required missing or too old; make deps INSTALL=1 offers" in done.stdout
    env["DEVPERF_ADO_ORG_URL"] = ""
    done = subprocess.run(
        [make, "-s", "-C", str(ROOT), "deps"], env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("system", "managers"),
    [
        ("Darwin", ("brew",)),
        ("Darwin", ()),
        ("Linux", ("apt", "dnf")),
        ("Linux", ("dnf",)),
        ("Linux", ("pacman", "brew")),
        ("Linux", ("brew",)),
        ("Linux", ()),
    ],
)
def test_install_sh_gives_the_same_gh_hint_as_the_list(tmp_path, monkeypatch, system, managers):
    """install.sh's one check before the binary exists (gh) agrees with deps.DEPS."""
    bin_ = _stub_bin(tmp_path, managers)
    (bin_ / "uname").write_text(
        f'#!/bin/sh\n[ "$1" = -m ] && echo {"arm64" if system == "Darwin" else "x86_64"}'
        f" || echo {system}\n"
    )
    (bin_ / "uname").chmod(0o755)
    env = {"PATH": str(bin_), "HOME": str(tmp_path), "SHELL": "/bin/sh"}
    done = subprocess.run(
        ["/bin/sh", str(ROOT / "install.sh")], env=env, capture_output=True, text=True
    )
    assert done.returncode == 1

    monkeypatch.setattr(deps.platform, "system", lambda: system)
    monkeypatch.setattr(deps.shutil, "which", lambda n, *a, **kw: n if n in managers else None)
    hint, _ = deps.hint(deps.DEPS[0], deps.package_manager(deps.os_name()))
    assert f"needs the GitHub CLI, logged in: {hint}, then gh auth login" in done.stderr
