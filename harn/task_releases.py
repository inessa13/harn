"""Authorize one staging release and recover only from durable provider evidence."""

import asyncio
import fcntl
import json
import logging

from sqlalchemy.exc import OperationalError

from . import release_runs as journal
from .catalog import CatalogUnavailable, load_catalog, project_url
from .deployments import Deployments, Run
from .git_providers import merge_token, provider_for
from .git_transport import WorkspaceError
from .git_urls import Host, Repository
from .interfaces import Blocked, Failure, ProviderError, PullState

log = logging.getLogger(__name__)
STALE = "Release unavailable or changed. Open /details for a fresh preview."
UNKNOWN = "Check the PR and CI with an operator. No automatic retry."
RETRY = "Use /details to review a new attempt."


async def lookup(store, topic, *, alias=None, selection=None, attempt=None):
    async with store.engine.connect() as conn:
        task_id = (await conn.exec_driver_sql(
            "SELECT id FROM tasks WHERE chat_id=? AND thread_id=?", (topic.chat_id, topic.thread_id)
        )).scalar_one_or_none()
        for p in await journal.published(conn, task_id):
            if (p.alias == alias or str(p.selection) == selection) and (
                    (attempt is None and p.state in ("PENDING", "FAILED")) or
                    (attempt is not None and p.attempt_id == attempt)):
                if p.broken:
                    raise Blocked("Rebase verification history is inconsistent.")
                version = await journal.generation(conn, journal.service(p.repository))
                if attempt is None and version is None:
                    raise Blocked("A rebase, release or rollback is active or unresolved for this service.")
                return p, version
    raise Blocked(STALE)


async def adapters(settings, project):
    repo = Repository.parse(project.repository)
    catalog = await asyncio.to_thread(load_catalog, settings, fresh=True)
    url = project_url(catalog.get(project.alias, {}))
    try:
        if url and Repository.parse(url) == repo:
            return provider_for(repo, settings), Deployments(repo, settings)
    except ValueError:
        pass
    raise Blocked("Restore the registered repository in the catalog.")


async def inspect(api, project):
    live = await api.inspect_pull(project.pr_number)
    pr = live.pr
    if (pr.repository != Repository.parse(project.repository) or pr.url != project.pr_url
            or pr.number != project.pr_number or pr.source != project.source or pr.sha != project.sha
            or pr.target != "master"):
        raise Blocked("PR identity, verified head or live master destination changed.")
    return live


async def prove(api, live, master=None):
    if live.pr.state != PullState.MERGED or not live.merge:
        raise Blocked("The PR merge is unconfirmed.")
    parents = await api.parents(live.merge)
    if (len(parents) != 2 or parents[1] != live.pr.sha or (master and parents[0] != master)
            or not await api.ancestor(live.merge, live.master)):
        raise Blocked("Cannot prove the verified merge and its parents on master.")


async def source_tip(api, source):
    try:
        return (await asyncio.to_thread(api.resolve_branch, source)).sha
    except WorkspaceError:
        raise Blocked("Cannot confirm the remote branch.") from None


async def proposal(settings, project, *, standalone=False, waiting=False):
    api, ci = await adapters(settings, project)
    live = await inspect(api, project)
    pr = live.pr
    if pr.state == PullState.OPEN:
        if project.candidate or live.draft or not live.current_base:
            raise Blocked("PR is not ready. Check draft status and master revision.")
        current = await api.ancestor(live.master, pr.sha)
        if not standalone:
            if current and not live.ready and not waiting:
                raise Blocked("PR is not ready. Check conflicts, branch protection and required checks.")
            if pr.repository.host == Host.GITHUB:
                merge_token(settings)
        action = "rebase" if standalone else ("merge" if current else "update")
        candidate = None
    else:
        if standalone:
            raise Blocked("Only an open PR can be rebased.")
        if pr.state == PullState.CLOSED:
            raise Blocked("PR closed without merge.")
        await prove(api, live)
        action = "retry" if project.candidate else "manual"
        candidate = project.candidate or live.master
        if project.candidate and (project.merge_sha != live.merge
                                  or not await api.ancestor(live.merge, candidate)
                                  or not await api.ancestor(candidate, live.master)):
            raise Blocked("The saved deployment commit is no longer eligible.")
    staging, included = None, True
    if not standalone:
        staging = await ci.preflight(candidate or pr.sha)
        included = await api.ancestor(staging["sha"], candidate or live.master)
        if not candidate and not included:
            included = await api.ancestor(staging["sha"], pr.sha)
    snapshot = dict(action=action, task=project.task_id, alias=project.alias, repository=project.repository,
                    url=pr.url, number=pr.number,
                    source=pr.source, head=pr.sha, master=live.master, target=pr.target, merge=live.merge,
                    candidate=candidate, staging=staging, warning=not included)
    if pr.state == PullState.OPEN:
        if await source_tip(api, "master") != live.master:
            raise Blocked("The Git and provider master revisions differ.")
        if await source_tip(api, pr.source) != project.sha:
            raise Blocked("The remote task branch differs from the verified commit.")
        snapshot.update(approval=project.approval, current=current)
    return snapshot, api, live


