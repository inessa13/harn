"""Run one recoverable Codex container against a task's isolated workspace."""

import asyncio
import fcntl
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from time import time
from uuid import UUID

import docker
from docker.errors import ContainerError, DockerException, ImageNotFound, NotFound
from docker.types import LogConfig, Mount
from requests.exceptions import RequestException
from sqlalchemy.exc import OperationalError

from .config import Settings
from .draft_runs import DraftError, DraftQueue, Run, parse_result
from .implementation import ImplementationError, implementation_prompt, parse_implementation, restore_change
from .revisions import RevisionError, capture
from .storage import Store
from .workspace import WorkspaceError, checkout_path, repository_identity


log = logging.getLogger(__name__)
RUN_SECONDS = 30 * 60


def codex_command(run: Run) -> list[str]:
    if run.model is None:
        raise DraftError("The Codex reservation has no saved model.")
    command = ["exec", "--sandbox", "danger-full-access"]
    if run.resume_thread:
        command.append("resume")
    command.extend(["--json", "--skip-git-repo-check", "--ignore-user-config", "-m", run.model,
                    "-c", 'model_provider="harn"', "-c", 'model_providers.harn.name="harn"',
                    "-c", 'model_providers.harn.base_url="http://model-proxy:8080/v1"',
                    "-c", 'model_providers.harn.wire_api="responses"'])
    if run.resume_thread:
        command.append(run.resume_thread)
    if run.implementing:
        return [*command, "--", implementation_prompt(run)]
    prompt = (
        f"Draft the shared OpenSpec change in openspec/changes/task-{run.task_id}/. "
        f"Read the selected projects under repos/: {json.dumps(run.projects)}. "
        "If returning from implementation, revise the specification for fresh approval, preserve partial "
        "project work and do not resume implementation yet. "
        "Use English and produce proposal.md, design.md, specs and tasks.md. "
        "When revising a draft, summarize the edits made in response to the member's feedback. "
        'Return only JSON: {"questions":["..."]} if clarification is needed, '
        'or {"summary":"..."} when the draft is ready for review.\n\n' + run.input
    )
    return [*command, "--", prompt]


def worker_mounts(settings: Settings, run: Run, *, inspect: bool = False) -> list[Mount]:
    root = settings.workspace_root.absolute()
    task = root / str(run.task_id)
    host = settings.host_workspace_root or root
    paths = [(task / ".codex", False), (task / "openspec/config.yaml", True),
             (task / f"openspec/changes/task-{run.task_id}", False)]
    if inspect:
        paths = []
    paths.extend((checkout_path(task, alias), inspect or not run.implementing) for alias in run.projects)
    mounts = []
    for path, readonly in paths:
        relative = path.relative_to(root)
        if path.resolve(strict=True) != root.resolve() / relative or not host.is_absolute():
            raise DraftError("Check the task workspace bind paths.")
        mounts.append(Mount(str(Path("/task") / path.relative_to(task)), str(host / relative),
                            type="bind", read_only=readonly))
    return mounts


class RuntimeRunner:
    def __init__(self, client: docker.DockerClient, settings: Settings, *, user: str | None = None):
        self.client = client
        self.settings = settings
        self.user = user if user is not None else f"{os.getuid()}:{os.getgid()}"

    def find(self, run: Run):
        try:
            return self.client.containers.get(f"harn-draft-{run.run_id}")
        except NotFound:
            return None

    def create(self, run: Run):
        try:
            mounts = worker_mounts(self.settings, run)
        except (OSError, WorkspaceError) as exc:
            raise DraftError("The prepared workspace could not be mounted.") from exc
        network = self.settings.implementation_network if run.implementing else self.settings.worker_network
        options = {"tmpfs": {"/tmp": "rw,nosuid,nodev,mode=1777"}}
        if run.implementing:
            # Dependency archives, caches and build trees can exceed the host's RAM.
            mounts.append(Mount("/tmp", source="", type="volume"))
            options = {
                "mem_limit": self.settings.implementation_memory_mib * 1024**2,
                "environment": {
                    "GIT_AUTHOR_NAME": "harn", "GIT_COMMITTER_NAME": "harn",
                    "GIT_AUTHOR_EMAIL": "harn@localhost", "GIT_COMMITTER_EMAIL": "harn@localhost",
                },
            }
        try:
            self.client.networks.get(network)
        except NotFound as exc:
            raise DraftError(f"Worker network '{network}' is missing. Check the model-proxy Compose project.") from exc
        image = self.settings.worker_image
        try:
            return self.client.containers.create(
                image, codex_command(run),
                name=f"harn-draft-{run.run_id}", network=network,
                mounts=mounts, read_only=True, **options,
                user=self.user, cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                log_config=LogConfig(type="json-file"), use_config_proxy=False, detach=True,
            )
        except ImageNotFound as exc:
            raise DraftError(f"Worker image '{image}' is missing. Run 'docker compose build worker'.") from exc

    def inspect_heads(self, run: Run) -> dict[str, str]:
        # Repository-local config is untrusted. Never invoke Git on these paths
        # in the orchestrator, which can access deployment keys and the socket.
        try:
            script = Path(__file__).with_name("inspect_checkouts.py").read_text()
            bases = {alias: base["sha"] for alias, base in run.bases.items()}
            output = self.client.containers.run(
                self.settings.worker_image, ["-I", "-c", script, f"ai/task-{run.task_id}", json.dumps(bases)],
                entrypoint="python3", network_mode="none", mounts=worker_mounts(self.settings, run, inspect=True),
                user=self.user, read_only=True, cap_drop=["ALL"], security_opt=["no-new-privileges"],
                remove=True, use_config_proxy=False, stderr=False,
            )
            return checked_heads(run, json.loads(output))
        except (OSError, ValueError, WorkspaceError, ContainerError, ImageNotFound) as exc:
            raise DraftError("Offline Git inspection failed. Check the worker image and checkouts.") from exc


