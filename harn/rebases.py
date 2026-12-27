"""Recover one confirmed branch update at a time per service."""

import asyncio
import fcntl
import json
import logging
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4

from sqlalchemy.exc import OperationalError

from . import ci_git, ci_recovery, github_actions, rebase_agent, rebase_git, release_progress
from . import rebase_runs as journal
from . import release_runs as releases
from . import task_releases as release
from . import release_versioning as versioning
from .git_transport import PushRejected, WorkspaceError, push_verified
from .git_urls import Repository
from .interfaces import Blocked, Failure, ProviderError, PullState
from .revisions import RevisionError, approved_files
from .status import checkpoint, retrying

log = logging.getLogger(__name__)
UNKNOWN = "Push outcome unknown. Check the task branch and PR with an operator. No automatic retry."
TERMINAL = ("FAILED", "DONE", "CANCELLED")


async def inputs(conn, row, project):
    saved = (
        await conn.exec_driver_sql(
            """
        SELECT v.archive,q.sha256,p.verification_image,p.verification_command
        FROM verification_requests q JOIN verification_projects p USING(implementation_id)
        JOIN draft_approvals a USING(task_id,revision,sha256)
        JOIN draft_revisions v USING(task_id,revision,sha256)
        JOIN spec_recordings s ON s.task_id=q.task_id AND s.revision=q.revision AND s.commit_sha=q.spec_commit
        WHERE q.task_id=? AND q.implementation_id=? AND q.state='passed' AND p.alias=? AND s.commit_url=?
    """,
            (row.task_id, row.implementation, row.alias, project.approval),
        )
    ).first()
    if (
        not saved
        or not (saved.verification_image or "").strip()
        or not (saved.verification_command or "").strip()
        or project.implementation != row.implementation
    ):
        raise Blocked("Missing approval or saved verification settings.")
    return saved


async def stop(store, row, reason, phase="FAILED", snapshot=None, preview=None, settings=None, failure=None):
    preview_text = await release.describe(preview, settings) if preview else None
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        result = await journal.move(
            conn, row, phase, reason=reason, merge_snapshot=json.dumps(snapshot) if snapshot else None
        )
        if not result:
            return
        if phase == "CANCELLED":
            await conn.exec_driver_sql(
                """
                UPDATE release_events SET next_attempt_at=NULL WHERE event_key IN (
                    SELECT 'question:'||run_id FROM rebase_turns WHERE token=?)
            """,
                (row.token,),
            )
        if snapshot:
            await conn.exec_driver_sql(
                """
                INSERT INTO release_attempts(token,task_id,alias,state,phase)
                VALUES(?,?,?,'MERGING','CONFIRMED')
            """,
                (row.token, row.task_id, row.alias),
            )
            await release_progress.refresh(conn, row.token)
            return
        await releases.free(conn, row.token)
        services = await releases.published(conn, row.task_id)
        info = json.loads(row.snapshot)
        if failure:
            p = next(p for p in services if p.alias == row.alias)
            buttons = await ci_recovery.offer(conn, p, failure)
            await journal.notice(conn, result, ci_recovery.summary(p, failure),
                                 json.dumps(dict(inline_keyboard=buttons)) if buttons else None)
            return
        if info["action"] in ("ci_fix", "ci_retry"):
            title = "Fix with Codex" if info["action"] == "ci_fix" else "Retry CI"
            p = next((p for p in services if p.alias == row.alias), None)
            text = f"{title} · {phase} · PR #{info['number']}\n{reason}\nNo merge performed."
            if result.confirmed:
                text += f"\nVerified commit: {result.candidate}"
            await journal.notice(conn, result, text, releases.markup([p]) if p and phase == "DONE" else None)
            return
        message = f"Rebase · {phase}\nPR #{info['number']} {info['url']}\nPrevious head: {row.head}"
        if "external_head" in info:
            message += f"\nExternal head: {info['external_head']}"
        if result.candidate:
            message += f"\n{'Verified commit' if result.confirmed else 'Candidate'}: {result.candidate}"
        check = (
            await conn.exec_driver_sql("SELECT state,exit_code FROM rebase_checks WHERE token=?", (row.token,))
        ).first()
        if check:
            message += f"\nVerification: {check.state}"
            if check.exit_code is not None:
                message += f" (exit {check.exit_code})"
        if phase == "FAILED":
            action = "Rebase" if info["action"] == "rebase" else "Release"
            stage = "Checking task branch" if info["current"] else "Preparing replay"
            if result.confirmed:
                stage = "Checking merge readiness"
            elif check and check.state == "failed":
                stage = "Running saved tests"
            elif check:
                stage = "Checking verified commit" if info["current"] else "Checking and pushing the verified branch"
            elif result.conflicted:
                stage = "Resolving conflicts"
            effect = "Branch updated." if result.confirmed else "No branch update completed."
            if info["current"]:
                effect = "Verified commit accepted." if result.confirmed else "No new commit accepted."
            message += f"\n{action} failed · Stage: {stage}\n{effect} No merge or deployment started."
        if result.conflicted and phase == "DONE":
            for turn in await conn.exec_driver_sql(
                "SELECT result FROM rebase_turns WHERE token=? AND result IS NOT NULL ORDER BY rowid", (row.token,)
            ):
                summary = (json.loads(turn.result) or {}).get("summary")
                if summary:
                    message += "\nResolution: " + summary
        message += "\n" + reason
        if services:
            message += "\n" + releases.progress(services)
        markup = releases.markup(services)
        if preview and services:
            project = next(p for p in services if p.alias == row.alias)
            version = await releases.generation(conn, releases.service(project.repository))
            if version is not None:
                token = await releases.save_preview(conn, row, project, version, preview)
                if preview.get("original_pr"):
                    message = preview_text
                else:
                    message += "\n\n" + preview_text
                markup = release.confirmation(token, preview["action"] == "rebase", preview)
        await journal.notice(conn, result, message, markup)


