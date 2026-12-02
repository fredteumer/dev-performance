"""⌨️ zsh and bash tab completion, generated from the live command tree.

Commands, flags and enum values are baked into the script so Tab never starts Python. Names
that change (people, teams, repos) are read from the database with the `sqlite3` CLI.

`tree()` walks the Typer/click commands once into plain `Node`s and `Param`s; `zsh_script()`
and `bash_script()` only render that, so the two shells complete the same things.
"""

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from devperf import __version__, config, db, metrics

# What a value completes to, by parameter name: a completer (QUERIES, "files", "csv") or fixed
# words. Anything else with an enum gets its choices; `--sort` gets the report's columns.
DYNAMIC: dict[str, str | tuple[str, ...]] = {
    "person": "people",
    "handle": "people",
    "team": "teams",
    "repo": "repo_names",
    "db": "files",
    "db_file": "files",
    "csv": "csv",
    "last": ("7d", "2w", "30d", "90d"),
}
# Positional REPO arguments take a full name (repos.find); --repo is a substring match.
DYNAMIC_ARGS: dict[str, str | tuple[str, ...]] = {"repo": "repos"}

# Database completers: name → (zsh tag, zsh description, query). Both shells run the same SQL.
QUERIES = {
    "people": ("people", "handle", "SELECT handle FROM people ORDER BY handle"),
    "teams": ("teams", "team", "SELECT DISTINCT team FROM people WHERE team <> '' ORDER BY team"),
    "repos": ("repos", "repo", "SELECT full_name FROM repos ORDER BY full_name"),
    "repo_names": ("repos", "repo", "SELECT DISTINCT name FROM repos ORDER BY name"),
}

Value = str | tuple[str, ...] | None


@dataclass
class Param:
    """One option or positional argument (help options are left out: every shell adds its own)."""

    opts: list[str]  # every spelling, `--no-x` included; empty for a positional argument
    meta: str
    desc: str
    flag: bool
    multiple: bool
    required: bool
    value: Value  # a DYNAMIC/QUERIES name, "cols", fixed words, or None (anything)

    @property
    def positional(self) -> bool:
        return not self.opts


@dataclass
class Node:
    """A drawer (has children) or a command (a leaf)."""

    path: tuple[str, ...]
    help: str
    params: list[Param]
    children: dict[str, "Node"] = field(default_factory=dict)
    report: str | None = None  # a `devperf report` command: `--sort` completes its columns


def _q(text: str) -> str:
    """Single-quote for zsh and bash."""
    return "'" + text.replace("'", "'\\''") + "'"


def _first_line(text: str | None) -> str:
    return (text or "").strip().splitlines()[0] if text else ""


def _value(p: Any, positional: bool) -> Value:
    from devperf.cli import _value_hint

    name = (p.name or "").lower()
    if name == "sort":
        return "cols"
    if positional and name in DYNAMIC_ARGS:
        return DYNAMIC_ARGS[name]
    if name in DYNAMIC:
        return DYNAMIC[name]
    hint = _value_hint(p)
    return tuple(hint.split("|")) if "|" in hint else None


def _param(p: Any) -> Param:
    positional = p.param_type_name == "argument"
    meta = (p.metavar or p.name if positional else p.name) or "value"
    return Param(
        opts=[] if positional else [*p.opts, *getattr(p, "secondary_opts", [])],
        meta=meta.lower().replace(":", " ").strip("<>"),
        desc=_first_line(getattr(p, "help", None)),
        flag=not positional and p.is_flag,
        multiple=getattr(p, "multiple", False),
        required=p.required,
        value=_value(p, positional),
    )


def tree(cmd: Any, path: tuple[str, ...] = ()) -> Node:
    """The command tree as plain data, the one thing both shells' scripts are rendered from."""
    params = [_param(p) for p in cmd.params if "--help" not in getattr(p, "opts", [])]
    node = Node(path, _first_line(cmd.help), params)
    if len(path) == 2 and path[0] == "report":
        node.report = path[1]
    for name, sub in getattr(cmd, "commands", {}).items():
        node.children[name] = tree(sub, (*path, name))
    return node