def checked_heads(run: Run, checks: dict) -> dict[str, str]:
    if not isinstance(checks, dict) or set(checks) != set(run.projects):
        raise DraftError("Missing Git inspection results.")
    heads = {}
    for alias, check in checks.items():
        if not isinstance(check, dict):
            raise DraftError(f"{alias}: Invalid Git inspection result.")
        if "error" in check:
            raise DraftError(f"{alias}: {check['error']}")
        if not isinstance(check.get("origin"), str) or not isinstance(check.get("sha"), str):
            raise DraftError(f"{alias}: Missing origin or commit SHA.")
        try:
            if repository_identity(check["origin"]) != repository_identity(run.bases[alias]["url"]):
                raise DraftError(f"{alias}: Unexpected origin.")
        except WorkspaceError as exc:
            raise DraftError(f"{alias}: Invalid origin.") from exc
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", check["sha"]):
            raise DraftError(f"{alias}: Invalid commit SHA.")
        heads[alias] = check["sha"]
    return heads


def events(output: bytes):
    for line in output.splitlines():
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError
            yield event
        except (ValueError, RecursionError):
            raise DraftError("Codex returned an invalid JSON event.") from None


def reported_thread(output: bytes, expected: str | None) -> str | None:
    for event in events(output):
        if event["type"] == "thread.started":
            try:
                thread = str(UUID(event["thread_id"]))
            except (ValueError, TypeError, KeyError, AttributeError):
                raise DraftError("Codex returned an invalid thread ID.") from None
            if expected and thread != expected:
                raise DraftError("Codex resumed a different thread.")
            return thread
    return None


def draft_result(output: bytes, *, implementing: bool = False) -> dict:
    message = None
    completed = False
    for event in events(output):
        item = event.get("item")
        if event["type"] == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message":
            message = item.get("text")
        if event["type"] == "turn.failed":
            raise DraftError("Codex reported a failed turn.")
        if event["type"] == "turn.completed":
            completed = True
    parse = parse_implementation if implementing else parse_result
    if not completed:
        raise DraftError("Codex exited before completing its turn. Check the worker logs and available memory.")
    return parse(message if isinstance(message, str) else None)


