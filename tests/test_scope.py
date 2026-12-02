"""📚 The repo scope file: parsing, matching, scoped discover/pulls, and --from-roster."""

from datetime import date
from pathlib import Path
from urllib.parse import unquote

import pytest
from typer.testing import CliRunner

from devperf import config, db, repos, scope
from devperf.cli import app
from devperf.commands import data, setup
from devperf.commands import repos as repos_cmd
from devperf.config import repos_file
from devperf.http import HttpError
from devperf.ingest.common import get_watermark, set_watermark
from devperf.sources import ado, github
from devperf.ui import Source

runner = CliRunner()
WIDE = {"COLUMNS": "200"}
TODAY = date(2026, 12, 1)


@pytest.fixture
def conn():
    c = db.connect(Path(":memory:"))
    db.migrate(c)
    return c


@pytest.fixture
def orgs(monkeypatch):
    monkeypatch.setenv("DEVPERF_GH_ORG", "acme")
    monkeypatch.setenv("DEVPERF_ADO_ORG_URL", "https://dev.azure.com/acme")


def said(result) -> str:
    """Output with line wrapping undone (the console's width depends on earlier tests)."""
    return " ".join(result.output.split())


def parse(text: str) -> scope.Scope:
    return scope.parse(text, Path("repos.txt"))


# Parsing and matching ---------------------------------------------------------------------------


def test_repos_file_defaults_to_the_data_home_and_the_env_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVPERF_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("DEVPERF_REPOS_FILE", raising=False)
    assert repos_file() == tmp_path / "home" / "repos.txt"
    monkeypatch.setenv("DEVPERF_REPOS_FILE", str(tmp_path / "elsewhere.txt"))
    assert repos_file() == tmp_path / "elsewhere.txt"


def test_parse_skips_comments_and_blanks_and_warns_on_malformed_lines_by_number():
    s = parse(
        "# team repos\n"
        "\n"
        "acme/api   # the API\n"
        "Platform Team/web\n"
        "!acme/api-legacy\n"
        "just-a-name\n"
        "a/b/c\n"
        "!\n"
        "/web\n"
    )
    assert [str(p) for p in s.includes] == ["acme/api", "Platform Team/web"]
    assert [(str(p), p.line) for p in s.excludes] == [("!acme/api-legacy", 5)]
    assert [w.split(":")[0] for w in s.warnings] == [
        "repos.txt line 6",
        "repos.txt line 7",
        "repos.txt line 8",
        "repos.txt line 9",
    ]
    assert "'just-a-name'" in s.warnings[0]


def test_globs_and_case_are_matched_and_excludes_win():
    s = parse("acme/web-*\nPLATFORM/*\n!platform/sandbox-?\n")
    assert s.match("gh", "acme/web-app") and s.match("gh", "Acme/WEB-admin")
    assert s.match("ado", "Platform/api") and not s.match("ado", "Platform/sandbox-1")
    assert s.match("ado", "Platform/sandbox-12")  # ? is one character
    assert not s.match("gh", "acme/api")
    assert s.included("ado", "Platform/sandbox-1") and s.excluded("ado", "Platform/sandbox-1")


def test_platform_prefixes_limit_a_pattern_to_one_platform():
    s = parse("gh:acme/*\nADO : Platform/*\nshared/*\n!ado:shared/old\nbb:x/y\n")
    assert [str(p) for p in s.includes] == ["gh:acme/*", "ado:Platform/*", "shared/*"]
    assert s.match("gh", "acme/api") and not s.match("ado", "acme/api")
    assert s.match("ado", "Platform/web") and not s.match("gh", "Platform/web")
    assert s.match("gh", "shared/x") and s.match("ado", "shared/x")
    assert s.match("gh", "shared/old") and not s.match("ado", "shared/old")
    assert s.warnings == ["repos.txt line 5: unknown platform prefix (gh: or ado:), got 'bb:x/y'"]


def test_a_file_with_only_excludes_means_everything_except_them():
    s = parse("# all but the old ones\n!acme/old-*\n")
    assert s.match("gh", "acme/api") and s.match("ado", "Platform/web")
    assert not s.match("gh", "acme/old-1")
    assert not s.warnings and not s.empty
    # Everything is in scope already, so --from-roster adds nothing (an include would narrow it).
    assert scope.additions(s, [("gh", "acme/api"), ("gh", "acme/old-1")]) == []


def test_a_file_with_no_patterns_is_empty_and_matches_nothing():
    s = parse("# copied from the template\n\n")
    assert s.empty and not s.match("gh", "acme/api")
    assert s.warnings == ["repos.txt has no patterns: discover and pulls refuse it"]
    assert scope.additions(s, [("gh", "acme/api")]) == [("gh", "acme/api")]


def test_unmatched_patterns_are_reported_as_likely_typos():
    s = parse("acme/api\nacme/wbe-*\n!acme/nope\nado:acme/web-app\n")
    assert [str(p) for p in s.unmatched({"gh": ["acme/api", "acme/web-app"], "ado": []})] == [
        "acme/wbe-*",
        "ado:acme/web-app",
        "!acme/nope",
    ]


def test_no_file_is_no_scope(tmp_path):
    assert scope.load(tmp_path / "missing.txt") is None


# Merging into the file -------------------------------------------------------------------------


