import re
import shutil
import subprocess

import pytest
import typer
from typer.testing import CliRunner

from devperf import db
from devperf.cli import app
from devperf.completion import QUERIES, bash_script, tree, zsh_script
from devperf.metrics import REPORTS

ROOT = typer.main.get_command(app)
SCRIPT = zsh_script(ROOT)
BASH = bash_script(ROOT)
runner = CliRunner()


def test_every_drawer_command_and_report_is_completable():
    for drawer, cmd in ROOT.commands.items():
        assert f"'{drawer}:" in SCRIPT
        for sub in getattr(cmd, "commands", {}):
            assert f"_devperf_{drawer}_{sub.replace('-', '_')}() {{" in SCRIPT
    for report in REPORTS:
        assert f"'{report}:" in SCRIPT


def test_values_complete_from_enums_db_and_report_columns():
    rounds = SCRIPT[SCRIPT.index("_devperf_report_review_rounds() {") :]
    rounds = rounds[: rounds.index("\n}")]
    assert "'*--person[Person (repeatable).]:person:__devperf_people'" in rounds
    assert ":by:(day week month year total)'" in rounds
    assert ":sort:_devperf_cols_review_rounds'" in rounds
    assert "'cycles avg'" in SCRIPT[SCRIPT.index("_devperf_cols_review_rounds() {") :]


@pytest.mark.parametrize("script", [SCRIPT, BASH], ids=["zsh", "bash"])
def test_helpers_never_shadow_a_dispatcher(script):
    defined = re.findall(r"^(\w+)\(\) \{", script, re.M)
    assert len(defined) == len(set(defined))
    assert all(f.startswith(("__devperf_", "_devperf")) for f in defined)


@pytest.mark.skipif(not shutil.which("zsh"), reason="zsh not installed")
def test_script_is_valid_zsh(tmp_path):
    f = tmp_path / "_devperf"
    f.write_text(SCRIPT)
    subprocess.run(["zsh", "-n", str(f)], check=True)


# ⌨️ bash ---------------------------------------------------------------------------------------


def _fn(body: str, name: str) -> str:
    start = body.index(f"\n{name}() {{\n")
    return body[start : body.index("\n}", start)]


def test_bash_has_every_drawer_command_and_flag():
    top = tree(ROOT)
    root = _fn(BASH, "_devperf")
    for drawer, node in top.children.items():
        assert f"{drawer}) _devperf_{drawer} " in root
        for sub, leaf in node.children.items():
            fn = f"_devperf_{drawer}_{sub.replace('-', '_')}"
            assert f"{sub}) {fn} " in _fn(BASH, f"_devperf_{drawer}")
            words = _fn(BASH, fn).split("__devperf_words '", 1)[1].split("'", 1)[0].split()
            assert words == [o for p in leaf.params for o in p.opts] + ["-h", "--help"]
    assert BASH.rstrip().endswith("complete -F __devperf_complete devperf")


def test_bash_and_zsh_read_the_same_database_values():
    for name, (_, _, sql) in QUERIES.items():
        assert f'__devperf_{name}() {{\n  __devperf_reply "$(__devperf_sql "{sql}")"' in BASH
        assert f"__devperf_{name}() {{\n  __devperf_values " in SCRIPT and sql in SCRIPT
    assert 'PRAGMA query_only=1" "$db"' in BASH
    rank = _fn(BASH, "_devperf_report_rank")
    assert "--person) __devperf_people; return ;;" in rank
    assert "--repo) __devperf_repo_names; return ;;" in rank
    assert "--sort) _devperf_cols_rank; return ;;" in rank
    assert "--by) __devperf_reply $'day\\nweek\\nmonth\\nyear\\ntotal'; return ;;" in rank
    assert "0) __devperf_repos ;;" in _fn(BASH, "_devperf_repos_state")
    assert "0) __devperf_files csv ;;" in _fn(BASH, "_devperf_roster_import")


BASH_32_FEATURES = ("declare -A", "local -A", "mapfile", "readarray", "${!", ",,", "^^")


def test_bash_script_avoids_bash_4_features():
    for feature in BASH_32_FEATURES:
        assert feature not in BASH


needs_bash = pytest.mark.skipif(not shutil.which("bash"), reason="bash not installed")


@needs_bash
def test_script_is_valid_bash(tmp_path):
    f = tmp_path / "devperf"
    f.write_text(BASH)
    subprocess.run(["bash", "-n", str(f)], check=True)


def comp_words(line: str) -> list[str]:
    """COMP_WORDS as bash makes them: split at blanks, with "=" and ":" words of their own."""
    words, word, quote, i = [], "", "", 0
    while i < len(line):
        ch = line[i]
        if quote:
            word += ch
            quote = "" if ch == quote else quote
        elif ch == "\\":
            word += line[i : i + 2]
            i += 1
        elif ch in "'\"":
            word, quote = word + ch, ch
        elif ch == " ":
            if word:
                words.append(word)
            word = ""
        elif ch in "=:":
            words += [word, ch] if word else [ch]
            word = ""
        else:
            word += ch
        i += 1
    if word or line.endswith(" "):
        words.append(word)
    return words


TEAMS = ["Platform Team", "it's ops", "ops:core", "ops:edge", 'x$y"z']
HARNESS = (
    '. "$1"; COMP_LINE=$2; COMP_POINT=${#2}; shift 2; COMP_WORDS=("$@");'
    ' COMP_CWORD=$(($# - 1)); __devperf_complete; printf "%s\\n" "${COMPREPLY[@]}"'
)


