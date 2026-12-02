import os
import platform
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from xml.sax.saxutils import escape

import typer
from rich.table import Table

from devperf import config, db, deps
from devperf import scope as scoping
from devperf.ui import Shell, console, drawer, err

app = drawer("🩺 Health checks, the daily auto-update and the local install.")

LABEL = "com.devperf.daily"
# 🔧 Where the upgrade notes live: a URL, so a release binary's user (no checkout) can open it.
UPGRADE_NOTES = (
    "https://github.com/fredteumer/dev-performance/blob/main/docs/upgrading.md"
    "#upgrading-to-the-config-file"
)
# launchd can refuse a bootstrap right after the bootout of the same label: wait, retry once.
BOOTSTRAP_RETRY_S = 2
UNIT = "devperf-daily"
# `data calendar` skips itself (⚠️, exit 0) where Outlook for Mac isn't installed.
DAILY = "devperf data sync; devperf data calendar"

OK, WARN, FAIL = "✅", "⚠️", "❌"

# sd_booted()'s check: systemctl alone can be on PATH without systemd running (WSL, containers).
SYSTEMD_RUNTIME = Path("/run/systemd/system")
# Where macOS keeps launchctl, for a PATH without /bin.
LAUNCHCTL = Path("/bin/launchctl")


def _launchctl() -> str | None:
    return shutil.which("launchctl") or (str(LAUNCHCTL) if LAUNCHCTL.is_file() else None)


def host() -> tuple[str, str | None]:
    """🔧 This machine's OS and daily-job backend: ("macOS", "launchd"), ("Linux", "systemd").

    The backend is None when neither is available. All OS detection goes through here.
    """
    system = platform.system()
    name = deps.os_name()
    if system == "Darwin" and _launchctl():
        return name, "launchd"
    if system == "Linux" and shutil.which("systemctl") and SYSTEMD_RUNTIME.is_dir():
        return name, "systemd"
    return name, None


def _run(cmd: list[str], timeout: int = 30) -> tuple[bool, str]:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return False, "not installed"
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    text = (out.stdout or out.stderr).strip().splitlines()
    return out.returncode == 0, text[0] if text else ""


def _orgs() -> dict[str, tuple[str, str]]:
    """🔧 The configured orgs with where each was set, as deps.check takes them."""

    def org(key: str) -> tuple[str, str]:
        r = config.resolve(key)
        return r.value, (r.where if r.source == "env" else f"{key} in {r.where}")

    return {"gh_org": org("gh_org"), "ado_org": org("ado_org_url")}


def gh_login() -> tuple[bool, str]:
    """🐙 Whether gh is logged in: (ok, its first line of output)."""
    return _run(["gh", "auth", "status"])


def az_login() -> tuple[bool, str]:
    """🔷 Whether az is logged in: (ok, the signed-in user, else az's first line)."""
    return _run(["az", "account", "show", "--query", "user.name", "-o", "tsv"])


def gh_org_check(org: str) -> tuple[bool, str]:
    """🐙 Whether the current gh login can see `org`: (ok, gh's first line of output)."""
    return _run(["gh", "api", f"orgs/{org}", "-q", ".login"])


def ado_org_check(url: str) -> tuple[bool, str]:
    """🔷 Whether the current az login can list projects in `url` (one cheap call)."""
    return _run(
        ["az", "devops", "project", "list", "--org", url, "--top", "1", "-o", "none"], timeout=60
    )


def rc_file(shell: str | None = None, os_name: str | None = None) -> str:
    """🔧 The startup file an interactive `shell` reads: ~/.zshrc for zsh, ~/.bash_profile for
    bash on macOS (Terminal opens login shells), ~/.bashrc for bash elsewhere."""
    shell = shell if shell is not None else Path(os.environ.get("SHELL", "")).name
    os_name = os_name or deps.os_name()
    if shell == "zsh":
        return "~/.zshrc"
    if shell == "bash":
        return "~/.bash_profile" if os_name == "macOS" else "~/.bashrc"
    return "your shell's startup file"