def test_append_keeps_every_hand_written_line_and_skips_covered_or_excluded(tmp_path):
    path = tmp_path / "repos.txt"
    hand = "# mine\nacme/api\n\nPlatform/*\n!Platform/sandbox\n  acme/zeta   # keep\nacme/odd"
    path.write_text(hand)
    current = scope.load(path)
    found = [
        ("gh", "acme/web"),
        ("gh", "ACME/API"),
        ("ado", "Platform/web"),
        ("ado", "Platform/sandbox"),
        ("ado", "Other/x[1]"),
        ("gh", "acme/Web"),
        ("ado", "acme/web"),  # same name on the other platform: its own line
    ]
    add = scope.additions(current, found)
    # case-insensitive de-dupe per platform keeps the first
    assert add == [("gh", "acme/web"), ("ado", "acme/web"), ("ado", "Other/x[1]")]

    scope.append(path, add, "added by test")
    text = path.read_text()
    assert text.startswith(hand + "\n")  # untouched, a newline added after the last line
    assert text.endswith("\n# added by test\ngh:acme/web\nado:acme/web\nado:Other/x[[]1]\n")
    again = scope.load(path)
    assert again.match("ado", "Other/x[1]") and not again.match("gh", "Other/x[1]")
    assert again.match("gh", "acme/odd") and not again.warnings
    assert not again.match("ado", "Platform/sandbox")
    assert scope.additions(again, found) == []


def test_append_keeps_the_files_permissions(tmp_path):
    path = tmp_path / "repos.txt"
    path.write_text("acme/api\n")
    path.chmod(0o600)
    scope.append(path, [("gh", "acme/web")], "added")
    assert path.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / ".repos.txt.tmp").exists()


def test_append_creates_the_file_and_its_folder(tmp_path):
    path = tmp_path / "new" / "repos.txt"
    scope.append(path, [("gh", "acme/api")], "added")
    assert path.read_text() == "# added\ngh:acme/api\n"


# Discover ---------------------------------------------------------------------------------------


def ado_repo(rid: str, project: str, name: str, disabled=False) -> dict:
    return {
        "id": rid,
        "name": name,
        "project": {"id": f"p-{project}", "name": project},
        "defaultBranch": "refs/heads/main",
        "webUrl": f"https://x/{project}/{name}",
        "isDisabled": disabled,
    }


class FakeAdo:
    """Serves the org repo listing, last pushes and per-project PR lists; records the paths."""

    def __init__(self, listing, prs=None, fail=()):
        self.listing, self.prs, self.fail, self.paths = listing, prs or {}, fail, []

    def get(self, path, params=None):
        self.paths.append(path)
        if path == "_apis/git/repositories":
            return {"value": self.listing}, {}
        if path.endswith("/pushes"):
            return {"value": [{"date": "2026-11-20T00:00:00Z"}]}, {}
        if path.endswith("/_apis/git/pullrequests"):
            project = unquote(path.split("/", 1)[0])
            if project in self.fail:
                raise HttpError("403 forbidden", 403)
            return {"value": self.prs.get(project, [])}, {}
        raise AssertionError(path)


LISTING = [
    ado_repo("A1", "Alpha", "api"),
    ado_repo("A2", "Alpha", "web"),
    ado_repo("B1", "Beta", "tools"),
]


def names(conn) -> dict[str, str]:
    return dict(conn.execute("SELECT full_name, state FROM v_repo_current").fetchall())


def test_discover_without_a_scope_records_every_repo(conn, orgs, monkeypatch):
    fake = FakeAdo(LISTING)
    monkeypatch.setattr(ado, "client", lambda: fake)
    assert repos_cmd.discover_source(conn, "ado", TODAY) == ["Alpha/api", "Alpha/web", "Beta/tools"]
    assert set(names(conn)) == {"Alpha/api", "Alpha/web", "Beta/tools"}
    assert sum(p.endswith("/pushes") for p in fake.paths) == 3


def test_scoped_discover_records_and_pushes_only_matching_repos(conn, orgs, monkeypatch):
    fake = FakeAdo(LISTING)
    monkeypatch.setattr(ado, "client", lambda: fake)
    repos_cmd.discover_source(conn, "ado", TODAY)  # all three known, from an earlier unscoped run
    fake.paths.clear()

    s = parse("alpha/API\n")
    fake.listing = LISTING[:2] + [ado_repo("A3", "Alpha", "new")]  # Beta/tools is gone now
    listed = repos_cmd.discover_source(conn, "ado", TODAY, s)

    assert listed == ["Alpha/api", "Alpha/web", "Alpha/new"]  # the whole listing, for typos
    assert [p for p in fake.paths if p.endswith("/pushes")] == [
        "p-Alpha/_apis/git/repositories/A1/pushes"
    ]
    # Alpha/new isn't recorded; Alpha/web and the vanished Beta/tools are left as they were.
    assert names(conn) == {"Alpha/api": "active", "Alpha/web": "active", "Beta/tools": "active"}


def test_scoped_discover_marks_a_vanished_in_scope_repo_deleted(conn, orgs, monkeypatch):
    fake = FakeAdo(LISTING)
    monkeypatch.setattr(ado, "client", lambda: fake)
    repos_cmd.discover_source(conn, "ado", TODAY)
    fake.listing = LISTING[1:]
    repos_cmd.discover_source(conn, "ado", TODAY, parse("Alpha/*\n"))
    assert names(conn)["Alpha/api"] == "deleted" and names(conn)["Beta/tools"] == "active"


