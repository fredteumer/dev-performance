"""👥 Team listings for picking roster people: 🐙 GitHub teams (read:org) and 🔷 ADO teams.

Payloads are shaped like the real APIs' (GitHub REST teams/members/users; ADO Core
Teams - Get Teams and Get Team Members With Extended Properties, api-version 7.1).
"""

from email.message import Message
from urllib.parse import unquote

from devperf.models import TeamMember
from devperf.sources import ado, github


class FakeClient:
    """Answers GET paths from a dict; a list value is served as GitHub pages via Link."""

    def __init__(self, routes: dict):
        self.routes, self.asked = routes, []

    def get(self, path, params=None):
        self.asked.append((path, dict(params or {})))
        key = unquote(path)
        if key not in self.routes:
            raise AssertionError(f"unexpected GET {key}")
        return self.routes[key], Message()


# 🐙 -------------------------------------------------------------------------------------------

GH_TEAMS = [
    {"id": 2, "node_id": "T_2", "slug": "platform", "name": "Platform", "privacy": "closed"},
    {"id": 1, "node_id": "T_1", "slug": "api-crew", "name": "API crew", "privacy": "closed"},
]
GH_MEMBERS = [
    {"login": "jdoe", "id": 11, "type": "User", "site_admin": False},
    {"login": "asmith-acme", "id": 12, "type": "User", "site_admin": False},
]
GH_USERS = {
    "users/jdoe": {"login": "jdoe", "name": "Jane Doe", "email": "jane@example.org"},
    "users/asmith-acme": {"login": "asmith-acme", "name": None, "email": None},
}


def test_github_teams_sorted_by_name():
    c = FakeClient({"orgs/acme/teams": GH_TEAMS})
    assert github.teams(c, "acme") == [
        {"slug": "api-crew", "name": "API crew"},
        {"slug": "platform", "name": "Platform"},
    ]
    assert c.asked == [("orgs/acme/teams", {"per_page": 100})]


def test_github_team_members_carry_the_public_name_and_email():
    c = FakeClient({"orgs/acme/teams/platform/members": GH_MEMBERS, **GH_USERS})
    assert github.team_members(c, "acme", "platform") == [
        TeamMember("gh", "jdoe", "Jane Doe", "jane@example.org"),
        TeamMember("gh", "asmith-acme", "", ""),
    ]


# 🔷 -------------------------------------------------------------------------------------------

ADO_PROJECTS = {
    "count": 2,
    "value": [
        {"id": "p2", "name": "Platform", "state": "wellFormed", "visibility": "private"},
        {"id": "p1", "name": "apps", "state": "wellFormed", "visibility": "private"},
    ],
}
ADO_TEAMS = {
    "count": 2,
    "value": [
        {
            "id": "564e8204-a90b-4432-883b-d4363c6125ca",
            "name": "Quality assurance",
            "url": "https://dev.azure.com/acme/_apis/projects/p2/teams/564e8204",
            "description": "Testing staff",
            "identityUrl": "https://vssps.dev.azure.com/acme/_apis/Identities/564e8204",
        },
        {"id": "66df9be7-3586-467b-9c5f-425b29afedfd", "name": "Platform Team"},
    ],
}
ADO_MEMBERS = {
    "count": 3,
    "value": [
        {
            "isTeamAdmin": False,
            "identity": {
                "id": "3b5f0c34",
                "displayName": "Jane Doe",
                "uniqueName": "JDoe@example.org",
                "url": "https://vssps.dev.azure.com/acme/_apis/Identities/3b5f0c34",
                "imageUrl": "https://dev.azure.com/acme/_api/_common/identityImage?id=3b5f0c34",
            },
        },
        {
            "isTeamAdmin": True,
            "identity": {
                "id": "19d9411e",
                "displayName": "[Platform]\\Contributors",
                "uniqueName": "vstfs:///Classification/TeamProject/p2\\Contributors",
                "isContainer": True,
            },
        },
        {
            "isTeamAdmin": False,
            "identity": {
                "id": "8c8c",
                "displayName": "Alex Smith",
                "uniqueName": "asmith@example.org",
            },
        },
    ],
}


def test_ado_projects_teams_and_members():
    team = "66df9be7-3586-467b-9c5f-425b29afedfd"
    c = FakeClient(
        {
            "_apis/projects": ADO_PROJECTS,
            "_apis/projects/Platform/teams": ADO_TEAMS,
            f"_apis/projects/Platform/teams/{team}/members": ADO_MEMBERS,
        }
    )
    assert ado.project_names(c) == ["apps", "Platform"]
    assert [t["name"] for t in ado.teams(c, "Platform")] == ["Platform Team", "Quality assurance"]
    # Groups (isContainer) are left out; UPNs are lower-cased like roster ADO accounts.
    assert ado.team_members(c, "Platform", team) == [
        TeamMember("ado", "jdoe@example.org", "Jane Doe"),
        TeamMember("ado", "asmith@example.org", "Alex Smith"),
    ]
    assert all(p.get("api-version") == "7.1" for _, p in c.asked)
    assert all(p.get("$top") == 100 and p.get("$skip") == 0 for _, p in c.asked)
