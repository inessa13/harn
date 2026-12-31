"""Exercise the topic view against the release journal and a disposable Git remote."""

import json
from dataclasses import replace
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import EditMessageText

from harn import finalization, rebases, release_controls, release_progress, release_runs, release_versioning, releases, status as forum, task_releases, telegram, topic_titles
from harn.git_providers import GitHub
from harn.verification_runs import Result, VerificationQueue
from tests.fixtures import event, release_event
from tests.test_rebases import actor, begin, git, setup, status
from tests.test_release_versioning import davo_metadata
from tests.test_recording import TOPIC

pytestmark = pytest.mark.asyncio
EDIT = EditMessageText(chat_id=-42, message_id=800, text="Progress")


async def test_saved_release_headline_preflight_parallel_blocked_and_cleanup(store, settings, tmp_path, monkeypatch,
                                                                            open_store):
    host = await setup(store, settings, tmp_path, monkeypatch)
    task_id = host.p.task_id
    edit = AsyncMock(side_effect=[0, 0, 20, 0, 0, 0])
    now = int(time())
    monkeypatch.setattr(topic_titles, "time", lambda: now)
    await topic_titles.observe(store.engine, -42, TOPIC, 700, "Member title")
    assert await topic_titles.sync_one(store.engine, -42, edit)
    assert edit.await_args.args[-1] == f"[Ready] #{task_id} · Member title"
    assert "Awaiting release: 1" in await forum.forum_status(store.engine, store.health, -42)
    async with store.engine.connect() as conn:
        projects = await release_runs.published(conn, task_id)
    keyboard = json.loads(release_runs.markup(projects))["inline_keyboard"]
    data = next(b["callback_data"] for row in keyboard for b in row if b["text"] == "🚀 Release ui")
    source = release_event(8200, data, keyboard, topic=TOPIC).callback_query.message
    click = await release_controls.claim(store, replace(actor, update_id=8200), source, data)
    assert click
    assert await topic_titles.sync_one(store.engine, -42, edit)
    assert edit.await_args.args[-1] == f"[Plan] #{task_id} · Member title"
    token = await begin(store, settings, host, mode="s", update=8201)
    async with store.engine.connect() as conn:
        progress = await release_progress.load(conn, task_id)
    assert progress.headline == "parallel"
    assert "Rebasing changes" in progress.status(False) and "Checking release inputs" in progress.render()
    workload = await forum.forum_status(store.engine, store.health, -42)
    assert "In-progress tasks: 1" in workload and "Releasing: 1" in workload
    assert await topic_titles.sync_one(store.engine, -42, edit)
    assert edit.await_args.args[-1] == f"[Rlses] #{task_id} · Member title"
    await store.engine.dispose()
    store = await open_store()
    assert not await topic_titles.sync_one(store.engine, -42, edit)
    now += 20
    assert await topic_titles.sync_one(store.engine, -42, edit)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE release_tracks SET stage='action' WHERE token=?", (token,))
    assert await topic_titles.sync_one(store.engine, -42, edit)
    assert edit.await_args.args[-1] == f"[Act] #{task_id} · Member title"
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE release_tracks SET stage='done' WHERE token=?", (token,))
        await conn.exec_driver_sql("INSERT INTO finalization_steps(task_id,step,kind,binding) VALUES(?,'workspace','workspace','{}')",
                                   (task_id,))
    assert await topic_titles.sync_one(store.engine, -42, edit)
    assert edit.await_args.args[-1] == f"[Clean] #{task_id} · Member title"
    assert (await store.task(-42, TOPIC)).state == "IMPLEMENTED"


