"""Publish approved specification snapshots with an isolated Git index."""

import asyncio
import fcntl
import logging
import os
import signal
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy.exc import OperationalError

from . import status
from .config import Settings
from .decline import work_guard
from .git_providers import provider_for
from .git_transport import GitAccess, git_access, git_environment
from .git_urls import Repository
from .revisions import RevisionError, approved_files
from .spec_recordings import Recording, RecordingQueue


log = logging.getLogger(__name__)
GIT_TIMEOUT = 60


class RecordingError(Exception):
    pass


class RecordingRepository:
    def __init__(self, root: Path, task_id: int, repo_url: str, files: dict[str, bytes],
                 settings: Settings | None = None):
        self.root = root
        self.provider = provider_for(Repository.parse(repo_url), settings)
        self.settings = settings
        self.path = f"openspec/changes/task-{task_id}"
        self.files = files
        self.blobs: dict[bytes, bytes] = {}

    async def remote_git(self, command: str, options: tuple[str, ...], ref: str, *,
                         failure: str, env: dict[str, str] | None = None) -> bytes:
        with git_access(self.provider.repository, self.settings) as access:
            return await self.git(command, *options, "--", access.url, ref, access=access, env=env, failure=failure)

    async def git(
        self, command: str, *args: str, data: bytes | None = None,
        env: dict[str, str] | None = None, absent: int | None = None,
        failure: str = "", access: GitAccess | None = None,
    ) -> bytes | None:
        status.working(GIT_TIMEOUT + 10)
        process = await asyncio.create_subprocess_exec(
            "git", "--no-replace-objects", "--git-dir", str(self.root),
            "-c", f"core.hooksPath={self.root / 'hooks'}",
            "-c", "core.protectHFS=true", "-c", "core.protectNTFS=true",
            *(access.options if access else ()), command, *args,
            env={**(access.env if access else git_environment()), "GIT_INDEX_FILE": str(self.root / "index"),
                 **(env or {})},
            stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(data), GIT_TIMEOUT)
        except (TimeoutError, asyncio.CancelledError) as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.communicate()
            if isinstance(exc, asyncio.CancelledError):
                raise
            reason = f"Git {command} timed out. {failure}".rstrip()
            raise RecordingError(access.failure(command, b"timed out", reason) if access else reason) from None
        if process.returncode == 0:
            return stdout
        if process.returncode == absent:
            return None
        # Transport diagnostics may contain credentials.
        reason = failure or f"Git {command} failed (exit code {process.returncode})."
        raise RecordingError(access.failure(command, stderr, reason) if access else reason)

    async def initialize(self) -> None:
        await self.git("init", "--bare", "--template=", "--object-format=sha1")
        hooks = self.root / "hooks"
        hooks.mkdir()
        # Git checks the advertised old SHA again on the server. Checking it here
        # also rejects a rewind to an ancestor that an ordinary push could fast-forward.
        hook = hooks / "pre-push"
        hook.write_text(
            '#!/bin/sh\n'
            'while read -r local_ref local_sha remote_ref remote_sha; do\n'
            '    test "$remote_sha" = "$HARN_RECORDING_PARENT" || exit 1\n'
            'done\n',
            encoding="ascii",
        )
        hook.chmod(0o700)
        for path, data in self.files.items():
            blob = await self.git("hash-object", "--no-filters", "-w", "--stdin", data=data)
            self.blobs[f"{self.path}/{path}".encode()] = blob.strip()

    async def default_branch(self) -> str:
        output = await self.remote_git(
            "ls-remote", ("--symref",), "HEAD",
            failure="Could not resolve the meta-repository HEAD. Check the repository URL and Git read access.",
        )
        for line in output.decode("utf-8", errors="replace").splitlines():
            value, _, ref = line.partition("\t")
            if ref == "HEAD" and value.startswith("ref: refs/heads/"):
                return value.removeprefix("ref: refs/heads/")
        raise RecordingError("The meta-repository did not advertise a default branch.")

    async def fetch(self, ref: str) -> str:
        await self.remote_git(
            "fetch", ("--no-tags", "--no-recurse-submodules"), ref,
            failure=f"Could not fetch {ref}. Check that the branch exists and the service has Git read access.",
        )
        return (await self.git("rev-parse", "--verify", "FETCH_HEAD^{commit}")).decode().strip()

    async def includes(self, ancestor: str, head: str) -> bool:
        if await self.git("cat-file", "-t", ancestor, absent=128) != b"commit\n":
            return False
        return await self.git("merge-base", "--is-ancestor", ancestor, head, absent=1) is not None

    async def changed_since(self, parent: str, head: str) -> bool:
        changes = await self.git("rev-list", "--full-history", "-1", f"{parent}..{head}", "--", self.path)
        return bool(changes)

    async def verify_tree(self, sha: str) -> None:
        tree = await self.git("ls-tree", "-rz", sha, "--", self.path)
        expected = {b"100644 blob " + blob + b"\t" + path for path, blob in self.blobs.items()}
        if set(tree.rstrip(b"\0").split(b"\0")) != expected:
            raise RecordingError("The commit tree does not match the approved archive.")

    async def task_tree(self, sha: str) -> bytes:
        for directory in ("openspec", "openspec/changes"):
            entries = await self.git("ls-tree", "-z", sha, "--", directory)
            if entries and not entries.startswith(b"040000 tree "):
                raise RecordingError(f"The meta-repository path {directory} must be a directory.")
        return await self.git("ls-tree", "-z", sha, "--", self.path)

    async def path_commit(self, parent: str, timestamp: str, message: str) -> str:
        await self.task_tree(parent)
        await self.git("read-tree", parent)
        paths = await self.git("ls-files", "-z", "--", self.path)
        removals = b"".join(b"0 " + b"0" * 40 + b"\t" + path + b"\0" for path in paths.split(b"\0") if path)
        additions = b"".join(b"100644 " + blob + b"\t" + path + b"\0" for path, blob in self.blobs.items())
        await self.git("update-index", "-z", "--index-info", data=removals + additions)
        tree = (await self.git("write-tree")).decode().strip()
        return await self.commit_tree(tree, parent, timestamp, message)

    async def commit_tree(self, tree: str, parent: str, timestamp: str, message: str) -> str:
        author = {
            "GIT_AUTHOR_NAME": "harn", "GIT_AUTHOR_EMAIL": "harn@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "harn", "GIT_COMMITTER_EMAIL": "harn@users.noreply.github.com",
            "GIT_AUTHOR_DATE": f"{timestamp} +0000", "GIT_COMMITTER_DATE": f"{timestamp} +0000",
        }
        return (await self.git("commit-tree", "--no-gpg-sign", tree, "-p", parent,
                               "-m", message, env=author)).decode().strip()

    async def build_commit(self, job: Recording, parent: str) -> str:
        message = (f"Record approved specification for task #{job.task_id} v{job.revision}\n\n"
                   f"Approved snapshot SHA-256: {job.sha256}")
        sha = await self.path_commit(parent, job.approved_at, message)
        await self.verify_tree(sha)
        return sha

    async def push(self, ref: str, parent: str, candidate: str) -> None:
        await self.remote_git(
            "push", ("--no-follow-tags", "--recurse-submodules=no"), f"{candidate}:{ref}",
            env={"HARN_RECORDING_PARENT": parent},
            failure=f"Could not push to {ref}. Check the service's Git write access and branch restrictions.",
        )


