import asyncio
import fcntl
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import docker
from docker.errors import DockerException
from sqlalchemy.exc import OperationalError

from . import artifact_runs, finalization_runs
from .decline import work_guard
from .git_providers import provider_for
from .git_urls import Repository
from .interfaces import ProviderError, PullState
from .recording import RecordingError, RecordingRepository
from .status import checkpoint, retrying


log = logging.getLogger(__name__)
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


def running_runtime(settings, task_id):
    root = settings.host_workspace_root or settings.workspace_root.resolve()
    task = root / str(task_id)
    client = docker.from_env(timeout=5)
    try:
        for container in client.containers.list(all=True, sparse=True):
            attrs = container.attrs
            if attrs["State"] not in {"running", "paused", "restarting"}:
                continue
            if any(mount["Type"] == "bind" and Path(mount["Source"]).is_relative_to(task)
                   for mount in attrs["Mounts"]):
                return True
        return False
    finally:
        client.close()


async def runtime_blocker(settings, task_id):
    try:
        with work_guard(settings.database_path, task_id) as idle:
            if not idle:
                return "Outstanding task work has not stopped. Try again once it has finished settling."
        if await asyncio.to_thread(running_runtime, settings, task_id):
            return "A live runtime still uses this task's workspace. Try again when it has stopped."
    except (DockerException, KeyError, OSError):
        return "Could not verify runtime activity. Check Docker access and try again."
    return None


def mount_id(descriptor):
    with open(f"/proc/self/fdinfo/{descriptor}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line
    raise OSError("Could not identify the workspace mount")


def remove_tree(parent, name, expected_mount, *, top=False):
    try:
        child = os.open(name, DIRECTORY, dir_fd=parent)
    except FileNotFoundError:
        return
    except NotADirectoryError:
        if top:
            raise
        os.unlink(name, dir_fd=parent)
        return
    try:
        if mount_id(child) != expected_mount:
            raise OSError("Unexpected workspace mount boundary")
        for entry in os.listdir(child):
            remove_tree(child, entry, expected_mount)
        opened = os.fstat(child)
        named = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino):
            raise OSError("Workspace directory changed during cleanup")
        os.rmdir(name, dir_fd=parent)
    finally:
        os.close(child)


def remove_workspace(root, task_id):
    if type(task_id) is not int or task_id <= 0:
        raise OSError("Invalid task ID")
    try:
        parent = os.open(root, DIRECTORY)
    except FileNotFoundError:
        return
    try:
        remove_tree(parent, str(task_id), mount_id(parent), top=True)
    finally:
        os.close(parent)


async def verify_deletion(repo, parent, candidate):
    paths = await repo.git("diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", "-z", parent, candidate)
    prefix = repo.path.encode() + b"/"
    if not paths or any(not path.startswith(prefix) for path in paths.rstrip(b"\0").split(b"\0")):
        raise RecordingError("The deletion commit changes paths outside the task's OpenSpec directory.")
    if await repo.task_tree(candidate):
        raise RecordingError("The deletion commit still contains the task's OpenSpec directory.")


async def delete_recording(repo, job, target, save_candidate):
    ref = f"refs/heads/{target.branch}"
    await repo.git("check-ref-format", ref, failure="The saved meta-repository branch name is invalid.")
    head = await repo.fetch(ref)
    candidate, parent = target.candidate_sha, target.parent_sha
    for attempt in range(3):
        tree = await repo.task_tree(head)
        if candidate and await repo.includes(candidate, head):
            await verify_deletion(repo, parent, candidate)
            if tree or await repo.changed_since(candidate, head):
                raise RecordingError("The task change was edited or restored after the deletion commit.")
            return f"deleted in {repo.provider.commit_url(candidate)}"
        if parent and head != parent:
            if not await repo.includes(parent, head):
                raise RecordingError("The saved branch was rewritten during cleanup.")
            if await repo.changed_since(parent, head):
                raise RecordingError("The task change was edited during cleanup.")
        if not tree:
            return "already absent"
        if attempt == 2:
            raise RecordingError("The saved branch is still advancing. Try cleanup again when it is stable.")
        if not tree.startswith(b"040000 tree "):
            raise RecordingError("The recorded OpenSpec path is not a directory.")
        for recorded in json.loads(target.recordings):
            if await repo.includes(recorded, head):
                if tree == await repo.task_tree(recorded):
                    break
                raise RecordingError("The task change differs from Harn's saved recording.")
        else:
            raise RecordingError("No saved recording is reachable on this branch for the task change.")
        rebuilt = await repo.path_commit(head, str(job.accepted_at), f"Delete OpenSpec change for task #{job.task_id}")
        if head == parent and candidate != rebuilt:
            raise RecordingError("The saved deletion commit could not be reproduced.")
        await verify_deletion(repo, head, rebuilt)
        await save_candidate(head, rebuilt)
        parent, candidate = head, rebuilt
        push_error = None
        try:
            await repo.push(ref, parent, candidate)
        except RecordingError as exc:
            push_error = exc
        head = await repo.fetch(ref)
        if head == parent:
            if push_error:
                raise push_error
            raise RecordingError("Could not confirm the deletion commit on the saved branch.")


