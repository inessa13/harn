import json
import shutil
from types import SimpleNamespace
from uuid import uuid4

import pytest

from harn import session_usage
from harn.intake import IncomingMessage
from harn.interfaces import RunEvent
from harn.telegram import deliver_one
from tests.fixtures import event
from tests.test_artifact_deletion import TOPIC, seed_task


pytestmark = pytest.mark.asyncio


def turn(*, resume=None):
    return SimpleNamespace(run_id=uuid4().hex, task_id=3, stage="EXPLORE", thread_id=None,
                           resume_thread=resume, token=uuid4().hex)


def started(thread):
    return json.dumps({"type": "thread.started", "thread_id": thread}).encode()


def telemetry(tokens):
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": {"total_tokens": tokens}, "model_context_window": 1000,
        "total_token_usage": {"total_tokens": 7500},
    }}}) + "\n"


async def test_live_resume_auxiliary_and_saved_usage(tmp_path, db_path, store, open_store):
    seed_task(db_path, "IMPLEMENTED")
    workspace = tmp_path / "workspaces"
    thread = str(uuid4())
    rollout = workspace / "3/.codex/sessions/2026/12/24" / f"rollout-test-{thread}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text(telemetry(300), encoding="utf-8")
    initial = turn()
    await session_usage.record(store.engine, workspace, initial, live=True)
    assert await session_usage.report(store.engine, workspace, 3) == [
        "Codex sessions: 1", "Session 1 (explore): context occupancy unavailable · In progress",
    ]
    await session_usage.record(store.engine, workspace, initial, output=started(thread), live=False)
    resumed = turn(resume=thread)
    await session_usage.record(store.engine, workspace, resumed)
    await session_usage.record(store.engine, workspace, turn(), "rebase", output=started(str(uuid4())), live=False)
    repair = turn()
    repair_thread = str(uuid4())
    repair_log = (workspace / ".spec-repairs" / repair.token / ".codex/sessions/2026/12/24"
                  / f"rollout-test-{repair_thread}.jsonl")
    repair_log.parent.mkdir(parents=True)
    repair_log.write_text(telemetry(135), encoding="utf-8")
    await session_usage.record(store.engine, workspace, repair, "spec repair", output=started(repair_thread), live=False)
    rollout.write_text(telemetry(300) + telemetry(656) + '{"incomplete":', encoding="utf-8")
    assert await session_usage.report(store.engine, workspace, 3) == [
        "Codex sessions: 3", "Session 1 (explore): 66% context occupied · In progress",
        "Session 2 (rebase): context occupancy unavailable · Not running",
        "Session 3 (spec repair): 14% context occupied · Not running",
    ]
    await session_usage.record(store.engine, workspace, resumed, live=False)
    shutil.rmtree(workspace)
    reopened = await open_store()
    assert "Session 1 (explore): 66% context occupied · Not running" in await session_usage.report(reopened.engine, workspace, 3)
    assert "Session 3 (spec repair): 14% context occupied · Not running" in await session_usage.report(reopened.engine, workspace, 3)
    assert await session_usage.report(reopened.engine, workspace, 2) == ["Codex sessions: 0"]


async def test_unstarted_turn_is_not_a_session(tmp_path, db_path, store):
    seed_task(db_path, "IMPLEMENTED")
    runtime = SimpleNamespace(observe=lambda _: RunEvent("created"))
    await session_usage.observe(store.engine, tmp_path, runtime, turn(), "rebase")
    assert await session_usage.report(store.engine, tmp_path, 3) == ["Codex sessions: 0"]


async def test_recovery_reconciles_interrupted_run_and_preserves_session(tmp_path, db_path, store, open_store):
    seed_task(db_path, "IMPLEMENTED")
    thread = str(uuid4())
    interrupted = turn(resume=thread)
    await session_usage.record(store.engine, tmp_path, interrupted, output=started(thread))
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("INSERT OR IGNORE INTO draft_sessions(task_id) VALUES (3)")
        await conn.exec_driver_sql("INSERT INTO draft_runs(run_id,task_id,input,state) VALUES (?,3,'','failed')",
                                   (interrupted.run_id,))
        await conn.exec_driver_sql("UPDATE codex_session_runs SET percent=27 WHERE run_id=?", (interrupted.run_id,))
    await store.engine.dispose()
    store = await open_store()
    assert await session_usage.report(store.engine, tmp_path, 3) == [
        "Codex sessions: 1", "Session 1 (explore): 27% context occupied · Not running"]
    await session_usage.record(store.engine, tmp_path, turn(resume=thread))
    assert await session_usage.report(store.engine, tmp_path, 3) == [
        "Codex sessions: 1", "Session 1 (explore): 27% context occupied · In progress"]


async def test_legacy_sessions_and_incomplete_coverage(tmp_path, db_path, store, open_store):
    seed_task(db_path, "IMPLEMENTED")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("DROP TABLE codex_session_runs")
        await conn.exec_driver_sql("INSERT OR IGNORE INTO draft_sessions(task_id) VALUES (3)")
        await conn.exec_driver_sql("""
            INSERT INTO draft_runs(run_id,task_id,input,state,thread_id,context_percent)
            VALUES ('legacy',3,'','completed',?,25)
        """, (str(uuid4()),))
    store = await open_store()
    lines = await session_usage.report(store.engine, tmp_path, 3)
    assert lines[0] == "Codex sessions: 1" and "older sessions may be missing" in lines[1]
    assert lines[2] == "Session 1 (spec drafting): 25% context occupied · Not running"


async def test_long_usage_replies_are_paginated_and_replay_safe(db_path, store, bot, open_store):
    seed_task(db_path, "IMPLEMENTED")
    lines = ["Codex sessions: 210"] + [f"Session {number}: context occupancy unavailable" for number in range(1, 211)]
    pages = session_usage.pages(3, "Task #3 usage\n\nAll time\nRequests: 0", lines, 4096)
    message = IncomingMessage(808, -42, TOPIC, 7, "/usage")
    await store.queue_usage(message, pages)
    assert await deliver_one(bot, store)
    store = await open_store()
    await store.queue_usage(message, pages)
    while await deliver_one(bot, store):
        pass
    texts = [sent.kwargs["text"] for sent in bot.send_message.await_args_list]
    assert len(texts) > 1 and texts == pages
    assert all(len(text.encode("utf-16-le")) <= 8192 for text in texts)
    assert "Session 210:" in texts[-1]
