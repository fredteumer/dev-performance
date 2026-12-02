"""📚 Every relative link in the markdown docs points at a file that exists, and an #anchor at a
heading in it (slugged the way GitHub does). Inline links (with or without a title), images and
reference-style links all count."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCS = sorted(
    [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md"), *(ROOT / ".github").rglob("*.md")]
    + [ROOT / "roster" / "README.md"]
)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# [text](dest) and ![alt](dest), dest optionally in <…>, optionally followed by a "title"
INLINE = re.compile(r"\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
# [ref]: dest "title"
DEFINITION = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*(<[^>]*>|\S+)")
# [text][ref], or [ref][] / [ref] alone when a definition exists for it
REFERENCE = re.compile(r"\[([^\]]*)\]\[([^\]]*)\]")


def _outside_fences(text: str) -> list[str]:
    """The lines outside fenced code blocks."""
    out, fence = [], None
    for line in text.splitlines():
        m = FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            continue
        if m:
            fence = m.group(1)
            continue
        out.append(line)
    return out


def _prose(text: str) -> list[str]:
    """Lines where links are links: outside fences, with inline code taken out."""
    return [re.sub(r"`[^`]*`", "", line) for line in _outside_fences(text)]


def slug(heading: str) -> str:
    """GitHub's heading anchor: link and code text kept, lowercased, punctuation and emoji
    dropped, spaces to hyphens."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def anchors(text: str) -> set[str]:
    """Every heading's anchor; repeats get -1, -2…, as on GitHub."""
    seen: dict[str, int] = {}
    for line in _outside_fences(text):
        if m := re.match(r"^ {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$", line):
            base = slug(m.group(1))
            seen[base] = seen.get(base, 0) + 1
    return {f"{base}-{i}" if i else base for base, n in seen.items() for i in range(n)}


def links(text: str) -> tuple[list[str], list[str]]:
    """(link destinations, reference labels used without a definition)."""
    lines = _prose(text)
    defs = {}
    for line in lines:
        if m := DEFINITION.match(line):
            defs[m.group(1).strip().lower()] = m.group(2)
    dests = [d for line in lines for d in INLINE.findall(line)] + list(defs.values())
    undefined = []
    for line in lines:
        if DEFINITION.match(line):
            continue
        for label_text, ref in REFERENCE.findall(line):
            label = (ref or label_text).strip().lower()
            if label not in defs:
                undefined.append(label)
    return [d.strip("<>") for d in dests], undefined


def broken(doc: Path) -> list[str]:
    dests, undefined = links(doc.read_text(encoding="utf-8"))
    out = [f"[{label}]: no definition" for label in undefined]
    for target in dests:
        if re.match(r"^[a-z][a-z0-9+.-]*:", target):  # https:, mailto:
            continue
        path, _, anchor = target.partition("#")
        dest = (doc.parent / path).resolve() if path else doc
        if not dest.exists():
            out.append(f"{target}: no such file")
        elif (
            anchor
            and dest.suffix == ".md"
            and anchor not in anchors(dest.read_text(encoding="utf-8"))
        ):
            out.append(f"{target}: no such heading")
    return out


def test_slug_matches_github():
    assert slug("Stack rank 🏆") == "stack-rank-"
    assert slug("Start here: `devperf onboard` 🌱") == "start-here-devperf-onboard-"
    assert slug("Data home") == "data-home"


def test_heading_anchors_keep_code_text_and_number_repeats():
    text = (
        "# Guide\n## Start here: `devperf onboard` 🌱\n"
        "## Notes\n```\n# not a heading\n```\n## Notes\n"
    )
    assert anchors(text) == {"guide", "start-here-devperf-onboard-", "notes", "notes-1"}


def test_titles_images_and_reference_links_are_checked(tmp_path):
    (tmp_path / "there.md").write_text("# Top\n## Start here: `devperf onboard` 🌱\n")
    (tmp_path / "pic.png").write_bytes(b"")
    doc = tmp_path / "doc.md"
    doc.write_text(
        '[a](there.md "a title") · ![pic](pic.png) · [b](<there.md#top>)\n'
        "[c](there.md#start-here-devperf-onboard-) · [d][ok] · [ok][] · `[e](nope.md)`\n"
        '[ok]: there.md "the same file"\n'
        "\n"
        "[f](gone.md 'title') · ![g](gone.png) · [h][missing] · [i](there.md#start-here--)\n"
        "[bad]: also-gone.md\n"
    )
    assert sorted(broken(doc)) == [
        "[missing]: no definition",
        "also-gone.md: no such file",
        "gone.md: no such file",
        "gone.png: no such file",
        "there.md#start-here--: no such heading",
    ]


def test_the_doctors_upgrade_link_points_at_a_heading_in_the_upgrade_notes():
    from devperf.commands.setup import UPGRADE_NOTES

    prefix = "https://github.com/fredteumer/dev-performance/blob/main/"
    assert UPGRADE_NOTES.startswith(prefix)
    path, _, anchor = UPGRADE_NOTES.removeprefix(prefix).partition("#")
    assert anchor in anchors((ROOT / path).read_text(encoding="utf-8"))


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_resolve(doc):
    assert broken(doc) == []
