"""Execute release cleanup from the journal without consulting mutable checkouts."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from . import artifact_runs, finalization_runs, spec_repair_files, spec_repair_runs, task_releases
from .artifact_deletion import remove_workspace, runtime_blocker
from .canonical import read_specs
from .spec_blocks import diagnostics
from .finalization_specs import Archive, SyncRejected
from .git_providers import provider_for
from .git_transport import PushRejected, WorkspaceError, push_verified
from .git_urls import Repository
from .interfaces import Blocked, Failure, ProviderError, full_sha
from .recording import RecordingError, RecordingRepository
from .revisions import RevisionError, approved_files


async def branch_tip(repo, ref):
    result = await repo.remote_git("ls-remote", ("--refs",), ref,
                                   failure="Could not read the product task ref. Check Git access.")
    if not result:
        return None
    sha, _, observed = result.decode("ascii").strip().partition("\t")
    if observed != ref or not full_sha(sha):
        raise Blocked("The product repository did not advertise a unique task ref.")
    return sha


async def clean_branch(settings, task_id, project):
    release_branch = bool(getattr(project, "original_url", None))
    expected = f"ai/release-task-{task_id}" if release_branch else f"ai/task-{task_id}"
    if (project.broken or project.source != expected or project.target != "master"
            or project.source == project.publication_target or not full_sha(project.sha)
            or not full_sha(project.merge_sha)):
        raise Blocked("The saved released PR or source ref is inconsistent.")
    identity = Repository.parse(project.repository)
    api = provider_for(identity, settings)
    live = await task_releases.inspect(api, project)
    if live.merge != project.merge_sha:
        raise Blocked("The live PR merge differs from the recorded release merge.")
    await task_releases.prove(api, live)
    ref = f"refs/heads/{project.source}"
    with TemporaryDirectory(prefix="harn-branch-cleanup-") as directory:
        root = Path(directory)
        repo = RecordingRepository(root, task_id, project.repository, {}, settings)
        await repo.initialize()
        tip = await branch_tip(repo, ref)
        if tip is None:
            return "Merged task branch is already absent."
        if tip != project.sha:
            raise Blocked("The product task ref moved from its verified merged head; it was not removed.")
        try:
            default = await repo.default_branch()
        except RecordingError as exc:
            raise RecordingError(f"Could not resolve the product repository's default branch. {exc}") from None
        if default == project.source:
            raise Blocked("The product task ref is the repository's default branch; it was not removed.")
        failure = None
        try:
            await asyncio.to_thread(push_verified, root, identity, ":" + ref, settings,
                                    lease=(task_id, project.sha), delete=True,
                                    **({"release_branch": True} if release_branch else {}))
        except WorkspaceError as exc:
            failure = exc
        observed = await branch_tip(repo, ref)
        if observed is None:
            return "Merged task branch removed."
        if observed != project.sha:
            raise Blocked("The product task ref moved during cleanup; the new head was not removed.")
        raise failure or RecordingError("Could not confirm removal of the product task ref.")


async def recording_for(engine, task_id, binding):
    async with engine.connect() as conn:
        recording = await finalization_runs.approved_recording(conn, task_id, binding["implementation"],
                                                               binding["approval"])
    if not recording or not recording.branch:
        raise Blocked("Could not identify the approved specification recording for the released implementation.")
    return recording


async def sync_specs(settings, engine, row, binding):
    recording = await recording_for(engine, row.task_id, binding)
    files = approved_files(recording.archive, recording.sha256)

    async def save(parent, candidate):
        async with engine.begin() as conn:
            await finalization_runs.checkpoint(conn, row, parent, candidate)

    with TemporaryDirectory(prefix="harn-meta-finalization-") as directory:
        repo = RecordingRepository(Path(directory), row.task_id, recording.repo_url, files, settings)
        await repo.initialize()
        archive = Archive(repo, row.task_id, binding["stamp"], recording.commit_sha)
        try:
            commit = await archive.publish(recording.branch, row.parent_sha, row.candidate_sha, save)
        except SyncRejected as exc:
            exc.recording = recording
            raise
        return f"Specs synced and change archived: {repo.provider.commit_url(commit)}"


async def repair_one(settings, engine):
    async with engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = (await conn.exec_driver_sql("""
            SELECT r.*,f.binding,f.step,f.parent_sha,f.candidate_sha,f.attempts FROM spec_repairs r
            JOIN finalization_steps f ON f.task_id=r.task_id AND f.step='spec' AND f.state='blocked'
            WHERE r.state IN ('preparing','ready','publishing') AND f.next_at<=unixepoch()
            AND NOT EXISTS (SELECT 1 FROM spec_repair_turns q WHERE q.token=r.token AND NOT q.cleaned)
            ORDER BY r.rowid LIMIT 1
        """)).first()
        dispose = (await conn.exec_driver_sql("""
            SELECT token FROM spec_repairs r WHERE state IN ('failed','canceled','done') AND NOT disposed
            AND NOT EXISTS (SELECT 1 FROM spec_repair_turns q WHERE q.token=r.token AND NOT q.cleaned)
            ORDER BY r.rowid LIMIT 1
        """)).scalar_one_or_none() if not row else None
    if not row:
        if dispose:
            try:
                await asyncio.to_thread(spec_repair_files.dispose, settings, dispose)
            except (OSError, Blocked):
                return False
            async with engine.begin() as conn:
                await conn.exec_driver_sql("UPDATE spec_repairs SET disposed=1 WHERE token=?", (dispose,))
        return bool(dispose)

    async def save(parent, candidate):
        async with engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            claim = await conn.exec_driver_sql("""
                UPDATE spec_repairs SET state='publishing' WHERE token=? AND state IN ('ready','publishing')
            """, (row.token,))
            if not claim.rowcount:
                raise Blocked("The repair was canceled before publication.")
            await finalization_runs.checkpoint(conn, row, parent, candidate)

    async def apply(archive, head):
        return await spec_repair_files.validate(settings, row.token, archive, head)

    try:
        binding = json.loads(row.binding)
        recording = await recording_for(engine, row.task_id, binding)
        if (recording.branch, recording.commit_sha) != (row.branch, row.recording):
            raise Blocked("The approved recording changed; restart cleanup against the saved branch.")
        files = approved_files(recording.archive, recording.sha256)
        with TemporaryDirectory(prefix="harn-meta-repair-") as directory:
            repo = RecordingRepository(Path(directory), row.task_id, recording.repo_url, files, settings)
            await repo.initialize()
            archive = Archive(repo, row.task_id, binding["stamp"], recording.commit_sha)
            if row.state == "preparing":
                ref = f"refs/heads/{row.branch}"
                await repo.git("check-ref-format", ref)
                head = await repo.fetch(ref)
                if head != row.head or not await repo.includes(row.recording, head):
                    raise Blocked("The saved meta-repository branch changed. Use /delete to retry on fresh state.")
                await repo.verify_tree(row.recording)
                await repo.verify_tree(head)
                await archive.check_directories(head)
                if await archive.entry(head, archive.destination):
                    raise Blocked("The approved archive path is occupied; repair cannot proceed.")
                live = await read_specs(repo, head)
                await asyncio.to_thread(spec_repair_files.populate, settings, row, archive, live)
                conflicts = diagnostics(live, files)
                async with engine.begin() as conn:
                    await conn.exec_driver_sql("BEGIN IMMEDIATE")
                    state = (await conn.exec_driver_sql("SELECT state FROM spec_repairs WHERE token=?",
                                                        (row.token,))).scalar_one()
                    if state == "preparing":
                        if conflicts:
                            await conn.exec_driver_sql("UPDATE spec_repairs SET diagnostic=? WHERE token=?",
                                                       (conflicts[:16000], row.token))
                        await spec_repair_runs.queue(conn, row)
                return True
            parent, candidate = (row.parent_sha, row.candidate_sha) if row.state == "publishing" else (None, None)
            commit = await archive.publish(row.branch, parent, candidate, save, repair_base=row.head, repair=apply)
            detail = f"Repaired specs synced and change archived: {repo.provider.commit_url(commit)}"
    except (Blocked, RecordingError, RevisionError, TimeoutError, OSError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, (Blocked, RevisionError, RecordingError)) else "Repair validation was interrupted."
        async with engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            state = (await conn.exec_driver_sql("SELECT state FROM spec_repairs WHERE token=?", (row.token,))).scalar_one()
            if state in ("ready", "publishing") and isinstance(exc, (RecordingError, TimeoutError)) and row.attempts < 4:
                await conn.exec_driver_sql("""
                    UPDATE finalization_steps SET attempts=attempts+1,next_at=unixepoch()+5,detail=?
                    WHERE task_id=? AND step='spec'
                """, (detail, row.task_id))
            elif state != "canceled":
                await spec_repair_runs.finish(conn, row, "failed", f"{detail} Use /delete to retry cleanup.")
        return True

    async with engine.begin() as conn:
        await spec_repair_runs.finish(conn, row, "done", "validated and published")
        await finalization_runs.finish(conn, row, detail)
    return True


async def clean_workspace(settings, engine, task_id):
    async with engine.connect() as conn:
        idle = await artifact_runs.eligible(conn, task_id)
        pending = (await conn.exec_driver_sql("""
            SELECT EXISTS (SELECT 1 FROM draft_runs WHERE task_id=? AND cleaned=0)
            OR EXISTS (SELECT 1 FROM verification_requests q JOIN verification_runs r USING(implementation_id)
                       WHERE q.task_id=? AND r.cleaned=0)
            OR EXISTS (SELECT 1 FROM rebases WHERE task_id=? AND cleaned=0)
            OR EXISTS (SELECT 1 FROM spec_repairs WHERE task_id=? AND requester IS NOT NULL AND NOT disposed)
        """, (task_id, task_id, task_id, task_id))).scalar_one()
    if not idle or pending:
        raise RecordingError("Wait for the task's workers and their runtime cleanup to finish.")
    if reason := await runtime_blocker(settings, task_id):
        raise RecordingError(reason)
    removal = asyncio.create_task(asyncio.to_thread(remove_workspace, settings.workspace_root, task_id))
    try:
        await asyncio.shield(removal)
    except asyncio.CancelledError:
        await asyncio.gather(removal, return_exceptions=True)
        raise
    return "Disposable task artifacts removed or already absent."


async def finalize_one(settings, store):
    engine = store.engine
    if await repair_one(settings, engine):
        return True
    async with engine.begin() as conn:
        row = await finalization_runs.pending(conn)
        if row is not None:
            await conn.exec_driver_sql("UPDATE tasks SET state='CLEANING_UP' WHERE id=? AND state='RELEASED'",
                                       (row.task_id,))
    if row is None:
        return False
    failed = retryable = False
    rejection = None
    try:
        binding = json.loads(row.binding)
        if row.kind == "branch":
            detail = await clean_branch(settings, row.task_id, SimpleNamespace(**binding))
        elif row.kind == "spec":
            detail = await sync_specs(settings, engine, row, binding)
        else:
            detail = await clean_workspace(settings, engine, row.task_id)
    except SyncRejected as exc:
        failed, detail, rejection = True, str(exc), exc
    except (Blocked, PushRejected, RevisionError) as exc:
        failed, detail = True, str(exc)
    except ProviderError as exc:
        failed, detail = True, str(exc)
        retryable = exc.kind in {Failure.THROTTLED, Failure.TRANSPORT}
    except (RecordingError, WorkspaceError) as exc:
        failed, retryable, detail = True, True, str(exc)
    except TimeoutError:
        failed, retryable, detail = True, True, "OpenSpec sync timed out."
    except (OSError, ValueError, RecursionError):
        failed, detail = True, "Check task evidence, permissions, and local Git, Docker or OpenSpec access."
    async with engine.begin() as conn:
        if rejection:
            await spec_repair_runs.offer(conn, row.task_id, rejection.recording, rejection)
        await finalization_runs.finish(conn, row, detail, failed=failed, retryable=retryable)
    return True
