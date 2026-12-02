"""🔧 The command-line tools devperf needs, how to check them and how to install them.

The one dependency list: `make deps`, `make install`, `install.sh` (through the installed
binary's `devperf setup deps`) and `devperf setup doctor` all read `DEPS`.

Stdlib only, and Python 3.9 syntax, so a fresh clone can run it before devperf, uv or a newer
Python is installed: `python3 -I src/devperf/deps.py` (`-I` keeps `src/devperf/`, with its own
`http.py`, off `sys.path`). macOS's own python3 is 3.9.

It never reads devperf's settings itself: callers pass the org values with where they came from
(`devperf setup deps` and doctor from `config`; the script from the environment only).
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field

# Package managers in the order they're looked for on Linux; Homebrew only when none is there.
LINUX_MANAGERS = ("apt", "dnf", "pacman", "brew")
OTHER = "other"  # no known package manager: the hint is the vendor's install page
HOMEBREW = "https://brew.sh"
# Run once before `sudo apt-get install …` commands, so a fresh machine's package lists are known.
APT_UPDATE = "sudo apt-get update"

# GitHub's own apt repository: Debian 11 and Ubuntu 20.04 have no gh, and 22.04's is too old.
GH_APT_GUIDE = "https://github.com/cli/cli/blob/trunk/docs/install_linux.md#debian"
GH_APT = (
    "(type -p wget >/dev/null || (sudo apt update && sudo apt install wget -y))"
    " && sudo mkdir -p -m 755 /etc/apt/keyrings"
    " && out=$(mktemp) && wget -nv -O$out https://cli.github.com/packages/githubcli-archive-keyring.gpg"
    " && cat $out | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null"
    " && sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg"
    " && sudo mkdir -p -m 755 /etc/apt/sources.list.d"
    ' && echo "deb [arch=$(dpkg --print-architecture)'
    " signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg]"
    ' https://cli.github.com/packages stable main"'
    " | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null"
    " && sudo apt update && sudo apt install gh -y"
)


@dataclass(frozen=True)
class Dep:
    name: str
    icon: str
    purpose: str
    # gh: a GitHub org is set (or a release install) · ado: an ADO org is set ·
    # source: installing from a checkout · "": never required
    needed_for: str
    check: tuple[str, ...]  # exits 0 when the dependency is there; prints its version
    install: dict[str, str]  # package manager (brew, apt, dnf, pacman, other) → command or URL
    min_version: str = ""  # older is ❌ too old
    # package manager → the page behind a long command: the hint shows it instead
    guide: dict[str, str] = field(default_factory=dict)


DEPS = (
    Dep(
        "gh",
        "🐙",
        "GitHub data and release downloads",
        "gh",
        ("gh", "--version"),
        {
            "brew": "brew install gh",
            "apt": GH_APT,
            "dnf": "sudo dnf install gh",
            "pacman": "sudo pacman -Syu --needed github-cli",
            OTHER: "https://cli.github.com",
        },
        min_version="2.17.0",  # the first with `gh auth token`, which devperf reads its token from
        guide={"apt": GH_APT_GUIDE},
    ),
    Dep(
        "az",
        "🔷",
        "Azure DevOps data",
        "ado",
        ("az", "version", "--query", '"azure-cli"', "-o", "tsv"),
        {
            "brew": "brew install azure-cli",
            "apt": "curl -sL https://aka.ms/InstallAzureCLIDeb | sudo bash",
            "dnf": "sudo dnf install azure-cli",
            "pacman": "sudo pacman -Syu --needed azure-cli",
            OTHER: "https://aka.ms/azcli",
        },
    ),
    Dep(
        "azure-devops",
        "🔷",
        "the az devops commands (az extension)",
        "ado",
        ("az", "extension", "show", "--name", "azure-devops", "--query", "version", "-o", "tsv"),
        dict.fromkeys(
            ("brew", "apt", "dnf", "pacman", OTHER), "az extension add --name azure-devops"
        ),
    ),
    Dep(
        "uv",
        "📦",
        "source installs (make install)",
        "source",
        ("uv", "--version"),
        {
            "brew": "brew install uv",
            "apt": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "dnf": "sudo dnf install uv",
            "pacman": "sudo pacman -Syu --needed uv",
            OTHER: "https://docs.astral.sh/uv/getting-started/installation/",
        },
    ),
    Dep(
        "sqlite3",
        "⌨️",
        "tab completion of people, teams and repos",
        "",
        ("sqlite3", "--version"),
        {
            "brew": "brew install sqlite",
            "apt": "sudo apt-get install sqlite3",
            "dnf": "sudo dnf install sqlite",
            "pacman": "sudo pacman -Syu --needed sqlite",
            OTHER: "https://sqlite.org/download.html",
        },
    ),
)


@dataclass(frozen=True)
class Status:
    dep: Dep
    found: bool  # there, and new enough
    detail: str  # the version when found, else why not (not on PATH, too old, the check's error)
    required: bool
    why: str  # why it's required or optional
    hint: str  # one line: the install command, or what to read / do first
    command: str  # what `--install` runs ("" when there's nothing to run here)
    too_old: bool = False


def os_name() -> str:
    """🔧 This machine's OS as shown to people: macOS, Linux, … (setup.host() builds on it)."""
    system = platform.system()
    return {"Darwin": "macOS"}.get(system, system or "unknown OS")