async def cancel(store, message, token):
    async with store.engine.connect() as conn:
        row = (
            await conn.exec_driver_sql(
                """
            SELECT r.*,p.snapshot FROM rebases r JOIN release_previews p USING(token)
            WHERE r.token=? AND r.phase='WAITING' AND p.user_id=? AND p.chat_id=? AND p.thread_id=?
        """,
                (token, message.user_id, message.chat_id, message.thread_id),
            )
        ).first()
    if not row:
        return release.STALE
    if json.loads(row.snapshot)["action"] == "ci_fix":
        await stop(store, row, "CI fix cancelled. No remote change.", "CANCELLED")
        return "See /details for CI status."
    await stop(store, row, "Rebase cancelled. No remote change.", "CANCELLED")
    return "See /details for rebase status."


async def checked_project(store, row):
    async with store.engine.connect() as conn:
        projects = await releases.published(conn, row.task_id)
        p = next((p for p in projects if p.alias == row.alias), None)
        if (
            not p
            or p.broken
            or not p.rebase
            or p.rebase.token != row.token
            or p.sha != (row.candidate if row.confirmed else row.head)
        ):
            raise Blocked("The verified publication changed.")
        return p


def merge_snapshot(data, candidate, release_pull=None):
    """After confirmation the projected publication already includes both changes."""
    if release_pull:
        data["original_pr"] = journal.original_pull(data)
        data.update(json.loads(release_pull), source=data.pop("supplement")["source"], merge=None)
    data.pop("external_head", None)
    data.pop("previous_pr", None)
    data.update(head=candidate, action="merge", current=True)
    return data


async def validate(settings, store, row):
    if row.user_id not in settings.allowed_user_ids:
        raise Blocked("Requester is no longer authorized.")
    p = await checked_project(store, row)
    data = json.loads(row.snapshot)
    if data["action"] == "ci_fix":
        api, live, _ = await ci_recovery.validate(settings, p, data)
        return p, api, live
    kwargs = {"prepared": True} if row.confirmed and data.get("versioning") else {}
    fresh, api, live = await release.proposal(
        settings, p, standalone=data["action"] == "rebase", waiting=row.confirmed, **kwargs, **release.selection_options(data)
    )
    if row.confirmed:
        merge_snapshot(data, row.candidate, row.release_pull)
    release.compare(data, fresh)
    return p, api, live