def _fn_name(*parts: str) -> str:
    return "_devperf_" + "_".join(p.replace("-", "_") for p in parts)


def sort_columns() -> dict[str, list[str]]:
    """Plain column names per report command, for `--sort` (built on an empty database)."""
    conn = db.connect(Path(":memory:"))
    db.migrate(conn)
    f = metrics.Filters()
    variants: dict[str, list] = {
        name: [lambda fn=fn: fn(conn, f, "total", "person")]
        for name, (_, fn) in metrics.REPORTS.items()
    }
    variants["touched"].append(lambda: metrics.touched(conn, f, "total", "person", summary=True))
    variants["rank"] = [
        lambda: metrics.rank(conn, f, "total"),
        lambda: metrics.rank(conn, f, "total", values=True),
        lambda: metrics.levels(conn, f, "total"),
    ]
    out: dict[str, list[str]] = {}
    for name, makers in variants.items():
        cols: list[str] = []
        for make in makers:
            try:
                rep = make()
            except (sqlite3.Error, ValueError, KeyError, TypeError):
                continue
            for c in rep.cols:
                plain = metrics._plain(c.name)
                if plain and plain not in ("#", "period") and plain not in cols:
                    cols.append(plain)
        out[name] = cols
    conn.close()
    return out


def _header(shell: str) -> str:
    return (
        f"# ⌨️ {shell} completion, generated by `devperf setup completion --shell {shell}`"
        f" (devperf {__version__}).\n# Don't edit: after CLI changes re-run `make install` or"
        " `make completion` (release binary: install.sh)."
    )


# zsh ------------------------------------------------------------------------------------------

ZSH_HELPERS = r"""
__devperf_sql() {
  local db=${DEVPERF_DB:-%(db)s}
  [[ -r $db ]] || return 1
  command sqlite3 -noheader -list -cmd "PRAGMA query_only=1" "$db" "$1" 2>/dev/null
}
__devperf_values() {  # __devperf_values <tag> <descr> <sql>
  local -a v expl
  v=(${(f)"$(__devperf_sql "$3")"})
  _wanted $1 expl $2 compadd -a v
}
"""
ZSH_FILES = {"files": "_files", "csv": "_files -g '*.csv'"}


def _zsh_desc(text: str) -> str:
    for ch in "\\[]:":
        text = text.replace(ch, "\\" + ch)
    return text


def _zsh_action(p: Param, cols_fn: str | None) -> str:
    v = p.value
    if v == "cols":
        return cols_fn or " "
    if isinstance(v, tuple):
        return "(" + " ".join(v) + ")"
    if v in QUERIES:
        return "__devperf_" + v
    return ZSH_FILES.get(v or "", " ")


def _zsh_specs(params: list[Param], cols_fn: str | None = None) -> list[str]:
    out = []
    for p in params:
        if p.positional:
            colon = ":" if p.required else "::"
            out.append(_q(f"{colon}{p.meta}:{_zsh_action(p, cols_fn)}"))
            continue
        desc = _zsh_desc(p.desc)
        tail = "" if p.flag else f":{p.meta}:{_zsh_action(p, cols_fn)}"
        if p.multiple:
            out += [_q(f"*{o}[{desc}]{tail}") for o in p.opts]
        elif len(p.opts) > 1:
            excl = " ".join(p.opts)
            out.append(f"'({excl})'{{{','.join(p.opts)}}}" + _q(f"[{desc}]{tail}"))
        else:
            out.append(_q(f"{p.opts[0]}[{desc}]{tail}"))
    return out


