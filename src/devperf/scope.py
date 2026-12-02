"""📚 The repo scope file: which repos `discover`, `backfill` and `sync` touch.

One pattern per line, `owner/name` (🐙) or `Project/repo` (🔷), matched against a repo's full
name case-insensitively (both platforms ignore case in names). An optional `gh:` or `ado:` prefix
limits a pattern to one platform; without one it applies to both. Globs (`*`, `?`, `[...]`) work;
`*` also matches `/`. A `!pattern` line excludes, after every include. `#` starts a comment
(neither platform allows `#` in a name). A repo is in scope when an include matches it and no
exclude does. Like .gitignore, a file with only `!` lines means every repo except those. A file
with no patterns at all is refused by discover and pulls (`Scope.empty`), so a scheduled sync
can't quietly pull nothing.

No file means no scope: every repo is pulled, as before. The file is local and gitignored, like
the roster; `roster/repos.example.txt` is the template.
"""

import os
import re
import sqlite3
import stat
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from devperf import config

SOURCES = ("gh", "ado")
PREFIX = re.compile(r"^(gh|ado)\s*:\s*", re.IGNORECASE)
Entry = tuple[str, str]  # (source, repo full name)


@dataclass(frozen=True)
class Pattern:
    text: str  # as written, without the leading `!` and platform prefix
    line: int
    exclude: bool = False
    source: str | None = None  # gh · ado · None = both

    def matches(self, src: str, name: str) -> bool:
        if self.source and self.source != src:
            return False
        return fnmatchcase(name.lower(), self.text.lower())

    def __str__(self) -> str:
        return (
            ("!" if self.exclude else "") + (f"{self.source}:" if self.source else "") + self.text
        )


@dataclass
class Scope:
    path: Path
    includes: list[Pattern] = field(default_factory=list)
    excludes: list[Pattern] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def included(self, src: str, name: str) -> bool:
        """An include line names it (whether or not an exclude drops it)."""
        return any(p.matches(src, name) for p in self.includes)

    def excluded(self, src: str, name: str) -> bool:
        return any(p.matches(src, name) for p in self.excludes)

    @property
    def empty(self) -> bool:
        """No patterns at all (only comments or blank lines)."""
        return not self.includes and not self.excludes

    def match(self, src: str, name: str) -> bool:
        """In scope: an include matches (or there are only excludes) and no exclude does."""
        hit = self.included(src, name) if self.includes else bool(self.excludes)
        return hit and not self.excluded(src, name)

    def unmatched(self, listed: dict[str, list[str]]) -> list[Pattern]:
        """Patterns that match none of the listed repos (per platform): likely typos."""
        return [
            p
            for p in self.includes + self.excludes
            if not any(p.matches(src, n) for src, names in listed.items() for n in names)
        ]


def _check(text: str) -> str | None:
    """Why `text` isn't an `owner/name` or `Project/repo` pattern, else None."""
    owner, slash, name = text.partition("/")
    if ":" in owner:
        return "unknown platform prefix (gh: or ado:)"
    if not slash or "/" in name:
        return "expected owner/name or Project/repo"
    if not owner.strip() or not name.strip():
        return "empty owner/project or repo name"
    return None


def parse(text: str, path: Path) -> Scope:
    """Malformed lines become warnings with their line number; the rest still apply."""
    scope = Scope(path)
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        exclude = line.startswith("!")
        body = line[1:].strip() if exclude else line
        source = None
        if m := PREFIX.match(body):
            source, body = m.group(1).lower(), body[m.end() :]
        if problem := _check(body):
            scope.warnings.append(f"{path.name} line {n}: {problem}, got {line!r}")
            continue
        (scope.excludes if exclude else scope.includes).append(Pattern(body, n, exclude, source))
    if scope.empty:
        scope.warnings.append(f"{path.name} has no patterns: discover and pulls refuse it")
    return scope


def load(path: Path | None = None) -> Scope | None:
    """The scope file at `path` (default `config.repos_file()`), or None if there is none."""
    path = path or config.repos_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return parse(text, path)


def matches(conn: sqlite3.Connection, scope: Scope) -> tuple[int, int]:
    """(repos the scope matches, repos known) among the database's non-deleted repos."""
    rows = conn.execute(
        "SELECT source, full_name FROM v_repo_current WHERE state != 'deleted'"
    ).fetchall()
    return sum(scope.match(src, name) for src, name in rows), len(rows)


def escape(name: str) -> str:
    """A literal repo name as a pattern (glob characters bracketed)."""
    return "".join(f"[{c}]" if c in "*?[" else c for c in name)


def additions(scope: Scope | None, found: list[Entry]) -> list[Entry]:
    """(source, name) pairs not already in scope and not excluded by a `!` line, de-duplicated
    per platform case-insensitively, in platform then name order. (With only `!` lines
    everything else is in scope already, so nothing is added: an include would narrow it.)"""
    seen: set[Entry] = set()
    out = []
    for src, name in sorted(found, key=lambda e: (SOURCES.index(e[0]), e[1].lower())):
        if (src, name.lower()) in seen:
            continue
        seen.add((src, name.lower()))
        if scope and (scope.match(src, name) or scope.excluded(src, name)):
            continue
        out.append((src, name))
    return out


def unpulled(scope: Scope | None, platforms: list[str], adding: list[Entry] = ()) -> list[str]:
    """Platforms in `platforms` that no include line (with `adding` appended) can match. With
    any include line, a platform none of them names has every repo out of scope."""
    covered = {p.source for p in scope.includes} if scope else set()
    covered |= {src for src, _ in adding}
    if not covered or None in covered:
        return []
    return [p for p in platforms if p not in covered]


def append(path: Path, entries: list[Entry], header: str) -> None:
    """Add `entries` as `src:name` lines under a `# header` comment at the end of the file,
    keeping every existing line as it was. Creates the file (and its folder) if needed."""
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    block = f"# {header}\n" + "".join(f"{src}:{escape(n)}\n" for src, n in entries)
    text = f"{old}\n{block}" if old.strip() else block
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    if path.exists():  # keep the file's permissions (say, 600) across the replace
        os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
    os.replace(tmp, path)