async def prepare(settings, store, row):
    data = json.loads(row.snapshot)
    repair = data["action"] == "ci_fix"
    plan = None if repair else data.get("versioning")
    if plan and not await release.plan_delivered(store, row.token):
        return
    p, _, _ = await validate(settings, store, row)
    source = row.master if data.get("supplement") else data.get("external_head", row.head)
    if not repair and not plan and data["current"] and source == row.head:
        if "previous_pr" in data:
            async with store.engine.begin() as conn:
                await journal.move(conn, row, "UPDATED", confirmed=1, candidate=source, remote_tip=source, pr_tip=source)
        else:
            await stop(store, row, "Already current with master. No update or check needed.", "DONE")
        return
    async with store.engine.connect() as conn:
        saved = await inputs(conn, row, p)
        solutions = (
            await conn.exec_driver_sql(
                """
            SELECT context,result FROM rebase_turns WHERE token=? AND state='finished' AND answer IS NULL
            ORDER BY rowid
        """,
                (row.token,),
            )
        ).all()
    files = approved_files(saved.archive, saved.sha256)
    if repair:
        candidate, context = await asyncio.to_thread(
            ci_git.prepare, settings, row, Repository.parse(p.repository), saved, files,
            p.release_evidence, solutions[-1] if solutions else None)
        await queue_candidate(store, row, context, settings, candidate, saved)
        return
    if row.phase == "ANSWERED":
        context = json.loads(row.context)
        candidate = None
    else:
        candidate, context = await asyncio.to_thread(
            rebase_git.replay, settings.workspace_root, row, Repository.parse(p.repository), solutions,
            source_sha=source, settings=settings, release_only=bool(data.get("supplement")),
        )
        if (candidate == source) != data["current"]:
            raise Blocked("Git ancestry differs from the confirmed preview.")
    if context and not solutions and row.phase != "ANSWERED":
        expected = data.get("replay")
        if expected in (None, "clean", "unavailable"):
            await stop(store, row, "Replay conflicts require explicit approval before starting Codex.",
                       preview=dict(data, replay=context["digest"]), settings=settings)
            return
        if expected != context["digest"]:
            raise Blocked("The replay conflict changed. Open a fresh preview before resolution.")
    if not context and not solutions and data.get("replay") not in (None, "clean", "unavailable"):
        raise Blocked("The previously approved conflict was not reproduced. Open a fresh preview.")
    if context:
        await asyncio.to_thread(rebase_git.prepare_context, settings.workspace_root, row.token, context, files)
    elif plan:
        if not data["current"]:
            async with store.engine.begin() as conn:
                await release_progress.refresh(conn, row.token, preparing=True)
        path = rebase_git.directory(settings.workspace_root, row.token) / "checkout"
        candidate = await asyncio.to_thread(versioning.prepare, path, Repository.parse(p.repository), plan, candidate)
    await queue_candidate(store, row, context, settings, candidate, saved)


async def queue_candidate(store, row, context, settings, candidate, saved):
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        if context:
            await rebase_agent.enqueue(conn, row, json.dumps(context), settings)
        elif await journal.move(conn, row, "VERIFYING", candidate=candidate):
            await conn.exec_driver_sql(
                """
                INSERT INTO rebase_checks(run_id,token,sha,image,command,state) VALUES (?,?,?,?,?,'queued')
            """,
                (uuid4().hex, row.token, candidate, saved.verification_image, saved.verification_command),
            )


