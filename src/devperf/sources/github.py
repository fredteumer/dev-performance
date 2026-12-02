"""🐙 GitHub: REST for repo listing, GraphQL for activity (PRs with timelines, issues, commits)."""

import time
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any

from devperf import config
from devperf.http import Client, HttpError, cli_token, paginate_github
from devperf.models import RepoInfo, TeamMember
from devperf.ui import err

RawSink = Callable[[str, Any], None]


def client() -> Client:
    token = cli_token(["gh", "auth", "token"])
    return Client(
        "https://api.github.com",
        {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "devperf",
        },
    )


def list_repos(c: Client, org: str | None = None) -> list[RepoInfo]:
    org = org or config.get("gh_org")
    return [
        RepoInfo(
            source="gh",
            org=org,
            project=None,
            name=r["name"],
            full_name=r["full_name"],
            external_id=r["node_id"],
            default_branch=r.get("default_branch"),
            url=r.get("html_url"),
            created_at=r.get("created_at"),
            pushed_at=r.get("pushed_at"),
            is_archived=bool(r.get("archived") or r.get("disabled")),
            archived_hint=r.get("updated_at"),
        )
        for r in paginate_github(c, f"orgs/{org}/repos", {"type": "all", "per_page": 100})
    ]


# --- 👥 Teams (need the read:org scope) ---------------------------------------------------------


def teams(c: Client, org: str) -> list[dict]:
    """The org's teams the token can see: [{slug, name}, …], by name."""
    found = [
        {"slug": t["slug"], "name": t.get("name") or t["slug"]}
        for t in paginate_github(c, f"orgs/{org}/teams", {"per_page": 100})
    ]
    return sorted(found, key=lambda t: t["name"].lower())


def team_members(c: Client, org: str, slug: str) -> list[TeamMember]:
    """A team's members (child teams' too), each with the name and email on their public
    profile (one call per member)."""
    out = []
    for m in paginate_github(c, f"orgs/{org}/teams/{slug}/members", {"per_page": 100}):
        user, _ = c.get(f"users/{m['login']}")
        user = user or {}
        out.append(TeamMember("gh", m["login"], user.get("name") or "", user.get("email") or ""))
    return out


# --- GraphQL ---------------------------------------------------------------------------------


def graphql(c: Client, query: str, variables: dict[str, Any], tries: int = 4) -> dict:
    for attempt in range(tries):
        data, _ = c.post("graphql", {"query": query, "variables": variables})
        errors = data.get("errors") or []
        if not errors:
            return data["data"]
        if any(e.get("type") == "RATE_LIMITED" for e in errors) and attempt < tries - 1:
            err.print("🌐 GraphQL rate limited — waiting 60s")
            time.sleep(60)
            continue
        raise HttpError(f"GraphQL: {errors[0].get('message')}")
    raise HttpError("GraphQL: retries exhausted")


ACTOR = "{ __typename login }"
WHO = "{ __typename ... on User { login } ... on Bot { login } ... on Mannequin { login } }"
REVIEWER = (
    "{ __typename ... on User { login } ... on Bot { login } ... on Mannequin { login } "
    "... on Team { slug } }"
)
TIMELINE_TYPES = (
    "READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT, REVIEW_REQUESTED_EVENT, "
    "REVIEW_REQUEST_REMOVED_EVENT, ASSIGNED_EVENT, UNASSIGNED_EVENT, PULL_REQUEST_COMMIT, "
    "HEAD_REF_FORCE_PUSHED_EVENT, MERGED_EVENT, CLOSED_EVENT, REOPENED_EVENT"
)
TIMELINE_NODES = f"""
  __typename
  ... on ReadyForReviewEvent {{ createdAt actor {ACTOR} }}
  ... on ConvertToDraftEvent {{ createdAt actor {ACTOR} }}
  ... on ReviewRequestedEvent {{ createdAt actor {ACTOR} requestedReviewer {REVIEWER} }}
  ... on ReviewRequestRemovedEvent {{ createdAt actor {ACTOR} requestedReviewer {REVIEWER} }}
  ... on AssignedEvent {{ createdAt actor {ACTOR} assignee {WHO} }}
  ... on UnassignedEvent {{ createdAt actor {ACTOR} assignee {WHO} }}
  ... on PullRequestCommit {{
    commit {{ oid committedDate authoredDate author {{ email name user {{ login }} }} }}
  }}
  ... on HeadRefForcePushedEvent {{ createdAt actor {ACTOR} }}
  ... on MergedEvent {{ createdAt actor {ACTOR} }}
  ... on ClosedEvent {{ createdAt actor {ACTOR} }}
  ... on ReopenedEvent {{ createdAt actor {ACTOR} }}
"""

