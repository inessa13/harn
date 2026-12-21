"""Apply a run observation to its durable reservation, including restart replay."""

import asyncio
import json
import logging
from time import time
from uuid import UUID

from .config import Settings
from .draft_runs import DraftError, DraftQueue, Run, parse_result
from .implementation import ImplementationError, parse_implementation, restore_change
from .interfaces import RuntimeRunner
from .revisions import RevisionError, capture


log = logging.getLogger(__name__)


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


async def reconcile(queue: DraftQueue, runtime: RuntimeRunner, run: Run, settings: Settings) -> None:
    if run.state in {"completed", "failed"}:
        await asyncio.to_thread(runtime.cleanup, run)
        await queue.cleaned(run)
        return

    event = await asyncio.to_thread(runtime.observe, run)
    if event.status == "missing":
        if run.state == "launched":
            raise DraftError("The launched Codex container is missing.")
        if time() >= run.deadline:
            raise DraftError("The Codex worker timed out before launch.")
        if run.implementing and not run.initialized:
            archive = await queue.approved_archive(run)
            await asyncio.to_thread(restore_change, settings.workspace_root, run, archive)
            await queue.initialized(run)
        await asyncio.to_thread(runtime.create, run)

    if run.state == "reserved":
        await queue.launched(run)
    expired = time() >= run.deadline
    if event.status in ("missing", "created") and not expired:
        await asyncio.to_thread(runtime.start, run)
        return
    if event.status == "running" and run.thread_id and not expired:
        return
    output = event.output
    thread_error = None
    try:
        thread_id = reported_thread(output, run.thread_id or run.resume_thread)
        if thread_id:
            await queue.thread(run, thread_id)
    except DraftError as exc:
        thread_error = exc
        thread_id = None
    if event.status == "finished":
        if event.failure:
            raise DraftError(event.failure)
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
            await publish_review(settings, queue, run.run_id, run.task_id, result)
        else:
            await queue.finish(run, result=result)
    elif expired:
        if event.status not in ("created", "missing"):
            await asyncio.to_thread(runtime.stop, run)
        raise DraftError("The Codex worker timed out.")


async def process_turn(queue: DraftQueue, runtime: RuntimeRunner, run: Run, settings: Settings) -> None:
    try:
        await reconcile(queue, runtime, run, settings)
    except (DraftError, ImplementationError) as exc:
        await queue.finish(run, error=str(exc))
        log.warning("Task #%s failed during %s: %s", run.task_id, run.stage, exc)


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
