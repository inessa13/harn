"""Plain events and adapter contracts shared by orchestration handlers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from .git_urls import Host, Repository

if TYPE_CHECKING:
    from .draft_runs import Run
    from .git_transport import Branch
    from .storage import PendingReply, Task


class PullState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"


@dataclass(frozen=True)
class PullRequest:
    repository: Repository
    source: str
    target: str
    number: int
    url: str
    state: PullState
    sha: str
    description: str


@dataclass(frozen=True)
class Inspection:
    pr: PullRequest
    master: str
    merge: str | None
    ready: bool
    destination: str
    draft: bool = False
    counts: tuple[int, int] | None = field(default=None, compare=False)

    merge_state: str | None = field(default=None, compare=False)

    @property
    def conflict(self):
        return self.merge_state == "dirty"

    @property
    def current_base(self):
        return self.destination == self.master


class Failure(StrEnum):
    CREDENTIALS = "missing API credentials"
    DENIED = "access denied or repository unavailable"
    THROTTLED = "rate limit exceeded"
    CONFLICT = "validation or duplicate conflict"
    TRANSPORT = "API unavailable"
    MALFORMED = "invalid API response"
    AMBIGUOUS = "multiple matching pull requests"
    UNCERTAIN = "unknown creation outcome"


class Blocked(Exception):
    """A safe release eligibility diagnostic."""

    def __init__(self, reason, *, stage=None):
        super().__init__(reason)
        self.stage = stage


class ProviderError(Exception):
    def __init__(self, host: Host, operation: str, kind: Failure,
                 status: int | None = None, retry_after: int | None = None):
        self.host = host
        self.operation = operation
        self.kind = kind
        self.status = status
        self.retry_after = retry_after
        suffix = f" (HTTP {status})" if status else ""
        if host == Host.BITBUCKET and status == 401:
            super().__init__(f"Bitbucket API {operation}: authentication failed{suffix}. Check HARN_BITBUCKET_API_TOKEN.")
        else:
            super().__init__(f"{host} {operation}: {kind}{suffix}.")


def full_sha(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value))


class GitProvider(Protocol):
    repository: Repository

    async def inspect_pull(self, number: int) -> Inspection: ...
    async def parents(self, sha: str) -> list[str]: ...
    async def ancestor(self, base: str, tip: str) -> bool: ...
    async def compare(self, base: str, tip: str, *, counts: bool = False) -> tuple[bool, tuple[int, int] | None]: ...
    async def release_version_passed(self, live: Inspection) -> bool: ...
    async def merge(self, expected: Inspection) -> str | None: ...
    async def version_tags(self, shas: set[str]) -> dict[str, str]: ...
    def resolve_branch(self, target: str = "") -> Branch: ...
    def commit_url(self, sha: str) -> str: ...
    async def find_pull_request(self, source: str, target: str, *, open_only: bool = False) -> PullRequest | None: ...
    async def create_pull_request(self, source: str, target: str, title: str, approval_url: str) -> PullRequest: ...


@dataclass(frozen=True)
class RunEvent:
    status: str
    output: bytes = b""
    failure: str | None = None


class RuntimeRunner(Protocol):
    def observe(self, run: Run) -> RunEvent: ...
    def create(self, run: Run) -> None: ...
    def start(self, run: Run) -> None: ...
    def stop(self, run: Run) -> None: ...
    def cleanup(self, run: Run) -> None: ...
    def inspect_heads(self, run: Run) -> dict[str, str]: ...


@dataclass(frozen=True)
class Delivery:
    message_id: int | None = None
    sent_at: int | None = None
    retry_after: int | None = None


class ChatNotifier(Protocol):
    async def deliver(self, reply: PendingReply) -> Delivery: ...


class TaskTracker(Protocol):
    async def task(self, chat_id: int, thread_id: int) -> Task | None: ...
    async def history(self, task_id: int) -> list[str]: ...
    async def next_reply(self, now: int) -> PendingReply | None: ...
    async def set_next_attempt(self, reply: PendingReply, timestamp: int | None) -> None: ...
    async def finish_delivery(self, reply: PendingReply, message_id: int, sent_at: int) -> None: ...
