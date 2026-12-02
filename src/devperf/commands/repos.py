from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Annotated

import typer
from rich.table import Table

from devperf import config, db, repos
from devperf import scope as scoping
from devperf.http import HttpError
from devperf.ingest.common import iso_start
from devperf.scope import Scope
from devperf.sources import ado, github
from devperf.ui import RepoState, Source, console, drawer, err, open_db, org, sources

app = drawer("📚 Repo inventory across GitHub and ADO, with dated state history.")

SOURCE_EMOJI = {"gh": "🐙", "ado": "🔷"}
STATE_STYLE = {"active": "green", "dormant": "yellow", "archived": "dim", "deleted": "red"}


def _date(value: str | None, flag: str) -> date:
    if value is None:
        return date.today()
    try:
        return date.fromisoformat(value)
    except ValueError:
        err.print(f"❌ {flag} expects YYYY-MM-DD, got {value!r}")
        raise typer.Exit(code=2) from None


def load_scope() -> Scope | None:
    """📚 The scope file, its malformed lines printed as warnings; None when there's no file."""
    try:
        found = scoping.load()
    except (OSError, UnicodeDecodeError) as e:
        err.print(f"❌ 📚 can't read the scope file {config.repos_file()}: {e}")
        raise typer.Exit(code=1) from None
    for w in found.warnings if found else []:
        err.print(f"⚠️ 📚 {w}")
    return found


def refuse_empty(scope: Scope | None) -> None:
    """❌ A scope file with no patterns would pull nothing: stop rather than do that quietly."""
    if scope and scope.empty:
        err.print(
            f"❌ 📚 {scope.path} has no patterns: add repos to it (or `!` lines to exclude some),"
            " or delete it to pull every repo"
        )
        raise typer.Exit(code=1)


def warn_unmatched(scope: Scope, listed: dict[str, list[str] | None]) -> None:
    """⚠️ Scope patterns that matched no listed repo, for patterns whose platforms (its prefix's,
    else every configured one) were all listed: one for a platform that wasn't is no typo."""
    ok = {s: names for s, names in listed.items() if names is not None}
    configured = [s for s in SOURCE_EMOJI if org(s)]
    for p in scope.unmatched(ok):
        if not all(s in ok for s in ([p.source] if p.source else configured)):
            continue
        err.print(f"⚠️ 📚 {scope.path.name} line {p.line}: {p} matches no repo (a typo?)")


def discover_source(conn, src: str, today: date, scope: Scope | None = None) -> list[str] | None:
    """List one platform's repos and reconcile them. Returns every listed repo's full name, or
    None on failure. 📚 With a scope, only matching repos are recorded or updated (🔷 and only
    they get the per-repo last-push call); the rest of the listing is only used to tell a typo."""
    emoji = SOURCE_EMOJI[src]
    where = config.get("gh_org") if src == "gh" else config.get("ado_org_url")
    run_id = db.start_run(conn, src, "discover")
    keep = (lambda name: scope.match("ado", name)) if scope else None
    try:
        with console.status(f"{emoji} listing repos in {where}…"):
            infos = (
                github.list_repos(github.client())
                if src == "gh"
                else ado.list_repos(ado.client(), keep=keep)
            )
    except HttpError as e:
        db.finish_run(conn, run_id, "failed", str(e))
        err.print(f"❌ {emoji} {e}")
        return None
    names = [i.full_name for i in infos]
    if scope:
        listed = {i.external_id for i in infos}
        infos = [i for i in infos if scope.match(src, i.full_name)]
        in_scope = lambda name: scope.match(src, name)  # noqa: E731
        counts = repos.reconcile(conn, src, infos, today, in_scope, listed)
    else:
        counts = repos.reconcile(conn, src, infos, today)
    db.finish_run(conn, run_id, "ok", counts)
    of = f" in scope of {len(names)}" if scope else ""
    console.print(
        f"{emoji} {counts['seen']} repos{of} · {counts['new']} new · "
        f"{counts['changed']} changed state · {counts['deleted']} gone"
    )
    return names


