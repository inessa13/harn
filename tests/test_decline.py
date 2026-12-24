import asyncio
import sqlite3
from time import time

import pytest

from harn.artifact_deletion import cleanup_one, runtime_blocker
from harn.decline import work_guard
from harn.draft_runs import DraftQueue
from harn.telegram import deliver_one, handle_update
from harn.verification_runs import Result, VerificationQueue
from tests.fixtures import event
from tests.test_artifact_deletion import accept, offer, read, seed_task, workspace
from tests.test_publication import Remotes, verified
from tests.test_recording import TOPIC, seed_review
from tests.test_verification import handoff, start


pytestmark = pytest.mark.asyncio


async def test_decline_invalidates_review_and_allows_confirmed_discard(settings, store, db_path, bot, workspace):
    approval = seed_review(db_path)
    await handle_update(event(100, "/delete", thread_id=TOPIC), settings, store, bot)
    assert "Use /decline" in (await store.next_reply(int(time()))).text
    for update in (event(101, "/decline", user_id=8, thread_id=TOPIC),
                   event(102, "/decline", thread_id=None), event(103, "/decline 3", thread_id=TOPIC)):
        await handle_update(update, settings, store, bot)
    assert (await store.task(-42, TOPIC)).state == "WAITING_APPROVAL"
    request = event(104, "/decline", thread_id=TOPIC)
    await asyncio.gather(*(handle_update(request, settings, store, bot) for _ in range(2)))
    assert (await store.task(-42, TOPIC)).state == "DECLINED"
    assert workspace.exists()
    assert read(db_path, "SELECT count(*) FROM processed_updates WHERE update_id=104") == [(1,)]
    await handle_update(approval, settings, store, bot)
    assert read(db_path, "SELECT count(*) FROM draft_approvals") == [(0,)]
    await handle_update(event(106, "/retry", thread_id=TOPIC), settings, store, bot)
    assert "cannot be retried" in read(db_path, "SELECT reply FROM processed_updates WHERE update_id=106")[0][0]
    token = await offer(settings, store, bot, 107)
    assert await accept(settings, store, bot, token, 108) == "Artifact cleanup queued."
    assert (await store.task(-42, TOPIC)).state == "DECLINED"
    assert await cleanup_one(settings, store)
    assert (await store.task(-42, TOPIC)).state == "DECLINED" and not workspace.exists()
    while await deliver_one(bot, store):
        pass
    assert any("Delete topic" in button.text for row in bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
               for button in row)


async def test_decline_fences_worker_result_and_waits_for_recovery(settings, store, db_path, bot, open_store, workspace):
    seed_task(db_path, "SPEC_DRAFTING")
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO draft_sessions(task_id) VALUES (3)")
        db.execute("INSERT INTO draft_runs(run_id,task_id,input,state) VALUES ('work',3,'draft','queued')")
        db.execute("INSERT INTO draft_runs(run_id,task_id,input,state) VALUES ('other',3,'draft','queued')")
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(10, 60)
    await queue.launched(run)
    await handle_update(event(100, "/decline", thread_id=TOPIC), settings, store, bot)
    await queue.finish(run, result={"questions": ["Late question"]})
    assert not read(db_path, "SELECT * FROM draft_events")
    store = await open_store()
    await handle_update(event(101, "/delete", thread_id=TOPIC), settings, store, bot)
    assert not read(db_path, "SELECT * FROM artifact_prompts")
    queue = DraftQueue(store.engine, settings)
    interrupted = await queue.next_run(100, 60)
    assert interrupted.run_id == run.run_id and interrupted.state == "failed"
    await queue.cleaned(interrupted)
    assert not await queue.next_run(101, 60)
    assert await offer(settings, store, bot, 102)


async def test_decline_does_not_admit_cleanup_while_preparation_holds_workspace(settings, store, db_path, workspace):
    seed_task(db_path, "PREPARING")
    with work_guard(settings.database_path, 3) as acquired:
        assert acquired
        await handle_update(event(100, "/decline", thread_id=TOPIC), settings, store)
        assert (await store.task(-42, TOPIC)).state == "DECLINED"
        assert "not stopped" in await runtime_blocker(settings, 3)
    assert await runtime_blocker(settings, 3) is None


async def test_decline_during_verification_does_not_publish(settings, store, tmp_path, db_path):
    await handoff(settings, store, tmp_path, ("api",))
    queue = VerificationQueue(store.engine)
    check = await start(queue)
    await handle_update(event(100, "/decline", thread_id=TOPIC), settings, store)
    await queue.finish(check, Result(0, "Late success"))
    draining = await queue.next_run(101, 60)
    assert draining.run_id == check.run_id and draining.state == "failed"
    await queue.cleaned(draining)
    assert await queue.next_run(102, 60) is None
    assert not read(db_path, "SELECT * FROM publication_batches")
    assert (await store.task(-42, TOPIC)).state == "DECLINED"


async def test_decline_during_publication_preserves_submitted_pr_but_stops_other_projects(
        settings, store, tmp_path, db_path):
    await verified(settings, store, tmp_path)
    remotes = Remotes()
    first = next(iter(remotes.adapters.values()))
    create = first.create_pull_request.side_effect
    submitted, settle = asyncio.Event(), asyncio.Event()

    async def create_after_decline(*args):
        submitted.set()
        await settle.wait()
        return await create(*args)

    first.create_pull_request.side_effect = create_after_decline
    async with asyncio.TaskGroup() as group:
        publisher = group.create_task(remotes.run(store))
        await asyncio.wait_for(submitted.wait(), 5)
        await handle_update(event(100, "/decline", thread_id=TOPIC), settings, store)
        assert (await store.task(-42, TOPIC)).state == "DECLINED"
        await handle_update(event(101, "/delete", thread_id=TOPIC), settings, store)
        assert not read(db_path, "SELECT * FROM artifact_prompts")
        settle.set()
    assert publisher.result()
    assert remotes.pushes == ["api"] and remotes.posts == [first.repository]
    assert read(db_path, "SELECT state FROM publication_batches") == [("cancelled",)]
    assert read(db_path, "SELECT phase FROM publications WHERE alias='api'") == [("confirmed",)]
    assert (await store.task(-42, TOPIC)).state == "DECLINED"
