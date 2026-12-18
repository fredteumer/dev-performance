from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote

from devperf import config
from devperf.http import Client, HttpError, cli_token
from devperf.models import RepoInfo, TeamMember

ADO_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"  # Azure DevOps AAD resource id
API = {"api-version": "7.1"}


def client() -> Client:
    token = cli_token(
        [
            "az",
            "account",
            "get-access-token",
            "--resource",
            ADO_RESOURCE,
            "--query",
            "accessToken",
            "-o",
            "tsv",
        ]
    )
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    return Client(config.get("ado_org_url"), headers)


def org_name() -> str:
    return config.get("ado_org_url").rstrip("/").rsplit("/", 1)[-1]


def _last_push(c: Client, project_id: str, repo_id: str) -> str | None:
    try:
        data, _ = c.get(f"{project_id}/_apis/git/repositories/{repo_id}/pushes", {**API, "$top": 1})
    except HttpError:
        return None  # disabled / empty / no permission — treated as "no pushes seen"
    pushes = (data or {}).get("value") or []
    return pushes[0]["date"] if pushes else None


def _repo_listing(c: Client) -> list[dict]:
    """Every repo in the organization, one call."""
    data, _ = c.get("_apis/git/repositories", API)
    return data["value"]


def list_repos(
    c: Client, workers: int = 8, keep: Callable[[str], bool] | None = None
) -> list[RepoInfo]:
    """Every repo in the organization. 📚 The last push (a call per repo) is only looked up for
    repos `keep` accepts (default: all); the others come back with `pushed_at` None."""
    raw = _repo_listing(c)

    def build(r: dict) -> RepoInfo:
        project = r["project"]
        disabled = bool(r.get("isDisabled"))
        wanted = keep is None or keep(f"{project['name']}/{r['name']}")
        pushed = None if disabled or not wanted else _last_push(c, project["id"], r["id"])
        branch = (r.get("defaultBranch") or "").removeprefix("refs/heads/") or None
        return RepoInfo(
            source="ado",
            org=org_name(),
            project=project["name"],
            name=r["name"],
            full_name=f"{project['name']}/{r['name']}",
            external_id=r["id"],
            default_branch=branch,
            url=r.get("webUrl"),
            created_at=None,
            pushed_at=pushed,
            is_archived=disabled,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(build, raw))


def projects(c: Client) -> list[str]:
    """Projects with at least one enabled repo, from the one-call repo listing."""
    names = {r["project"]["name"] for r in _repo_listing(c) if not r.get("isDisabled")}
    return sorted(names, key=str.lower)


# 🔀 Pull requests ---------------------------------------------------------------------------

WORK_ITEM_FIELDS = [
    "System.Id",
    "System.TeamProject",
    "System.WorkItemType",
    "System.Title",
    "System.State",
    "System.AreaPath",
    "System.CreatedBy",
    "System.CreatedDate",
    "System.AssignedTo",
    "System.ChangedDate",
    "Microsoft.VSTS.Common.ActivatedDate",
    "Microsoft.VSTS.Common.ClosedDate",
    "Microsoft.VSTS.Common.ClosedBy",
    "Microsoft.VSTS.Common.StateChangeDate",
]
Sink = Callable[[str, Any], None] | None


def _q(name: str) -> str:
    return quote(name, safe="")


def _paged(c: Client, path: str, params: dict, top: str, skip: str, size: int = 1000):
    offset = 0
    while True:
        data, _ = c.get(path, {**API, **params, top: size, skip: offset})
        items = (data or {}).get("value") or []
        yield offset, items
        if len(items) < size:
            return
        offset += size


# 👥 Teams --------------------------------------------------------------------------------------


def project_names(c: Client) -> list[str]:
    """Every project in the organization (Boards-only ones too), by name."""
    names = [
        p["name"] for _, page in _paged(c, "_apis/projects", {}, "$top", "$skip", 100) for p in page
    ]
    return sorted(names, key=str.lower)


def teams(c: Client, project: str) -> list[dict]:
    """A project's teams: [{id, name}, …], by name."""
    path = f"_apis/projects/{_q(project)}/teams"
    found = [
        {"id": t["id"], "name": t["name"]}
        for _, page in _paged(c, path, {}, "$top", "$skip", 100)
        for t in page
    ]
    return sorted(found, key=lambda t: t["name"].lower())