@app.command()
def discover(
    source: Annotated[Source, typer.Option(help="Which platform to scan.")] = Source.all,
) -> None:
    """Find repos in the GitHub org and every ADO project; record new ones and state changes."""
    conn = open_db()
    scope = load_scope()
    refuse_empty(scope)
    listed = {src: discover_source(conn, src, date.today(), scope) for src in sources(source)}
    if scope:
        warn_unmatched(scope, listed)
    _summary(conn)
    if any(names is None for names in listed.values()):
        raise typer.Exit(code=1)


def scope_line(conn, scope: Scope | None) -> str:
    """📚 Whether a scope file is in use and how many known repos it matches."""
    if scope is None:
        return f"📚 no scope file ({config.repos_file()}): every repo is pulled"
    matched, known = scoping.matches(conn, scope)
    return f"📚 scope file {scope.path}: matches {matched} of {known} known repos"


def _summary(conn) -> None:
    rows = conn.execute(
        "SELECT source, state, COUNT(*) n FROM v_repo_current GROUP BY 1, 2 ORDER BY 1, 2"
    ).fetchall()
    by_source: dict[str, list[str]] = {}
    for r in rows:
        by_source.setdefault(r["source"], []).append(f"{r['state']} {r['n']}")
    for src, parts in by_source.items():
        console.print(f"📚 {SOURCE_EMOJI[src]} " + " · ".join(parts))


@app.command("list")
def list_(
    state: Annotated[RepoState | None, typer.Option(help="Only this state.")] = None,
    source: Annotated[Source, typer.Option(help="Platform filter.")] = Source.all,
    as_of: Annotated[
        str | None, typer.Option("--as-of", metavar="DATE", help="State as of DATE.")
    ] = None,
) -> None:
    """List repos with their state, when it started, and days since last push."""
    conn = open_db()
    day = _date(as_of, "--as-of")
    scope = load_scope()
    rows = repos.list_as_of(
        conn,
        day,
        state.value if state else None,
        None if source == Source.all else source.value,
    )
    table = Table(title=f"📚 repos as of {day}", title_justify="left", box=None, pad_edge=False)
    for col in ("", "repo", "state", "since", "last push", "idle", "why"):
        table.add_column(col, no_wrap=col in ("since", "last push", "idle"))
    for r in rows:
        pushed = r["pushed_at"][:10] if r["pushed_at"] else "—"
        idle = f"{(day - date.fromisoformat(pushed)).days}d" if r["pushed_at"] else "—"
        style = STATE_STYLE.get(r["state"], "")
        why = r["reason"]
        if scope and not scope.match(r["source"], r["full_name"]):
            # 📚 discover no longer updates it: its state is as of the last time it was listed.
            style, why = "dim", f"out of scope · state frozen since {r['last_seen_at'][:10]}"
        table.add_row(
            SOURCE_EMOJI[r["source"]],
            r["full_name"],
            f"[{style}]{r['state']}[/]",
            r["effective_from"],
            pushed,
            idle,
            f"[dim]{why}[/]",
        )
    console.print(table)
    console.print(f"📚 {len(rows)} repos")
    console.print(scope_line(conn, scope), soft_wrap=True)


@app.command()
def state(
    repo: Annotated[str, typer.Argument(help="Repo name (owner/name or project/name).")],
    new_state: Annotated[RepoState, typer.Argument(metavar="STATE", help="New state.")],
    from_: Annotated[
        str | None, typer.Option("--from", metavar="DATE", help="Effective date (default today).")
    ] = None,
) -> None:
    """Record a manual state change (sticky until the repo is archived or deleted)."""
    conn = open_db()
    try:
        row = repos.find(conn, repo)
    except LookupError as e:
        err.print(f"❌ {e}")
        raise typer.Exit(code=1) from None
    day = _date(from_, "--from")
    cur = repos.current_state(conn, row["id"])
    if cur and cur["state"] == new_state.value:
        # Same state, but pin it as manual so discover won't flip it.
        conn.execute("UPDATE repo_state SET reason = 'manual' WHERE id = ?", (cur["id"],))
    else:
        repos.set_state(conn, row["id"], new_state.value, day, "manual")
    conn.commit()
    console.print(f"✅ 📚 {row['full_name']} → {new_state.value} from {day} (manual)")


# 📚 Filling the scope from the roster -----------------------------------------------------------

Found = dict[str, set[str]]  # repo full name → {opened · reviewed · committed}
ADO_WORKERS = 8


