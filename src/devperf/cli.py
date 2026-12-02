import difflib
import os
import sys
import typing
from enum import Enum
from typing import Annotated, Any

import typer
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from devperf import __version__, config
from devperf.commands import data, db, report, repos, roster, setup
from devperf.commands.onboard import onboard
from devperf.ui import CONTEXT, console, err

app = typer.Typer(
    context_settings=CONTEXT,
    add_help_option=False,
    add_completion=False,
    rich_markup_mode="rich",
)
app.add_typer(setup.app, name="setup")
app.add_typer(db.app, name="db")
app.add_typer(roster.app, name="roster")
app.add_typer(repos.app, name="repos")
app.add_typer(data.app, name="data")
app.add_typer(report.app, name="report")
app.command("onboard")(onboard)


# Typer vendors its own click (and from 0.29 has no click types at all), so these walk the
# command tree by duck typing.
def _value_hint(p: Any) -> str:
    t = getattr(p, "type", None)
    if t is not None:  # typer < 0.29: click param types
        if hasattr(t, "choices"):
            return "|".join(str(c) for c in t.choices)
        return p.metavar or t.name.upper()
    ann = getattr(getattr(p, "type_descriptor", None), "annotation", None)
    for arg in typing.get_args(ann) or (ann,):  # unwrap X | None, list[X]
        if isinstance(arg, type) and issubclass(arg, Enum):
            return "|".join(str(m.value) for m in arg)
    if p.metavar:
        return p.metavar
    inner = next((a for a in typing.get_args(ann) if a is not type(None)), ann)
    return getattr(inner, "__name__", "VALUE").upper()


def _param_token(p: Any) -> str | None:
    if p.name == "help":
        return None
    if p.param_type_name == "argument":
        return f"<{(p.metavar or p.name or '').upper()}>"
    flag = max(p.opts, key=len)
    if p.is_flag:
        return f"[{flag}]"
    value = _value_hint(p)
    token = f"{flag}={value}"  # no space: Rich wraps on any whitespace, nbsp included
    return token if p.required else f"[{token}]"


def _signature(cmd: Any, skip: set[str] = frozenset()) -> list[str]:
    return [t for p in cmd.params if (t := _param_token(p)) and t not in skip]


def _split_emoji(text: str) -> tuple[str, str]:
    head, _, rest = text.partition(" ")
    return (head, rest) if head and not head[0].isalnum() else ("•", text)


def _drawer(name: str, cmd: Any) -> Panel:
    first = (cmd.help or "").strip().splitlines()[0] if cmd.help else ""
    pending = first.startswith("🚧 ")
    emoji, blurb = _split_emoji(first.removeprefix("🚧 "))
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", no_wrap=True)
    grid.add_column()

    if hasattr(cmd, "commands"):
        subs = list(cmd.commands.items())
        sigs = [
            set(_signature(c)) for _, c in subs if not getattr(c.callback, "devperf_standalone", 0)
        ]
        common = set.intersection(*sigs) if len(sigs) > 1 else set()
        for sub_name, sub in subs:
            line = Text((sub.help or "").strip().splitlines()[0] if sub.help else "")
            own = getattr(sub.callback, "devperf_standalone", False)
            sig = " ".join(_signature(sub, set() if own else common))
            grid.add_row(sub_name, Group(line, Text(sig, style="dim")) if sig else line)
        if common:
            ordered = [t for t in _signature(subs[0][1]) if t in common]
            grid.add_row("[magenta]flags[/]", Text(" ".join(ordered), style="dim"))
    else:
        sig = " ".join(_signature(cmd))
        row = Text("🚧 " if pending else "").append(sig or "(no args)", style="dim")
        grid.add_row(f"devperf {name}", row)

    return Panel(
        grid,
        title=f"{emoji} [bold]{name}[/] [dim]— {blurb}[/]",
        title_align="left",
        border_style="blue",
    )


def render_drawers(root: Any) -> None:
    try:
        db_state = "ok" if config.db_path().exists() else "[yellow]missing[/]"
    except config.ConfigError:
        db_state = "[red]config error[/] (devperf setup config)"
    console.print(
        f"📊 [bold]devperf[/] — team performance, terminal-first   "
        f"[dim]v{__version__} · 🗄️ db: {db_state}[/]"
    )
    console.print(
        "[bold]USAGE[/]  devperf <drawer> <command> \\[flags]   "
        "[dim]·  devperf <drawer> -h  for full flag help[/]\n"
    )
    # Drawers first, standalone commands last.
    ordered = sorted(root.commands.items(), key=lambda kv: not hasattr(kv[1], "commands"))
    for name, cmd in ordered:
        console.print(_drawer(name, cmd))
    console.print(
        "[bold]GLOBAL[/]  -h/--help · -V/--version · --db PATH [dim](or DEVPERF_DB)[/] · "
        "NO_COLOR=1 [dim]to disable colour[/]"
    )


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    show_help: Annotated[
        bool, typer.Option("-h", "--help", is_eager=True, help="Show all drawers.")
    ] = False,
    version: Annotated[bool, typer.Option("-V", "--version", help="Print version.")] = False,
    db_file: Annotated[
        str | None,
        typer.Option("--db", metavar="PATH", envvar="DEVPERF_DB", help="Database path override."),
    ] = None,
) -> None:
    """📊 devperf — team performance across GitHub and Azure DevOps."""
    if db_file:
        os.environ["DEVPERF_DB"] = db_file
        # typer may vendor its own click, so compare the source by name
        if getattr(ctx.get_parameter_source("db_file"), "name", "") == "COMMANDLINE":
            config.from_flag("db", "--db", db_file)
    if version:
        console.print(f"devperf {__version__}")
        raise typer.Exit()
    if show_help or ctx.invoked_subcommand is None:
        render_drawers(ctx.command)
        raise typer.Exit()


def _suggest(root: Any, word: str) -> list[str]:
    """Drawer commands matching a bare word: `devperf list` → ['devperf roster list', …]."""
    hits = [
        f"devperf {d} {c}"
        for d, drawer in root.commands.items()
        for c in getattr(drawer, "commands", {})
        if c == word
    ]
    if hits:
        return hits
    names = {
        f"devperf {d} {c}": c
        for d, dr in root.commands.items()
        for c in getattr(dr, "commands", {})
    }
    names |= {f"devperf {d}": d for d in root.commands}
    close = set(difflib.get_close_matches(word, names.values(), n=3, cutoff=0.6))
    return [full for full, short in names.items() if short in close]


def run() -> None:
    args = sys.argv[1:]
    word = next((a for a in args if not a.startswith("-")), None)
    root = typer.main.get_command(app)
    if word and word == (args[0] if args else None) and word not in root.commands:
        hint = _suggest(root, word)
        console.print(
            f"❌ [bold]{word}[/] isn't a top-level command — commands live in drawers."
            if hint
            else f"❌ unknown command [bold]{word}[/]."
        )
        for h in hint:
            rest = " ".join(args[1:])
            console.print(f"   💡 {h}{' ' + rest if rest else ''}")
        console.print("   [dim]devperf -h lists every drawer[/]")
        raise SystemExit(2)
    try:
        app()
    except config.ConfigError as e:  # a bad setting, found when a command first reads it
        err.print(f"❌ 🔧 {e}")
        err.print("   💡 devperf setup config shows every setting and where it comes from")
        raise SystemExit(2) from None