def zsh_script(root: Any) -> str:
    top = tree(root)
    cols = sort_columns()
    helpers = ZSH_HELPERS.strip("\n") % {"db": str(config.db_path().resolve()).replace(" ", "\\ ")}
    for name, (tag, descr, sql) in QUERIES.items():
        helpers += f'\n__devperf_{name}() {{\n  __devperf_values {tag} {descr} "{sql}"\n}}'
    lines = [
        "#compdef devperf\n" + _header("zsh"),
        helpers,
    ]
    for report, names in cols.items():
        if names:
            vals = " ".join(_q(n) for n in names)
            lines.append(
                f"{_fn_name('cols', report)}() {{\n"
                f"  local -a v=({vals}) expl\n"
                f"  _wanted columns expl column compadd -a v\n}}"
            )
    help_spec = "'(- *)'{-h,--help}'[show help]'"

    def dispatcher(node: Node, label: str, specs: list[str]) -> None:
        fn = _fn_name(*node.path) if node.path else "_devperf"
        entries = [_q(f"{n}:{c.help.replace(':', ' ')}") for n, c in node.children.items()]
        cases = "\n".join(
            f"        {n}) {_fn_name(*c.path)} && ret=0 ;;" for n, c in node.children.items()
        )
        lines.append(
            f"{fn}() {{\n"
            '  local curcontext="$curcontext" state line ret=1\n'
            "  typeset -A opt_args\n"
            "  _arguments -C \\\n"
            + "".join(f"    {s} \\\n" for s in specs)
            + "    '1: :->cmd' '*:: :->args' && ret=0\n"
            "  case $state in\n"
            f"    cmd) local -a c=({' '.join(entries)})\n"
            f"         _describe -t commands {_q(label)} c && ret=0 ;;\n"
            "    args)\n"
            '      curcontext="${curcontext%:*:*}:devperf-$words[1]:"\n'
            "      case $words[1] in\n"
            f"{cases}\n"
            "      esac ;;\n"
            "  esac\n"
            "  return ret\n}"
        )

    def leaf(node: Node) -> None:
        cols_fn = _fn_name("cols", node.report) if node.report and cols.get(node.report) else None
        specs = [*_zsh_specs(node.params, cols_fn), help_spec]
        fn = _fn_name(*node.path)
        lines.append(f"{fn}() {{\n  _arguments -s -S \\\n    " + " \\\n    ".join(specs) + "\n}")

    dispatcher(
        top, "devperf drawer", ["'(- *)'{-h,--help}'[show all drawers]'", *_zsh_specs(top.params)]
    )
    for name, node in top.children.items():
        if node.children:
            dispatcher(node, f"{name} command", [help_spec])
            for sub in node.children.values():
                leaf(sub)
        else:
            leaf(node)
    lines.append(
        'if [[ $zsh_eval_context[-1] == loadautofunc ]]; then\n  _devperf "$@"\nelse\n'
        "  compdef _devperf devperf\nfi"
    )
    return "\n\n".join(lines) + "\n"


# bash -----------------------------------------------------------------------------------------