async def send(settings, store, row):
    data = json.loads(row.snapshot)
    source = data.get("external_head", row.head)
    unchanged = source == row.candidate
    repair = data["action"] == "ci_fix"
    if repair and unchanged:
        raise Blocked("Expected a new CI fix commit.")
    if not repair and ((unchanged and not data["current"]) or (not data.get("versioning") and unchanged != data["current"])):
        raise Blocked("Candidate differs from the confirmed update plan.")
    with TemporaryDirectory() as temp:
        bare = Path(temp) / "trusted.git"
        if not unchanged:
            await asyncio.to_thread(rebase_git.export, settings.workspace_root, row, bare,
                                    parent=row.head if repair else None)
        p, api, _ = await validate(settings, store, row)
        supplement = data.get("supplement")
        if supplement and await api.find_pull_request(supplement["source"], "master"):
            raise Blocked("An unrelated PR already uses the release branch. Review it before retrying.")
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            saved = await inputs(conn, row, p)
            approved_files(saved.archive, saved.sha256)
            if not (
                await conn.exec_driver_sql(
                    """
                SELECT 1 FROM rebase_checks WHERE token=? AND sha=? AND state='passed' AND exit_code=0
                    AND reason IS NULL AND image=? AND command=?
            """,
                    (row.token, row.candidate, saved.verification_image, saved.verification_command),
                )
            ).first():
                raise Blocked("No matching successful rebase check.")
            if unchanged:
                await journal.move(conn, row, "UPDATED", confirmed=1, remote_tip=source, pr_tip=source)
                return
            pushing = await journal.move(conn, row, "PUSHING")
            if not pushing:
                return
        branch = supplement["source"] if supplement else data["source"]
        try:
            await asyncio.to_thread(
                push_verified,
                bare,
                Repository.parse(p.repository),
                f"{row.candidate}:refs/heads/{branch}",
                settings,
                lease=(row.task_id, "" if supplement else source),
                release_branch=bool(supplement),
            )
        except PushRejected as exc:
            async with store.engine.begin() as conn:
                await journal.move(conn, pushing, "INTERRUPTED", reason=str(exc))
        except Exception:
            # The server might have received the update. Only the reader below can advance.
            pass


async def release_pull(settings, store, row, data):
    """Reconcile every uncertain write by reading the exact verified branch and PR."""
    branch = data["supplement"]["source"]
    api = release.provider_for(Repository.parse(data["repository"]), settings)
    tip = await release.source_tip(api, branch)
    if tip != row.candidate:
        await stop(store, row, "Release branch changed. Inspect the remote branch before continuing.")
        return
    pull = await api.find_pull_request(branch, "master")
    if not pull:
        if row.phase in ("CREATING_PR", "PR_UNKNOWN"):
            raise Blocked("Release PR creation is unconfirmed. Check Bitbucket before continuing.")
        # The push is proven. Check the original merge and current master again before the POST.
        try:
            _, api, _ = await validate(settings, store, row)
        except Blocked as exc:
            await stop(store, row, f"{exc} No release PR created.")
            return
        async with store.engine.begin() as conn:
            creating = await journal.move(conn, row, "CREATING_PR", remote_tip=tip)
            if not creating:
                return
        try:
            await api.create_pull_request(branch, "master", data["supplement"]["title"], data["approval"])
        except ProviderError as exc:
            if exc.kind not in (Failure.UNCERTAIN, Failure.CONFLICT):
                async with store.engine.begin() as conn:
                    await journal.move(conn, creating, "INTERRUPTED", reason=release.diagnostic(exc))
        except Exception:
            # The POST may have reached the provider. Never repeat it after a lost response.
            pass
        return
    if (pull.repository != api.repository or pull.source != branch or pull.target != "master"
            or pull.state != PullState.OPEN or pull.sha != tip
            or pull.description.strip() != f"Approved specification: {data['approval']}"):
        raise Blocked("The release PR differs from the verified branch or approval.")
    async with store.engine.begin() as conn:
        await journal.move(conn, row, "UPDATED", confirmed=1, remote_tip=tip, pr_tip=pull.sha, reason=None,
                           release_pull=json.dumps(dict(number=pull.number, url=pull.url)))


