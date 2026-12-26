"""Apply a run observation to its durable reservation, including restart replay."""

import asyncio
import json
import logging
import shutil
from pathlib import Path
from time import time
from uuid import UUID

from . import canonical, session_usage, start_modes
from .config import Settings
from .draft_runs import DraftError, DraftQueue, Run, parse_answer, parse_exploration, parse_result, session_rollout
from .implementation import ImplementationError, parse_implementation, restore_change
from .interfaces import RuntimeRunner
from .revision_labels import project_labels
from .revisions import RevisionConflict, RevisionError, approved_files, capture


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


def context_percent(output: bytes) -> int | None:
    # Codex token-usage updates provide the latest context size and model window.
    # The turn.completed usage object is cumulative and must not be used here.
    latest = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
            if event.get("type") != "thread.token_usage.updated":
                continue
            usage = event["token_usage"]
            used = usage["last"]["total_tokens"]
            capacity = usage["model_context_window"]
            if (type(used) is int and type(capacity) is int and 0 <= used <= capacity and capacity > 0):
                latest = (used * 100 * 2 + capacity) // (2 * capacity)
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return latest


def session_context(settings: Settings, run: Run, thread_id: str | None) -> int | None:
    """Read the current turn's Codex rollout token-count event, not cumulative usage."""
    path = session_rollout(settings.workspace_root, run.task_id, thread_id)
    resumed_chat = getattr(run, "resumed_chat", False)
    if path is None or (resumed_chat and (run.rollout_offset is None or thread_id != run.resume_thread)):
        return None
    try:
        current = False
        latest = None
        with path.open(encoding="utf-8") as stream:
            if resumed_chat:
                stream.seek(run.rollout_offset)
            for line in stream:
                event = json.loads(line)
                payload = event.get("payload", {})
                if event.get("type") != "event_msg":
                    continue
                if payload.get("type") == "task_started":
                    started = payload.get("started_at")
                    current = resumed_chat or (type(started) is int and run.deadline - 1800 <= started <= run.deadline)
                    latest = None
                elif current and payload.get("type") == "token_count":
                    info = payload.get("info") or {}
                    used = (info.get("last_token_usage") or {}).get("total_tokens")
                    capacity = info.get("model_context_window")
                    if type(used) is int and type(capacity) is int and 0 <= used <= capacity and capacity > 0:
                        latest = (used * 200 + capacity) // (2 * capacity)
        return latest if current else None
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None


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


def draft_result(output: bytes, *, implementing: bool = False, asking: bool = False, parser=None) -> dict:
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
    parse = parse_answer if asking else parse_implementation if implementing else parse_result
    if not completed:
        raise DraftError("Codex exited before completing its turn. Check the worker logs and available memory.")
    return (parser or parse)(message if isinstance(message, str) else None)


def question_snapshot(root: Path, run: Run) -> Path:
    return root / str(run.task_id) / f".ask-{run.run_id}"


def remove_question_snapshot(root: Path, run: Run) -> None:
    snapshot = question_snapshot(root.resolve(), run)
    try:
        if snapshot.parent.resolve() != snapshot.parent or snapshot.is_symlink():
            raise DraftError("Check the task's question snapshot path.")
        if snapshot.exists():
            shutil.rmtree(snapshot)
    except OSError as exc:
        raise DraftError("Could not remove the question snapshot.") from exc


def prepare_question_snapshot(root: Path, run: Run, archive: bytes) -> None:
    snapshot = question_snapshot(root.resolve(), run)
    try:
        files = approved_files(archive, run.sha256)
        remove_question_snapshot(root, run)
        for name, contents in files.items():
            path = snapshot / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
    except RevisionError as exc:
        raise DraftError(str(exc)) from exc
    except OSError as exc:
        raise DraftError("Could not prepare the reviewed specification for this question.") from exc