def test_a_repo_renamed_out_of_scope_is_not_marked_deleted(conn, orgs, monkeypatch):
    fake = FakeAdo(LISTING)
    monkeypatch.setattr(ado, "client", lambda: fake)
    repos_cmd.discover_source(conn, "ado", TODAY)
    fake.listing = [ado_repo("A1", "Alpha", "api-renamed"), *LISTING[1:]]
    repos_cmd.discover_source(conn, "ado", TODAY, parse("Alpha/api\nAlpha/web\n"))
    assert names(conn)["Alpha/api"] == "active"


def test_discover_warns_about_patterns_that_match_nothing(conn, orgs, monkeypatch, scope_file):
    scope_file.parent.mkdir()
    scope_file.write_text("Alpha/api\nAlpah/*\nacme/*\nado:acme/*\n")
    monkeypatch.setattr(ado, "client", lambda: FakeAdo(LISTING))
    gh_repos = [
        {"name": "site", "full_name": "acme/site", "node_id": "G1", "pushed_at": None},
    ]
    monkeypatch.setattr(github, "client", lambda: FakeGitHub(rest=gh_repos))
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)
    result = runner.invoke(app, ["repos", "discover"], env=WIDE)
    assert result.exit_code == 0, result.output
    assert "repos.txt line 2: Alpah/* matches no repo (a typo?)" in said(result)
    assert "line 1" not in said(result) and "line 3" not in said(result)
    assert "line 4: ado:acme/* matches no repo" in said(result)  # acme is a GitHub org

    # Only one platform listed: an unprefixed pattern may belong to the other, so no warning,
    # but one prefixed for the listed platform can be checked.
    result = runner.invoke(app, ["repos", "discover", "--source", "ado"], env=WIDE)
    assert "Alpah" not in said(result) and "line 4: ado:acme/* matches no repo" in said(result)
    assert set(names(conn)) == {"Alpha/api", "acme/site"}


# Scoped pulls ------------------------------------------------------------------------------------


def add_repo(conn, rid, full, source="ado", state="active"):
    project = full.split("/")[0] if source == "ado" else None
    conn.execute(
        "INSERT INTO repos (id, source, org, project, name, full_name, external_id, pushed_at, "
        "first_seen_at, last_seen_at) VALUES (?, ?, 'acme', ?, ?, ?, ?, '2026-11-01', 'x', "
        "'2026-11-15T08:00:00Z')",
        (rid, source, project, full.split("/")[-1], full, f"R{rid}"),
    )
    conn.execute(
        "INSERT INTO repo_state (repo_id, state, effective_from, reason) VALUES (?, ?, "
        "'2026-01-01', 'auto')",
        (rid, state),
    )


def test_repos_to_pull_follow_the_scope_and_without_one_are_unchanged(conn):
    add_repo(conn, 1, "acme/api", "gh")
    add_repo(conn, 2, "acme/web", "gh")
    add_repo(conn, 3, "acme/gone", "gh", "deleted")
    every = [r["full_name"] for r in data._repos(conn, "gh", None)]
    assert every == ["acme/api", "acme/web"]
    assert [r["full_name"] for r in data._repos(conn, "gh", None, parse("acme/*\n!*/web\n"))] == [
        "acme/api"
    ]
    assert data._repos(conn, "gh", "web", parse("acme/api\n")) == []
    assert [r["full_name"] for r in data._repos(conn, "gh", "web")] == ["acme/web"]


def pr(n, repo, created, status="completed", closed=None):
    return {
        "pullRequestId": n,
        "status": status,
        "creationDate": created,
        "closedDate": closed or created,
        "repository": {"id": repo},
    }


class AdoPull:
    """Fakes for a 🔷 pull: records the since of each project listing and which PRs got stored."""

    def __init__(self, monkeypatch, conn, listing, prs):
        self.listed: list[tuple[str, str]] = []
        self.builds: list[tuple[str, str]] = []
        self.items: list[str] = []
        self.stored: list[int] = []

        def list_prs(c, project, since, sink):
            self.listed.append((project, since))
            return [p for p in prs if p["project"] == project]

        def builds(c, project, since, sink):
            self.builds.append((project, since))
            return iter(())

        def work_item_ids(c, project, since):
            self.items.append(project)
            return []

        monkeypatch.setattr(ado, "client", lambda: FakeAdo(listing))
        monkeypatch.setattr(ado, "StateCategories", lambda c: lambda *a: "completed")
        monkeypatch.setattr(ado, "list_prs", list_prs)
        monkeypatch.setattr(ado, "list_pr_builds", builds)
        monkeypatch.setattr(ado, "list_commits", lambda *a: iter(()))
        monkeypatch.setattr(ado, "work_item_ids", work_item_ids)
        monkeypatch.setattr(ado, "work_items", lambda *a: iter(()))
        monkeypatch.setattr(data, "fetch_pr", lambda c, proj, p: (p, [], [], None, [], []))
        monkeypatch.setattr(
            data.ado_ingest,
            "store_pr",
            lambda conn, ids, repo_id, p, *a, **k: self.stored.append(p["pullRequestId"]),
        )
        monkeypatch.setattr(data, "open_db", lambda: conn)
        monkeypatch.setattr(
            repos_cmd.repos, "derive", lambda info, today, floor: ("active", TODAY, "x")
        )

    def run(self, kind, since=None):
        self.listed.clear(), self.builds.clear(), self.items.clear(), self.stored.clear()
        data._run(Source.ado, None, kind, since)


def write_scope(path: Path, text: str) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)