# bash 3.2 (macOS /bin/bash) and up: no associative arrays, mapfile, compopt-only features or
# bash-completion helpers. Database values and report columns are matched in shell code, never
# through `compgen -W`, which would expand `$(…)` in a value.
BASH_HELPERS = r"""
__devperf_sql() {
  local db=$DEVPERF_DB
  [ -n "$db" ] || db=%(db)s
  [ -r "$db" ] || return 1
  command sqlite3 -noheader -list -cmd "PRAGMA query_only=1" "$db" "$1" 2>/dev/null
}
__devperf_words() {  # __devperf_words <words>: the generated commands or flags that match $cur
  COMPREPLY=($(compgen -W "$1" -- "$cur"))
}
__devperf_reply() {  # __devperf_reply <values, one per line>: those that match $cur, quoted
  # Quoted to suit what's typed: after ' or " readline keeps that quote open (and closes it),
  # so a value is escaped for inside it; otherwise %%q. Without a quote, bash splits a word at
  # ":" and readline replaces only what follows the last one, so replies drop what precedes it.
  local v q o= c=$cur pre= sq="'" sqr="'\\''" bs='\' bsr='\\' dl='$' dlr='\$' bt='`' btr='\`'
  local dq='"' dqr='\"'
  case $c in
    "$sq"*) o=$sq c=${c#?} ;;
    "$dq"*) o=$dq c=${c#?} c=${c//"$bs"/} ;;
    *)
      c=${c//"$bs"/}
      case $COMP_WORDBREAKS in *:*) pre=${c%%"${c##*:}"} ;; esac ;;
  esac
  COMPREPLY=()
  while IFS= read -r v; do
    case $v in "$c"*) ;; *) continue ;; esac
    [ -n "$v" ] || continue
    case $o in
      "$sq") q=${v//"$sq"/"$sqr"} ;;
      "$dq")
        q=${v//"$bs"/"$bsr"} q=${q//"$dl"/"$dlr"} q=${q//"$bt"/"$btr"} q=${q//"$dq"/"$dqr"} ;;
      *) printf -v q '%%q' "${v#"$pre"}" ;;
    esac
    COMPREPLY+=("$q")
  done <<__DEVPERF__
$1
__DEVPERF__
}
__devperf_files() {  # __devperf_files [ext]: directories, and files (only *.ext with an ext)
  local f c=${cur//\\/} quote=1
  COMPREPLY=()
  if compopt -o filenames 2>/dev/null; then quote=; fi  # bash 4+; 3.2 quotes here
  while IFS= read -r f; do
    if [ -d "$f" ]; then
      [ -n "$quote" ] && f=$f/
    elif [ -z "$f" ] || { [ -n "$1" ] && [ "${f%%.$1}" = "$f" ]; }; then
      continue
    fi
    [ -n "$quote" ] && printf -v f '%%q' "$f"
    COMPREPLY+=("$f")
  done <<__DEVPERF__
$(compgen -f -- "$c")
__DEVPERF__
}
__devperf_scan() {  # __devperf_scan <first word> <options that take a value>
  # Positional words from <first word> up to the cursor: how many (__devperf_n) and where the
  # first one is (__devperf_at, the cursor's index when there's none).
  local i=$1 w
  __devperf_n=0 __devperf_at=$__devperf_cw
  while [ "$i" -lt "$__devperf_cw" ]; do
    w=${__devperf_w[i]}
    case $w in
      -*)
        case " $2 " in
          *" $w "*)  # skip its value, and the "=" bash splits out of --opt=value
            i=$((i + 1))
            [ "${__devperf_w[i]}" = = ] && i=$((i + 1)) ;;
        esac ;;
      *)
        [ "$__devperf_n" -eq 0 ] && __devperf_at=$i
        __devperf_n=$((__devperf_n + 1)) ;;
    esac
    i=$((i + 1))
  done
}
__devperf_complete() {
  # COMP_WORDS, with the words bash split at ":" joined again (ops : x → ops:x) unless typed
  # apart; "=" stays a word of its own (--opt = value), handled here and in __devperf_scan.
  local __devperf_w __devperf_cw=0 __devperf_n __devperf_at cur prev i=0 n=0 pos=0 w gap
  __devperf_w=()
  while [ "$i" -lt "${#COMP_WORDS[@]}" ]; do
    w=${COMP_WORDS[i]} gap=
    while :; do
      case ${COMP_LINE:pos:1} in " " | "	") pos=$((pos + 1)) gap=1 ;; *) break ;; esac
    done
    if [ -z "$gap" ] && [ "$n" -gt 0 ] && [[ $w == :* || ${__devperf_w[n-1]} == *: ]]; then
      __devperf_w[n-1]=${__devperf_w[n-1]}$w
    else
      __devperf_w[n]=$w n=$((n + 1))
    fi
    [ "$i" -eq "$COMP_CWORD" ] && __devperf_cw=$((n - 1))
    pos=$((pos + ${#w})) i=$((i + 1))
  done
  [ "$__devperf_cw" -gt 0 ] || return 0
  cur=${__devperf_w[__devperf_cw]} prev=${__devperf_w[__devperf_cw-1]}
  if [ "$cur" = = ]; then  # --opt=<Tab>
    cur=
  elif [ "$prev" = = ] && [ "$__devperf_cw" -gt 1 ]; then  # --opt=val<Tab>
    prev=${__devperf_w[__devperf_cw-2]}
  fi
  COMPREPLY=()
  _devperf 1
  return 0
}
"""