async def reconcile(queue: RecordingQueue, job: Recording, repo: RecordingRepository) -> str:
    branch = job.branch
    if not branch:
        branch = await repo.default_branch()
        await queue.save_branch(job, branch)
    ref = f"refs/heads/{branch}"
    await repo.git("check-ref-format", ref, failure="The saved meta-repository branch name is invalid.")
    head = await repo.fetch(ref)
    while True:
        if job.candidate_sha and await repo.includes(job.candidate_sha, head):
            await repo.verify_tree(job.candidate_sha)
            return job.candidate_sha

        advanced = job.parent_sha is not None and head != job.parent_sha
        if advanced:
            if not await repo.includes(job.parent_sha, head):
                raise RecordingError(f"The history of {ref} was rewritten after recording began.")
            if await repo.changed_since(job.parent_sha, head):
                raise RecordingError(f"{ref} changed the task tree at {repo.path} during recording.")
            if job.rebuilt:
                raise RecordingError(f"{ref} advanced again after the candidate was rebuilt.")

        candidate = await repo.build_commit(job, head)
        if job.candidate_sha and not advanced and job.candidate_sha != candidate:
            raise RecordingError("The saved commit candidate could not be reproduced.")
        if candidate != job.candidate_sha:
            await queue.save_candidate(job, head, candidate, job.rebuilt or advanced)
            job = replace(job, parent_sha=head, candidate_sha=candidate, rebuilt=job.rebuilt or advanced)
        push_error = None
        if not await queue.active(job):
            raise RecordingError("Recording stopped because the task is no longer active.")
        try:
            await repo.push(ref, head, candidate)
        except RecordingError as exc:
            push_error = exc
        head = await repo.fetch(ref)
        if await repo.includes(candidate, head):
            await repo.verify_tree(candidate)
            return candidate
        if push_error is None:
            raise RecordingError(f"The accepted commit is missing from {ref} after push. Check the branch history.")
        if head == job.parent_sha:
            raise push_error


async def record_one(settings: Settings, queue: RecordingQueue) -> bool:
    # One recorder per SQLite database, including during service replacement.
    with settings.database_path.with_suffix(".recording.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        job = await queue.next_recording()
        if job is None:
            return False
        with work_guard(settings.database_path, job.task_id) as acquired:
            if not acquired or not await queue.active(job):
                return False
            await record_claimed(settings, queue, job)
        return True


async def record_claimed(settings, queue, job):
    try:
        files = await asyncio.to_thread(approved_files, job.archive, job.sha256)
        with TemporaryDirectory(prefix="harn-recording-") as root:
            repo = RecordingRepository(Path(root), job.task_id, job.repo_url, files, settings)
            await repo.initialize()
            sha = await reconcile(queue, job, repo)
            link = repo.provider.commit_url(sha)
    except (RecordingError, RevisionError, ValueError) as exc:
        await queue.finish(job, error=str(exc))
        log.warning("Task #%s specification recording failed: %s", job.task_id, exc)
    except OSError:
        error = "Could not access the temporary Git repository or run Git."
        await queue.finish(job, error=error)
        log.warning("Task #%s specification recording failed: %s", job.task_id, error)
    else:
        await queue.finish(job, commit=(sha, link))


async def run_recordings(settings: Settings, queue: RecordingQueue) -> None:
    while True:
        try:
            recorded = await record_one(settings, queue)
            status.checkpoint()
            if not recorded:
                await asyncio.sleep(1)
        except OperationalError:
            status.retrying(3)
            log.warning("SQLite temporarily unavailable for specification recording")
            await asyncio.sleep(3)