PRS = f"""
query($owner: String!, $name: String!, $cursor: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(first: 25, after: $cursor, orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        id number title url state isDraft createdAt updatedAt closedAt mergedAt
        baseRefName headRefName additions deletions changedFiles body
        author {ACTOR}
        mergedBy {ACTOR}
        mergeCommit {{ oid parents(first: 2) {{ totalCount }} }}
        commits(first: 100) {{
          totalCount
          nodes {{ commit {{ oid authoredDate author {{ email name user {{ login }} }} }} }}
        }}
        assignees(first: 20) {{ nodes {{ login }} }}
        closingIssuesReferences(first: 20) {{
          nodes {{ number repository {{ nameWithOwner }} }}
        }}
        comments(first: 100) {{
          totalCount
          nodes {{ id createdAt bodyText author {ACTOR} }}
        }}
        reviews(first: 50) {{
          totalCount
          nodes {{
            id state submittedAt createdAt bodyText author {ACTOR}
            comments(first: 50) {{
              totalCount
              nodes {{ id createdAt bodyText replyTo {{ id }} author {ACTOR} }}
            }}
          }}
        }}
        timelineItems(first: 100, itemTypes: [{TIMELINE_TYPES}]) {{
          pageInfo {{ hasNextPage endCursor }}
          nodes {{ {TIMELINE_NODES} }}
        }}
      }}
    }}
  }}
  rateLimit {{ remaining resetAt }}
}}
"""

MORE_TIMELINE = f"""
query($id: ID!, $cursor: String) {{
  node(id: $id) {{
    ... on PullRequest {{
      timelineItems(first: 100, after: $cursor, itemTypes: [{TIMELINE_TYPES}]) {{
        pageInfo {{ hasNextPage endCursor }}
        nodes {{ {TIMELINE_NODES} }}
      }}
    }}
  }}
}}
"""

ISSUES = f"""
query($owner: String!, $name: String!, $since: DateTime!, $cursor: String) {{
  repository(owner: $owner, name: $name) {{
    issues(first: 50, after: $cursor, filterBy: {{since: $since}},
           orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        id number title url state stateReason createdAt updatedAt closedAt
        issueType {{ name }}
        author {ACTOR}
        assignees(first: 10) {{ nodes {{ login }} }}
        timelineItems(first: 50, itemTypes: [ASSIGNED_EVENT, CLOSED_EVENT]) {{
          nodes {{
            __typename
            ... on AssignedEvent {{ createdAt }}
            ... on ClosedEvent {{ createdAt actor {ACTOR} }}
          }}
        }}
      }}
    }}
  }}
}}
"""

COMMITS = """
query($owner: String!, $name: String!, $since: GitTimestamp!, $cursor: String, $ref: String!) {
  repository(owner: $owner, name: $name) {
    ref(qualifiedName: $ref) {
      target {
        ... on Commit {
          history(first: 100, after: $cursor, since: $since) {
            pageInfo { hasNextPage endCursor }
            nodes {
              oid authoredDate committedDate additions deletions message
              author { email name user { login } }
              associatedPullRequests(first: 1) { nodes { number } }
            }
          }
        }
      }
    }
  }
}
"""


def _split(full_name: str) -> dict[str, str]:
    owner, name = full_name.split("/", 1)
    return {"owner": owner, "name": name}


def iter_prs(c: Client, full_name: str, since: str, sink: RawSink | None = None) -> Iterator[dict]:
    """PRs updated at/after `since`, newest first, with complete timelines."""
    variables: dict[str, Any] = {**_split(full_name), "cursor": None}
    page = 0
    while True:
        data = graphql(c, PRS, variables)
        page += 1
        if sink:
            sink(f"prs-{page:04d}", data)
        conn = data["repository"]["pullRequests"]
        for node in conn["nodes"]:
            if node["updatedAt"] < since:
                return
            _complete_timeline(c, node)
            yield node
        if not conn["pageInfo"]["hasNextPage"]:
            return
        variables["cursor"] = conn["pageInfo"]["endCursor"]