def package_manager(os_: str) -> str:
    """📦 brew on macOS; on Linux the first of apt/dnf/pacman on PATH, else brew; else OTHER."""
    if os_ == "macOS":
        return "brew"
    if os_ == "Linux":
        for name in LINUX_MANAGERS:
            if shutil.which(name):
                return name
    return OTHER


def hint(dep: Dep, manager: str) -> tuple[str, str]:
    """(one-line hint, command to run or "") for installing `dep` with `manager`."""
    command = dep.install[manager]
    if manager == OTHER:
        return f"see {command}", ""
    if manager == "brew" and not shutil.which("brew"):
        return f"install Homebrew first ({HOMEBREW}), then {command}", ""
    if manager in dep.guide:
        return f"see {dep.guide[manager]}", command
    return command, command


def required(
    dep: Dep, *, gh_org: tuple[str, str], ado_org: tuple[str, str], source: bool, release: bool
) -> tuple[bool, str]:
    """(required?, why) for one dependency. gh_org / ado_org are (value, where it was set, such
    as "DEVPERF_GH_ORG"), the value "" when unset."""
    if dep.needed_for == "gh":
        if gh_org[0]:
            return True, f"GitHub org set in {gh_org[1]}"
        if release:
            return True, "release installs download with it"
        return False, "only with a GitHub org set"
    if dep.needed_for == "ado":
        if ado_org[0]:
            return True, f"Azure DevOps org set in {ado_org[1]}"
        return False, "only with an Azure DevOps org set"
    if dep.needed_for == "source":
        return (True, "installing from source") if source else (False, "only for source installs")
    return False, "optional"


def _text(value) -> str:
    return value.decode(errors="replace") if isinstance(value, bytes) else value or ""


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in text.split("."))


def probe(dep: Dep) -> tuple[bool, str, bool]:
    """(found, version or why not, too old). Runs only the dependency's own check command."""
    program = dep.check[0]
    if not shutil.which(program):
        return False, "not on PATH" if program == dep.name else f"{program} not on PATH", False
    try:
        out = subprocess.run(list(dep.check), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e), False
    lines = (_text(out.stdout) or _text(out.stderr)).strip().splitlines()
    first = lines[0].strip() if lines else ""
    if out.returncode:
        # az: "ERROR: The extension azure-devops is not installed. Please install …"
        why = re.sub(r"^error:\s*", "", first, flags=re.I).split(". ")[0]
        why = why or f"{' '.join(dep.check)} failed"
        return False, (why if len(why) <= 60 else why[:59] + "…"), False
    match = re.search(r"\d+(?:\.\d+)+", first)
    version = match.group(0) if match else first
    if dep.min_version and match and _version(version) < _version(dep.min_version):
        return False, f"{version} is too old, needs {dep.min_version}+", True
    return True, version, False


def check(
    *,
    gh_org: tuple[str, str],
    ado_org: tuple[str, str],
    source: bool = False,
    release: bool = False,
) -> list[Status]:
    """Every dependency's status, with the install hint for this OS."""
    manager = package_manager(os_name())
    out = []
    for dep in DEPS:
        found, detail, too_old = probe(dep)
        need, why = required(dep, gh_org=gh_org, ado_org=ado_org, source=source, release=release)
        line, command = hint(dep, manager)
        out.append(Status(dep, found, detail, need, why, line, command, too_old))
    return out


def failing(s: Status) -> bool:
    """❌: missing and required, or there but too old."""
    return not s.found and (s.required or s.too_old)


def _line(s: Status) -> str:
    if s.found:
        return f"✅ {s.dep.name} {s.detail} · {s.dep.purpose}"
    mark = "❌" if failing(s) else "⚠️ "
    state = "too old" if s.too_old else "missing"
    need = f"required: {s.why}" if s.required else s.why
    text = f"{mark} {s.dep.name} {state} ({s.detail}) · {s.dep.purpose}; {need}\n     → {s.hint}"
    if s.command and s.command != s.hint:
        text += f"\n       {s.command}"
    return text