# 👥 People on the team at some point since :since: a status period other than departed that
# overlaps [since, today], or no status history at all.
ON_TEAM = """
    SELECT p.id FROM people p
    WHERE NOT EXISTS (SELECT 1 FROM person_status s WHERE s.person_id = p.id)
       OR EXISTS (SELECT 1 FROM person_status s WHERE s.person_id = p.id
                  AND s.status != 'departed' AND s.effective_from <= :today
                  AND (s.effective_to IS NULL OR s.effective_to > :since))
"""


def roster_accounts(conn, src: str, since: str, today: date | None = None) -> set[str]:
    """👥 Lower-cased accounts of roster people on the team at some point since `since` (people
    who had departed before it are left out): 🐙 logins; 🔷 ADO unique names (UPNs) plus every
    email linked to a person (identities and person_emails), since ADO names people by UPN."""
    if src == "gh":
        sql = f"SELECT external_id FROM identities WHERE source = 'gh' AND person_id IN ({ON_TEAM})"
    else:
        sql = (
            f"SELECT external_id FROM identities WHERE source = 'ado' AND person_id IN ({ON_TEAM})"
            f" UNION SELECT email FROM identities WHERE person_id IN ({ON_TEAM})"
            " AND email IS NOT NULL"
            f" UNION SELECT email FROM person_emails WHERE person_id IN ({ON_TEAM})"
        )
    params = {"since": since[:10], "today": (today or date.today()).isoformat()}
    return {r[0].lower() for r in conn.execute(sql, params) if r[0]}


DEPARTED_NOW = """
    SELECT s.person_id FROM person_status s
    WHERE s.status = 'departed' AND s.effective_from <= :today
      AND (s.effective_to IS NULL OR s.effective_to > :today)
"""


def departed_logins(conn, today: date | None = None) -> set[str]:
    """🐙 Lower-cased GitHub logins of people departed as of today: their accounts are often
    removed when they leave, so the platform not knowing them is expected."""
    sql = (
        f"SELECT external_id FROM identities WHERE source = 'gh' AND person_id IN ({DEPARTED_NOW})"
    )
    params = {"today": (today or date.today()).isoformat()}
    return {r[0].lower() for r in conn.execute(sql, params) if r[0]}


def pulled_roster_repos(conn, src: str, since: str, today: date | None = None) -> Found:
    """👥 Repos where roster people (the same ones as `roster_accounts`) opened a PR, reviewed
    one or committed since `since`, from data already pulled. Commits count through any of the
    person's identities, since a commit email links to whichever one the person has. 🐙 Only
    the configured org's repos; repos currently marked deleted are left out."""
    team = f"SELECT id FROM identities WHERE person_id IN ({ON_TEAM})"
    live = "SELECT id FROM v_repo_current WHERE source = :src AND state IS NOT 'deleted'"
    sql = f"""
        SELECT r.full_name, 'opened' FROM pull_requests pr JOIN repos r ON r.id = pr.repo_id
         WHERE pr.source = :src AND pr.created_at >= :since AND pr.author_id IN ({team})
           AND r.id IN ({live})
        UNION
        SELECT r.full_name, 'reviewed' FROM reviews v
          JOIN pull_requests pr ON pr.id = v.pr_id JOIN repos r ON r.id = pr.repo_id
         WHERE pr.source = :src AND v.submitted_at >= :since AND v.reviewer_id IN ({team})
           AND r.id IN ({live})
        UNION
        SELECT r.full_name, 'committed' FROM commits c JOIN repos r ON r.id = c.repo_id
         WHERE c.source = :src AND c.authored_at >= :since AND c.author_id IN ({team})
           AND r.id IN ({live})
    """
    params = {"src": src, "since": since[:10], "today": (today or date.today()).isoformat()}
    prefix = f"{(config.get('gh_org') or '').lower()}/"
    found: Found = defaultdict(set)
    for name, kind in conn.execute(sql, params):
        if src != "gh" or name.lower().startswith(prefix):
            found[name].add(kind)
    return found


def merge_found(*parts: Found) -> Found:
    """Union of repo → kinds, one entry per repo whatever the case of its name (the first
    spelling seen wins, so pass pulled data first: it's the name the database knows)."""
    merged: Found = defaultdict(set)
    names: dict[str, str] = {}
    for part in parts:
        for name, kinds in part.items():
            merged[names.setdefault(name.lower(), name)] |= kinds
    return merged