PRS = [
    {**pr(1, "A1", "2026-02-01T00:00:00Z"), "project": "Alpha"},
    {**pr(2, "A2", "2026-02-02T00:00:00Z"), "project": "Alpha"},
    {**pr(3, "B1", "2026-02-03T00:00:00Z"), "project": "Beta"},
]


def test_scoped_ado_pull_skips_projects_and_keeps_only_matching_repos(
    conn, orgs, monkeypatch, tmp_path, scope_file
):
    monkeypatch.setenv("DEVPERF_RAW_DIR", str(tmp_path / "raw"))
    write_scope(scope_file, "Alpha/api\n")
    fake = AdoPull(monkeypatch, conn, LISTING, PRS)
    fake.run("backfill", "2026-01-01")

    assert [p for p, _ in fake.listed] == ["Alpha"]  # Beta isn't listed at all
    assert [p for p, _ in fake.builds] == ["Alpha"]
    assert fake.items == ["Alpha"]  # work items still per project in scope
    assert fake.stored == [1]  # Alpha/web's PR is listed with the project but not kept
    assert set(names(conn)) == {"Alpha/api"}
    # A scope-file pull is a full pull of the scope: it moves (per-repo) watermarks.
    assert get_watermark(conn, "ado", "Alpha/api", "pulls")
    assert get_watermark(conn, "ado", "Alpha/api", "builds")
    assert get_watermark(conn, "ado", "Alpha", "work_items")
    assert get_watermark(conn, "ado", "Alpha/web", "pulls") is None
    run = conn.execute("SELECT kind, status, scope FROM sync_runs WHERE kind = 'backfill'")
    assert tuple(run.fetchone()) == ("backfill", "ok", None)


def test_a_repo_added_to_the_scope_is_pulled_from_the_backfill_date(
    conn, orgs, monkeypatch, tmp_path, scope_file
):
    monkeypatch.setenv("DEVPERF_RAW_DIR", str(tmp_path / "raw"))
    write_scope(scope_file, "Alpha/api\n")
    prs = [
        {**pr(1, "A1", "2026-02-01T00:00:00Z"), "project": "Alpha"},
        {**pr(2, "A2", "2026-02-02T00:00:00Z"), "project": "Alpha"},
        {**pr(4, "A1", "2026-11-30T12:00:00Z"), "project": "Alpha"},
        {**pr(5, "A1", "2026-03-01T00:00:00Z", "active"), "project": "Alpha"},
    ]
    fake = AdoPull(monkeypatch, conn, LISTING, prs)
    fake.run("backfill", "2026-01-01")
    for scope_name in ("Alpha/api", "Alpha"):
        for entity in ("pulls", "builds", "work_items"):
            set_watermark(conn, "ado", scope_name, entity, "2026-11-30T00:00:00Z")
    conn.commit()

    write_scope(scope_file, "Alpha/api\nAlpha/web\n")
    fake.run("sync")

    # The project is listed from the new repo's start (the earliest backfill's date)…
    assert fake.listed == [("Alpha", "2026-01-01T00:00:00Z")]
    assert fake.builds == [("Alpha", "2026-01-01T00:00:00Z")]
    # …but Alpha/api only re-reads what moved since its own watermark, plus open PRs.
    assert sorted(fake.stored) == [2, 4, 5]
    for entity in ("pulls", "builds"):
        assert get_watermark(conn, "ado", "Alpha/web", entity) > "2026-11-30"

    fake.run("sync")  # both repos now have watermarks: the listing starts from them
    assert fake.listed[0][1] > "2026-11-30"
    assert sorted(fake.stored) == [5]


def test_a_repo_added_after_a_narrow_backfill_starts_at_the_earliest_backfill(
    conn, orgs, monkeypatch, tmp_path, scope_file
):
    monkeypatch.setenv("DEVPERF_RAW_DIR", str(tmp_path / "raw"))
    fake = AdoPull(monkeypatch, conn, LISTING, PRS)
    write_scope(scope_file, "Alpha/api\n")
    fake.run("backfill", "2026-01-01")
    fake.run("backfill", "2026-11-01")  # a narrow re-pull, now the last backfill
    assert fake.listed == [("Alpha", "2026-11-01T00:00:00Z")]

    write_scope(scope_file, "Alpha/api\nBeta/*\n")
    fake.run("sync")
    assert ("Beta", "2026-01-01T00:00:00Z") in fake.listed  # not 2026-11-01
    assert 3 in fake.stored
    # `backfill` without --since still reuses the last one's date.
    fake.run("backfill")
    assert {since for _, since in fake.listed} == {"2026-11-01T00:00:00Z"}


def test_without_a_backfill_a_new_repo_starts_at_the_configured_date(conn):
    assert data.earliest_backfill_since(conn, "ado") == config.get("backfill_since")