def _complete_timeline(c: Client, node: dict) -> None:
    timeline = node["timelineItems"]
    while timeline["pageInfo"]["hasNextPage"]:
        cursor = timeline["pageInfo"]["endCursor"]
        more = graphql(c, MORE_TIMELINE, {"id": node["id"], "cursor": cursor})
        nxt = more["node"]["timelineItems"]
        timeline["nodes"].extend(nxt["nodes"])
        timeline["pageInfo"] = nxt["pageInfo"]


def iter_issues(
    c: Client, full_name: str, since: str, sink: RawSink | None = None
) -> Iterator[dict]:
    yield from _paged(c, ISSUES, full_name, since, ["repository", "issues"], "issues", sink)


def iter_commits(
    c: Client, full_name: str, since: str, branches: list[str], sink: RawSink | None = None
) -> Iterator[dict]:
    """Commits landed on any of `branches` since `since`, each sha once."""
    path = ["repository", "ref", "target", "history"]
    seen: set[str] = set()
    for branch in branches:
        label = f"commits-{branch.replace('/', '__')}"
        extra = {"ref": f"refs/heads/{branch}"}
        for node in _paged(c, COMMITS, full_name, since, path, label, sink, extra):
            if node["oid"] not in seen:
                seen.add(node["oid"])
                yield node


def _paged(
    c: Client,
    query: str,
    full_name: str,
    since: str,
    path: list[str],
    label: str,
    sink: RawSink | None,
    extra: dict[str, Any] | None = None,
) -> Iterator[dict]:
    variables: dict[str, Any] = {
        **_split(full_name),
        "since": since,
        "cursor": None,
        **(extra or {}),
    }
    page = 0
    while True:
        data = graphql(c, query, variables)
        page += 1
        if sink:
            sink(f"{label}-{page:04d}", data)
        conn: Any = data
        for key in path:
            conn = conn.get(key) if conn else None
        if not conn:  # e.g. empty repo, or a branch that's been deleted
            return
        yield from conn["nodes"]
        if not conn["pageInfo"]["hasNextPage"]:
            return
        variables["cursor"] = conn["pageInfo"]["endCursor"]


# 📚 Repos a person worked in (`devperf repos scope --from-roster`) ----------------------------

ORG_ID = "query($org: String!) { organization(login: $org) { id } }"
# One call per person and year: the repos they opened PRs in, reviewed PRs in, and committed to
# (commits GitHub counts as contributions: default branch, an email on their account).
BY_REPO = "(maxRepositories: 100) { repository { nameWithOwner } }"
CONTRIBUTIONS = f"""
query($login: String!, $org: ID!, $from: DateTime!, $to: DateTime!) {{
  user(login: $login) {{
    contributionsCollection(from: $from, to: $to, organizationID: $org) {{
      restrictedContributionsCount
      opened: pullRequestContributionsByRepository{BY_REPO}
      reviewed: pullRequestReviewContributionsByRepository{BY_REPO}
      committed: commitContributionsByRepository{BY_REPO}
    }}
  }}
}}
"""
KINDS = ("opened", "reviewed", "committed")
MAX_REPOS = 100


def org_id(c: Client, org: str | None = None) -> str:
    org = org or config.get("gh_org")
    return graphql(c, ORG_ID, {"org": org})["organization"]["id"]


def contributed_repos(
    c: Client, login: str, org_node: str, since: date, until: date
) -> tuple[dict[str, set[str]], bool, int]:
    """{opened · reviewed · committed: repo full names} for `login` in the org (its node id,
    from `org_id`) between the two dates, and whether a list hit GitHub's 100-repo cap (so some
    may be missing), and how many contributions were in repos the token can't see (skipped). A
    collection spans at most a year, so longer ranges go in yearly windows."""
    found: dict[str, set[str]] = {k: set() for k in KINDS}
    capped = False
    hidden = 0
    start = since
    while start <= until:
        end = min(start + timedelta(days=364), until)
        data = graphql(
            c,
            CONTRIBUTIONS,
            {
                "login": login,
                "org": org_node,
                "from": f"{start}T00:00:00Z",
                "to": f"{end}T23:59:59Z",
            },
        )
        coll = (data.get("user") or {}).get("contributionsCollection") or {}
        hidden += coll.get("restrictedContributionsCount") or 0
        for kind in KINDS:
            entries = coll.get(kind) or []
            capped |= len(entries) >= MAX_REPOS
            found[kind] |= {e["repository"]["nameWithOwner"] for e in entries}
        start = end + timedelta(days=1)
    return found, capped, hidden