async def reconcile(settings, store, row):
    data = json.loads(row.snapshot)
    if data.get("supplement"):
        return await release_pull(settings, store, row, data)
    api = release.provider_for(Repository.parse(data["repository"]), settings)
    live = await api.inspect_pull(data["number"])
    pr = live.pr
    tip = await release.source_tip(api, data["source"])
    if (
        pr.repository != Repository.parse(data["repository"])
        or pr.number != data["number"]
        or pr.url != data["url"]
        or pr.source != data["source"]
        or pr.target != "master"
        or (data["action"] == "ci_fix" and pr.state != PullState.OPEN)
        or pr.sha != row.candidate
        or tip != row.candidate
    ):
        raise Blocked(UNKNOWN)
    async with store.engine.begin() as conn:
        await journal.move(conn, row, "UPDATED", confirmed=1, remote_tip=tip, pr_tip=pr.sha, reason=None)


async def updated(settings, store, row):
    async with store.engine.connect() as conn:
        state = (await conn.exec_driver_sql("SELECT state FROM tasks WHERE id=?", (row.task_id,))).scalar_one()
    if state == "DECLINED":
        await stop(store, row, "The submitted branch update settled after decline. No release started.", "DONE")
        return
    data = json.loads(row.snapshot)
    if data["action"] == "rebase" or (row.conflicted and not row.release_conflicts):
        text = (
            "PR updated. Review the resolution and confirm Release again."
            if row.conflicted and data["action"] == "update"
            else "PR updated. Choose Release when ready."
        )
        if data["current"]:
            text = "Verified commit accepted. Choose Release when ready."
        p = await checked_project(store, row)
        api, _ = await release.adapters(settings, p)
        live = await release.inspect(api, p)
        if live.master != row.master or live.pr.state != PullState.OPEN:
            text = "Master or PR state changed. Review /details before release."
        preview = None
        if (
            row.conflicted
            and data["action"] == "update"
            and live.current_base
            and live.ready
            and live.master == row.master
            and live.pr.state == PullState.OPEN
            and row.user_id in settings.allowed_user_ids
        ):
            preview, _, _ = await release.proposal(settings, p, **release.selection_options(data))
            if preview["action"] not in ("merge", "update") or preview["master"] != row.master:
                preview = None
        await stop(store, row, text, "DONE", preview=preview, settings=settings)
        return
    _, _, live = await validate(settings, store, row)
    if not live.current_base or not live.ready:
        if time() - row.updated > 1800:
            if not live.current_base:
                raise Blocked(f"PR destination {live.destination} has not refreshed to master {live.master}. Wait for refresh.")
            raise Blocked("Provider checks still block merge. Review checks and confirm again.")
        return
    source = data.get("external_head", row.head)
    reason = ("Release version verified." if data.get("versioning") else
              "Verified commit accepted." if data["current"] and row.candidate == source else
              "Conflict resolution verified." if row.conflicted else "Clean rebase verified.")
    snapshot = merge_snapshot(data, row.candidate, row.release_pull)
    if row.release_pull and not row.automation_id:
        await stop(store, row, "Release PR verified. Confirm merge and deployment.", "DONE",
                   preview=snapshot, settings=settings)
    else:
        await stop(store, row, reason + " Continuing release.", "DONE", snapshot)