def path_hint(shell: str | None = None, os_name: str | None = None) -> str:
    """🔧 How to put ~/.local/bin on PATH for `shell` (fish has its own command for it)."""
    shell = shell if shell is not None else Path(os.environ.get("SHELL", "")).name
    if shell == "fish":
        return "run once: fish_add_path ~/.local/bin"
    return f'add to {rc_file(shell, os_name)}: export PATH="$HOME/.local/bin:$PATH"'


def _scope_check() -> tuple[str, str]:
    """📚 Whether a scope file is in use, its lines, and how many known repos it matches."""
    path = config.repos_file()
    try:
        scope = scoping.load(path)
    except (OSError, UnicodeDecodeError) as e:
        return FAIL, f"{path}: {e}"
    if scope is None:
        return OK, f"none ({path}): every repo is pulled"
    detail = f"{path}: {len(scope.includes)} include · {len(scope.excludes)} exclude lines"
    if config.db_path().exists():
        try:
            conn = db.connect_ro()
            try:
                matched, known = scoping.matches(conn, scope)
            finally:
                conn.close()
            detail += f", matches {matched} of {known} known repos"
        except sqlite3.Error:
            pass  # no schema yet: the database row says so
    if scope.warnings:
        return WARN, f"{detail} · {len(scope.warnings)} problems: devperf repos scope"
    return OK, detail


def _checks() -> list[tuple[str, str, str, str]]:
    rows: list[tuple[str, str, str, str]] = []

    def add(area: str, name: str, status: str, detail: str) -> None:
        rows.append((area, name, status, detail))

    os_name, backend = host()
    mac = os_name == "macOS"
    add(
        "🔧",
        "os",
        OK if backend else WARN,
        f"{os_name}, daily job via {backend}"
        if backend
        else f"{os_name}: no launchd or systemd, so no `devperf setup schedule`",
    )
    python = sys.version.split()[0]
    add("🔧", "python", OK, f"{python} (bundled in the binary)" if config.FROZEN else python)
    add("🗄️", "sqlite (python)", OK, sqlite3.sqlite_version)

    logs = config.outlook_logs()
    try:
        logs.stat()
        add("🌴", "calendar source", OK, str(logs))
    except FileNotFoundError:
        if config.resolve("outlook_logs").source != "default":  # data calendar fails on it
            add("🌴", "calendar source", FAIL, f"outlook_logs: no such folder {logs}")
        else:
            where = f"not found at {logs}" if mac else "is macOS-only"
            add("🌴", "calendar source", WARN, f"Outlook for Mac {where}: data calendar skips")
    except OSError as e:
        add("🌴", "calendar source", WARN, f"{logs}: {e.strerror}")

    # 🔧 gh, az, azure-devops, uv, sqlite3: the same list as `make deps` (deps.DEPS).
    found = {}
    for s in deps.check(**_orgs(), source=config.checkout() is not None):
        found[s.dep.name] = s.found
        if s.found:
            add(s.dep.icon, s.dep.name, OK, s.detail)
        else:
            status = FAIL if deps.failing(s) else WARN
            why = f"{s.detail}; {s.why}" if s.too_old else s.why
            add(s.dep.icon, s.dep.name, status, f"{s.hint} ({why})")
    # Logins and org access matter for a configured platform; without one they're only a warning.
    gh_org, ado_org = config.get("gh_org"), config.get("ado_org_url")
    gh_bad, az_bad = (FAIL if gh_org else WARN), (FAIL if ado_org else WARN)

    if found["gh"]:
        ok, _ = gh_login()
        add("🐙", "gh auth", OK if ok else gh_bad, "logged in" if ok else "run: gh auth login")
        if gh_org:
            ok, out = gh_org_check(gh_org)
            add("🐙", f"org {gh_org}", OK if ok else FAIL, "reachable" if ok else out)
    if not gh_org:
        add("🐙", "org", WARN, "not set: devperf setup config set gh_org <org> (skipped)")

    if found["az"]:
        ok, out = az_login()
        add("🔷", "az login", OK if ok else az_bad, out if ok else "run: az login")
        if ado_org and found["azure-devops"]:
            ok, out = ado_org_check(ado_org)
            add("🔷", "ADO org", OK if ok else FAIL, ado_org if ok else out)
    if not ado_org:
        add(
            "🔷",
            "ADO org",
            WARN,
            "not set: devperf setup config set ado_org_url https://dev.azure.com/<org> (skipped)",
        )

    db_file = config.db_path()
    add(
        "🗄️",
        "database",
        OK if db_file.exists() else WARN,
        str(db_file) if db_file.exists() else f"{db_file} missing, run: devperf db init",
    )
    add("🗄️", "data home", OK, str(config.data_home()))
    roster = config.roster_csv()
    add(
        "👥",
        "roster",
        OK if roster.exists() else WARN,
        str(roster)
        if roster.exists()
        else f"{roster} missing, copy the repo's roster/roster.example.csv",
    )
    add("📚", "repo scope", *_scope_check())
    notes = config.notes_dir()
    add("📓", "1:1 notes", OK, str(notes) if notes.is_dir() else f"{notes} (not created yet)")

    local_bin = Path.home() / ".local" / "bin"
    on_path = str(local_bin) in os.environ.get("PATH", "").split(os.pathsep)
    add(
        "🔧",
        "~/.local/bin on PATH",
        OK if on_path else WARN,
        "yes" if on_path else path_hint(),
    )
    devperf = shutil.which("devperf")
    if config.FROZEN:  # this run is the binary; PATH may still find another devperf first
        this = os.path.realpath(sys.executable)
        same = devperf is not None and os.path.realpath(devperf) == this
        found = "" if same else f", but PATH finds {devperf}" if devperf else ", not on PATH"
        detail = f"release binary {this}{found}"
        add("📦", "devperf installed", OK if same else WARN, detail)
    else:
        how = f"from {repo}" if (repo := config.checkout()) else "not from a checkout"
        add(
            "📦",
            "devperf installed",
            OK if devperf else WARN,
            f"{devperf} ({how})" if devperf else "run: make install",
        )
    return rows


