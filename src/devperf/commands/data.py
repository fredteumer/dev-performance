import json
import os
import sqlite3
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer
from rich.console import Group
from rich.live import Live
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeElapsedColumn
from rich.table import Table
from rich.text import Text

from devperf import config, db, roster
from devperf.commands.repos import discover_source, load_scope, refuse_empty, warn_unmatched
from devperf.http import HttpError
from devperf.ingest import ado as ado_ingest
from devperf.ingest import calendar as cal
from devperf.ingest import gh as gh_ingest
from devperf.ingest.common import (
    Identities,
    get_watermark,
    iso_start,
    link_reverts,
    raw_sink,
    set_watermark,
)
from devperf.scope import Scope
from devperf.sources import ado, github, outlook
from devperf.ui import Source, console, drawer, err, open_db, sources

app = drawer("🔁 Pull activity from 🐙 GitHub and 🔷 ADO into the database (idempotent).")

SYNC_OVERLAP = timedelta(minutes=10)
ADO_WORKERS = 12
SinceFor = Callable[[str, str], str]  # (scope, entity) → ISO timestamp
EMOJI = {"gh": "🐙", "ado": "🔷"}


def _repos(conn, src: str, repo: str | None, scope: Scope | None = None) -> list:
    """Non-deleted repos to pull: `--repo` if given, and 📚 only those the scope file matches."""
    rows = conn.execute(
        """
        SELECT id, full_name, project, external_id, default_branch, pushed_at
        FROM v_repo_current
        WHERE source = :src AND state != 'deleted'
          AND (:repo IS NULL OR full_name = :repo COLLATE NOCASE OR name = :repo COLLATE NOCASE)
        ORDER BY full_name COLLATE NOCASE
        """,
        {"src": src, "repo": repo},
    ).fetchall()
    return [r for r in rows if scope.match(src, r["full_name"])] if scope else rows


def _moved_since(pr: dict, since: str) -> bool:
    """What `ado.list_prs` lists, for one repo's own `since`: created or closed since, or open."""
    if pr.get("status") == "active":
        return True
    return any((pr.get(k) or "")[:19] >= since[:19] for k in ("creationDate", "closedDate"))


def landing_branches(conn, repo_id: int, default_branch: str | None) -> list[str]:
    """Where work lands: the default branch plus every branch merged PRs targeted (dev, prod…)."""
    rows = conn.execute(
        "SELECT base_ref, COUNT(*) n FROM pull_requests WHERE repo_id = ? AND state = 'merged' "
        "AND base_ref IS NOT NULL GROUP BY 1 ORDER BY n DESC",
        (repo_id,),
    ).fetchall()
    branches = [default_branch] if default_branch else []
    return branches + [r["base_ref"] for r in rows if r["base_ref"] not in branches]


class _LineProgress:
    """Plain-line stand-in for rich Progress when stdout isn't a terminal (pipes, logs, CI)."""

    EVERY = 15.0

    def __init__(self) -> None:
        self.console = console
        self.tasks: dict[int, dict] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def _say(self, t: dict) -> None:
        of = f"/{t['total']}" if t["total"] else ""
        stamp = datetime.now().strftime("%H:%M:%S")
        console.print(f"{stamp} {t['desc']} {t['done']}{of}", soft_wrap=True)
        t["said"] = time.monotonic()

    def add_task(self, desc: str, total: int | None = None) -> int:
        tid = len(self.tasks)
        self.tasks[tid] = {"desc": desc, "total": total, "done": 0, "said": 0.0}
        self._say(self.tasks[tid])
        return tid

    def update(self, tid: int, description=None, total=None, completed=None) -> None:
        t = self.tasks[tid]
        t["total"] = total if total is not None else t["total"]
        t["done"] = completed if completed is not None else t["done"]
        if description and description != t["desc"]:
            t["desc"] = description
            self._say(t)

    def advance(self, tid: int, n: int = 1) -> None:
        t = self.tasks[tid]
        t["done"] += n
        if time.monotonic() - t["said"] >= self.EVERY:
            self._say(t)

    def remove_task(self, tid: int) -> None:
        self.tasks.pop(tid, None)