async def reconcile(queue: DraftQueue, runtime: RuntimeRunner, run: Run, settings: Settings) -> None:
    if run.state in {"completed", "failed"}:
        await session_usage.observe(queue.engine, settings.workspace_root, runtime, run, closing=True)
        await asyncio.to_thread(runtime.cleanup, run)
        if run.asking:
            await asyncio.to_thread(remove_question_snapshot, settings.workspace_root, run)
        if run.stage == "SPEC_DRAFTING":
            try:
                await asyncio.to_thread(canonical.remove, settings.workspace_root, run)
            except (DraftError, OSError, RuntimeError):
                log.warning("Task #%s canonical snapshot could not be removed during worker cleanup.", run.task_id)
        await queue.cleaned(run)
        return

    if not await queue.active(run):
        return
    event = await session_usage.observe(queue.engine, settings.workspace_root, runtime, run)
    if run.resumed_chat and event.status in ("missing", "created") and time() < run.deadline:
        if event.status == "created" or run.state == "reserved":
            if run.asking:
                archive = await queue.question_archive(run)
            rollout = await asyncio.to_thread(session_rollout, settings.workspace_root, run.task_id, run.resume_thread)
            if rollout is None:
                raise DraftError("The saved conversation could not be resumed.")
            if event.status == "missing":
                if run.rollout_offset is None:
                    try:
                        offset = (await asyncio.to_thread(rollout.stat)).st_size
                    except OSError:
                        raise DraftError("The saved conversation could not be resumed.") from None
                    await queue.mark_rollout(run, offset)
                if run.asking:
                    await asyncio.to_thread(prepare_question_snapshot, settings.workspace_root, run, archive)
    if event.status == "missing":
        if run.state == "launched":
            raise DraftError("The launched Codex container is missing.")
        if time() >= run.deadline:
            raise DraftError("The Codex worker timed out before launch.")
        if run.stage == "SPEC_DRAFTING":
            await canonical.prepare(queue, run)
        if run.implementing and not run.initialized:
            archive = await queue.approved_archive(run)
            await asyncio.to_thread(restore_change, settings.workspace_root, run, archive)
            await queue.initialized(run)
        if not await queue.active(run):
            return
        await asyncio.to_thread(runtime.create, run)

    if run.state == "reserved" and not await queue.launched(run):
        return
    expired = time() >= run.deadline
    if event.status in ("missing", "created") and not expired:
        if await queue.active(run):
            await session_usage.start(queue.engine, settings.workspace_root, runtime, run)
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
    if (event.status == "finished" or expired) and (not run.resumed_chat or not thread_error):
        measured = await asyncio.to_thread(session_context, settings, run, thread_id or run.thread_id or run.resume_thread)
        await queue.observe_context(run, measured if measured is not None else context_percent(output))
    if event.status == "finished":
        if event.failure:
            raise DraftError(event.failure)
        if thread_error:
            raise thread_error
        if not thread_id:
            raise DraftError("Codex did not report a thread ID.")
        result = draft_result(output, implementing=run.implementing, asking=run.asking or run.stage == start_modes.ASK,
                              parser=parse_exploration if run.stage == start_modes.EXPLORE else None)
        if run.implementing:
            heads = None
            labels = None
            if "requirement" not in result:
                heads = await asyncio.to_thread(runtime.inspect_heads, run)
                changed = any(sha != run.bases[alias]["sha"] for alias, sha in heads.items())
                if changed != ("changes" in result):
                    raise DraftError("The implementation report disagrees with the local commits. "
                                     "Explain existing coverage if all projects are unchanged.")
                labels = await project_labels(settings, {alias: base["url"] for alias, base in run.bases.items()}, heads)
            await queue.finish(run, result=result, heads=heads, labels=labels)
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
        base = await canonical.pinned(queue, run_id)
        for _ in range(3):
            conflict = None
            try:
                snapshot = await asyncio.to_thread(capture, settings.workspace_root, task_id, base.files)
            except RevisionConflict as exc:
                conflict = exc
            fresh = await canonical.fetch(base.url, base.branch, settings)
            if conflict:
                if fresh.files == base.files:
                    raise conflict
            else:
                if all(base.files.get(path) == fresh.files.get(path) for path in snapshot.spec_paths):
                    break
            base = fresh
        else:
            raise RevisionError("Canonical specs keep changing. Retry when the meta-repository is stable.")
    except (RevisionError, DraftError) as exc:
        await queue.save_result(run_id, task_id, result, str(exc), None, legacy=legacy,
                                conflict=isinstance(exc, RevisionConflict))
        log.warning("Task #%s draft failed validation: %s", task_id, exc)
    else:
        await queue.save_result(run_id, task_id, result, None, snapshot, legacy=legacy, checked_sha=fresh.sha)
        log.info("Task #%s draft queued for review", task_id)
