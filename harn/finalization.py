"""Execute release cleanup from the journal without consulting mutable checkouts."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from . import artifact_runs, finalization_runs, task_releases
from .artifact_deletion import remove_workspace, runtime_blocker
from .finalization_specs import Archive
from .git_providers import provider_for
from .git_transport import PushRejected, WorkspaceError, push_verified
from .git_urls import Repository
from .interfaces import Blocked, Failure, ProviderError, full_sha
from .recording import RecordingError, RecordingRepository
from .revisions import RevisionError, approved_files


async def branch_tip(repo, ref):
    result = await repo.git("ls-remote", "--refs", "--", repo.remote, ref,
                            failure="Could not read the product task ref. Check Git access.")
    if not result:
        return None
    sha, _, observed = result.decode("ascii").strip().partition("\t")
    if observed != ref or not full_sha(sha):
        raise Blocked("The product repository did not advertise a unique task ref.")
    return sha


async def clean_branch(settings, task_id, project):
    if (project.broken or project.source != f"ai/task-{task_id}" or project.target != "master"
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
        repo = RecordingRepository(root, task_id, project.repository, {})
        await repo.initialize()
        tip = await branch_tip(repo, ref)
        if tip is None:
            return "Merged task branch is already absent."
        if tip != project.sha:
            raise Blocked("The product task ref moved from its verified merged head; it was not removed.")
        try:
            default = await repo.default_branch()
        except RecordingError:
            raise RecordingError("Could not resolve the product repository's default branch.") from None
        if default == project.source:
            raise Blocked("The product task ref is the repository's default branch; it was not removed.")
        failure = None
        try:
            await asyncio.to_thread(push_verified, root, identity, ":" + ref, settings.github_git_token_path,
                                    lease=(task_id, project.sha), delete=True)
        except WorkspaceError as exc:
            failure = exc
        observed = await branch_tip(repo, ref)
        if observed is None:
            return "Merged task branch removed."
        if observed != project.sha:
            raise Blocked("The product task ref moved during cleanup; the new head was not removed.")
        raise failure or RecordingError("Could not confirm removal of the product task ref.")


async def sync_specs(engine, row, binding):
    async with engine.connect() as conn:
        recording = await finalization_runs.approved_recording(conn, row.task_id, binding["implementation"],
                                                               binding["approval"])
    if not recording or not recording.branch:
        raise Blocked("Could not identify the approved specification recording for the released implementation.")
    files = approved_files(recording.archive, recording.sha256)

    async def save(parent, candidate):
        async with engine.begin() as conn:
            await finalization_runs.checkpoint(conn, row, parent, candidate)

    with TemporaryDirectory(prefix="harn-meta-finalization-") as directory:
        repo = RecordingRepository(Path(directory), row.task_id, recording.repo_url, files)
        await repo.initialize()
        archive = Archive(repo, row.task_id, binding["stamp"], recording.commit_sha)
        commit = await archive.publish(recording.branch, row.parent_sha, row.candidate_sha, save)
        return f"Specs synced and change archived: {repo.provider.commit_url(commit)}"


async def clean_workspace(settings, engine, task_id):
    async with engine.connect() as conn:
        idle = await artifact_runs.eligible(conn, task_id)
        pending = (await conn.exec_driver_sql("""
            SELECT EXISTS (SELECT 1 FROM draft_runs WHERE task_id=? AND cleaned=0)
            OR EXISTS (SELECT 1 FROM verification_requests q JOIN verification_runs r USING(implementation_id)
                       WHERE q.task_id=? AND r.cleaned=0)
            OR EXISTS (SELECT 1 FROM rebases WHERE task_id=? AND cleaned=0)
        """, (task_id, task_id, task_id))).scalar_one()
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
    async with engine.connect() as conn:
        row = await finalization_runs.pending(conn)
    if row is None:
        return False
    failed = retryable = False
    try:
        binding = json.loads(row.binding)
        if row.kind == "branch":
            detail = await clean_branch(settings, row.task_id, SimpleNamespace(**binding))
        elif row.kind == "spec":
            detail = await sync_specs(engine, row, binding)
        else:
            detail = await clean_workspace(settings, engine, row.task_id)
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
        await finalization_runs.finish(conn, row, detail, failed=failed, retryable=retryable)
    return True