def gh_roster_repos(
    c, logins: set[str], since: date, until: date, departed: set[str] = frozenset()
) -> tuple[Found, list[str]]:
    """🐙 One contributions query per person (and year): repos they opened PRs in, reviewed PRs
    in, or committed to, in the org. A login in `departed` that fails is counted in one note
    instead of a problem each."""
    found: Found = defaultdict(set)
    problems: list[str] = []
    gone = 0
    node = github.org_id(c, config.get("gh_org"))
    prefix = f"{config.get('gh_org').lower()}/"
    for login in sorted(logins):
        try:
            got, capped, hidden = github.contributed_repos(c, login, node, since, until)
        except HttpError as e:
            if login in departed and "Could not resolve to a User" in str(e):
                gone += 1
            else:
                problems.append(f"{login}: {e}")
            continue
        if capped:
            problems.append(f"{login}: over {github.MAX_REPOS} repos of one kind, some missed")
        if hidden:
            problems.append(
                f"{login}: {hidden} contributions in repos this token can't see were skipped"
            )
        for kind, names in got.items():
            for name in names:
                if name.lower().startswith(prefix):
                    found[name].add(kind)
    if gone:
        console.print(
            f"[dim]🐙 {gone} departed people's logins weren't found on GitHub (expected)[/]"
        )
    return found, problems


def ado_roster_repos(c, accounts: set[str], since: str) -> tuple[Found, list[str]]:
    """🔷 Per project, the list of PRs created since `since` (no threads, policies or commits):
    repos where a roster account created one or voted on one."""
    found: Found = defaultdict(set)
    problems: list[str] = []

    def scan(project: str) -> tuple[str, list[dict], str | None]:
        try:
            return project, list(ado.prs_created(c, project, since)), None
        except HttpError as e:
            return project, [], str(e)

    with ThreadPoolExecutor(max_workers=ADO_WORKERS) as pool:
        for project, prs, problem in pool.map(scan, ado.projects(c)):
            if problem:
                problems.append(f"{project}: {problem}")
            for pr in prs:
                repo = pr["repository"]
                full = f"{(repo.get('project') or {}).get('name') or project}/{repo['name']}"
                author = ((pr.get("createdBy") or {}).get("uniqueName") or "").lower()
                if author in accounts:
                    found[full].add("opened")
                if any(
                    r.get("vote") and (r.get("uniqueName") or "").lower() in accounts
                    for r in pr.get("reviewers") or []
                ):
                    found[full].add("reviewed")
    return found, problems


def roster_repos(
    conn, source: Source, since: str | None
) -> tuple[dict[scoping.Entry, set[str]], bool]:
    """👥 Repos roster people opened, reviewed or committed to PRs in, per platform (list calls
    only), with whether a platform failed. Prints progress and problems as it goes."""
    from devperf.commands.data import earliest_backfill_since  # data imports this module

    if not conn.execute("SELECT 1 FROM people LIMIT 1").fetchone():
        err.print("❌ 👥 no roster people yet: run devperf roster import first")
        raise typer.Exit(code=1)
    found: dict[scoping.Entry, set[str]] = {}
    failed = False
    for src in sources(source):
        emoji = SOURCE_EMOJI[src]
        day = since or earliest_backfill_since(conn, src)
        accounts = roster_accounts(conn, src, day)
        if not accounts:
            what = "GitHub login" if src == "gh" else "ADO account or email"
            console.print(
                f"⚠️ 👥 no roster person on the team since {day} has a {what}: {emoji} skipped"
            )
            continue
        pulled = pulled_roster_repos(conn, src, day)
        try:
            with console.status(f"{emoji} 👥 finding repos {len(accounts)} accounts worked in…"):
                if src == "gh":
                    got, problems = gh_roster_repos(
                        github.client(),
                        accounts,
                        date.fromisoformat(day),
                        date.today(),
                        departed_logins(conn),
                    )
                else:
                    got, problems = ado_roster_repos(ado.client(), accounts, iso_start(day))
        except HttpError as e:
            err.print(f"❌ {emoji} {e}")
            failed = True
            got, problems = {}, []
        for p in problems:
            err.print(f"⚠️ {emoji} {p}")
        seen = {name.lower() for name in got}
        only_pulled = sum(1 for name in pulled if name.lower() not in seen)
        got = merge_found(pulled, got)
        extra = f" ({only_pulled} only in data already pulled)" if only_pulled else ""
        console.print(f"{emoji} 👥 {len(got)} repos roster people worked in since {day}{extra}")
        for name, kinds in got.items():
            found[src, name] = kinds
    return found, failed