def test_project_watermarks_from_before_per_repo_ones_still_count(conn):
    add_repo(conn, 1, "Alpha/api")
    add_repo(conn, 2, "Alpha/web")
    set_watermark(conn, "ado", "Alpha", "pulls", "2026-11-30T00:00:00Z")
    since_for = data._sync_since(conn, "ado")
    assert since_for("Alpha/api", "pulls") == "2026-11-29T23:50:00Z"  # legacy project mark
    assert since_for("Alpha/api", "commits") == "2026-01-01T00:00:00Z"  # was always per repo

    set_watermark(conn, "ado", "Alpha/api", "pulls", "2026-12-01T00:00:00Z")
    since_for = data._sync_since(conn, "ado")
    assert since_for("Alpha/api", "pulls") == "2026-11-30T23:50:00Z"
    # Once the project has per-repo marks, a repo without one is new to the pull.
    assert since_for("Alpha/web", "pulls") == "2026-01-01T00:00:00Z"
    # A repo pulled under the project mark that left the scope and came back carries on from it.
    conn.execute(
        "INSERT INTO commits (source, repo_id, sha, authored_at) VALUES ('ado', 2, 'abc', 'x')"
    )
    assert data._sync_since(conn, "ado")("Alpha/web", "pulls") == "2026-11-29T23:50:00Z"
    # A project whose name prefixes another's doesn't count.
    set_watermark(conn, "ado", "Alpha2/x", "pulls", "2026-12-01T00:00:00Z")
    set_watermark(conn, "ado", "Al", "pulls", "2026-11-30T00:00:00Z")
    assert data._sync_since(conn, "ado")("Al/x", "pulls") == "2026-11-29T23:50:00Z"


def test_discover_and_pulls_refuse_a_scope_file_with_no_patterns(
    conn, orgs, monkeypatch, scope_file
):
    write_scope(scope_file, "# nothing yet\n")
    fake = AdoPull(monkeypatch, conn, LISTING, PRS)
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)
    for args in (["data", "sync"], ["data", "backfill"], ["repos", "discover"]):
        result = runner.invoke(app, args, env=WIDE)
        assert result.exit_code == 1, args
        assert "has no patterns" in said(result) and "delete it to pull every repo" in said(result)
    assert fake.listed == [] and names(conn) == {}


def test_a_scope_with_no_repos_on_a_platform_skips_it(conn, orgs, monkeypatch, scope_file):
    write_scope(scope_file, "acme/*\n")
    fake = AdoPull(monkeypatch, conn, LISTING, PRS)
    fake.run("sync")  # no error
    assert fake.listed == [] and fake.items == []


# --from-roster -----------------------------------------------------------------------------------


class FakeGitHub:
    """GraphQL: the org id and one contributions answer per login; REST: the org repo list."""

    def __init__(self, contributions=None, rest=None, fail=()):
        self.contributions, self.rest, self.fail = contributions or {}, rest or [], fail
        self.asked: list[dict] = []

    def get(self, path, params=None):
        return self.rest, {}

    def post(self, path, body):
        v = body["variables"]
        if "organization(login" in body["query"]:
            return {"data": {"organization": {"id": "O_1"}}}, {}
        self.asked.append(v)
        if v["login"] in self.fail:
            return {"errors": [{"message": "Could not resolve to a User"}]}, {}
        got = self.contributions.get(v["login"], {})
        coll = {
            kind: [{"repository": {"nameWithOwner": n}} for n in got.get(kind, [])]
            for kind in github.KINDS
        }
        coll["restrictedContributionsCount"] = got.get("hidden", 0)
        return {"data": {"user": {"contributionsCollection": coll}}}, {}


def person(conn, handle, gh=None, ado_upn=None, email=None):
    pid = conn.execute(
        "INSERT INTO people (handle, name) VALUES (?, ?) RETURNING id", (handle, handle)
    ).fetchone()[0]
    if gh:
        conn.execute(
            "INSERT INTO identities (person_id, source, external_id) VALUES (?, 'gh', ?)",
            (pid, gh),
        )
    if ado_upn:
        conn.execute(
            "INSERT INTO identities (person_id, source, external_id) VALUES (?, 'ado', ?)",
            (pid, ado_upn),
        )
    if email:
        conn.execute("INSERT INTO person_emails (person_id, email) VALUES (?, ?)", (pid, email))


def vote(unique, value):
    return {"uniqueName": unique, "vote": value}


def ado_pr(repo: dict, author: str, reviewers=()) -> dict:
    return {
        "repository": {"id": repo["id"], "name": repo["name"], "project": repo["project"]},
        "createdBy": {"uniqueName": author},
        "reviewers": list(reviewers),
    }


def roster_fakes(conn, monkeypatch):
    person(conn, "jdoe", gh="JDoe_acme", ado_upn="jdoe@example.org")
    person(conn, "asmith", ado_upn="asmith@example.org", email="Alex@Home.example")
    person(conn, "nobody")
    gamma = ado_repo("G1", "Gamma", "infra")
    listing = [*LISTING, gamma, ado_repo("D1", "Dead", "x", disabled=True)]
    prs = {
        "Alpha": [
            ado_pr(LISTING[0], "JDOE@example.org"),
            ado_pr(LISTING[1], "other@example.org", [vote("asmith@example.org", 0)]),
        ],
        "Beta": [ado_pr(LISTING[2], "other@example.org", [vote("alex@home.example", 10)])],
    }
    ado_fake = FakeAdo(listing, prs, fail=("Gamma",))
    gh_fake = FakeGitHub(
        {
            "jdoe_acme": {
                "opened": ["acme/api", "elsewhere/fork"],
                "reviewed": ["acme/web"],
                "committed": ["acme/api", "acme/docs"],
            }
        }
    )
    monkeypatch.setattr(ado, "client", lambda: ado_fake)
    monkeypatch.setattr(github, "client", lambda: gh_fake)
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)
    return ado_fake, gh_fake


