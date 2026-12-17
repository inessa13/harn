"""Run one recoverable drafting container against a task's isolated workspace."""

import asyncio
import fcntl
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from time import time
from uuid import UUID

import docker
from docker.errors import DockerException, ImageNotFound, NotFound
from docker.types import LogConfig, Mount
from requests.exceptions import RequestException
from sqlalchemy.exc import OperationalError

from .config import Settings
from .draft_runs import DraftQueue, Run
from .revisions import RevisionError, capture
from .storage import Store
from .workspace import WorkspaceError, checkout_path


log = logging.getLogger(__name__)
RUN_SECONDS = 30 * 60


class DraftError(Exception):
    """A terminal error safe to include in the task's failure record."""


def codex_command(run: Run, model: str) -> list[str]:
    command = ["exec", "--sandbox", "danger-full-access"]
    if run.resume_thread:
        command.append("resume")
    command.extend(["--json", "--skip-git-repo-check", "--ignore-user-config", "-m", model,
                    "-c", 'model_provider="harn"', "-c", 'model_providers.harn.name="harn"',
                    "-c", 'model_providers.harn.base_url="http://model-proxy:8080/v1"',
                    "-c", 'model_providers.harn.wire_api="responses"'])
    if run.resume_thread:
        command.append(run.resume_thread)
    prompt = (
        f"Draft the shared OpenSpec change in openspec/changes/task-{run.task_id}/. "
        f"Read the selected projects under repos/: {json.dumps(run.projects)}. "
        "Use English and produce proposal.md, design.md, specs and tasks.md. "
        "When revising a draft, summarize the edits made in response to the member's feedback. "
        'Return only JSON: {"questions":["..."]} if clarification is needed, '
        'or {"summary":"..."} when the draft is ready for review.\n\n' + run.input
    )
    return [*command, "--", prompt]


def worker_mounts(settings: Settings, run: Run) -> list[Mount]:
    root = settings.workspace_root.absolute()
    task = root / str(run.task_id)
    host = settings.host_workspace_root or root
    paths = [(task / ".codex", False), (task / "openspec/config.yaml", True),
             (task / f"openspec/changes/task-{run.task_id}", False)]
    paths.extend((checkout_path(task, alias), True) for alias in run.projects)
    mounts = []
    for path, readonly in paths:
        relative = path.relative_to(root)
        if path.resolve(strict=True) != root.resolve() / relative or not host.is_absolute():
            raise DraftError("Check the task workspace bind paths.")
        mounts.append(Mount(str(Path("/task") / path.relative_to(task)), str(host / relative),
                            type="bind", read_only=readonly))
    return mounts


class RuntimeRunner:
    def __init__(self, client: docker.DockerClient, settings: Settings):
        self.client = client
        self.settings = settings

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
        network = self.settings.worker_network
        try:
            self.client.networks.get(network)
        except NotFound as exc:
            raise DraftError(f"Drafting network '{network}' is missing. Check the model-proxy Compose project.") from exc
        image = self.settings.worker_image
        try:
            return self.client.containers.create(
                image, codex_command(run, self.settings.draft_model),
                name=f"harn-draft-{run.run_id}", network=network,
                mounts=mounts, read_only=True,
                user=f"{os.getuid()}:{os.getgid()}", cap_drop=["ALL"],
                security_opt=["no-new-privileges"], tmpfs={"/tmp": "rw,nosuid,nodev,mode=1777"},
                log_config=LogConfig(type="json-file"), use_config_proxy=False, detach=True,
            )
        except ImageNotFound as exc:
            raise DraftError(f"Drafting image '{image}' is missing. Run 'docker compose build worker'.") from exc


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


def draft_result(output: bytes) -> dict:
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
    try:
        result = json.loads(message) if completed and isinstance(message, str) else None
    except (ValueError, RecursionError):
        result = None
    if isinstance(result, dict):
        if result.keys() == {"summary"} and isinstance(result["summary"], str) and result["summary"].strip():
            return result
        if result.keys() == {"questions"}:
            questions = result["questions"]
            if (isinstance(questions, list) and questions
                    and all(isinstance(q, str) and q.strip() for q in questions)
                    and len("\n".join(questions).encode("utf-16-le", errors="surrogatepass")) <= 8192):
                return result
    raise DraftError("Codex must return clarification questions or a draft summary.")


async def reconcile(queue: DraftQueue, runtime: RuntimeRunner, run: Run) -> None:
    container = await asyncio.to_thread(runtime.find, run)
    if run.state in {"completed", "failed"}:
        if container is not None:
            await asyncio.to_thread(container.remove)
        await queue.cleaned(run)
        return

    if container is None:
        if run.state == "launched":
            raise DraftError("The launched drafting container is missing.")
        if time() >= run.deadline:
            raise DraftError("The drafting worker timed out before launch.")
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
            raise DraftError("The drafting worker timed out.")
        if state["ExitCode"] != 0 or status == "dead":
            raise DraftError(f"Codex exited with code {state['ExitCode']}.")
        if thread_error:
            raise thread_error
        if not thread_id:
            raise DraftError("Codex did not report a thread ID.")
        result = draft_result(output)
        snapshot = None
        if "summary" in result:
            snapshot = await asyncio.to_thread(capture, runtime.settings.workspace_root, run.task_id)
        await queue.finish(run, result=result, snapshot=snapshot)
    elif expired:
        if status != "created":
            await asyncio.to_thread(container.stop, timeout=5)
        raise DraftError("The drafting worker timed out.")


async def process_run(queue: DraftQueue, runtime: RuntimeRunner, run: Run) -> None:
    try:
        await reconcile(queue, runtime, run)
    except (DraftError, RevisionError) as exc:
        await queue.finish(run, error=str(exc))
        log.warning("Task #%s drafting failed: %s", run.task_id, exc)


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
        await schedule(settings, DraftQueue(store.engine))


async def adopt_review(settings: Settings, queue: DraftQueue) -> None:
    saved = await queue.pending_review()
    if saved is None:
        return
    result = json.loads(saved.result)
    try:
        snapshot = await asyncio.to_thread(capture, settings.workspace_root, saved.task_id)
    except RevisionError as exc:
        await queue.save_result(saved.run_id, saved.task_id, result, str(exc), None, legacy=True)
        log.warning("Task #%s saved draft failed validation: %s", saved.task_id, exc)
    else:
        await queue.save_result(saved.run_id, saved.task_id, result, None, snapshot, legacy=True)
        log.info("Task #%s saved draft queued for review", saved.task_id)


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
                log.warning("Drafting scheduler %s error (%s): %s: %s. Retrying in %ss.",
                            source, context, type(reason).__name__, reason, delay)
            else:
                delay = 1
            await asyncio.sleep(delay)
    finally:
        if client:
            client.close()
