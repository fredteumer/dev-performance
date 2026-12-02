import sqlite3
from collections.abc import Callable
from enum import StrEnum
from typing import Any, NoReturn

import typer
from rich.console import Console

from devperf import config, db

CONTEXT = {"help_option_names": ["-h", "--help"]}

console = Console()
err = Console(stderr=True)


def drawer(help_text: str) -> typer.Typer:
    return typer.Typer(help=help_text, context_settings=CONTEXT, no_args_is_help=True)


def wip[F: Callable[..., Any]](fn: F) -> F:
    """Mark a command as not built yet: 🚧 shows in `devperf -h` and `devperf <drawer> -h`."""
    fn.__doc__ = f"🚧 {(fn.__doc__ or '').strip()}"
    return fn


def standalone[F: Callable[..., Any]](fn: F) -> F:
    """Keep a command out of its drawer's shared `flags` row in `devperf -h` (it shows its own)."""
    fn.devperf_standalone = True  # type: ignore[attr-defined]
    return fn


def open_db() -> sqlite3.Connection:
    """Open the database for a command; applies pending migrations, fails if not initialised."""
    path = config.db_path()
    if not path.exists():
        err.print(f"❌ no database at {path} — run: devperf db init")
        raise typer.Exit(code=1)
    conn = db.connect(path)
    for version in db.migrate(conn):
        err.print(f"🗃️ applied migration {version}")
    return conn


def stub(what: str) -> NoReturn:
    err.print(f"🚧 [bold]devperf {what}[/] isn't implemented yet")
    raise typer.Exit(code=1)


class Source(StrEnum):
    gh = "gh"
    ado = "ado"
    all = "all"


ORG_KEY = {"gh": "gh_org", "ado": "ado_org_url"}


def _set_org(src: str) -> str:
    key = ORG_KEY[src]
    value = "<org>" if src == "gh" else "https://dev.azure.com/<org>"
    return f"devperf setup config set {key} {value} (or {config.SETTINGS[key].env})"


def org(src: str) -> str:
    return config.get("gh_org") if src == "gh" else config.get("ado_org_url")


def sources(source: Source) -> list[str]:
    """Platforms to pull: `all` skips any without an org configured; a named one must have it."""
    wanted = ["gh", "ado"] if source == Source.all else [source.value]
    ready = [s for s in wanted if org(s)]
    for s in wanted:
        if not org(s) and (source != Source.all or not ready):
            err.print(f"❌ 🔧 no {s} org configured: {_set_org(s)}")
            raise typer.Exit(code=2)
        if not org(s):
            err.print(f"⚠️ 🔧 skipping {s}, to include it: {_set_org(s)}")
    return ready


class Grain(StrEnum):
    day = "day"
    week = "week"
    month = "month"
    year = "year"
    total = "total"


class Fmt(StrEnum):
    box = "box"
    csv = "csv"
    md = "md"


class PersonStatus(StrEnum):
    active = "active"
    ooo = "ooo"
    leave = "leave"
    departed = "departed"


class Employment(StrEnum):
    fte = "fte"
    contractor = "contractor"
    intern = "intern"


class RepoState(StrEnum):
    active = "active"
    dormant = "dormant"
    archived = "archived"
    deleted = "deleted"


class Shell(StrEnum):
    zsh = "zsh"
    bash = "bash"