def _lines(words: list[str] | tuple[str, ...]) -> str:
    """Words one per line, as a bash $'…' string (values may hold spaces and quotes)."""
    body = "\\n".join(w.replace("\\", "\\\\").replace("'", "\\'") for w in words)
    return f"$'{body}'"


def _bash_value(v: Value, report: str | None, cols: dict[str, list[str]]) -> str:
    """The shell code that completes a value, or "" for none."""
    if v == "cols":
        return _fn_name("cols", report) if report and cols.get(report) else ""
    if isinstance(v, tuple):
        return "__devperf_reply " + _lines(v)
    if v in QUERIES:
        return "__devperf_" + v
    return {"files": "__devperf_files", "csv": "__devperf_files csv"}.get(v or "", "")


def _bash_fn(node: Node, cols: dict[str, list[str]]) -> str:
    """One function per drawer or command, called with the index of the word after its name."""
    fn = _fn_name(*node.path) if node.path else "_devperf"
    options = [p for p in node.params if not p.positional]
    takes = [p for p in options if not p.flag]
    scan = f"  __devperf_scan $1 {_q(' '.join(o for p in takes for o in p.opts))}"
    body = []
    if node.children:  # past the subcommand: hand over to it
        body += [
            scan,
            "  if [ $__devperf_n -gt 0 ]; then",
            "    case ${__devperf_w[__devperf_at]} in",
            *(
                f"      {n}) {_fn_name(*c.path)} $((__devperf_at + 1)) ;;"
                for n, c in node.children.items()
            ),
            "    esac",
            "    return",
            "  fi",
        ]
    if takes:  # the cursor is on an option's value
        body += ["  case $prev in"]
        for p in takes:
            action = _bash_value(p.value, node.report, cols)
            body += [f"    {'|'.join(p.opts)}) {action + '; ' if action else ''}return ;;"]
        body += ["  esac"]
    flags = " ".join([*(o for p in options for o in p.opts), "-h", "--help"])
    body += [f"  case $cur in -*) __devperf_words {_q(flags)}; return ;; esac"]
    if node.children:
        body += [f"  __devperf_words {_q(' '.join(node.children))}"]
    else:
        args = [p for p in node.params if p.positional]
        cases = [
            f"    {i}) {action} ;;"
            for i, p in enumerate(args)
            if (action := _bash_value(p.value, node.report, cols))
        ]
        if cases:
            body += [scan, "  case $__devperf_n in", *cases, "  esac"]
    return f"{fn}() {{\n" + "\n".join(body) + "\n}"


def bash_script(root: Any) -> str:
    top = tree(root)
    cols = sort_columns()
    helpers = BASH_HELPERS.strip("\n") % {"db": _q(str(config.db_path().resolve()))}
    for name, (_, _, sql) in QUERIES.items():
        helpers += f'\n__devperf_{name}() {{\n  __devperf_reply "$(__devperf_sql "{sql}")"\n}}'
    lines = [_header("bash") + "\n# Works on bash 3.2 and up.", helpers]
    for report, names in cols.items():
        if names:
            lines.append(f"{_fn_name('cols', report)}() {{\n  __devperf_reply {_lines(names)}\n}}")

    def walk(node: Node) -> None:
        lines.append(_bash_fn(node, cols))
        for child in node.children.values():
            walk(child)

    walk(top)
    lines.append("complete -F __devperf_complete devperf")
    return "\n\n".join(lines) + "\n"


SCRIPTS = {"zsh": zsh_script, "bash": bash_script}