@pytest.fixture
def complete(tmp_path):
    """COMPREPLY for `devperf <line>` with the cursor at its end, on a small DB."""
    path = tmp_path / "devperf.db"
    conn = db.connect(path)
    db.migrate(conn)
    conn.executemany(
        "INSERT INTO people (handle, name, team) VALUES (?, ?, ?)",
        [(f"p{i}", "P", team) for i, team in enumerate(TEAMS)]
        + [("jdoe", "J Doe", ""), ("jroe", "J Roe", None), ("asmith", "A Smith", "")],
    )
    conn.execute(
        "INSERT INTO repos (source, org, name, full_name, external_id, first_seen_at, last_seen_at)"
        " VALUES ('gh', 'acme', 'foo', 'acme/foo', 'R1', '2026-01-01', '2026-01-01')"
    )
    conn.commit()
    conn.close()
    (tmp_path / "team.csv").write_text("")
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "sub").mkdir()
    script = tmp_path / "devperf.bash"
    script.write_text(BASH)

    def run(line: str) -> list[str]:
        line = f"devperf {line}"
        done = subprocess.run(
            ["bash", "-c", HARNESS, "-", str(script), line, *comp_words(line)],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin", "DEVPERF_DB": str(path)},
            check=True,
        )
        return [w for w in done.stdout.split("\n") if w]

    return run


def test_comp_words_splits_like_bash():
    assert comp_words("devperf report --by=w") == ["devperf", "report", "--by", "=", "w"]
    assert comp_words("devperf --team ops:") == ["devperf", "--team", "ops", ":"]
    assert comp_words("devperf --team 'a b") == ["devperf", "--team", "'a b"]
    assert comp_words("devperf x\\ y ") == ["devperf", "x\\ y", ""]


@needs_bash
def test_bash_completes_drawers_commands_and_flags(complete):
    assert complete("") == ["onboard", "setup", "db", "roster", "repos", "data", "report"]
    assert complete("onboard --") == ["--status", "--step", "--help"]
    assert complete("onboard --step sc") == ["scope", "schedule"]
    assert complete("re") == ["repos", "report"]
    assert complete("--db x.db rep") == ["repos", "report"]
    assert complete("-") == ["-V", "--version", "--db", "-h", "--help"]
    assert "merge-time" in complete("report ")
    assert complete("report rank --le") == ["--levels"]
    assert complete("setup completion --shell ") == ["zsh", "bash"]


@needs_bash
def test_bash_completes_values(complete):
    assert complete("report rank --by w") == ["week"]
    assert complete("report rank --by=m") == ["month"]
    assert complete("report rank --by=") == ["day", "week", "month", "year", "total"]
    assert complete("report rank --last ") == ["7d", "2w", "30d", "90d"]
    assert complete("report review-rounds --sort cyc") == ["cycles\\ avg"]
    assert complete("report rank --since ") == []
    assert complete("report rank --person j") == ["jdoe", "jroe"]
    assert complete("report rank --repo ") == ["foo"]
    assert complete("repos state ") == ["acme/foo"]
    assert complete("repos state acme/foo --from 2026-01-01 d") == ["dormant", "deleted"]
    assert complete("report person a") == ["asmith"]
    assert sorted(complete("roster import ")) == ["sub/", "team.csv"]  # no notes.txt


@needs_bash
@pytest.mark.parametrize(
    ("typed", "replies"),
    [
        ("Pla", ["Platform\\ Team"]),  # no quote: %q
        ("it", ["it\\'s\\ ops"]),
        ('"Pla', ["Platform Team"]),  # inside "…": readline closes the quote
        ('"it', ["it's ops"]),
        ('"x', ['x\\$y\\"z']),
        ("'Pla", ["Platform Team"]),  # inside '…'
        ("'it", ["it'\\''s ops"]),
        ("'x", ['x$y"z']),
        ("Platform\\ T", ["Platform\\ Team"]),
    ],
)
def test_bash_quotes_values_to_suit_an_open_quote(complete, typed, replies):
    assert complete(f"report rank --team {typed}") == replies


@needs_bash
def test_bash_completes_after_a_colon(complete):
    # bash splits "ops:c" at ":" and readline replaces only what follows it.
    assert complete("report rank --team ops:") == ["core", "edge"]
    assert complete("report rank --team ops:c") == ["core"]
    assert complete("report rank --team=ops:e") == ["edge"]
    assert complete("report rank --team 'ops:e") == ["ops:edge"]  # quoted: one word
    # A value with a colon is one word, so it doesn't shift the positionals after it.
    assert complete("repos state --from 2026-01-01T10:00 ") == ["acme/foo"]
    assert complete("repos state --from 2026-01-01T10:00 acme/foo a") == ["active", "archived"]


@needs_bash
def test_bash_completes_nothing_from_a_missing_database(complete, tmp_path):
    (tmp_path / "devperf.db").unlink()
    assert complete("report rank --person ") == []


# --shell ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "login", "first", "note"),
    [
        (["--shell", "bash"], "/bin/zsh", "# ⌨️ bash completion", False),
        (["--shell", "zsh"], "/bin/bash", "#compdef devperf", False),
        ([], "/usr/local/bin/bash", "# ⌨️ bash completion", False),
        ([], "/bin/zsh", "#compdef devperf", False),
        ([], "/usr/bin/fish", "#compdef devperf", True),
        ([], "", "#compdef devperf", True),
    ],
)
def test_shell_flag_defaults_to_the_login_shell(monkeypatch, args, login, first, note):
    monkeypatch.setenv("SHELL", login)
    result = runner.invoke(app, ["setup", "completion", *args])
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith(first)
    assert ("no tab completion for" in result.stderr) is note