async def reconcile(queue: DraftQueue, runtime: RuntimeRunner, run: Run) -> None:
    container = await asyncio.to_thread(runtime.find, run)
    if run.state in {"completed", "failed"}:
        if container is not None:
            await asyncio.to_thread(container.remove, v=True)
        await queue.cleaned(run)
        return

    if container is None:
        if run.state == "launched":
            raise DraftError("The launched Codex container is missing.")
        if time() >= run.deadline:
            raise DraftError("The Codex worker timed out before launch.")
        if run.implementing and not run.initialized:
            archive = await queue.approved_archive(run)
            await asyncio.to_thread(restore_change, runtime.settings.workspace_root, run, archive)
            await queue.initialized(run)
        container = await asyncio.to_thread(runtime.create, run)

    if run.state == "reserved":
        await queue.launched(run)
    expired = time() >= run.deadline
    status = container.status
    if status == "created" and not expired:
        await asyncio.to_thread(container.start)
        return

    # Docker retains stdout after exit. A restart can replay the same stream.
    if status == "running" and run.thread_id and not expired:
        return
    output = await asyncio.to_thread(container.logs, stderr=False)
    thread_error = None
    try:
        thread_id = reported_thread(output, run.thread_id or run.resume_thread)
        if thread_id:
            await queue.thread(run, thread_id)
    except DraftError as exc:
        thread_error = exc
        thread_id = None
    if status in {"exited", "dead"}:
        state = container.attrs["State"]
        if datetime.fromisoformat(state["FinishedAt"]).timestamp() > run.deadline:
            raise DraftError("The Codex worker timed out.")
        if state.get("OOMKilled"):
            raise DraftError("Docker reported an out-of-memory kill in the Codex worker. "
                             "Check worker and host memory before retrying.")
        if state["ExitCode"] != 0 or status == "dead":
            raise DraftError(f"Codex exited with code {state['ExitCode']}.")
        if thread_error:
            raise thread_error
        if not thread_id:
            raise DraftError("Codex did not report a thread ID.")
        result = draft_result(output, implementing=run.implementing)
        if run.implementing:
            heads = None
            if "requirement" not in result:
                heads = await asyncio.to_thread(runtime.inspect_heads, run)
                changed = any(sha != run.bases[alias]["sha"] for alias, sha in heads.items())
                if changed != ("changes" in result):
                    raise DraftError("The implementation report disagrees with the local commits. "
                                     "Explain existing coverage if all projects are unchanged.")
            await queue.finish(run, result=result, heads=heads)
        elif "summary" in result:
            await publish_review(runtime.settings, queue, run.run_id, run.task_id, result)
        else:
            await queue.finish(run, result=result)
    elif expired:
        if status != "created":
            await asyncio.to_thread(container.stop, timeout=5)
        raise DraftError("The Codex worker timed out.")


async def process_run(queue: DraftQueue, runtime: RuntimeRunner, run: Run) -> None:
    try:
        await reconcile(queue, runtime, run)
    except (DraftError, ImplementationError) as exc:
        await queue.finish(run, error=str(exc))
        log.warning("Task #%s failed during %s: %s", run.task_id, run.stage, exc)


async def run_drafting(settings: Settings, store: Store) -> None:
    # A second poller may observe the same reservation for recovery. Only one
    # process can inspect and start its container, including during a restart.
    lock_path = settings.database_path.with_name(settings.database_path.name + ".draft.lock")
    with lock_path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        await schedule(settings, DraftQueue(store.engine, settings))


async def publish_review(settings: Settings, queue: DraftQueue, run_id: str, task_id: int,
                         result: dict, *, legacy: bool = False) -> None:
    try:
        snapshot = await asyncio.to_thread(capture, settings.workspace_root, task_id)
    except RevisionError as exc:
        await queue.save_result(run_id, task_id, result, str(exc), None, legacy=legacy)
        log.warning("Task #%s draft failed validation: %s", task_id, exc)
    else:
        await queue.save_result(run_id, task_id, result, None, snapshot, legacy=legacy)
        log.info("Task #%s draft queued for review", task_id)


async def adopt_review(settings: Settings, queue: DraftQueue) -> None:
    saved = await queue.pending_review()
    if saved:
        await publish_review(settings, queue, saved.run_id, saved.task_id, json.loads(saved.result), legacy=True)


async def schedule(settings: Settings, queue: DraftQueue) -> None:
    client = None
    delay = 1
    try:
        while True:
            run = None
            try:
                await adopt_review(settings, queue)
                run = await queue.next_run(int(time()), RUN_SECONDS)
                if run:
                    if client is None:
                        client = await asyncio.to_thread(docker.from_env)
                    await process_run(queue, RuntimeRunner(client, settings), run)
            except (OperationalError, DockerException, RequestException) as exc:
                # A lost Docker reply can follow a successful create, start or remove.
                context = f"task={run.task_id} run={run.run_id} state={run.state}" if run else "polling queue"
                if isinstance(exc, OperationalError):
                    source, reason = "SQLite", exc.orig  # Omit SQL and bound task data.
                else:
                    source = "Docker API" if client is not None else "Docker connection"
                    reason = exc
                delay = min(2 * delay, 30)
                log.warning("Codex scheduler %s error (%s): %s: %s. Retrying in %ss.",
                            source, context, type(reason).__name__, reason, delay)
            else:
                delay = 1
            await asyncio.sleep(delay)
    finally:
        if client:
            client.close()