def _progress() -> Progress | _LineProgress:
    if not console.is_terminal:
        return _LineProgress()
    return Progress(
        TextColumn("{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    )


def _checkpoint(conn, run_id: int, scope: str, n: dict, saved: dict, status="running") -> None:
    """Commit the pulled rows together with the scope's counts; `saved` keeps the committed
    counts, which is what a failed scope records after its rollback."""
    db.scope_progress(conn, run_id, scope, n, status)
    conn.commit()
    saved.clear()
    saved.update(n)


def _scope_failed(conn, run_id: int, scope: str, saved: dict, e: Exception) -> None:
    conn.rollback()
    db.scope_progress(conn, run_id, scope, saved | {"error": str(e)[:200]}, "failed")
    conn.commit()


def _pull_gh(conn, rows: list, since_for: SinceFor, run_id: int, scoped: bool):
    c = github.client()
    ids = Identities(conn, "gh")
    started = db.utcnow()
    totals = {"repos": 0, "prs": 0, "issues": 0, "commits": 0, "truncated": 0}
    errors: list[str] = []
    progress = _progress()
    db.plan_scopes(conn, run_id, [r["full_name"] for r in rows])
    with progress:
        task = progress.add_task("🐙", total=len(rows))
        for r in rows:
            full = r["full_name"]
            progress.update(task, description=f"🐙 {full}")
            sink = raw_sink("gh", full, run_id)
            n = {"prs": 0, "issues": 0, "commits": 0, "truncated": 0}
            saved: dict = {}
            _checkpoint(conn, run_id, full, n, saved)
            try:
                for node in github.iter_prs(c, full, since_for(full, "pulls"), sink):
                    n["truncated"] += gh_ingest.store_pr(conn, ids, r["id"], node)["truncated"]
                    n["prs"] += 1
                link_reverts(conn, [r["id"]])
                set_watermark(conn, "gh", full, "pulls", started)
                _checkpoint(conn, run_id, full, n, saved)
                for node in github.iter_issues(c, full, since_for(full, "issues"), sink):
                    gh_ingest.store_issue(conn, ids, r["id"], full, node)
                    n["issues"] += 1
                set_watermark(conn, "gh", full, "issues", started)
                _checkpoint(conn, run_id, full, n, saved)
                branches = landing_branches(conn, r["id"], r["default_branch"])
                commits = github.iter_commits(c, full, since_for(full, "commits"), branches, sink)
                for node in commits:
                    gh_ingest.store_commit(conn, ids, r["id"], node)
                    n["commits"] += 1
                set_watermark(conn, "gh", full, "commits", started)
                _checkpoint(conn, run_id, full, n, saved, "ok")
            except HttpError as e:
                _scope_failed(conn, run_id, full, saved, e)
                errors.append(f"{full}: {e}")
                progress.console.print(f"❌ 🐙 {full}: {e}")
            warn = f" · ⚠️ {n['truncated']} truncated" if n["truncated"] else ""
            progress.console.print(
                f"🐙 {full:<48} 🔀 {n['prs']:>4} PRs · 📋 {n['issues']:>4} issues · "
                f"{n['commits']:>5} commits{warn}"
            )
            for k, v in n.items():
                totals[k] += v
            totals["repos"] += 1
            progress.advance(task)
    return totals, errors


def _unattributed_removals(conn, project: str) -> list[int]:
    rows = conn.execute(
        "SELECT number FROM work_items WHERE source = 'ado' AND project = ?"
        " AND state_category = 'removed' AND closed_by_id IS NULL",
        (project,),
    )
    return [r[0] for r in rows]


def fetch_pr(
    c, project: str, pr: dict
) -> tuple[dict, list | None, list, list | None, list | None, list[str]]:
    """A PR's threads, work item ids, and (once completed) policy evaluations and own commits,
    plus errors.

    Threads failing (or own commits failing on a squash merge) skips the PR (threads None + an
    error), so its stored squash commits aren't replaced by none. Policies failing — or commits
    failing on a non-squash completed PR — only reports: the PR is stored with None for that
    piece, keeping what was stored before. Open and abandoned PRs skip both."""
    n = pr["pullRequestId"]
    squash = ado_ingest.merge_strategy(pr) == "squash"
    try:
        threads, links = ado.pr_detail(c, project, pr)
        # 🌿 a squash merge's own commits are credited instead of the squash commit
        commits: list | None = ado.pr_commits(c, project, pr) if squash else None
    except HttpError as e:
        return pr, None, [], None, None, [f"{project} PR {n}: {e}"]
    if pr["status"] != "completed":
        return pr, threads, links, None, None, []
    errs: list[str] = []
    if not squash:
        try:
            commits = ado.pr_commits(c, project, pr)
        except HttpError as e:
            errs.append(f"{project} PR {n} commits: {e}")
    try:
        policies = ado.pr_policies(c, project, pr)
    except HttpError as e:
        policies = None
        errs.append(f"{project} PR {n} policies: {e}")
    return pr, threads, links, policies, commits, errs


def _pull_ado(conn, rows: list, since_for: SinceFor, run_id: int, scoped: bool):
    """Per project: PRs (+ threads, policies, work item links), PR pipeline runs, landed commits,
    work items."""
    c = ado.client()
    ids = Identities(conn, "ado")
    categories = ado.StateCategories(c)
    started = db.utcnow()
    totals = {
        "projects": 0,
        "repos": len(rows),
        "prs": 0,
        "builds": 0,
        "work_items": 0,
        "commits": 0,
    }
    errors: list[str] = []
    by_project: dict[str, list] = defaultdict(list)
    for r in rows:
        by_project[r["project"]].append(r)

    progress = _progress()
    db.plan_scopes(conn, run_id, list(by_project))
    with progress, ThreadPoolExecutor(max_workers=ADO_WORKERS) as pool:
        for project, repos_ in by_project.items():
            sink = raw_sink("ado", project, run_id)
            by_ext = {r["external_id"]: r for r in repos_}
            n = {"prs": 0, "builds": 0, "work_items": 0, "commits": 0}
            saved: dict = {}
            _checkpoint(conn, run_id, project, n, saved)
            task = progress.add_task(f"🔷 {project} · listing PRs", total=None)
            try:
                # 🔁 PRs and PR pipeline runs are listed per project but tracked per repo, so a
                # repo new to the scope is pulled from the earliest backfill date while the rest
                # of its project only re-reads what moved since their own watermark.
                pr_since = {r["external_id"]: since_for(r["full_name"], "pulls") for r in repos_}
                prs = [
                    p
                    for p in ado.list_prs(c, project, min(pr_since.values()), sink)
                    if p["repository"]["id"] in by_ext
                    and _moved_since(p, pr_since[p["repository"]["id"]])
                ]
                progress.update(task, description=f"🔷 {project} · 🔀 PRs", total=len(prs))
                batch: list[dict] = []
                fetched = pool.map(fetch_pr, [c] * len(prs), [project] * len(prs), prs)
                for pr, threads, links, policies, commits, errs in fetched:
                    progress.advance(task)
                    errors += errs
                    if threads is None:
                        continue
                    repo_id = by_ext[pr["repository"]["id"]]["id"]
                    ado_ingest.store_pr(
                        conn, ids, repo_id, pr, threads, links, policies, commits=commits
                    )
                    batch.append(
                        {
                            "pr": pr,
                            "threads": threads,
                            "work_items": links,
                            "policies": policies,
                            "commits": commits,
                        }
                    )
                    n["prs"] += 1
                    if len(batch) == 250:
                        sink(f"pr-detail-{pr['pullRequestId']}", batch)
                        _checkpoint(conn, run_id, project, n, saved)
                        batch = []
                if batch:
                    sink(f"pr-detail-{batch[-1]['pr']['pullRequestId']}", batch)
                link_reverts(conn, [r["id"] for r in repos_])
                if not scoped:
                    for r in repos_:
                        set_watermark(conn, "ado", r["full_name"], "pulls", started)
                _checkpoint(conn, run_id, project, n, saved)

                progress.update(task, description=f"🔷 {project} · ⏱️ PR pipelines", total=None)
                try:
                    since = min(since_for(r["full_name"], "builds") for r in repos_)
                    for build in ado.list_pr_builds(c, project, since, sink):
                        target = ado_ingest.build_pr(build)
                        if target and target[0] in by_ext:
                            ado_ingest.store_build(conn, by_ext[target[0]]["id"], target[1], build)
                            n["builds"] += 1
                    if not scoped:
                        for r in repos_:
                            set_watermark(conn, "ado", r["full_name"], "builds", started)
                except HttpError as e:
                    if e.status != 404:  # 404 = Pipelines turned off in this project
                        errors.append(f"{project} pipelines: {e}")
                _checkpoint(conn, run_id, project, n, saved)

                progress.update(task, description=f"🔷 {project} · commits", total=None)
                for r in repos_:
                    since = since_for(r["full_name"], "commits")
                    if (r["pushed_at"] or "") < since:
                        continue  # nothing pushed in the window
                    branches = landing_branches(conn, r["id"], r["default_branch"])
                    commits = ado.list_commits(c, project, r["external_id"], branches, since, sink)
                    for commit in commits:
                        ado_ingest.store_commit(conn, ids, r["id"], commit)
                        n["commits"] += 1
                    set_watermark(conn, "ado", r["full_name"], "commits", started)
                # A --repo pull ends here; otherwise work items are the last phase.
                _checkpoint(conn, run_id, project, n, saved, "ok" if scoped else "running")

                if not scoped:
                    progress.update(task, description=f"🔷 {project} · 📋 work items")
                    wids = ado.work_item_ids(c, project, since_for(project, "work_items"))
                    # Removed items with no known remover are re-read until one is found.
                    wids = sorted({*wids, *_unattributed_removals(conn, project)})
                    progress.update(task, total=len(wids), completed=0)
                    for item in ado.work_items(c, wids, sink):
                        f = item["fields"]
                        cat = categories(
                            project, f.get("System.WorkItemType", ""), f.get("System.State", "")
                        )
                        changes = None
                        if cat == "removed" and not f.get("Microsoft.VSTS.Common.ClosedBy"):
                            try:
                                changes = ado.state_changes(c, item["id"], sink)
                            except HttpError as e:
                                errors.append(f"{project} work item {item['id']} updates: {e}")
                        ado_ingest.store_work_item(conn, ids, item, cat, changes)
                        n["work_items"] += 1
                        progress.advance(task)
                    set_watermark(conn, "ado", project, "work_items", started)
                    _checkpoint(conn, run_id, project, n, saved, "ok")
            except HttpError as e:
                _scope_failed(conn, run_id, project, saved, e)
                errors.append(f"{project}: {e}")
                progress.console.print(f"❌ 🔷 {project}: {e}")
            progress.remove_task(task)
            progress.console.print(
                f"🔷 {project:<36} 🔀 {n['prs']:>5} PRs · ⏱️ {n['builds']:>5} runs · "
                f"📋 {n['work_items']:>5} items · {n['commits']:>5} commits"
            )
            for k, v in n.items():
                totals[k] += v
            totals["projects"] += 1
    linked = ado_ingest.link_commit_authors(conn)
    conn.commit()
    totals["commit_authors_linked"] = linked
    return totals, errors


PULLERS = {"gh": _pull_gh, "ado": _pull_ado}


def last_backfill_since(conn, src: str) -> tuple[str, str]:
    """The --since of the last successful full backfill for `src`, else the configured default."""
    row = conn.execute(
        "SELECT since FROM sync_runs WHERE source = ? AND kind = 'backfill' AND status = 'ok' "
        "AND scope IS NULL AND since IS NOT NULL ORDER BY id DESC LIMIT 1",
        (src,),
    ).fetchone()
    if row:
        return row[0], "last backfill"
    return config.get("backfill_since"), "default"


# 🔷 ADO PR and PR-pipeline watermarks are per repo. They used to be per project, set only by
# pulls that covered every repo in it, so a repo without its own mark still uses its project's
# when the project has no per-repo marks yet (nothing pulled since the change), or when the repo
# has pulled data (it was covered then, left the scope, and is back).
ADO_REPO_ENTITIES = ("pulls", "builds")


def _project_mark(conn, full_name: str, entity: str) -> str | None:
    project = full_name.split("/", 1)[0]
    per_repo = conn.execute(
        "SELECT 1 FROM watermarks WHERE source = 'ado' AND entity = ?"
        " AND substr(scope, 1, length(?) + 1) = ? || '/' LIMIT 1",
        (entity, project, project),
    ).fetchone()
    pulled = conn.execute(
        "SELECT 1 FROM repos r WHERE r.source = 'ado' AND r.full_name = ? AND ("
        " EXISTS (SELECT 1 FROM pull_requests WHERE repo_id = r.id)"
        " OR EXISTS (SELECT 1 FROM pr_builds WHERE repo_id = r.id)"
        " OR EXISTS (SELECT 1 FROM commits WHERE repo_id = r.id))",
        (full_name,),
    ).fetchone()
    return get_watermark(conn, "ado", project, entity) if pulled or not per_repo else None


def earliest_backfill_since(conn, src: str) -> str:
    """The earliest --since of any successful full backfill for `src`, else the configured
    default. Where a never-pulled repo starts, so a narrow `backfill --since` doesn't cut the
    history of repos added to the scope later."""
    row = conn.execute(
        "SELECT MIN(since) FROM sync_runs WHERE source = ? AND kind = 'backfill' AND status = 'ok'"
        " AND scope IS NULL AND since IS NOT NULL",
        (src,),
    ).fetchone()
    return row[0] or config.get("backfill_since")


def _sync_since(conn, src: str) -> SinceFor:
    fallback = iso_start(earliest_backfill_since(conn, src))

    def since_for(scope: str, entity: str) -> str:
        mark = get_watermark(conn, src, scope, entity)
        if not mark and src == "ado" and entity in ADO_REPO_ENTITIES and "/" in scope:
            mark = _project_mark(conn, scope, entity)
        if not mark:
            return fallback
        moment = datetime.fromisoformat(mark.replace("Z", "+00:00")) - SYNC_OVERLAP
        return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    return since_for


def _summary(src: str, kind: str, totals: dict, errors: list[str]) -> None:
    emoji = EMOJI[src]
    where = (
        f"{totals['repos']} repos"
        if src == "gh"
        else f"{totals['projects']} projects / {totals['repos']} repos"
    )
    items = totals.get("issues", totals.get("work_items", 0))
    console.print(
        f"{'❌' if errors else '✅'} {emoji} {kind}: {totals['prs']} PRs · {items} "
        f"{'issues' if src == 'gh' else 'work items'} · {totals['commits']} commits"
        + (f" · {totals['builds']} PR pipeline runs" if "builds" in totals else "")
        + f" across {where}"
        + (f" · {len(errors)} errors" if errors else "")
    )
    for e in errors[:10]:
        err.print(f"   ❌ {e[:200]}")
    if len(errors) > 10:
        err.print(f"   … {len(errors) - 10} more in `devperf data status`")
    if totals.get("truncated"):
        console.print(
            f"⚠️ {totals['truncated']} PR collections hit a page cap (reviews > 50, "
            "comments > 100 or review comments > 50); counts there are lower bounds"
        )
    if "commit_authors_linked" in totals:
        console.print(f"👥 linked {totals['commit_authors_linked']} commit emails to ADO accounts")


def _run(source: Source, repo: str | None, kind: str, since: str | None) -> None:
    conn = open_db()
    failed = False
    scope = load_scope()
    refuse_empty(scope)
    listed: dict[str, list[str] | None] = {}
    for src in sources(source):
        emoji = EMOJI[src]
        listed[src] = discover_source(conn, src, date.today(), scope)
        if listed[src] is None:
            failed = True
            continue
        rows = _repos(conn, src, repo, scope)
        if not rows and scope and repo is None:
            console.print(f"⚠️ 📚 {emoji} no {src} repo matches {scope.path}: skipped")
            continue
        if not rows:
            where = f" in scope ({scope.path})" if scope else ""
            err.print(f"⚠️ no {src} repos match {repo!r}{where}")
            failed = True
            continue
        in_scope = f" in scope ({scope.path.name})" if scope else ""
        if kind == "backfill":
            day, why = (since, "--since") if since else last_backfill_since(conn, src)
            since_for: SinceFor = lambda *_, d=day: iso_start(d)  # noqa: E731
            console.print(f"🚀 🔁 backfill {emoji} {len(rows)} repos{in_scope} since {day} ({why})")
        else:
            day = None
            since_for = _sync_since(conn, src)
            console.print(f"🚀 🔁 sync {emoji} {len(rows)} repos{in_scope} from their watermarks")
        run_id = db.start_run(conn, src, kind, since=day, scope=repo)
        try:
            totals, errors = PULLERS[src](conn, rows, since_for, run_id, repo is not None)
        except BaseException as e:
            conn.rollback()
            db.finish_run(conn, run_id, "failed", {"crash": f"{type(e).__name__}: {e}"})
            raise
        db.finish_run(conn, run_id, "failed" if errors else "ok", {**totals, "errors": errors})
        _summary(src, kind, totals, errors)
        failed |= bool(errors)
    if scope:
        warn_unmatched(scope, listed)
    if failed:
        raise typer.Exit(code=1)


@app.command()
def backfill(
    since: Annotated[
        str | None,
        typer.Option(
            metavar="DATE", help="Pull from this date (default: the last full backfill's date)."
        ),
    ] = None,
    source: Annotated[Source, typer.Option(help="Which platform to pull.")] = Source.all,
    repo: Annotated[str | None, typer.Option(help="Only this repo.")] = None,
) -> None:
    """Full pull of PRs (+ timelines, reviews, comments), issues/work items and commits."""
    if since is not None:
        try:
            date.fromisoformat(since)
        except ValueError:
            err.print(f"❌ --since expects YYYY-MM-DD, got {since!r}")
            raise typer.Exit(code=2) from None
    _run(source, repo, "backfill", since)


@app.command()
def sync(
    source: Annotated[Source, typer.Option(help="Which platform to pull.")] = Source.all,
    repo: Annotated[str | None, typer.Option(help="Only this repo.")] = None,
) -> None:
    """Incremental pull from each repo's watermark (falls back to the earliest backfill date)."""
    _run(source, repo, "sync", None)


@app.command()
def calendar(
    logs: Annotated[
        str | None,
        typer.Option(
            metavar="DIR", help="Outlook's Osa log folder (default: the outlook_logs setting)."
        ),
    ] = None,
) -> None:
    """🌴 Import free/busy (teammates) and your own calendar from Outlook for Mac's local logs."""
    root = Path(logs).expanduser() if logs else config.outlook_logs()
    try:
        next(root.iterdir(), None)
    except FileNotFoundError:
        if logs or config.resolve("outlook_logs").source != "default":  # chosen: a typo
            err.print(f"❌ 🌴 no such folder: {root}")
            raise typer.Exit(code=1) from None
        # The built-in default is missing: no Outlook for Mac (Linux, or a Mac without it).
        console.print(f"⚠️ 🌴 no Outlook for Mac logs at {root}: calendar import skipped")
        return
    except OSError as e:
        err.print(f"❌ 🌴 can't read {root}: {e.strerror}")
        who = "this terminal" if sys.stdin.isatty() else os.path.realpath(sys.executable)
        err.print(f"   💡 grant {who} Full Disk Access (System Settings → Privacy & Security)")
        raise typer.Exit(code=1) from None
    conn = open_db()
    console.print(f"🚀 🌴 reading Outlook free/busy from {root}")
    run_id = db.start_run(conn, "outlook", "calendar")
    n = {"responses": 0, "windows": 0, "owners": 0, "events": 0}
    try:
        for a in outlook.iter_appointments(root):  # first, so GetSchedule skips synced owners
            n["events"] += cal.store_event(conn, a)
        fetches = []
        for s in outlook.iter_schedules(root):
            n["responses"] += 1
            n["windows"] += cal.store(conn, s)
            fetches.append((s.fetched_at, s.token))
        cal.match_adds(conn, outlook.iter_calendar_adds(root), fetches)
        n["synced_blocks"] = cal.rebuild_synced(conn)
        days = cal.rebuild_days(conn)
        conn.commit()
    except BaseException as e:
        conn.rollback()
        db.finish_run(conn, run_id, "failed", {"crash": f"{type(e).__name__}: {e}"})
        raise
    owners = cal.owners(conn)
    unlinked = [o for o in owners if not o["handle"]]
    n |= {"owners": len(owners), "unlinked": len(unlinked), "days": days}
    db.finish_run(conn, run_id, "ok", n)
    console.print(
        f"✅ 🌴 {n['responses']} responses · {n['windows']} new/updated windows · "
        f"{n['events']} new/updated events from your calendar's sync · "
        f"{len(owners)} calendars ({len(unlinked)} unlinked) · {days} working days"
    )
    if new := cal.newest_unlinked(conn):
        console.print(
            f"💡 🌴 calendar {new['token'][:8]} added {new['added_at'][:16]}Z isn't linked:"
            " devperf roster link-calendar HANDLE"
        )
    elif unlinked:
        console.print(
            "💡 see who's who: devperf roster calendars"
            " · then devperf roster link-calendar HANDLE ID"
        )


class CalFmt(StrEnum):
    csv = "csv"
    ics = "ics"


@app.command("export-calendar")
def export_calendar(
    handle: Annotated[str, typer.Argument(help="Whose calendar (roster handle).")],
    start: Annotated[
        str | None,
        typer.Option("--from", metavar="YYYY-MM-DD", help="First day (default: today)."),
    ] = None,
    days: Annotated[int, typer.Option(help="How many days from --from.")] = 90,
    fmt: Annotated[CalFmt, typer.Option("--format", help="csv, or ics to import elsewhere.")] = (
        CalFmt.csv
    ),
    out: Annotated[
        Path | None, typer.Option(metavar="FILE", help="Write here instead of stdout.")
    ] = None,
) -> None:
    """🌴 Export one person's imported free/busy blocks for a date range (times + show-as only)."""
    conn = open_db()
    try:
        pid = roster.person_id(conn, handle)
        first = date.fromisoformat(roster.check_date(start)) if start else date.today()
    except ValueError as e:  # RosterError, or a well-formed but impossible date
        err.print(f"❌ {e}")
        raise typer.Exit(code=1) from None
    if not conn.execute("SELECT 1 FROM calendar_owners WHERE person_id = ?", (pid,)).fetchone():
        err.print(
            f"❌ 🌴 {handle} has no linked calendar — devperf roster calendars / link-calendar"
        )
        raise typer.Exit(code=1)
    zone = ZoneInfo(config.get("work_tz"))
    lo = datetime.combine(first, datetime.min.time(), zone).astimezone(UTC)
    hi = datetime.combine(first + timedelta(days=days), datetime.min.time(), zone).astimezone(UTC)
    rows, gaps = cal.export(conn, pid, lo, hi)

    def write(f) -> None:
        if fmt is CalFmt.ics:
            cal.write_ics(rows, f, handle)
        else:
            cal.write_csv(rows, f)

    if out:
        with out.expanduser().open("w", newline="") as f:
            write(f)
    else:
        write(sys.stdout)
    last = first + timedelta(days=days - 1)
    err.print(
        f"✅ 🌴 {len(rows)} blocks for {handle}, {first} → {last}" + (f" → {out}" if out else "")
    )
    for a, b in gaps:
        a, b = a.astimezone(zone).date(), (b.astimezone(zone) - timedelta(seconds=1)).date()
        err.print(
            f"⚠️ 🌴 no data {a} → {b}: Outlook hasn't fetched it (see docs/outlook-calendar.md)"
        )


def _count_row(table: Table, conn, name: str, sql: str) -> None:
    by = dict(conn.execute(sql).fetchall())
    table.add_row(name, str(by.get("gh", 0)), str(by.get("ado", 0)))


@app.command()
def status() -> None:
    """Show row counts, recent runs and watermarks per source."""
    conn = open_db()
    counts = Table(title="🗄️ rows", title_justify="left", box=None)
    for col in ("table", "🐙 gh", "🔷 ado"):
        counts.add_column(col, justify="right" if col != "table" else "left")
    for table in ("repos", "identities", "pull_requests", "commits", "work_items", "pr_builds"):
        _count_row(counts, conn, table, f"SELECT source, COUNT(*) FROM {table} GROUP BY source")
    for table in ("pr_events", "reviews", "pr_comments", "pr_links", "pr_policies"):
        _count_row(
            counts,
            conn,
            table,
            f"SELECT p.source, COUNT(*) FROM {table} t "
            "JOIN pull_requests p ON p.id = t.pr_id GROUP BY p.source",
        )
    console.print(counts)

    runs = Table(title="🔁 recent runs", title_justify="left", box=None)
    for col in ("source", "kind", "since · scope", "started", "status", "detail"):
        runs.add_column(col)
    for r in conn.execute(
        "SELECT source, kind, since, scope, started_at, status, detail FROM sync_runs "
        "ORDER BY id DESC LIMIT 8"
    ):
        style = {"ok": "green", "failed": "red"}.get(r["status"], "yellow")
        runs.add_row(
            r["source"],
            r["kind"],
            " · ".join(x for x in (r["since"], r["scope"]) if x),
            r["started_at"],
            f"[{style}]{r['status']}[/]",
            f"[dim]{(r['detail'] or '')[:90]}[/]",
        )
    console.print(runs)

    marks = Table(title="⏱️ watermarks", title_justify="left", box=None)
    for col in ("source", "entity", "scopes", "oldest", "newest"):
        marks.add_column(col)
    for r in conn.execute(
        "SELECT source, entity, COUNT(*) n, MIN(value) lo, MAX(value) hi FROM watermarks "
        "GROUP BY 1, 2 ORDER BY 1, 2"
    ):
        marks.add_row(r["source"], r["entity"], str(r["n"]), r["lo"], r["hi"])
    console.print(marks)


SCOPE_NOUN = {"gh": "repos", "ado": "projects"}
COUNT_COLS = {  # detail key → column header, per source
    "gh": {"prs": "🔀 PRs", "issues": "📋 issues", "commits": "commits"},
    "ado": {"prs": "🔀 PRs", "builds": "⏱️ runs", "work_items": "📋 items", "commits": "commits"},
}
RECENT_SCOPES = 10
STALE_AFTER = timedelta(hours=2)  # an open run silent this long has likely lost its process
LOCK_RETRIES = 3


def _at(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _since(iso: str | None, now: datetime) -> str:
    """'4m 05s' from an ISO-8601 UTC timestamp to now."""
    if not iso:
        return ""
    secs = int((now - _at(iso)).total_seconds())
    h, rest = divmod(max(secs, 0), 3600)
    m, s = divmod(rest, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s" if m else f"{s}s"


def _detail(text: str | None) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _load_run(conn, r, has_scopes: bool, now: datetime) -> dict:
    scopes = []
    if has_scopes:
        scopes = [
            dict(s) | {"counts": _detail(s["detail"])}
            for s in conn.execute(
                "SELECT scope, status, started_at, finished_at, updated_at, detail"
                " FROM sync_run_scopes WHERE run_id = ?"
                " ORDER BY status != 'running', status != 'failed',"
                " finished_at DESC, rowid DESC",
                (r["id"],),
            )
        ]
    totals: dict[str, int] = defaultdict(int)
    for s in scopes:
        for k, v in s["counts"].items():
            if isinstance(v, int):
                totals[k] += v
    if not scopes:
        totals.update((k, v) for k, v in _detail(r["detail"]).items() if isinstance(v, int))
    last = max([s["updated_at"] or "" for s in scopes] + [r["started_at"]])
    open_ = r["status"] == "running"
    stale = open_ and now - _at(last) > STALE_AFTER
    return dict(r) | {
        "running": open_ and not stale,
        "stale": stale,
        "last_update": last,
        "scopes_table": has_scopes,
        "scopes": scopes,
        "totals": dict(totals),
    }


def progress_snapshot(conn, now: datetime | None = None) -> list[dict]:
    """🔁 Open `sync_runs` rows with their scopes, plus each source's last finished pull when
    none of them is live.

    Each run: the row's fields, `running` (open and updated within `STALE_AFTER`), `stale` (open
    but silent longer than that: its process is likely gone), `last_update`, `scopes_table`
    (False on a database that predates 0015), `scopes` (sync_run_scopes rows with parsed
    `counts`) and `totals` (summed over scopes; the run's own detail when it has no scope rows).
    Reads in one transaction so the counts are one consistent snapshot, and never writes."""
    now = now or datetime.now(UTC)
    conn.execute("BEGIN")
    try:
        has_scopes = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sync_run_scopes'"
            ).fetchone()
        )
        open_runs = [
            _load_run(conn, r, has_scopes, now)
            for r in conn.execute("SELECT * FROM sync_runs WHERE status = 'running' ORDER BY id")
        ]
        if any(r["running"] for r in open_runs):
            return open_runs
        last = conn.execute(
            "SELECT * FROM sync_runs WHERE id IN (SELECT MAX(id) FROM sync_runs"
            " WHERE kind IN ('backfill', 'sync') AND status != 'running' GROUP BY source)"
            " ORDER BY id"
        ).fetchall()
        return [_load_run(conn, r, has_scopes, now) for r in last] + open_runs
    finally:
        conn.rollback()


def _counts_line(src: str, counts: dict) -> str:
    cols = COUNT_COLS.get(src, {})
    if not counts:
        return ""  # nothing recorded, rather than a row of zeros
    # A count a run didn't record (🔷 runs before PR pipelines were pulled) is left out, not 0.
    return " · ".join(f"{counts[k]:,} {label}" for k, label in cols.items() if k in counts)


def _run_view(run: dict, show_all: bool, now: datetime) -> Group:
    src = run["source"]
    cols = COUNT_COLS.get(src, {})
    noun = SCOPE_NOUN.get(src, "scopes")
    scopes = run["scopes"]
    by_status: dict[str, list] = defaultdict(list)
    for s in scopes:
        by_status[s["status"]].append(s)
    done = len(by_status["ok"]) + len(by_status["failed"])

    style = {"ok": "green", "failed": "red"}.get(run["status"], "yellow")
    label = run["status"]
    what = run["kind"] + (f" since {run['since']}" if run["since"] else "")
    what += f" --repo {run['scope']}" if run["scope"] else ""
    if run["running"] or run["stale"]:
        if run["stale"]:
            style, label = "red", "stale (process likely gone)"
        last = run["last_update"]
        when = f"for {_since(run['started_at'], now)} · last update {_since(last, now)} ago"
    else:
        end = _at(run["finished_at"] or run["started_at"])
        when = f"at {run['finished_at']} · took {_since(run['started_at'], end)}"
    lines = [f"{EMOJI.get(src, '🔁')} [bold]{src}[/] {what} · [{style}]{label}[/] {when}"]
    counts = _counts_line(src, run["totals"])
    if scopes:
        fail = f" · [red]{len(by_status['failed'])} failed[/]" if by_status["failed"] else ""
        lines.append(
            f"   {done}/{len(scopes)} {noun} done{fail}" + (f" · {counts}" if counts else "")
        )
    elif counts:
        lines.append(f"   {counts}")
    if not scopes and (run["running"] or run["stale"]) and run["kind"] in ("backfill", "sync"):
        why = "for this run" if run["scopes_table"] else "(the database predates it)"
        lines.append(f"   [dim]per-scope progress not recorded {why}[/]")
    parts: list = [Text.from_markup("\n".join(lines))]

    ok = by_status["ok"] if show_all else by_status["ok"][:RECENT_SCOPES]
    shown = by_status["running"] + by_status["failed"] + ok
    if shown:
        table = Table(box=None, padding=(0, 2))
        for col in (noun.removesuffix("s"), "status", *cols.values(), "time"):
            table.add_column(
                col, justify="left" if col in (noun.removesuffix("s"), "status") else "right"
            )
        for s in shown:
            st = {"ok": "green", "failed": "red"}.get(s["status"], "yellow")
            end = _at(s["finished_at"]) if s["finished_at"] else now
            table.add_row(
                s["scope"],
                f"[{st}]{s['status']}[/]",
                *(f"{s['counts'].get(k, 0):,}" for k in cols),
                _since(s["started_at"], end),
            )
        parts.append(table)
    more = []
    if hidden := len(by_status["ok"]) - len(ok):
        more.append(f"{hidden} more done (--all lists them)")
    if by_status["pending"] and run["running"]:
        more.append(f"{len(by_status['pending'])} pending")
    elif not run["running"] and (by_status["pending"] or by_status["running"]):
        more.append(f"{len(by_status['pending']) + len(by_status['running'])} never finished")
    if more:
        parts.append(Text("   … " + " · ".join(more), style="dim"))
    return Group(*parts)


LOCKED = "⚠️ 🗄️ the database is locked by another process"


def _db_problem(e: sqlite3.DatabaseError, path: Path) -> str | None:
    """A plain message for databases a read-only connection can't use; None if unexpected."""
    msg = str(e)
    if "readonly" in msg:
        return (
            f"❌ 🗄️ can't read {path} read-only: in WAL mode SQLite must create {path.name}-shm"
            " next to it, and that folder isn't writable"
        )
    if "no such table" in msg:
        return f"❌ 🗄️ {path} has no schema yet — run: devperf db init"
    if "not a database" in msg:
        return f"❌ 🗄️ {path} isn't a SQLite database"
    return None


def _snapshot_retrying(conn) -> list[dict] | None:
    """`progress_snapshot`, retried while the database is locked (WAL readers rarely are: only
    during a writer's recovery or an exclusive checkpoint). None if it stays locked."""
    for attempt in range(LOCK_RETRIES):
        try:
            return progress_snapshot(conn)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) and "busy" not in str(e):
                raise
            if attempt < LOCK_RETRIES - 1:
                time.sleep(1)
    return None


def _progress_view(runs: list[dict] | None, show_all: bool) -> Group:
    """The whole screen: running runs, or a 'nothing running' line and each source's last pull."""
    if runs is None:
        return Group(Text(f"{LOCKED}; trying again at the next refresh"))
    now = datetime.now(UTC)
    stamp = Text(f"🔁 {now.astimezone():%H:%M:%S}", style="dim")
    if not runs:
        return Group(stamp, Text("✅ no run in progress, and no backfill or sync has run yet"))
    parts: list = [stamp]
    if not any(r["running"] for r in runs):
        parts.append(Text("✅ no run in progress · last pull per source:"))
    for run in runs:
        parts += [Text(""), _run_view(run, show_all, now)]
    return Group(*parts)


@app.command("progress")
def progress_cmd(
    watch: Annotated[bool, typer.Option("--watch", "-w", help="Refresh until Ctrl-C.")] = False,
    every: Annotated[
        int, typer.Option(min=1, metavar="SECONDS", help="Seconds between refreshes (--watch).")
    ] = 5,
    show_all: Annotated[
        bool,
        typer.Option("--all", help=f"List every finished scope, not the last {RECENT_SCOPES}."),
    ] = False,
) -> None:
    """Live per-source and per-repo/project counts of a running backfill or sync (read-only)."""
    path = config.db_path()
    if not path.exists():
        err.print(f"❌ no database at {path} — run: devperf db init")
        raise typer.Exit(code=1)
    conn = None

    def view() -> Group:
        return _progress_view(_snapshot_retrying(conn), show_all)

    try:
        conn = db.connect_ro(path)
        if not watch:
            runs = _snapshot_retrying(conn)
            if runs is None:
                err.print(f"{LOCKED}; try again in a moment")
                raise typer.Exit(code=1)
            console.print(_progress_view(runs, show_all))
        elif console.is_terminal:
            with Live(view(), console=console, auto_refresh=False) as live:
                while True:
                    time.sleep(every)
                    live.update(view(), refresh=True)
        else:  # piped or logged: one snapshot per refresh
            while True:
                console.print(view())
                time.sleep(every)
    except KeyboardInterrupt:
        pass  # Ctrl-C ends --watch cleanly
    except sqlite3.DatabaseError as e:
        if not (problem := _db_problem(e, path)):
            raise
        err.print(problem)
        raise typer.Exit(code=1) from None
    finally:
        if conn is not None:
            conn.close()
