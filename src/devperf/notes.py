"""📓 1:1 notes: `<notes dir>/<handle>.md`, one `# YYYY-MM-DD` H1 per meeting.

Soft context for `devperf report person`, read at display time and printed to the terminal only.
Nothing here is a metric input, and the text is never stored in the DB or written to a file.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from devperf import config

H1 = re.compile(r"^ {0,3}#[ \t]+(\S.*?)\s*$")  # `# x` (up to 3 spaces in), not `## x` or `#x`
NO_SPACE = re.compile(r"^ {0,3}#\d{4}-\d{2}-\d{2}\s*$")  # `#2026-03-05`: text, but a likely typo
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

# Problems are reported by line number with these fixed texts: never with the note's own words.
NOT_A_DATE = "heading isn't `# YYYY-MM-DD`, its text is left out"
SPACE = "`#YYYY-MM-DD` needs a space after # to start a meeting"
OPEN_FENCE = "code fence never closed, headings after it are ignored"


class NotesError(Exception):
    pass


@dataclass
class Meeting:
    day: str  # YYYY-MM-DD
    text: str  # everything under the heading, up to the next H1


@dataclass
class Notes:
    path: Path
    meetings: list[Meeting]  # oldest first, whatever order the file is in
    problems: list[tuple[int, str]] = field(default_factory=list)  # (line number, fixed text)


def _valid(day: str) -> bool:
    try:
        date.fromisoformat(day)
    except ValueError:
        return False
    return True


def parse(text: str, path: Path) -> Notes:
    """Split a notes file into meetings. Text before the first H1 is ignored."""
    by_day: dict[str, list[str]] = {}
    problems: list[tuple[int, str]] = []
    body: list[str] | None = None
    fence: tuple[str, int, int] | None = None  # (char, length, line) of the open fence
    for n, line in enumerate(text.splitlines(), 1):
        if fence:  # CommonMark: closed by the same char, at least as long, nothing after it
            bare = line.strip()
            if FENCE.match(line) and len(bare) >= fence[1] and bare == fence[0] * len(bare):
                fence = None
        elif opened := FENCE.match(line):
            fence = (opened[1][0], len(opened[1]), n)
        elif head := H1.match(line):
            if not (DAY.fullmatch(head[1]) and _valid(head[1])):
                problems.append((n, NOT_A_DATE))
                body = None
                continue
            body = by_day.setdefault(head[1], [])
            if body:  # the same date twice: one meeting
                body.append("")
            continue
        elif NO_SPACE.match(line):
            problems.append((n, SPACE))
        if body is not None:
            body.append(line)
    if fence:
        problems.append((fence[2], OPEN_FENCE))
    meetings = [Meeting(d, "\n".join(by_day[d]).strip("\n")) for d in sorted(by_day)]
    return Notes(path, meetings, problems)


def read(handle: str, folder: Path | None = None) -> Notes:
    """The person's notes, or no meetings when there's no file."""
    folder = folder or config.notes_dir()
    if not handle or any(bad in handle for bad in ("/", "\\", "..")):
        raise NotesError(f"handle {handle!r} can't be a notes file name")
    path = folder / f"{handle}.md"
    if path.resolve().parent != folder.resolve():
        raise NotesError(f"{path} is outside the notes folder {folder}")
    if not path.is_file():
        return Notes(path, [])
    return parse(path.read_text(encoding="utf-8-sig", errors="replace"), path)
