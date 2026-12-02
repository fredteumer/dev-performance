from dataclasses import dataclass


@dataclass(frozen=True)
class RepoInfo:
    """A repo as reported by a platform, normalised across GitHub and ADO."""

    source: str  # gh · ado
    org: str
    project: str | None
    name: str
    full_name: str
    external_id: str
    default_branch: str | None
    url: str | None
    created_at: str | None
    pushed_at: str | None
    is_archived: bool
    archived_hint: str | None = None  # best guess at when it was archived (gh updated_at)


@dataclass(frozen=True)
class TeamMember:
    """👥 A member of a GitHub or ADO team, for picking roster people (`devperf onboard`)."""

    source: str  # gh · ado
    login: str  # 🐙 the login · 🔷 the UPN (unique name), lower-cased
    name: str  # display name ("" when the platform doesn't share one)
    email: str = ""  # 🐙 the public profile email, if any