async def test_task_28_automatic_release(store, settings, tmp_path, monkeypatch, bot, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False, changed=("api",), task_id=28)
    monkeypatch.setitem(release_versioning.POLICIES, host.repo, {"davo-tools-v1": release_versioning.DavoToolsPolicy()})
    catalog = {"api": {"url": host.p.repository, "release_versioning": "davo-tools-v1"}}
    monkeypatch.setattr(task_releases, "load_catalog", lambda *a, **kw: catalog)
    host.preflight = host.dispatch = AsyncMock(side_effect=AssertionError("Unexpected deployment"))
    host.release_version_passed = AsyncMock(return_value=False)
    source = tmp_path / "source"
    davo_metadata(source, "1.7.2")
    git(source, "add", ".")
    git(source, "commit", "-m", "Baseline")
    git(source, "push", host.remote, "master")
    host.master = host.destination = git(source, "rev-parse", "master")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE draft_runs SET result=? WHERE run_id=?",
                                   (json.dumps({"changes": "feat: Add reports"}), host.p.implementation))
        await conn.exec_driver_sql("UPDATE verification_projects SET verification_image='build://demo'")
    now = int(time())
    monkeypatch.setattr(release_progress, "time", lambda: now)
    monkeypatch.setattr(telegram, "time", lambda: now)
    await store.toggle_auto(replace(actor, update_id=8000), settings)
    propose = task_releases.proposal

    async def observe_preflight(*args, **kwargs):
        async with store.engine.connect() as conn:
            progress = await release_progress.load(conn, 28)
            assert progress.headline == "plan" and not progress.admitted
            assert not (await conn.exec_driver_sql("SELECT token FROM release_tracks")).first()
        return await propose(*args, **kwargs)

    with monkeypatch.context() as preflight:
        preflight.setattr(task_releases, "proposal", observe_preflight)
        await task_releases.check_automation(settings, store)
    await task_releases.check_automation(settings, store)
    async with store.engine.connect() as conn:
        token = (await conn.exec_driver_sql("SELECT token FROM release_tracks")).scalar_one()
        assert not (await conn.exec_driver_sql("SELECT 1 FROM release_events WHERE event_key LIKE 'auto-busy:%'")).first()
    await rebases.poll(settings, store)
    assert (await status(store, token)).phase == "PREPARING"
    while await telegram.deliver_one(bot, store):
        pass
    first = bot.send_message.await_args.kwargs["text"]
    assert "Task #28 · Automatic release" in first and "1.7.2 → 1.8.0" in first and "staging" not in first
    await rebases.poll(settings, store)
    assert await telegram.deliver_one(bot, store)
    assert "🔄 Wait for verification" in bot.edit_message_text.await_args.kwargs["text"]
    queue = VerificationQueue(store.engine)
    check = await queue.next_run(now, 1800)
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("""
            INSERT INTO verification_environments(run_id,task_id,alias,phase,started,cache,build_started)
            VALUES (?,28,'api','building',?,'MISS',?)
        """, (check.run_id, now, now))
        await release_progress.refresh(conn, token)
    assert await telegram.deliver_one(bot, store)
    now += 14
    assert not await telegram.deliver_one(bot, store)
    now += 1
    with monkeypatch.context() as offline:
        offline.setattr(task_releases, "adapters", AsyncMock(side_effect=AssertionError("Unexpected remote read")))
        assert await telegram.deliver_one(bot, store, settings)
    assert "Build verification image · 00:15" in bot.edit_message_text.await_args.kwargs["text"]
    now += 227
    store = await open_store()
    assert await telegram.deliver_one(bot, store)
    assert "Build verification image · 04:02" in bot.edit_message_text.await_args.kwargs["text"]
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE verification_environments SET ready=?,phase='ready'", (now,))
    await queue.launched(check)
    now += 27
    await queue.finish(await queue.next_run(now, 1800), Result(0, "passed", seconds=27))
    await queue.cleaned(check)
    await rebases.poll(settings, store)
    await rebases.poll(settings, store)
    await task_releases.check_automation(settings, store)
    now += 31
    assert await telegram.deliver_one(bot, store)
    update = bot.edit_message_text.await_args.kwargs
    assert "✅ Build verification image · 04:02" in update["text"] and "✅ Run tests · 00:27" in update["text"]
    assert "🔄 Wait for CI · 00:31" in update["text"] and "View CI" in str(update["reply_markup"])
    history = AsyncMock(return_value=([], 0))
    monkeypatch.setattr(GitHub, "tag_history", history)
    for topic in (1, TOPIC):
        text, _ = await releases.browse(settings, store, replace(actor, thread_id=topic), catalog, "rel", [])
        assert "Task #28 · v1.8.0" in text and "Waiting for CI · 00:31" in text
    for number, command in enumerate(("/status", "/details"), 8100):
        await telegram.handle_update(event(number, command, thread_id=TOPIC), settings, store)
        assert await telegram.deliver_one(bot, store)
        text = bot.send_message.await_args.kwargs["text"]
        if command == "/status":
            assert "Waiting for CI" in text.splitlines()[0] and "Automation: ON" in text and "Waiting for CI · 00:31" in text
            assert "UPDATED" not in text and "No action required" in text
        else:
            assert "Cache: MISS" in text and "04:02" in text and "exit 0" in text and check.sha[:7] in text
    host.release_version_passed.return_value = True
    await rebases.poll(settings, store)
    assert await telegram.deliver_one(bot, store)
    assert "🔄 Merge into master" in bot.edit_message_text.await_args.kwargs["text"]
    monkeypatch.setattr(release_versioning, "tag_target", lambda *args: None)
    await task_releases.check_releases(settings, store)
    assert await telegram.deliver_one(bot, store)
    assert "🔄 Verify tag v1.8.0" in bot.edit_message_text.await_args.kwargs["text"]
    assert not await telegram.deliver_one(bot, store)
    monkeypatch.setattr(release_versioning, "tag_target", lambda *args: "f" * 40)
    await task_releases.check_releases(settings, store)
    assert await telegram.deliver_one(bot, store)
    assert "1/1" in bot.edit_message_text.await_args.kwargs["text"]
    assert all(call.kwargs["message_id"] == 800 for call in bot.edit_message_text.await_args_list)
    bot.send_message.return_value = event(850).message
    assert await telegram.deliver_one(bot, store)
    assert "Release duration: 05:00" in bot.send_message.await_args.kwargs["text"]
    for name in ("clean_branch", "sync_specs", "clean_workspace"):
        monkeypatch.setattr(finalization, name, AsyncMock(return_value="Specs synced and change archived: https://example.org/archive"))
    for _ in range(3):
        assert await finalization.finalize_one(settings, store)
    assert await telegram.deliver_one(bot, store)
    final = bot.edit_message_text.await_args.kwargs
    assert final["message_id"] == 850 and "Task #28 · DONE" in final["text"]
    assert "View archived change" in str(final["reply_markup"]) and "Delete topic" in str(final["reply_markup"])
    await task_releases.check_automation(settings, store)
    assert len(host.merges) == 1 and not await telegram.deliver_one(bot, store)