def report(statuses: list[Status], *, warn: bool = False, install_cmd: str = "") -> int:
    """Print one line per dependency (only the missing ones with `warn`); exit code 1 when a
    required one is missing or one is too old, unless `warn` (installers: GitHub-only or
    ADO-only setups are fine)."""
    missing = [s for s in statuses if not s.found]
    if not warn:
        os_ = os_name()
        print(f"🔧 dependencies on {os_} ({package_manager(os_)})")
    for s in statuses:
        if not warn or not s.found:
            print(_line(s))
    bad = [s for s in statuses if failing(s)]
    offer = f"; {install_cmd} offers to install them, asking first" if install_cmd else ""
    if warn:
        if missing:
            names = ", ".join(s.dep.name for s in missing)
            print(f"⚠️  🔧 missing: {names}{offer}")
        else:
            print("✅ 🔧 dependencies found: " + ", ".join(s.dep.name for s in statuses))
        return 0
    if bad:
        print(f"❌ {len(bad)} required missing or too old{offer}")
        return 1
    print("✅ required dependencies found" + (offer if missing else ""))
    return 0


def _tool(command: str) -> str | None:
    """The program a command needs first (`sudo apt-get …` → apt-get, `curl … | sh` → curl);
    None for a compound command that sorts out its own tools."""
    words = command.split()
    word = words[1] if words[0] == "sudo" and len(words) > 1 else words[0]
    return word if re.fullmatch(r"[\w.+-]+", word) else None


def install(statuses: list[Status], ask=input) -> None:
    """📦 Offer each missing dependency's install command, one at a time, and run the accepted
    ones after all the questions. Every command is shown in full before its question (a sudo in
    it is never a surprise); apt installs start with one `sudo apt-get update`, said up front."""
    accepted: list[Status] = []
    for s in statuses:
        if s.found:
            continue
        if not s.command:
            print(f"⚠️  {s.dep.name}: nothing to install it with here; {s.hint}")
            continue
        tool = _tool(s.command)
        if tool and not shutil.which(tool) and not any(a.dep.name == tool for a in accepted):
            print(f"⚠️  {s.dep.name}: needs {tool} first; then run: {s.command}")
            continue
        first = f" (after `{APT_UPDATE}`)" if s.command.startswith("sudo apt-get install") else ""
        try:
            answer = ask(f"📦 install {s.dep.name} with `{s.command}`{first}? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() in ("y", "yes"):
            accepted.append(s)
        else:
            print(f"💡 skipped {s.dep.name}: {s.hint} when you want it")
    if any(s.command.startswith("sudo apt-get install") for s in accepted):
        print(f"🚀 {APT_UPDATE}")
        subprocess.run(["sh", "-c", APT_UPDATE])
    for s in accepted:
        print(f"🚀 {s.command}")
        subprocess.run(["sh", "-c", s.command])
        # The exit status can't be trusted (`curl … | sh` is 0 when curl fails): look again.
        found, detail, _ = probe(s.dep)
        print(
            f"✅ {s.dep.name} {detail}" if found else f"❌ {s.dep.name} still not usable: {detail}"
        )


def run(
    *,
    gh_org: tuple[str, str],
    ado_org: tuple[str, str],
    source: bool = False,
    release: bool = False,
    offer_install: bool = False,
    warn: bool = False,
    install_cmd: str = "",
) -> int:
    """Check, optionally offer installs and check again; print the report; return the exit code."""
    kw = {"gh_org": gh_org, "ado_org": ado_org, "source": source, "release": release}
    statuses = check(**kw)
    if offer_install and any(not s.found for s in statuses):
        install(statuses)
        statuses = check(**kw)
    return report(statuses, warn=warn, install_cmd="" if offer_install else install_cmd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="deps.py", description="🔧 Check (and install) devperf's command-line dependencies."
    )
    parser.add_argument("--install", action="store_true", help="offer to install what's missing")
    parser.add_argument("--warn", action="store_true", help="list only what's missing; exit 0")
    parser.add_argument("--source", action="store_true", help="installing from a checkout")
    parser.add_argument("--release", action="store_true", help="installing a release binary")
    parser.add_argument("--install-cmd", default="", help="how to re-run with installs")
    args = parser.parse_args(argv)
    note = "reads env vars only; `devperf setup deps` also reads your config file"
    print(f"\033[2m{note}\033[0m" if sys.stdout.isatty() else note)
    return run(
        gh_org=(os.environ.get("DEVPERF_GH_ORG", ""), "DEVPERF_GH_ORG"),
        ado_org=(os.environ.get("DEVPERF_ADO_ORG_URL", ""), "DEVPERF_ADO_ORG_URL"),
        source=args.source,
        release=args.release,
        offer_install=args.install,
        warn=args.warn,
        install_cmd=args.install_cmd,
    )


if __name__ == "__main__":
    sys.exit(main())