def preview_additions(
    found: dict[scoping.Entry, set[str]], current: Scope | None
) -> tuple[list[scoping.Entry], str, int]:
    """📚 Print the repos `found` would add to the scope file; returns (them, a note about ones
    `!` lines exclude, how many are already in scope)."""
    add = scoping.additions(current, list(found))
    excluded = [e for e in found if current and current.excluded(*e)]
    kept = sum(1 for e in found if current and current.match(*e))
    for src, name in add:
        kinds = ", ".join(sorted(found[src, name]))
        console.print(f"  {SOURCE_EMOJI[src]} {src}:{name}  [dim]{kinds}[/]")
    return add, f" · {len(excluded)} excluded by ! lines" if excluded else "", kept


def unpulled_platforms(scope: Scope | None, adding: list[scoping.Entry] = ()) -> list[str]:
    """Configured platforms the scope file (with `adding` appended) has no include line for."""
    return scoping.unpulled(scope, [s for s in ("gh", "ado") if org(s)], adding)


def warn_unpulled(
    scope: Scope | None, adding: list[scoping.Entry] = (), would: bool = False
) -> None:
    """⚠️ Say when the scope file leaves a configured platform with no include line at all
    (`would`: it isn't written yet, as on a dry run)."""
    path = scope.path if scope else config.repos_file()
    has, are = ("would have", "would be") if would else ("has", "are")
    for src in unpulled_platforms(scope, adding):
        err.print(
            f"⚠️ 📚 {path} {has} no line that can match {SOURCE_EMOJI[src]} {src} repos, so none"
            f" {are} pulled; add a line `{src}:*/*` to keep them all",
            soft_wrap=True,
        )


def scope_header(since: str | None) -> str:
    when = f"since {since}" if since else "since the backfill start"
    return f"added by devperf repos scope --from-roster on {date.today()} (PRs {when})"


def _from_roster(conn, source: Source, since: str | None, dry_run: bool) -> None:
    found, failed = roster_repos(conn, source, since)
    path = config.repos_file()
    current = load_scope()
    add, skipped, kept = preview_additions(found, current)
    if dry_run:
        console.print(
            f"💡 📚 dry run: would add {len(add)} repos to {path}{skipped}", soft_wrap=True
        )
    elif add:
        scoping.append(path, add, scope_header(since))
        console.print(
            f"✅ 📚 added {len(add)} repos to {path} ({kept} already in scope{skipped})"
            " · review it; the next backfill or sync pulls new repos from the backfill start",
            soft_wrap=True,
        )
    else:
        console.print(
            f"✅ 📚 nothing to add to {path} ({kept} already in scope{skipped})", soft_wrap=True
        )
    warn_unpulled(current, add, would=dry_run)
    if failed:
        raise typer.Exit(code=1)


@app.command("scope")
def scope_cmd(
    from_roster: Annotated[
        bool,
        typer.Option(
            "--from-roster",
            help="Add repos where roster people opened, reviewed or committed to PRs.",
        ),
    ] = False,
    since: Annotated[
        str | None,
        typer.Option(
            metavar="DATE", help="With --from-roster: PRs since (default: earliest backfill)."
        ),
    ] = None,
    source: Annotated[Source, typer.Option(help="With --from-roster: which platform.")] = (
        Source.all
    ),
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="With --from-roster: print, don't write.")
    ] = False,
) -> None:
    """Show the repo scope file, or add the repos roster people work in (--from-roster)."""
    if since is not None:
        _date(since, "--since")
    if not from_roster:
        if since or dry_run or source != Source.all:
            err.print("❌ --since, --source and --dry-run go with --from-roster")
            raise typer.Exit(code=2)
        conn = open_db()
        current = load_scope()
        console.print(scope_line(conn, current), soft_wrap=True)
        if current:
            console.print(
                f"   {len(current.includes)} include · {len(current.excludes)} exclude lines"
            )
        warn_unpulled(current)
        return
    _from_roster(open_db(), source, since, dry_run)