def _config_rows() -> list[tuple[str, str, str, str]]:
    """🔧 The config file in use, then any setting that can't be used."""
    path = config.config_file()
    bad = config.problems()
    detail = str(path) if path.exists() else f"{path} (none yet: defaults and DEVPERF_* variables)"
    rows = [("🔧", "config", FAIL if bad else OK, detail)]
    rows += [("🔧", "config", FAIL, problem) for problem in bad]
    rows += [("🔧", "config", WARN, unknown) for unknown in config.unknown_keys()]
    if not bad and (keys := _old_defaults()):
        note = f"their defaults changed, see {UPGRADE_NOTES}"
        rows.append(("🔧", "upgrade", WARN, f"{' and '.join(keys)} never set; {note}"))
    return rows


def _old_defaults() -> list[str]:
    """🔧 Settings whose default changed with the config file and that were never set, when the
    database already has pulls (so it was set up with the old defaults)."""
    keys = [k for k in ("tracking_start", "work_tz") if config.resolve(k).source == "default"]
    path = config.db_path()
    if not keys or not path.exists():
        return []
    try:
        conn = db.connect_ro(path)
        try:
            pulled = conn.execute("SELECT 1 FROM sync_runs LIMIT 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return keys if pulled else []


@app.command()
def doctor() -> None:
    """Check the OS, tools (as setup deps), gh/az auth, org access, calendar, database, install."""
    console.print("🩺 [bold]devperf doctor[/]")
    rows = _config_rows()
    try:
        rows += _checks()
    except config.ConfigError:  # already listed above
        rows.append(("🔧", "other checks", FAIL, "skipped until the settings above are fixed"))
    table = Table(show_header=False, box=None, padding=(0, 1))
    for area, name, status, detail in rows:
        table.add_row(area, name, status, f"[dim]{detail}[/]")
    console.print(table)
    if any(status == FAIL for *_, status, _ in rows):
        console.print("❌ some checks failed")
        raise typer.Exit(code=1)
    console.print("✅ ready")


@app.command("deps")
def deps_command(
    install: Annotated[
        bool, typer.Option("--install", help="Offer to install each missing one, asking first.")
    ] = False,
    warn: Annotated[
        bool, typer.Option("--warn", help="List only what's missing, and exit 0 (installers).")
    ] = False,
    release: Annotated[
        bool, typer.Option("--release", help="Count gh as required, as install.sh does.")
    ] = False,
) -> None:
    """🔧 Check gh, az (+ azure-devops), uv and sqlite3; --install offers to install them."""
    code = deps.run(
        **_orgs(),
        source=config.checkout() is not None,
        release=release,
        offer_install=install,
        warn=warn,
        install_cmd="devperf setup deps --install",
    )
    if code:
        raise typer.Exit(code=code)


def login_shell() -> Shell:
    """zsh or bash from `$SHELL`; anything else gets zsh, with a note on stderr."""
    name = Path(os.environ.get("SHELL", "")).name
    if name in Shell.__members__:
        return Shell(name)
    err.print(
        f"⚠️  no tab completion for {name or 'an unknown shell'}: printing zsh's (pick with --shell)"
    )
    return Shell.zsh


@app.command()
def completion(
    shell: Annotated[
        Shell | None, typer.Option("--shell", help="zsh or bash (default: your login shell).")
    ] = None,
) -> None:
    """⌨️ Print the zsh or bash tab-completion script (make install writes it for your shell)."""
    from devperf.cli import app as root_app
    from devperf.completion import SCRIPTS

    script = SCRIPTS[shell or login_shell()]
    print(script(typer.main.get_command(root_app)), end="")


def _job_env(devperf: str) -> dict[str, str]:
    """PATH (devperf's own dir first) and every DEVPERF_* variable, carried into the daily job,
    plus the data home and config file in use (absolute), so the job resolves settings the same
    way, and the time zone when it's the default, so the job's TZ can't put calendar days in
    another zone."""
    env = {k: v for k, v in os.environ.items() if k == "PATH" or k.startswith("DEVPERF_")}
    env["DEVPERF_HOME"] = str(config.data_home().absolute())
    env["DEVPERF_CONFIG"] = str(config.config_file().absolute())
    if config.resolve("work_tz").source == "default":  # this shell's zone, not the job's TZ
        env["DEVPERF_WORK_TZ"] = config.get("work_tz")
    env["PATH"] = f"{Path(devperf).parent}:{env.get('PATH', '/usr/bin:/bin')}"
    return dict(sorted(env.items()))


def _plist(devperf: str, hour: int, minute: int, log: Path) -> str:
    envs = "".join(
        f"<key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in _job_env(devperf).items()
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>
    <string>/bin/sh</string><string>-c</string>
    <string>echo "🚀 $(date)"; {escape(DAILY)}; echo "✅ done $(date)"</string>
  </array>
  <key>EnvironmentVariables</key><dict>{envs}</dict>
  <key>StartCalendarInterval</key><dict>
    <key>Hour</key><integer>{hour}</integer><key>Minute</key><integer>{minute}</integer>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict></plist>
"""


def _systemd_quote(value: str) -> str:
    """A double-quoted systemd value: C escapes, and %% so specifiers aren't expanded."""
    for a, b in (("\\", "\\\\"), ('"', '\\"'), ("\n", "\\n"), ("%", "%%")):
        value = value.replace(a, b)
    return f'"{value}"'


def _units(devperf: str, hour: int, minute: int, log: Path) -> tuple[str, str]:
    """🔁 The systemd user (service, timer) pair: daily at HH:MM, a missed run caught up later."""
    envs = "".join(
        f"Environment={_systemd_quote(f'{k}={v}')}\n" for k, v in _job_env(devperf).items()
    )
    # $$ and %% are systemd's escapes for a literal $ and %.
    script = f'echo "🚀 $$(date)"; {DAILY}; echo "✅ done $$(date)"'.replace("%", "%%")
    out = str(log).replace("%", "%%")
    service = f"""[Unit]
Description=devperf daily sync

[Service]
Type=oneshot
{envs}ExecStart=/bin/sh -c '{script}'
StandardOutput=append:{out}
StandardError=append:{out}
"""
    timer = f"""[Unit]
Description=devperf daily sync at {hour:02d}:{minute:02d}

[Timer]
OnCalendar=*-*-* {hour:02d}:{minute:02d}:00
Persistent=true
Unit={UNIT}.service

[Install]
WantedBy=timers.target
"""
    return service, timer


def _xdg(var: str, default: str) -> Path:
    """An XDG base dir; relative values are invalid per the spec and ignored."""
    value = os.environ.get(var, "")
    return Path(value) if os.path.isabs(value) else Path.home() / default


def job_file(backend: str) -> Path:
    """🔁 The file that installs the daily job: the launchd plist or the systemd timer."""
    if backend == "launchd":
        return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    return _xdg("XDG_CONFIG_HOME", ".config") / "systemd" / "user" / f"{UNIT}.timer"


def scheduled() -> Path | None:
    """🔁 The installed daily job's file, else None (also on a host without launchd or systemd)."""
    _, backend = host()
    path = job_file(backend) if backend else None
    return path if path and path.exists() else None


def _pinned(backend: str, path: Path) -> dict[str, str]:
    """The DEVPERF_HOME / DEVPERF_CONFIG the installed job was given."""
    want = ("DEVPERF_HOME", "DEVPERF_CONFIG")
    if backend == "launchd":
        try:
            with path.open("rb") as f:
                env = plistlib.load(f).get("EnvironmentVariables") or {}
        except (OSError, plistlib.InvalidFileException, ValueError):
            return {}
        return {k: v for k, v in env.items() if k in want}
    service = path.with_name(f"{UNIT}.service")
    try:
        text = service.read_text()
    except OSError:
        return {}
    out = {}
    for m in re.finditer(r'^Environment="((?:[^"\\]|\\.)*)"$', text, re.M):
        raw = re.sub(r"\\(.)", lambda c: {"n": "\n"}.get(c[1], c[1]), m[1]).replace("%%", "%")
        key, _, value = raw.partition("=")
        if key in want:
            out[key] = value
    return out


def job_status() -> tuple[str, str]:
    """🔁 The daily job: ("ok", its file), ("missing", why) or ("stale", why): its file is
    there but launchd / systemd doesn't have it loaded or enabled, or it was scheduled for
    another data home or config file (`devperf setup schedule` again fixes both)."""
    _, backend = host()
    if backend is None:
        return "missing", "no launchd or systemd here"
    path = job_file(backend)
    if not path.exists():
        return "missing", f"no daily job ({backend})"
    if backend == "launchd":
        cmd = [_launchctl() or "launchctl", "print", f"gui/{os.getuid()}/{LABEL}"]
    else:
        cmd = ["systemctl", "--user", "is-enabled", path.name]
    try:
        loaded = subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        loaded = False
    if not loaded:
        how = "loaded" if backend == "launchd" else "enabled"
        return "stale", f"{path} is there but {backend} doesn't have it {how}"
    pinned = _pinned(backend, path)
    here = {
        "DEVPERF_HOME": str(config.data_home().absolute()),
        "DEVPERF_CONFIG": str(config.config_file().absolute()),
    }
    if any(pinned.get(k) != v for k, v in here.items()):
        return "stale", f"{path} runs with another data home or config file"
    return "ok", str(path)


def _launchd(devperf: str | None, hour: int, minute: int) -> Path | None:
    """Install the LaunchAgent and return its log; devperf=None removes it."""
    plist = job_file("launchd")
    domain = f"gui/{os.getuid()}"
    # launchd opens the log itself, and can't under ~/Documents etc. without a privacy grant.
    log = Path.home() / "Library/Logs/devperf/daily.log"
    launchctl = _launchctl() or "launchctl"
    subprocess.run([launchctl, "bootout", f"{domain}/{LABEL}"], capture_output=True)
    if devperf is None:
        plist.unlink(missing_ok=True)
        console.print(f"🧹 🔁 daily job removed ({plist})")
        return None
    log.parent.mkdir(parents=True, exist_ok=True)
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_text(_plist(devperf, hour, minute, log))
    bootstrap = [launchctl, "bootstrap", domain, str(plist)]
    done = subprocess.run(bootstrap, capture_output=True)
    if done.returncode:  # launchd may still be tearing the old job down: once more, shortly
        time.sleep(BOOTSTRAP_RETRY_S)
        done = subprocess.run(bootstrap, capture_output=True)
    if done.returncode:
        plist.unlink(missing_ok=True)  # a job launchd didn't take mustn't look installed
        console.print(f"❌ launchctl bootstrap failed: {done.stderr.decode().strip()}")
        console.print(
            "   ⚠️ any earlier daily job was removed first, so none is installed now;"
            " run devperf setup schedule again"
        )
        raise typer.Exit(code=1)
    console.print(f"✅ 🔁 daily at {hour:02d}:{minute:02d} and at each login: {DAILY}")
    return log


def _systemd(devperf: str | None, hour: int, minute: int) -> Path | None:
    """Install the systemd user timer + service and return the log; devperf=None removes them."""
    timer = job_file("systemd")
    units = timer.parent
    service = units / f"{UNIT}.service"
    log = _xdg("XDG_STATE_HOME", ".local/state") / "devperf" / "daily.log"

    def systemctl(*args: str, check: bool = True) -> None:
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True)
        if check and done.returncode:
            why = done.stderr.decode().strip()
            console.print(f"❌ systemctl --user {' '.join(args)} failed: {why}")
            raise typer.Exit(code=1)

    def remove() -> None:
        systemctl("disable", "--now", timer.name, check=False)
        service.unlink(missing_ok=True)
        timer.unlink(missing_ok=True)
        systemctl("daemon-reload", check=False)

    if devperf is None:
        remove()
        console.print(f"🧹 🔁 daily job removed ({timer}, {service.name})")
        return None
    log.parent.mkdir(parents=True, exist_ok=True)
    units.mkdir(parents=True, exist_ok=True)
    service_text, timer_text = _units(devperf, hour, minute, log)
    service.write_text(service_text)
    timer.write_text(timer_text)
    try:
        systemctl("daemon-reload")
        systemctl("enable", timer.name)
        systemctl("restart", timer.name)  # so a changed --at takes effect
    except typer.Exit:
        # No user manager to talk to (no login session, say): leave no half-installed job.
        remove()
        console.print(f"🧹 removed {timer.name} and {service.name} again")
        raise
    systemctl("start", "--no-block", service.name)
    console.print(
        f"✅ 🔁 daily at {hour:02d}:{minute:02d} (a missed run happens at the next login): {DAILY}"
    )
    return log


@app.command()
def schedule(
    at: Annotated[str, typer.Option(metavar="HH:MM", help="Daily run time (local).")] = "07:00",
    off: Annotated[bool, typer.Option("--off", help="Remove the daily job.")] = False,
) -> None:
    """🔁 Run `devperf data sync` + `data calendar` daily and once now (launchd or systemd)."""
    os_name, backend = host()
    if backend is None:
        console.print(
            f"❌ no launchd (macOS) or systemd (Linux) on {os_name}: can't install the daily job."
            f" Run `{DAILY}` from cron or by hand instead."
        )
        raise typer.Exit(code=1)
    install = _launchd if backend == "launchd" else _systemd
    if off:
        install(None, 0, 0)
        return
    try:
        hour, minute = (int(x) for x in at.split(":"))
        assert 0 <= hour < 24 and 0 <= minute < 60
    except (ValueError, AssertionError):
        console.print(f"❌ --at must be HH:MM, got {at!r}")
        raise typer.Exit(code=1) from None
    devperf = shutil.which("devperf")
    if not devperf:
        console.print(
            "❌ devperf isn't on PATH — run: sh install.sh (release) or make install (source)"
        )
        raise typer.Exit(code=1)
    log = install(devperf, hour, minute)
    console.print("🚀 running once now in the background")
    console.print(f"   📓 log: {log}   🧹 remove: devperf setup schedule --off")
    pinned = ("DEVPERF_HOME", "DEVPERF_CONFIG", "DEVPERF_WORK_TZ")
    overrides = sorted(k for k in os.environ if k.startswith("DEVPERF_") and k not in pinned)
    note = f"; copied into the job, overriding it: {', '.join(overrides)}" if overrides else ""
    console.print(f"   🔧 settings: {config.config_file()}{note}")


class ConfigAction(StrEnum):
    show = "show"
    set = "set"
    unset = "unset"


@app.command("config")
def config_cmd(
    action: Annotated[
        ConfigAction,
        typer.Argument(metavar="show|set|unset", help="show (default) · set KEY VALUE · unset KEY"),
    ] = ConfigAction.show,
    key: Annotated[str | None, typer.Argument(metavar="KEY", help="A setting.")] = None,
    value: Annotated[str | None, typer.Argument(metavar="VALUE", help="Its new value.")] = None,
) -> None:
    """🔧 Show each setting and where it comes from; set KEY VALUE / unset KEY edit the file."""
    path = config.config_file()
    usage, args = {
        "show": ("", 0),
        "set": (" set KEY VALUE", 2),
        "unset": (" unset KEY", 1),
    }[action]
    if sum(a is not None for a in (key, value)) != args:
        console.print(f"❌ usage: devperf setup config{usage}")
        raise typer.Exit(code=2)
    try:
        if action == ConfigAction.set:
            assert key is not None and value is not None
            shown = config.show(config.set_value(key, value))
            console.print(f"✅ 🔧 {key} = {shown} in {path}")
        elif action == ConfigAction.unset:
            assert key is not None
            gone = config.unset_value(key)
            console.print(
                f"✅ 🔧 removed {key} from {path}" if gone else f"💡 {key} isn't in {path}"
            )
        else:
            config.read_file()
    except config.ConfigError as e:
        console.print(f"❌ 🔧 {e}")
        raise typer.Exit(code=2) from None
    if action != ConfigAction.show:
        if key == "work_tz":
            console.print(
                "💡 a scheduled daily job keeps its zone: run devperf setup schedule again"
            )
        if key in config.SETTINGS and os.environ.get(env := config.SETTINGS[key].env):
            console.print(f"⚠️ {env} is set and overrides the file: {os.environ[env]!r}")
        return
    made = "" if path.exists() else " [dim](none yet: `set KEY VALUE` writes it)[/]"
    console.print(f"🔧 [bold]config file[/] {path}{made}", soft_wrap=True)
    console.print("[dim]   precedence: flag > env var > config file > default[/]")
    table = Table(box=None, padding=(0, 1))
    table.add_column("key", style="bold cyan", no_wrap=True)
    table.add_column("value", overflow="fold")
    table.add_column("from", no_wrap=True)
    bad = False
    for name, shown, source, problem in config.rows():
        if problem:
            bad = True
            table.add_row(name, f"[red]❌ {problem}[/]", "")
        else:
            table.add_row(name, shown, f"[dim]{source}[/]")
    console.print(table)
    for unknown in config.unknown_keys():
        console.print(f"⚠️ {unknown}")
    if bad:
        raise typer.Exit(code=1)