def describe(data):
    if data["action"] == "rebase":
        plan = ("Already current. No update or tests needed." if data["current"] else
                "Replay onto master, resolve conflicts, run saved tests and update this PR on success.")
        return (f"Confirm rebase\n\nTask: #{data['task']}\nService: {data['alias']}\n"
                f"Pull request: #{data['number']} {data['url']}\nBranch: {data['source']} → master\n"
                f"Verified commit: {data['head']}\nCurrent master: {data['master']}\n\n"
                f"{plan} No merge or deployment will occur.")
    text = (f"Confirm release\n\nTask: #{data['task']}\nService: {data['alias']}\nEnvironment: staging\n"
            f"Pull request: #{data['number']} {data['url']}\nBranch: {data['source']} → master\n"
            f"Verified commit: {data['head']}\nCurrent master: {data['master']}\n"
            f"Current staging: {data['staging']['sha']}\n\n")
    if data["action"] == "merge":
        text += "Merge the pull request and deploy the resulting merge commit to staging."
    elif data["action"] == "update":
        text += ("Rebase onto master, run saved tests and update this PR on success. "
                 "A clean replay continues automatically to merge and staging deployment. "
                 "Any conflict requires fresh release confirmation after resolution.")
    elif data["action"] == "retry":
        text += f"Retry deployment of {data['candidate']}. No merge will occur."
    else:
        later = ", including later changes" if data["candidate"] != data["merge"] else ""
        text += f"Already merged. Deploy current master at {data['candidate']}{later}. No merge will occur."
    if data["warning"]:
        text += "\n⚠️ Deployment could remove changes from the current staging revision."
    return text


def confirmation(token, standalone=False):
    buttons = [[dict(text="Confirm rebase" if standalone else "Confirm release", callback_data=f"rel:c:{token}"),
                dict(text="Cancel", callback_data=f"rel:x:{token}")]]
    return json.dumps(dict(inline_keyboard=buttons))


async def callback(settings, store, message, action, key):
    if not message.is_allowed(settings.chat_id, settings.allowed_user_ids):
        return STALE
    if action in ("s", "b"):
        project, version = await lookup(store, message, selection=key)
        data, _, _ = await proposal(settings, project, standalone=action == "b")
        token = await journal.preview(store, message, project, version, data)
        await store.queue_reply(message, describe(data), markup=confirmation(token, action == "b"))
        return None
    if action == "x":
        cancelled = await journal.consume(store, message, key, False)
        if not cancelled:
            return STALE
        return "Rebase cancelled." if json.loads(cancelled.snapshot)["action"] == "rebase" else "Release cancelled."
    preview = await journal.pending(store, message, key)
    if action != "c" or not preview:
        return STALE
    try:
        project, version = await lookup(store, message, alias=preview.alias)
        data, _, _ = await proposal(settings, project, standalone=json.loads(preview.snapshot)["action"] == "rebase")
        if version != preview.generation or data != json.loads(preview.snapshot):
            raise Blocked(STALE)
    except (Blocked, CatalogUnavailable, ProviderError):
        await journal.consume(store, message, key, False)
        raise
    if not await journal.consume(store, message, key, True):
        return STALE
    if data["action"] == "rebase":
        return "Rebase requested. Follow progress here or in /details."
    return "Release requested. Follow progress here or in /details."


async def refused(store, attempt, exc):
    if exc.kind == Failure.UNCERTAIN:
        await journal.advance(store, attempt, "UNKNOWN", reason=UNKNOWN)
    else:
        await journal.advance(store, attempt, "FAILED", reason=f"{exc} {RETRY}")


def new_deployment(repo, deployment, staging):
    if repo.host == Host.GITHUB:
        return int(deployment) > int(staging["latest"])
    return deployment not in (staging["latest"], staging["current"])