async def clean_target(settings, engine, job, target):
    key = (job.task_id, target.position)

    async def save_candidate(parent, candidate):
        async with engine.begin() as conn:
            await conn.exec_driver_sql("""
                UPDATE artifact_targets SET parent_sha=?,candidate_sha=? WHERE task_id=? AND position=?
            """, (parent, candidate, *key))

    with TemporaryDirectory(prefix="harn-delete-") as root:
        repo = RecordingRepository(Path(root), job.task_id, target.repo_url, {}, settings)
        await repo.initialize()
        outcome = await delete_recording(repo, job, target, save_candidate)
    async with engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE artifact_targets SET outcome=? WHERE task_id=? AND position=?", (outcome, *key))


async def cleanup_one(settings, store):
    engine = store.engine
    with settings.database_path.with_suffix(".artifacts.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        async with engine.begin() as conn:
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
            job = (await conn.exec_driver_sql("""
                SELECT * FROM artifact_jobs WHERE state IN ('queued','running') ORDER BY task_id LIMIT 1
            """)).first()
            if job is None:
                return False
            protected = await finalization_runs.protects_change(conn, job.task_id)
            await conn.exec_driver_sql("UPDATE artifact_jobs SET state='running' WHERE task_id=?", (job.task_id,))
            targets = (await conn.exec_driver_sql("""
                SELECT * FROM artifact_targets WHERE task_id=? AND outcome IS NULL ORDER BY position
            """, (job.task_id,))).all()
            publications = (await conn.exec_driver_sql("""
                SELECT alias,repository,source,pr_number,pr_url,target FROM publications
                WHERE task_id=? AND (phase='confirmed' OR create_attempt IS NOT NULL)
                UNION
                SELECT p.alias,p.repository,p.source,json_extract(v.snapshot,'$.number'),json_extract(v.snapshot,'$.url'),p.target
                FROM publications p JOIN rebases r USING(task_id,alias) JOIN release_previews v USING(token)
                WHERE p.task_id=? AND r.confirmed=1 AND json_extract(v.snapshot,'$.previous_pr') IS NOT NULL
            """, (job.task_id, job.task_id))).all()
        if protected:
            await artifact_runs.finish(engine, job.task_id, artifact_runs.PROTECTED, protected=True)
            return True
        for project in publications:
            try:
                repo = Repository.parse(project.repository)
                provider = provider_for(repo, settings)
                if project.pr_number is None:
                    pull = await provider.find_pull_request(project.source, project.target)
                    if pull is None:
                        continue
                else:
                    pull = (await provider.inspect_pull(project.pr_number)).pr
                    if (pull.number, pull.url) != (project.pr_number, project.pr_url):
                        raise ValueError
                if (pull.repository, pull.source) != (repo, project.source):
                    raise ValueError
            except (ProviderError, ValueError, OSError):
                await artifact_runs.finish(engine, job.task_id,
                                           f"{project.alias}: Could not rule out an external merge. Check PR access.")
                return True
            if pull.state == PullState.MERGED:
                await artifact_runs.finish(engine, job.task_id,
                                           f"{project.alias}: PR is merged. Confirm the staging release from /details.",
                                           protected=True)
                return True
        if reason := await runtime_blocker(settings, job.task_id):
            await artifact_runs.finish(engine, job.task_id, f"Workspace: {reason}")
            return True
        for target in targets:
            try:
                await clean_target(settings, engine, job, target)
            except (RecordingError, ValueError, OSError) as exc:
                reason = str(exc) if isinstance(exc, RecordingError) else "Could not prepare Git cleanup."
                await artifact_runs.finish(engine, job.task_id, f"Meta-repository {target.repo_url} · {target.branch}: {reason}")
                return True
        removal = asyncio.create_task(asyncio.to_thread(remove_workspace, settings.workspace_root, job.task_id))
        try:
            await asyncio.shield(removal)
        except asyncio.CancelledError:
            await asyncio.gather(removal, return_exceptions=True)
            raise
        except (OSError, RecursionError):
            await artifact_runs.finish(engine, job.task_id, "Workspace: Could not safely remove all local artifacts. "
                                       "Check directory permissions, entry types and mounts. Local removal may be partial.")
        else:
            await artifact_runs.finish(engine, job.task_id, None)
        return True


async def run_artifact_deletions(settings, store):
    from .finalization import finalize_one

    while True:
        try:
            with settings.database_path.with_suffix(".finalization.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    finalized = False
                else:
                    finalized = await finalize_one(settings, store)
            cleaned = await cleanup_one(settings, store)
            checkpoint()
            if not cleaned and not finalized:
                await asyncio.sleep(1)
        except OperationalError:
            retrying(3)
            log.warning("SQLite temporarily unavailable for artifact deletion")
            await asyncio.sleep(3)