def team_members(c: Client, project: str, team_id: str) -> list[TeamMember]:
    """A team's people (groups left out): their UPN (unique name) and display name."""
    path = f"_apis/projects/{_q(project)}/teams/{_q(team_id)}/members"
    out = []
    for _, page in _paged(c, path, {}, "$top", "$skip", 100):
        for m in page:
            ident = m.get("identity") or {}
            upn = (ident.get("uniqueName") or "").lower()
            if ident.get("isContainer") or not upn:
                continue
            out.append(TeamMember("ado", upn, ident.get("displayName") or ""))
    return out


def list_prs(c: Client, project: str, since: str, sink: Sink = None) -> list[dict]:
    """PRs created or closed since `since`, plus every PR still open (they may have moved)."""
    path = f"{_q(project)}/_apis/git/pullrequests"
    queries = {
        "created": {
            "searchCriteria.status": "all",
            "searchCriteria.minTime": since,
            "searchCriteria.queryTimeRangeType": "created",
        },
        "closed": {
            "searchCriteria.status": "all",
            "searchCriteria.minTime": since,
            "searchCriteria.queryTimeRangeType": "closed",
        },
        "active": {"searchCriteria.status": "active"},
    }
    found: dict[int, dict] = {}
    for label, params in queries.items():
        for offset, items in _paged(c, path, params, "$top", "$skip"):
            if sink:
                sink(f"prs-{label}-{offset:06d}", items)
            for pr in items:
                found[pr["pullRequestId"]] = pr
    return sorted(found.values(), key=lambda p: p["pullRequestId"])


def prs_created(c: Client, project: str, since: str) -> Iterator[dict]:
    """📚 PRs created in `project` since `since`, list payload only (author, reviewers, votes,
    repository): what `devperf repos scope --from-roster` reads."""
    params = {
        "searchCriteria.status": "all",
        "searchCriteria.minTime": since,
        "searchCriteria.queryTimeRangeType": "created",
    }
    for _, items in _paged(c, f"{_q(project)}/_apis/git/pullrequests", params, "$top", "$skip"):
        yield from items


def pr_detail(c: Client, project: str, pr: dict) -> tuple[list[dict], list[str]]:
    """A PR's threads (system events + comments) and linked work item ids."""
    base = (
        f"{_q(project)}/_apis/git/repositories/{pr['repository']['id']}"
        f"/pullRequests/{pr['pullRequestId']}"
    )
    threads, _ = c.get(f"{base}/threads", API)
    items, _ = c.get(f"{base}/workitems", API)
    return (threads or {}).get("value") or [], [w["id"] for w in (items or {}).get("value") or []]


def pr_commits(c: Client, project: str, pr: dict, top: int = 1000) -> list[dict]:
    """🌿 A PR's own (source branch) commits, newest first. Fetched for completed PRs (squash
    credit + earliest commit date)."""
    path = (
        f"{_q(project)}/_apis/git/repositories/{pr['repository']['id']}"
        f"/pullRequests/{pr['pullRequestId']}/commits"
    )
    data, _ = c.get(path, {**API, "$top": top})
    return (data or {}).get("value") or []


def pr_policies(c: Client, project: str, pr: dict) -> list[dict] | None:
    """A PR's branch-policy evaluations (latest per policy). None = the PR carries no project
    id to ask with. Errors raise, so the caller can report them and keep what it had."""
    project_id = (pr["repository"].get("project") or {}).get("id")
    if not project_id:
        return None
    artifact = f"vstfs:///CodeReview/CodeReviewId/{project_id}/{pr['pullRequestId']}"
    data, _ = c.get(
        f"{_q(project)}/_apis/policy/evaluations",
        {"api-version": "7.1-preview.1", "artifactId": artifact},
    )
    return (data or {}).get("value") or []


# ⏱️ Pipelines ---------------------------------------------------------------------------------


def list_pr_builds(c: Client, project: str, since: str, sink: Sink = None) -> Iterator[dict]:
    """Pipeline runs triggered by PRs that finished since `since` (running ones come later)."""
    path = f"{_q(project)}/_apis/build/builds"
    params = {
        **API,
        "reasonFilter": "pullRequest",
        "statusFilter": "completed",
        "queryOrder": "finishTimeAscending",
        "minTime": since,
        "$top": 1000,
    }
    page = 0
    while True:
        data, headers = c.get(path, params)
        items = (data or {}).get("value") or []
        if sink:
            sink(f"builds-{page:06d}", items)
        yield from items
        token = headers.get("x-ms-continuationtoken") if headers else None
        if not token or not items:
            return
        params = {**params, "continuationToken": token}
        page += 1