async def drive(settings, store, row):
    try:
        if row.phase in TERMINAL:
            await asyncio.to_thread(rebase_git.cleanup, settings.workspace_root, row.token)
            async with store.engine.begin() as conn:
                await conn.exec_driver_sql("UPDATE rebases SET cleaned=1 WHERE token=?", (row.token,))
        elif row.phase == "INTERRUPTED":
            await stop(store, row, row.reason + " Retry from /details with a fresh confirmation.")
        elif row.phase == "PREPARING" and json.loads(row.snapshot)["action"] == "ci_retry":
            if row.user_id not in settings.allowed_user_ids:
                raise Blocked("Requester is no longer authorized.")
            await ci_recovery.submit(settings, store, row, await checked_project(store, row))
        elif row.phase in ("PREPARING", "ANSWERED", "RESOLVED"):
            await prepare(settings, store, row)
        elif row.phase == "VERIFIED":
            await send(settings, store, row)
        elif row.phase in ("PUSHING", "UNKNOWN", "CREATING_PR", "PR_UNKNOWN"):
            await reconcile(settings, store, row)
        elif row.phase in ("RETRYING", "RETRY_UNKNOWN", "CI_WAIT") or (
                row.phase == "UPDATED" and json.loads(row.snapshot)["action"] == "ci_fix"):
            p = await checked_project(store, row)
            if await ci_recovery.monitor(settings, store, row, p):
                await stop(store, row, f"GitHub Actions passed at {p.sha[:7]}. Review the PR and confirm Release.", "DONE")
        elif row.phase == "UPDATED":
            await updated(settings, store, row)
    except github_actions.Failed as exc:
        await stop(store, row, str(exc), failure=exc.evidence)
    except OperationalError:
        raise
    except Exception as exc:
        if row.phase in ("RETRYING", "RETRY_UNKNOWN") and not isinstance(exc, Blocked):
            if row.phase == "RETRYING":
                async with store.engine.begin() as conn:
                    result = await journal.move(conn, row, "RETRY_UNKNOWN", reason=ci_recovery.UNCERTAIN)
                    if result:
                        await journal.notice(conn, result, ci_recovery.UNCERTAIN)
        elif row.phase in TERMINAL:
            log.warning("Rebase cleanup pending for task %s", row.task_id)
        elif row.phase in ("PUSHING", "UNKNOWN", "CREATING_PR", "PR_UNKNOWN"):
            if row.phase == "CREATING_PR":
                async with store.engine.begin() as conn:
                    reason = "Release PR outcome unknown. Checking Bitbucket without repeating creation."
                    result = await journal.move(conn, row, "PR_UNKNOWN", reason=reason)
                    if result:
                        await journal.notice(conn, result, reason)
            elif row.phase == "PUSHING":
                async with store.engine.begin() as conn:
                    result = await journal.move(conn, row, "UNKNOWN", reason=UNKNOWN)
                    if result:
                        info = json.loads(row.snapshot)
                        action = "Rebase" if info["action"] == "rebase" else "Release"
                        await journal.notice(
                            conn,
                            result,
                            f"{action} · PR #{info['number']} · Stage: Checking push outcome\n"
                            f"{UNKNOWN} No merge or deployment started.\n"
                            f"Expected: {info.get('external_head', row.head)}\nCandidate: {row.candidate}",
                        )
        else:
            reason = release.diagnostic(exc)
            if isinstance(exc, RevisionError):
                reason = "Cannot verify the approved specification. Check the saved revision."
            elif isinstance(exc, WorkspaceError):
                reason = str(exc)
            elif isinstance(exc, (OSError, subprocess.SubprocessError)):
                reason = "Rebase inputs unavailable. Check Git access and the workspace."
            await stop(store, row, reason + " Review /details for a fresh attempt.")


async def poll(settings, store):
    async with store.engine.connect() as conn:
        rows = (
            await conn.exec_driver_sql(
                """
            SELECT r.*,p.user_id,p.chat_id,p.thread_id,p.snapshot,p.automation_id FROM rebases r JOIN release_previews p USING(token)
            WHERE p.chat_id=? AND r.cleaned=0 AND r.phase NOT IN ('WAITING','RESOLVING','VERIFYING')
                AND NOT EXISTS (SELECT 1 FROM rebase_turns q WHERE q.token=r.token AND q.cleaned=0)
                AND NOT EXISTS (SELECT 1 FROM rebase_checks c WHERE c.token=r.token AND c.cleaned=0)
        """,
                (settings.chat_id,),
            )
        ).all()
    await asyncio.gather(*(drive(settings, store, row) for row in rows))


async def run_rebases(settings, store):
    path = settings.database_path
    with path.with_name(path.name + ".rebase.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        while True:
            try:
                await poll(settings, store)
            except OperationalError:
                retrying(5)
                log.warning("SQLite temporarily unavailable for rebase tracking")
            else:
                checkpoint()
            await asyncio.sleep(5)