async def test_progress_throttling_and_replacement(store, settings, tmp_path, monkeypatch, bot, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False, changed=("api",))
    now = int(time())
    monkeypatch.setattr(telegram, "time", lambda: now)
    await begin(store, settings, host, "s")
    while await telegram.deliver_one(bot, store):
        pass
    bot.send_message.reset_mock()
    now += 15
    bot.edit_message_text.side_effect = TelegramRetryAfter(method=EDIT, message="Wait", retry_after=40)
    assert await telegram.deliver_one(bot, store)
    await rebases.poll(settings, store)
    now += 39
    assert not await telegram.deliver_one(bot, store)
    store = await open_store()
    now += 1
    bot.edit_message_text.side_effect = TelegramNetworkError(method=EDIT, message="offline")
    assert await telegram.deliver_one(bot, store)
    now += 30
    bot.edit_message_text.side_effect = TelegramBadRequest(method=EDIT, message="Bad Request: message to edit not found")
    assert await telegram.deliver_one(bot, store)
    bot.send_message.return_value = event(820).message
    assert await telegram.deliver_one(bot, store)
    assert not await telegram.deliver_one(bot, store)
    bot.edit_message_text.side_effect = None
    now += 15
    assert await telegram.deliver_one(bot, store)
    assert bot.edit_message_text.await_args.kwargs["message_id"] == 820
    bot.send_message.assert_awaited_once()


async def test_generation_and_upgrade_recover_current_phase(store, settings, tmp_path, monkeypatch, open_store):
    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False, changed=("api",))
    await begin(store, settings, host, "s")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE processed_updates SET next_attempt_at=NULL")
    initial = await store.next_reply(int(time()))
    assert initial.source == "release_progress" and "🔄 Rebase changes" in initial.text
    await rebases.poll(settings, store)
    await store.finish_delivery(initial, 812, int(time()))
    edit = await store.next_reply(int(time()))
    assert edit.reply_to == 812 and edit.generation > initial.generation and "🔄 Wait for verification" in edit.text
    async with store.engine.begin() as conn:
        assert not (await conn.exec_driver_sql("SELECT plan_sent FROM release_tracks")).scalar_one()
        await conn.exec_driver_sql("DROP TABLE release_tracks")
        await conn.exec_driver_sql("DROP TABLE release_progress")
    upgraded = await open_store()
    recovered = await upgraded.next_reply(int(time()))
    assert "🔄 Wait for verification" in recovered.text
    await upgraded.finish_delivery(recovered, 814, int(time()))
    assert not await (await open_store()).next_reply(int(time()))


@pytest.mark.parametrize("owner,expected", [("task", "Task #29"), ("rollback", "rollback"), ("unknown", "unknown")])
async def test_automation_reports_real_conflicts(store, settings, tmp_path, monkeypatch, owner, expected):
    from harn import release_runs, rollback_runs
    from tests.test_releases import A, B, release

    host = await setup(store, settings, tmp_path, monkeypatch, conflict=False, changed=("api",))
    if owner == "task":
        async with store.engine.begin() as conn:
            other = SimpleNamespace(task_id=29, alias="api", repository=host.p.repository)
            token = await release_runs.save_preview(conn, actor, other, 0, {"action": "merge"})
            assert await release_runs.reserve(conn, release_runs.service(host.p.repository), token)
    else:
        token = await rollback_runs.propose(store, actor, "api", host.repo, release(2, A), release(2, A), B)
        assert await rollback_runs.claim(store, token, "dispatching")
        if owner == "unknown":
            await rollback_runs.recover_rollbacks(store)
    await store.toggle_auto(replace(actor, update_id=8000), settings)
    for _ in range(2):
        await task_releases.check_automation(settings, store)
    async with store.engine.connect() as conn:
        notice = (await conn.exec_driver_sql("SELECT reply FROM release_events WHERE event_key LIKE 'auto-busy:%'")).scalar_one()
        assert expected in notice
        assert not (await conn.exec_driver_sql("SELECT * FROM release_tracks")).first()
    assert not host.merges and not host.pushes