def test_ado_from_roster_reads_only_pr_lists_and_keeps_authors_and_voters(conn, monkeypatch):
    ado_fake, _ = roster_fakes(conn, monkeypatch)
    accounts = repos_cmd.roster_accounts(conn, "ado", "2026-06-01")
    assert accounts == {"jdoe@example.org", "asmith@example.org", "alex@home.example"}
    found, problems = repos_cmd.ado_roster_repos(ado_fake, accounts, "2026-06-01T00:00:00Z")
    # Alpha/web's only roster reviewer never voted; Beta/tools was voted on via an alt email.
    assert dict(found) == {"Alpha/api": {"opened"}, "Beta/tools": {"reviewed"}}
    assert problems and problems[0].startswith("Gamma: 403")
    assert all(p.endswith("/_apis/git/pullrequests") for p in ado_fake.paths[1:])
    assert "Dead/_apis/git/pullrequests" not in ado_fake.paths


def status(conn, handle, state, frm, to=None):
    pid = conn.execute("SELECT id FROM people WHERE handle = ?", (handle,)).fetchone()[0]
    conn.execute(
        "INSERT INTO person_status (person_id, status, effective_from, effective_to)"
        " VALUES (?, ?, ?, ?)",
        (pid, state, frm, to),
    )


def test_from_roster_leaves_out_people_who_left_before_the_window(conn):
    person(conn, "gone", gh="gone_acme", ado_upn="gone@example.org", email="gone@home.example")
    status(conn, "gone", "active", "2026-01-01", "2026-05-01")
    status(conn, "gone", "departed", "2026-05-01")
    person(conn, "left", gh="left_acme")  # left during the window: their work still counts
    status(conn, "left", "active", "2026-01-01", "2026-08-01")
    status(conn, "left", "departed", "2026-08-01")
    person(conn, "new", gh="new_acme")  # status history not recorded: counted
    person(conn, "future", gh="future_acme")  # starts after today
    status(conn, "future", "active", "2027-01-01")
    today = date(2026, 12, 1)
    assert repos_cmd.roster_accounts(conn, "gh", "2026-06-01", today) == {"left_acme", "new_acme"}
    assert repos_cmd.roster_accounts(conn, "ado", "2026-06-01", today) == set()
    assert repos_cmd.roster_accounts(conn, "gh", "2026-04-01", today) == {
        "gone_acme",
        "left_acme",
        "new_acme",
    }
    assert "gone@home.example" in repos_cmd.roster_accounts(conn, "ado", "2026-04-01", today)


def test_gh_from_roster_asks_once_per_login_and_year(conn, orgs, monkeypatch):
    _, gh_fake = roster_fakes(conn, monkeypatch)
    gh_fake.fail = ("ghost",)
    gh_fake.contributions["jdoe_acme"]["hidden"] = 2  # in each yearly answer
    logins = repos_cmd.roster_accounts(conn, "gh", "2025-06-01") | {"ghost"}
    found, problems = repos_cmd.gh_roster_repos(
        gh_fake, logins, date(2025, 6, 1), date(2026, 12, 1)
    )
    assert dict(found) == {
        "acme/api": {"opened", "committed"},
        "acme/web": {"reviewed"},
        "acme/docs": {"committed"},
    }
    assert problems == [
        "ghost: GraphQL: Could not resolve to a User",
        "jdoe_acme: 4 contributions in repos this token can't see were skipped",  # 2 per year
    ]
    windows = [(v["from"], v["to"]) for v in gh_fake.asked if v["login"] == "jdoe_acme"]
    assert windows == [
        ("2025-06-01T00:00:00Z", "2026-05-31T23:59:59Z"),
        ("2026-06-01T00:00:00Z", "2026-12-01T23:59:59Z"),
    ]
    assert {v["org"] for v in gh_fake.asked} == {"O_1"}


def pulled(
    conn, src, full_name, *, pr_by=None, review_by=None, commit_by=None, at="2026-07-01", state=None
):
    """A repo with one PR, review or commit by the given identity (external id) at `at`."""
    org_, _, name = full_name.partition("/")
    rid = conn.execute(
        "INSERT INTO repos (source, org, name, full_name, external_id, first_seen_at, last_seen_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (src, org_, name, full_name, f"{src}-{full_name}", at, at),
    ).fetchone()[0]
    if state:
        conn.execute(
            "INSERT INTO repo_state (repo_id, state, effective_from, reason) VALUES (?, ?, ?, 't')",
            (rid, state, at),
        )

    def ident(ext):
        return conn.execute("SELECT id FROM identities WHERE external_id = ?", (ext,)).fetchone()[0]

    if pr_by or review_by:
        pid = conn.execute(
            "INSERT INTO pull_requests (source, repo_id, number, external_id, author_id, state,"
            " created_at, fetched_at) VALUES (?, ?, 1, ?, ?, 'open', ?, ?) RETURNING id",
            (src, rid, f"pr-{src}-{full_name}", ident(pr_by) if pr_by else None, at, at),
        ).fetchone()[0]
        if review_by:
            conn.execute(
                "INSERT INTO reviews (pr_id, reviewer_id, state, submitted_at)"
                " VALUES (?, ?, 'APPROVED', ?)",
                (pid, ident(review_by), at),
            )
    if commit_by:
        conn.execute(
            "INSERT INTO commits (source, repo_id, sha, author_id, authored_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (src, rid, f"sha-{full_name}", ident(commit_by), at),
        )