async def resume(settings, store, row):
    data = json.loads(row.snapshot)
    if row.phase == "DEPLOYING":
        if not row.run_id:
            if row.state != "UNKNOWN":
                await journal.advance(store, row, "UNKNOWN", reason=UNKNOWN)
            return
        repo = Repository.parse(data["repository"])
        ci = Deployments(repo, settings)
        state, deployment = await ci.evidence(Run(row.run_id, row.run_url), row.candidate)
        if deployment and not new_deployment(repo, deployment, data["staging"]):
            state = "UNKNOWN"
        if not state and row.age > 3600 and not deployment:
            state = "UNKNOWN"
        if state or deployment:
            reason = {"FAILED": f"Deployment failed. {RETRY}", "UNKNOWN": UNKNOWN}.get(state)
            await journal.advance(store, row, state or row.state, deployment=deployment,
                                  reason=reason if state else row.reason)
        return
    project, _ = await lookup(store, row, alias=row.alias, attempt=row.id)
    if row.phase == "CONFIRMED":
        fresh, api, live = await proposal(settings, project)
        if fresh != data:
            raise Blocked(STALE)
        intent = await journal.advance(store, row, "MERGING")
        if not intent:
            return
        try:
            sha = await api.merge(live)
        except ProviderError as exc:
            await refused(store, intent, exc)
        else:
            if sha:
                await journal.advance(store, intent, "MERGING", merge=sha)
        return
    api, ci = await adapters(settings, project)
    live = await inspect(api, project)
    if project.repository != data["repository"]:
        raise Blocked(STALE)
    if (live.pr.url, live.pr.sha, live.pr.source) != (data["url"], data["head"], data["source"]):
        raise Blocked(STALE)
    merging = data["action"] == "merge"
    if row.phase == "MERGING" and live.pr.state == PullState.OPEN and row.age < 90:
        return  # Allow provider propagation and asynchronous merges.
    if row.phase == "MERGING" and live.pr.state == PullState.CLOSED:
        await journal.advance(store, row, "FAILED", reason="PR closed without merging.")
        return
    await prove(api, live, data["master"] if merging else None)
    if row.merge_sha and live.merge != row.merge_sha:
        raise Blocked("Merge response differs from the recorded PR.")
    if row.phase == "MERGING":
        await journal.advance(store, row, "MERGED", merge=live.merge, candidate=live.merge)
        return
    if (not merging and live.master != data["master"]) or not await api.ancestor(row.candidate, live.master):
        raise Blocked(STALE)
    if (row.task_id != data["task"] or await ci.preflight(row.candidate) != data["staging"]):
        raise Blocked("Staging or CI configuration changed.")
    intent = await journal.advance(store, row, "DEPLOYING")
    if not intent:
        return
    try:
        run = await ci.dispatch(row.candidate, branch=data["staging"]["branch"])
    except ProviderError as exc:
        await refused(store, intent, exc)
    else:
        await journal.advance(store, intent, "DEPLOYING", run=run)


async def check(settings, store, row):
    try:
        if row.user_id not in settings.allowed_user_ids and row.phase != "DEPLOYING":
            raise Blocked("Requester is no longer authorized.")
        await resume(settings, store, row)
    except (Blocked, CatalogUnavailable, ProviderError) as exc:
        if row.phase in ("CONFIRMED", "MERGED"):
            await journal.advance(store, row, "FAILED", reason=f"{exc} {RETRY}")
        else:
            await journal.advance(store, row, "UNKNOWN", reason=f"{exc} {UNKNOWN}")


async def check_releases(settings, store):
    rows = await journal.active(store, settings.chat_id)

    async def drive(row):
        # Follow forward transitions in one poll. Each remote write has its own durable checkpoint.
        for _ in range(3):
            await check(settings, store, row)
            if row.phase not in ("CONFIRMED", "MERGING"):
                return
            current = await journal.active(store, settings.chat_id, row.token)
            if not current or current[0].state == "UNKNOWN" or current[0].phase == row.phase:
                return
            row = current[0]

    await asyncio.gather(*(drive(row) for row in rows))


async def run_releases(settings, store):
    path = settings.database_path
    with path.with_name(path.name + ".release.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        while True:
            try:
                await check_releases(settings, store)
            except OperationalError:
                log.warning("SQLite temporarily unavailable for release tracking")
            await asyncio.sleep(15)
