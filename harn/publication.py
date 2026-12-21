"""Reconcile a verified implementation without replaying completed writes."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .git_urls import Repository
from .interfaces import Failure, GitProvider, ProviderError, PullRequest, PullState


@dataclass(frozen=True)
class Project:
    alias: str
    repository: Repository
    target: str
    base: str
    sha: str
    create_attempt: int | None = None
    number: int | None = None
    url: str | None = None


@dataclass(frozen=True)
class Batch:
    task_id: int
    token: str
    attempt: int
    approval: str
    projects: tuple[Project, ...]

    @property
    def source(self):
        return f"ai/task-{self.task_id}"


class PublicationError(Exception):
    """Only safe diagnostics may cross the adapter boundary."""

    def __init__(self, alias: str | None, operation: str, reason: str):
        self.alias = alias
        self.operation = operation
        super().__init__(reason)


class Journal(Protocol):
    async def claim(self) -> Batch | None: ...
    async def record(self, batch: Batch, project: Project, tip: str | None, *,
                     phase: str | None = None, pr: PullRequest | None = None) -> None: ...
    async def finish(self, batch: Batch, error: PublicationError | None = None) -> None: ...


class GitPublisher(Protocol):
    def preflight(self, batch: Batch) -> None: ...
    def tip(self, batch: Batch, project: Project) -> str | None: ...
    def push(self, batch: Batch, project: Project) -> None: ...


# An earlier POST can become visible only after the service has restarted.
VISIBILITY_DELAYS = (1, 2, 4)


async def read_tip(journal: Journal, git: GitPublisher, batch: Batch, p: Project) -> str | None:
    tip = await asyncio.to_thread(git.tip, batch, p)
    await journal.record(batch, p, tip)
    if tip is not None and tip != p.sha:
        raise PublicationError(p.alias, "branch conflict", f"Expected {p.sha}, found {tip}.")
    return tip


async def ensure_branch(journal: Journal, git: GitPublisher, batch: Batch, p: Project) -> None:
    if await read_tip(journal, git, batch, p) is None:
        if p.number is not None:
            raise PublicationError(p.alias, "branch lookup", "The confirmed PR branch is missing.")
        await journal.record(batch, p, None, phase="pushing")
        failure = None
        try:
            await asyncio.to_thread(git.push, batch, p)
        except PublicationError as exc:
            failure = exc
        if await read_tip(journal, git, batch, p) is None:
            raise failure or PublicationError(p.alias, "push", "Remote branch still missing after push.")
    if p.create_attempt is None and p.number is None:
        await journal.record(batch, p, p.sha, phase="pushed")


def validate_pr(batch: Batch, p: Project, pr: PullRequest) -> None:
    if pr.state != PullState.OPEN:
        raise PublicationError(p.alias, "PR validation", "Matching PR is closed or merged.")
    link = r"(?:^|[\s(<])" + re.escape(batch.approval) + r"(?=$|[\s)>])"
    if (pr.repository != p.repository or pr.source != batch.source or pr.target != p.target
            or pr.sha != p.sha or not re.search(link, pr.description)):
        raise PublicationError(p.alias, "PR validation", "Repository, branches, SHA or approval link mismatch.")
    if p.number is not None and (pr.number, pr.url) != (p.number, p.url):
        raise PublicationError(p.alias, "PR validation", "Previously confirmed PR identity changed.")


async def reconcile_pr(journal: Journal, git: GitPublisher, provider: GitProvider, batch: Batch,
                       p: Project, *, after_create: bool = False) -> PullRequest | None:
    pr = await provider.find_pull_request(batch.source, p.target)
    if pr is not None:
        return pr
    if p.number is not None:
        raise PublicationError(p.alias, "PR lookup", "Previously confirmed PR is missing.")
    if after_create or p.create_attempt is not None:
        for delay in VISIBILITY_DELAYS:
            await asyncio.sleep(delay)
            if await read_tip(journal, git, batch, p) is None:
                raise PublicationError(p.alias, "PR lookup", "Task branch disappeared.")
            pr = await provider.find_pull_request(batch.source, p.target)
            if pr is not None:
                return pr
        if after_create or p.create_attempt == batch.attempt:
            raise PublicationError(p.alias, "PR lookup", "Creation outcome unknown. Check the provider before retry.")
    return None


async def publish_project(journal: Journal, git: GitPublisher, provider: GitProvider, batch: Batch, p: Project):
    await ensure_branch(journal, git, batch, p)
    pr = await reconcile_pr(journal, git, provider, batch, p)
    if pr is None:
        await journal.record(batch, p, p.sha, phase="creating")
        try:
            pr = await provider.create_pull_request(batch.source, p.target, f"Task #{batch.task_id}", batch.approval)
        except ProviderError as exc:
            if exc.kind not in (Failure.UNCERTAIN, Failure.CONFLICT):
                raise
            if await read_tip(journal, git, batch, p) is None:
                raise PublicationError(p.alias, "PR lookup", "Task branch disappeared.") from None
            pr = await reconcile_pr(journal, git, provider, batch, p, after_create=True)
    validate_pr(batch, p, pr)
    await journal.record(batch, p, p.sha, phase="confirmed", pr=pr)


async def publish_one(journal: Journal, git: GitPublisher, provider_for: Callable[[Repository], GitProvider]) -> bool:
    batch = await journal.claim()
    if batch is None:
        return False
    try:
        await asyncio.to_thread(git.preflight, batch)
        for project in batch.projects:
            if project.sha != project.base:
                try:
                    await publish_project(journal, git, provider_for(project.repository), batch, project)
                except ProviderError as exc:
                    raise PublicationError(project.alias, "PR " + exc.operation, str(exc)) from None
    except PublicationError as exc:
        await journal.finish(batch, exc)
    else:
        await journal.finish(batch)
    return True