def pulled_team(conn):
    person(conn, "jdoe", gh="JDoe_acme", ado_upn="jdoe@example.org")
    person(conn, "gone", gh="gone_acme")  # departed during the window: their work still counts
    status(conn, "gone", "active", "2026-01-01", "2026-10-01")
    status(conn, "gone", "departed", "2026-10-01")
    conn.execute(
        "INSERT INTO identities (source, external_id) VALUES ('gh', 'stranger_acme')"
    )  # not on the roster
    pulled(conn, "gh", "acme/API", pr_by="JDoe_acme")
    pulled(conn, "gh", "acme/web", pr_by="stranger_acme", review_by="JDoe_acme")
    pulled(conn, "gh", "acme/lib", commit_by="jdoe@example.org")  # email linked to the ADO one
    pulled(conn, "gh", "acme/tools", pr_by="gone_acme")
    pulled(conn, "gh", "acme/old", pr_by="JDoe_acme", at="2026-03-01")  # before the window
    pulled(conn, "gh", "acme/stale", pr_by="stranger_acme")  # nobody on the roster
    pulled(conn, "gh", "elsewhere/fork", pr_by="JDoe_acme")  # another org
    pulled(conn, "gh", "acme/gone", pr_by="JDoe_acme", state="deleted")
    pulled(conn, "ado", "Alpha/api", pr_by="jdoe@example.org")


def test_from_roster_finds_repos_in_data_already_pulled(conn, orgs):
    pulled_team(conn)
    gh = repos_cmd.pulled_roster_repos(conn, "gh", "2026-06-01", TODAY)
    assert dict(gh) == {
        "acme/API": {"opened"},
        "acme/web": {"reviewed"},
        "acme/lib": {"committed"},
        "acme/tools": {"opened"},
    }
    assert dict(repos_cmd.pulled_roster_repos(conn, "ado", "2026-06-01", TODAY)) == {
        "Alpha/api": {"opened"}
    }
    assert "acme/old" in repos_cmd.pulled_roster_repos(conn, "gh", "2026-01-01", TODAY)


def test_pulled_and_platform_repos_merge_whatever_the_case():
    merged = repos_cmd.merge_found(
        {"acme/API": {"opened"}}, {"acme/api": {"reviewed"}, "acme/x": {"committed"}}
    )
    assert dict(merged) == {"acme/API": {"opened", "reviewed"}, "acme/x": {"committed"}}


def test_from_roster_adds_pulled_repos_the_platform_missed_and_warns_a_platform_drops(
    conn, orgs, monkeypatch, scope_file
):
    pulled_team(conn)
    gh_fake = FakeGitHub(fail=("gone_acme",))  # the API knows no contributions at all
    monkeypatch.setattr(github, "client", lambda: gh_fake)
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)

    result = runner.invoke(
        app,
        ["repos", "scope", "--from-roster", "--source", "gh", "--since", "2026-06-01"],
        env=WIDE,
    )
    assert result.exit_code == 0, result.output
    out = said(result)
    assert "4 repos roster people worked in since 2026-06-01 (4 only in data already pulled)" in out
    assert "gone_acme" not in out  # departed: the account being gone is expected
    assert "1 departed people's logins weren't found on GitHub (expected)" in out
    assert scope_file.read_text().endswith("gh:acme/API\ngh:acme/lib\ngh:acme/tools\ngh:acme/web\n")
    assert "no line that can match 🔷 ado repos, so none are pulled; add a line `ado:*/*`" in out

    shown = runner.invoke(app, ["repos", "scope"], env=WIDE)
    assert "no line that can match 🔷 ado repos" in said(shown)
    scope_file.write_text(scope_file.read_text() + "ado:*/*\n")
    shown = runner.invoke(app, ["repos", "scope"], env=WIDE)
    assert "no line that can match" not in said(shown)


def test_a_login_that_isnt_departed_still_warns(conn, orgs, monkeypatch):
    person(conn, "jdoe", gh="jdoe_acme")
    gh_fake = FakeGitHub(fail=("jdoe_acme",))
    found, problems = repos_cmd.gh_roster_repos(
        gh_fake, {"jdoe_acme"}, date(2026, 6, 1), TODAY, repos_cmd.departed_logins(conn, TODAY)
    )
    assert problems == ["jdoe_acme: GraphQL: Could not resolve to a User"]


def test_a_dry_run_says_what_the_file_would_leave_out(conn, orgs, monkeypatch, scope_file):
    pulled_team(conn)
    monkeypatch.setattr(ado, "client", lambda: FakeAdo(LISTING))
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)
    result = runner.invoke(
        app, ["repos", "scope", "--from-roster", "--source", "ado", "--dry-run"], env=WIDE
    )
    assert result.exit_code == 0, result.output
    assert "would have no line that can match 🐙 gh repos, so none would be pulled" in said(result)
    assert not scope_file.exists()


def test_other_errors_for_a_departed_login_still_warn(conn, orgs, monkeypatch):
    pulled_team(conn)

    def broken(c, login, *a):
        raise HttpError("HTTP 502: Bad Gateway", 502)

    monkeypatch.setattr(github, "contributed_repos", broken)
    departed = repos_cmd.departed_logins(conn, TODAY)
    assert departed == {"gone_acme"}
    _, problems = repos_cmd.gh_roster_repos(
        FakeGitHub(), {"gone_acme"}, date(2026, 6, 1), TODAY, departed
    )
    assert problems == ["gone_acme: HTTP 502: Bad Gateway"]


