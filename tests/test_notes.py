from pathlib import Path

import pytest

from devperf import notes

FILE = """\
Preamble before any meeting is ignored.

# 2026-11-17
## Wins
Shipped the importer.

````
```
# 2026-01-01 inside a code fence is not a heading
````

# Monday catch-up
Not a dated meeting: left out.

  # 2026-11-03
### Growth
Wants more review work.
# 2026-13-40
bad date, left out
#hashtag is text, not a heading
# 2026-11-03
Second entry on the same day.
#2026-11-04
"""


def test_parse_splits_meetings_by_dated_h1_in_any_order():
    got = notes.parse(FILE, Path("jdoe.md"))
    assert [m.day for m in got.meetings] == ["2026-11-03", "2026-11-17"]  # oldest first
    nov3, nov17 = got.meetings
    assert nov3.text == (
        "### Growth\nWants more review work.\n\nSecond entry on the same day.\n#2026-11-04"
    )
    assert nov17.text.startswith("## Wins\nShipped the importer.")
    # a ``` line doesn't close a ```` fence (CommonMark: same char, at least as long)
    assert "# 2026-01-01 inside a code fence" in nov17.text
    assert "Monday" not in nov17.text and "Preamble" not in nov17.text
    # malformed headings are skipped, not fatal; problems carry line numbers, never note text
    assert got.problems == [(12, notes.NOT_A_DATE), (18, notes.NOT_A_DATE), (23, notes.SPACE)]


def test_parse_warns_when_a_fence_is_never_closed():
    got = notes.parse("# 2026-11-03\nhi\n~~~\n# 2026-11-17\n", Path("jdoe.md"))
    assert [m.day for m in got.meetings] == ["2026-11-03"]
    assert got.problems == [(3, notes.OPEN_FENCE)]


def test_read_missing_file_bom_and_bad_handles(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVPERF_NOTES", str(tmp_path))
    got = notes.read("nobody")
    assert got.path == tmp_path / "nobody.md" and got.meetings == [] and got.problems == []
    # editors that write a byte-order mark don't hide the first meeting
    (tmp_path / "jdoe.md").write_text("﻿# 2026-11-03\nhello\n", encoding="utf-8")
    assert [(m.day, m.text) for m in notes.read("jdoe").meetings] == [("2026-11-03", "hello")]
    for bad in ("../jdoe", "a/b", "a\\b", "..", ""):
        with pytest.raises(notes.NotesError):
            notes.read(bad)