# Commits --------------------------------------------------------------------------------------


def list_commits(
    c: Client, project: str, repo_id: str, branches: list[str], since: str, sink: Sink = None
) -> Iterator[dict]:
    """Commits landed on any of `branches` since `since`, each sha once."""
    path = f"{_q(project)}/_apis/git/repositories/{repo_id}/commits"
    seen: set[str] = set()
    for branch in branches:
        params = {
            "searchCriteria.fromDate": since,
            "searchCriteria.itemVersion.version": branch,
            "searchCriteria.itemVersion.versionType": "branch",
        }
        try:
            pages = _paged(c, path, params, "searchCriteria.$top", "searchCriteria.$skip")
            for offset, items in pages:
                if sink:
                    sink(f"commits-{repo_id}-{branch.replace('/', '__')}-{offset:06d}", items)
                for commit in items:
                    if commit["commitId"] not in seen:
                        seen.add(commit["commitId"])
                        yield _full_comment(c, path, commit)
        except HttpError as e:
            if e.status != 404:  # empty repo / deleted branch → no commits
                raise


def _full_comment(c: Client, path: str, commit: dict) -> dict:
    """⏪ Lists truncate commit messages; a revert's "This reverts commit <sha>." is past the cut,
    so re-read just the commits whose subject says they're a revert. If that read fails, keep the
    truncated message (the revert goes unlinked) rather than lose the rest of the branch."""
    comment = commit.get("comment") or ""
    if not commit.get("commentTruncated") or not comment.startswith("Revert"):
        return commit
    try:
        full, _ = c.get(f"{path}/{commit['commitId']}", API)
    except HttpError:
        return commit
    return {**commit, "comment": (full or {}).get("comment") or comment}


# 📋 Work items -------------------------------------------------------------------------------


def work_item_ids(c: Client, project: str, since: str) -> list[int]:
    """Ids of work items in `project` changed since `since` (WIQL caps a query at 20,000)."""
    wiql = (
        "SELECT [System.Id] FROM WorkItems "
        f"WHERE [System.TeamProject] = '{project.replace(chr(39), chr(39) * 2)}' "
        f"AND [System.ChangedDate] >= '{since}' ORDER BY [System.Id]"
    )
    data, _ = c.post(
        f"{_q(project)}/_apis/wit/wiql?api-version=7.1&timePrecision=true", {"query": wiql}
    )
    return [w["id"] for w in data["workItems"]]


def work_items(c: Client, ids: list[int], sink: Sink = None) -> Iterator[dict]:
    for i in range(0, len(ids), 200):
        chunk = ids[i : i + 200]
        data, _ = c.post(
            "_apis/wit/workitemsbatch?api-version=7.1",
            {"ids": chunk, "fields": WORK_ITEM_FIELDS, "errorPolicy": "omit"},
        )
        items = [w for w in (data or {}).get("value") or [] if w]
        if sink:
            sink(f"workitems-{chunk[0]}", items)
        yield from items


def state_changes(c: Client, item_id: int, sink: Sink = None) -> list[dict]:
    """A work item's updates that changed System.State, oldest first."""
    out: list[dict] = []
    path = f"_apis/wit/workitems/{item_id}/updates"
    for offset, items in _paged(c, path, {}, "$top", "$skip", 200):
        if sink:
            sink(f"workitem-updates-{item_id}-{offset:06d}", items)
        out += [u for u in items if "System.State" in (u.get("fields") or {})]
    return out


class StateCategories:
    """(project, type, state) → proposed · in_progress · resolved · completed · removed."""

    NAMES = {
        "Proposed": "proposed",
        "InProgress": "in_progress",
        "Resolved": "resolved",
        "Completed": "completed",
        "Removed": "removed",
    }

    def __init__(self, c: Client):
        self.c = c
        self.cache: dict[tuple[str, str], dict[str, str]] = {}

    def __call__(self, project: str, wtype: str, state: str) -> str | None:
        if (project, wtype) not in self.cache:
            try:
                data, _ = self.c.get(
                    f"{_q(project)}/_apis/wit/workitemtypes/{_q(wtype)}/states", API
                )
                states = (data or {}).get("value") or []
            except HttpError:
                states = []
            self.cache[project, wtype] = {
                s["name"]: self.NAMES.get(s["category"], s["category"].lower()) for s in states
            }
        return self.cache[project, wtype].get(state)