def test_unpulled_names_platforms_no_include_line_can_match(tmp_path):
    def parsed(text):
        return scope.parse(text, tmp_path / "repos.txt")

    both = ["gh", "ado"]
    assert scope.unpulled(parsed("ado:Alpha/*\n"), both) == ["gh"]
    assert scope.unpulled(parsed("Alpha/*\n"), both) == []  # unprefixed: both platforms
    assert scope.unpulled(parsed("ado:Alpha/*\ngh:*/*\n"), both) == []
    assert scope.unpulled(parsed("!acme/x\n"), both) == []  # excludes only: everything else
    assert scope.unpulled(None, both) == []  # no file: everything
    assert scope.unpulled(None, both, [("gh", "acme/a")]) == ["ado"]
    assert scope.unpulled(parsed("ado:Alpha/*\n"), ["ado"]) == []  # gh not configured


def test_from_roster_merges_into_the_file_and_dry_run_writes_nothing(
    conn, orgs, monkeypatch, scope_file
):
    roster_fakes(conn, monkeypatch)
    write_scope(scope_file, "# by hand\nacme/w*\n!acme/docs\n")
    before = scope_file.read_text()

    dry = runner.invoke(app, ["repos", "scope", "--from-roster", "--dry-run"], env=WIDE)
    assert dry.exit_code == 0, dry.output
    assert "would add 3 repos" in said(dry) and "1 excluded by ! lines" in said(dry)
    assert scope_file.read_text() == before

    result = runner.invoke(app, ["repos", "scope", "--from-roster", "--since", "2026-06-01"])
    assert result.exit_code == 0, result.output
    for name in ("acme/api", "Alpha/api", "Beta/tools"):
        assert name in said(result)
    text = scope_file.read_text()
    assert text.startswith(before + "\n# added by devperf repos scope --from-roster on ")
    assert text.endswith("(PRs since 2026-06-01)\ngh:acme/api\nado:Alpha/api\nado:Beta/tools\n")
    assert "acme/docs\n" not in text.split("!acme/docs")[1]  # excluded stays out
    assert "acme/web\n" not in text  # covered by the acme/w* glob

    again = runner.invoke(app, ["repos", "scope", "--from-roster", "--since", "2026-06-01"])
    assert "nothing to add" in said(again) and scope_file.read_text() == text


def test_from_roster_needs_imported_people_and_says_when_none_have_accounts(
    conn, orgs, monkeypatch
):
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)
    result = runner.invoke(app, ["repos", "scope", "--from-roster"])
    assert result.exit_code == 1 and "devperf roster import" in said(result)

    person(conn, "jdoe")
    result = runner.invoke(app, ["repos", "scope", "--from-roster", "--source", "gh"], env=WIDE)
    assert result.exit_code == 0
    assert "no roster person on the team since 2026-01-01 has a GitHub login" in said(result)


def test_from_roster_flags_need_from_roster(conn, monkeypatch):
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)
    result = runner.invoke(app, ["repos", "scope", "--dry-run"])
    assert result.exit_code == 2


# Showing the scope -------------------------------------------------------------------------------


def test_repos_list_and_scope_show_the_file_and_how_many_repos_match(conn, monkeypatch, scope_file):
    add_repo(conn, 1, "acme/api", "gh")
    add_repo(conn, 2, "acme/web", "gh")
    add_repo(conn, 3, "acme/gone", "gh", "deleted")
    monkeypatch.setattr(repos_cmd, "open_db", lambda: conn)
    result = runner.invoke(app, ["repos", "list"], env=WIDE)
    assert "no scope file" in said(result) and "every repo is pulled" in said(result)
    assert "out of scope" not in said(result)

    write_scope(scope_file, "acme/*\n!acme/web\nnot a pattern\n")
    # Pinned: the idle column counts days to "today".
    result = runner.invoke(app, ["repos", "list", "--as-of", "2026-12-01"], env=WIDE)
    assert f"scope file {scope_file}: matches 1 of 2 known repos" in said(result)
    assert "repos.txt line 3: expected owner/name or Project/repo" in said(result)
    # Only acme/web is out of scope: its state is no longer updated.
    assert said(result).count("out of scope · state frozen since 2026-11-15") == 1
    assert "acme/web active 2026-01-01 2026-11-01 30d out of scope" in said(result)

    result = runner.invoke(app, ["repos", "scope"], env=WIDE)
    assert result.exit_code == 0
    assert "matches 1 of 2" in said(result) and "1 include · 1 exclude lines" in said(result)


def test_doctor_shows_the_scope_file(monkeypatch, tmp_path, scope_file):
    path = tmp_path / "devperf.db"
    c = db.connect(path)
    db.migrate(c)
    add_repo(c, 1, "acme/api", "gh")
    add_repo(c, 2, "acme/web", "gh")
    c.commit()
    c.close()
    monkeypatch.setenv("DEVPERF_DB", str(path))
    assert setup._scope_check() == ("✅", f"none ({scope_file}): every repo is pulled")
    write_scope(scope_file, "acme/api\n")
    assert setup._scope_check() == (
        "✅",
        f"{scope_file}: 1 include · 0 exclude lines, matches 1 of 2 known repos",
    )
    write_scope(scope_file, "oops\n")
    status, detail = setup._scope_check()
    assert status == "⚠️" and detail.endswith("2 problems: devperf repos scope")


def test_reconcile_without_a_scope_still_marks_unlisted_repos_deleted(conn):
    add_repo(conn, 1, "acme/api", "gh")
    repos.reconcile(conn, "gh", [], TODAY)
    assert names(conn) == {"acme/api": "deleted"}
