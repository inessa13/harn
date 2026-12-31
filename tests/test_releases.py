import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import DeleteMessage, EditMessageText

from harn import release_controls, releases
from harn.deployments import Deployments, Release, Run
from harn.git_urls import Host, Repository
from harn.git_providers import GitHub
from harn.interfaces import Failure, ProviderError
from harn.releases import page
from harn.rollback_runs import check_rollbacks, recover_rollbacks
from harn.storage import Cleanup
from harn.telegram import deliver_one, handle_update
from tests.fixtures import approval_event, event, release_event

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("catalog")]
A, B, C = "a" * 40, "b" * 40, "c" * 40


def release(i, sha, state="success"):
    return Release(str(i), sha, state, datetime(2026, 12, 20, tzinfo=UTC), f"Commit {i}")


def button_named(rows, text):
    return next(button for row in rows for button in row if button.text == text)


def edited(bot, mid=800):
    edit = bot.edit_message_text.await_args.kwargs
    assert edit["message_id"] == mid
    return edit["text"], edit["reply_markup"].inline_keyboard


async def test_history_displays_new_deployment_description_without_rewriting_older_entries():
    from harn.git_urls import Repository

    stamp = datetime(2026, 12, 24, tzinfo=UTC)
    repo = Repository.parse("https://github.com/example/api")
    entries = [Release("new", A, "success", stamp, "Fix checkout · 3 commits"),
               Release("old", B, "success", stamp, "Merge pull request #1 from old-branch")]
    text, _ = await page("api", repo, entries, 1)
    assert "Fix checkout · 3 commits" in text and "Merge pull request #1 from old-branch" in text


@pytest.fixture
def api(monkeypatch, catalog):
    monkeypatch.setattr("harn.releases.load_catalog", catalog)
    history = AsyncMock(return_value=[release(4, C, "failure"), release(3, A), release(2, A), release(1, B)])
    dispatch = AsyncMock(return_value=Run("123", "https://github.com/example/api/actions/runs/123"))
    result = AsyncMock(return_value="success")
    monkeypatch.setattr(Deployments, "history", history)
    monkeypatch.setattr(Deployments, "dispatch", dispatch)
    monkeypatch.setattr(Deployments, "result", result)
    return Deployments


async def reply(bot, store):
    assert await deliver_one(bot, store)
    sent = bot.send_message.await_args.kwargs
    return sent["text"], sent["reply_markup"].inline_keyboard if "reply_markup" in sent else []


async def request(settings, store, bot, command="/rollback api"):
    await handle_update(event(1, command), settings, store, bot)
    text, buttons = await reply(bot, store)
    assert "Current: aaaaaaa" in text and "Target:  bbbbbbb" in text
    return [b.callback_data for b in buttons[0]]


async def test_overview_pages_and_select(settings, store, bot, api):
    api.history.side_effect = [[], ProviderError(Host.BITBUCKET, "deployments", Failure.DENIED, 403)]
    await handle_update(event(1, "/rel", thread_id=None, is_topic=False), settings, store, bot)
    text, _ = await reply(bot, store)
    assert "api · staging · No deployments yet." in text and "ui · staging · bitbucket.org" in text and "access denied" in text
    api.history.side_effect = None
    api.history.return_value += [release(i, C) for i in range(5, 12)]
    await handle_update(event(2, "/rel api"), settings, store, bot)
    text, rows = await reply(bot, store)
    assert "Deployment failed" in text and text.count("Current") == 1 and text.count("2026-12-20 00:00:00") == 5
    assert [button.text for button in rows[0]] == ["Rollback", "Next"]
    assert all(len(b.callback_data.encode()) <= 64 for row in rows for b in row)
    await handle_update(release_event(3, rows[0][1].callback_data, rows, topic=10), settings, store, bot)
    await wait_for_navigation(store)
    text, page = edited(bot)
    assert "Page 2" in text and [button.text for button in page[0]] == ["Rollback", "Previous", "Next"]
    await handle_update(release_event(4, page[0][0].callback_data, page, topic=10), settings, store, bot)
    _, targets = edited(bot)
    assert targets[0][0].callback_data.endswith(C)
    assert targets[-1] == page[-1] and targets[-2] == page[-2][1:]
    assert await store.next_reply(0) is None
    await handle_update(release_event(5, targets[0][0].callback_data, targets, topic=10), settings, store, bot)
    assert "Confirm rollback" in (await reply(bot, store))[0]
    api.dispatch.assert_not_awaited()


async def test_version_labels_keep_exact_rollback_payload(settings, store, bot, api, monkeypatch):
    tags = AsyncMock(return_value={B: "v1.10.0"})
    monkeypatch.setattr(GitHub, "version_tags", tags)
    await handle_update(event(1, "/rel api"), settings, store, bot)
    text, buttons = await reply(bot, store)
    assert "v1.10.0 (bbbbbbb)" in text and "aaaaaaa" in text and B not in text
    tags.assert_awaited_once_with({A, B, C})
    await handle_update(release_event(2, buttons[0][0].callback_data, buttons, topic=10), settings, store, bot)
    _, targets = edited(bot)
    button = targets[0][0]
    assert button.text == "bbbbbbb" and button.callback_data.endswith(B)
    await handle_update(release_event(3, button.callback_data, targets, topic=10), settings, store, bot)
    text, confirm = await reply(bot, store)
    assert "Target:  v1.10.0 (bbbbbbb)" in text and B not in text
    tags.side_effect = ProviderError(Host.GITHUB, "version tags", Failure.DENIED)
    await handle_update(approval_event(4, confirm[0][0].callback_data, topic=10), settings, store, bot)
    text, _ = await reply(bot, store)
    assert "Target: bbbbbbb" in text and B not in text
    api.dispatch.assert_awaited_once_with(B)


async def test_history_dates_are_full_utc_across_years():
    offset = timezone(timedelta(hours=2))
    entries = [replace(release(2, A), date=datetime(2027, 1, 1, 3, 0, 42, tzinfo=offset)),
               replace(release(1, B), date=datetime(2027, 1, 1, 1, 0, 15, tzinfo=offset))]
    text, _ = await page("api", Repository.parse("https://github.com/example/api"), entries, 1)
    assert "aaaaaaa · 2027-01-01 01:00:42 · Current" in text
    assert "bbbbbbb · 2026-12-31 23:00:15" in text


async def test_rollback_reveal_refuses_unbound_or_ineligible_history(settings, store, bot, api):
    api.history.return_value = [release(5, A), release(4, A), release(3, B)]
    await handle_update(event(1, "/rel api"), settings, store, bot)
    text, buttons = await reply(bot, store)
    assert text.count("Current") == 1
    reveal = buttons[0][0].callback_data
    for update, args in enumerate(({"topic": 11}, {"topic": 10, "actor": 8}, {"topic": 10, "message_id": 900}), 2):
        await handle_update(release_event(update, reveal, buttons, **args), settings, store, bot)
    bot.edit_message_text.assert_not_awaited()
    api.history.return_value[-1] = release(3, B, "failure")
    await handle_update(release_event(5, reveal, buttons, topic=10), settings, store, bot)
    explanation, _ = await reply(bot, store)
    assert "history changed" in explanation
    bot.edit_message_text.assert_not_awaited()
    bot.send_message.return_value = event(802).message
    await handle_update(event(6, "/rel api"), settings, store, bot)
    _, buttons = await reply(bot, store)
    assert not any(button.text == "Rollback" for row in buttons for button in row)
    api.dispatch.assert_not_awaited()


@pytest.mark.parametrize("args", [{"chat_id": -100}, {"user_id": 9}, {"is_forum": False}, {"is_bot": True}])
async def test_access(settings, store, bot, api, args):
    for i, text in enumerate(["/rel", "/rollback api"], 1):
        await handle_update(event(i, text, **args), settings, store, bot)
    api.history.assert_not_awaited()


async def test_confirm_once_and_resume_after_restart(settings, store, open_store, bot, api):
    yes, no = await request(settings, store, bot)
    settings.allowed_user_ids = frozenset({7, 8})
    for i, fields in enumerate([{"actor": 8}, {"actor": 9}, {"chat": -99}, {"topic": 11}], 2):
        await handle_update(approval_event(i, yes, **{"topic": 10, **fields}), settings, store, bot)
    api.dispatch.assert_not_awaited()
    await store.engine.dispose()
    store = await open_store()
    for i in (6, 7):
        await handle_update(approval_event(i, yes, topic=10), settings, store, bot)
    api.dispatch.assert_awaited_once_with(B)
    await store.engine.dispose()
    store = await open_store()
    await recover_rollbacks(store)
    text, links = await reply(bot, store)
    assert "Rollback started" in text and links[0][0].url.endswith("/123")
    api.result.side_effect = [None, "success"]
    for _ in range(3):
        await check_rollbacks(settings, store)
    api.result.assert_awaited_with("123")
    assert "Rollback succeeded" in (await reply(bot, store))[0]
    assert not await deliver_one(bot, store)


@pytest.mark.parametrize("action", ["cancel", "new release", "removed target", "new repo", "lost response", "crash"])
async def test_no_replay(action, settings, store, bot, api, catalog):
    yes, no = await request(settings, store, bot, "/rollback api bbbbbbb")
    if action == "cancel":
        keyboard = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
        await handle_update(release_event(2, no, keyboard, topic=10), settings, store, bot)
        assert bot.answer_callback_query.await_args.kwargs["text"] is None
        bot.delete_message.assert_awaited_once_with(chat_id=-42, message_id=800)
    elif action == "new release":
        api.history.return_value.insert(0, release(5, A))
    elif action == "removed target":
        api.history.return_value.pop()
    elif action == "new repo":
        catalog.return_value = {"api": {"url": "https://github.com/other/repo"}}
    elif action == "lost response":
        api.dispatch.side_effect = ProviderError(Host.GITHUB, "dispatch", Failure.UNCERTAIN)
    else:
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE rollbacks SET state='dispatching'")
        await recover_rollbacks(store)
    for i in (3, 4):
        await handle_update(approval_event(i, yes, topic=10), settings, store, bot)
    await recover_rollbacks(store)
    await check_rollbacks(settings, store)
    assert api.dispatch.await_count == int(action == "lost response")
    if action in ("lost response", "crash"):
        assert "outcome unknown" in (await reply(bot, store))[0]
    assert not await deliver_one(bot, store)


async def test_rollback_cancel_clears_controls_when_deletion_is_denied(settings, store, bot, api):
    yes, no = await request(settings, store, bot)
    keyboard = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    bot.delete_message.side_effect = TelegramForbiddenError(DeleteMessage(chat_id=-42, message_id=800), "denied")
    await handle_update(release_event(2, no, keyboard, topic=10, message_id=803), settings, store, bot)
    await handle_update(release_event(12, no, keyboard, topic=11), settings, store, bot)
    await handle_update(release_event(13, no, keyboard, topic=10, actor=8), settings, store, bot)
    bot.delete_message.assert_not_awaited()
    await handle_update(release_event(3, no, keyboard, topic=10), settings, store, bot)
    bot.edit_message_reply_markup.assert_awaited_once_with(chat_id=-42, message_id=800, reply_markup=None)
    await handle_update(release_event(4, yes, keyboard, topic=10), settings, store, bot)
    api.dispatch.assert_not_awaited()
    bot.send_message.assert_awaited_once()


async def test_failed_current_or_ambiguous_sha(settings, store, bot, api):
    api.history.return_value.append(release(0, "bbbbbbb" + "d" * 33))
    for i, arg in enumerate(["ccccccc", "aaaaaaa", "bbbbbbb", "master"], 1):
        await handle_update(event(i, "/rollback api " + arg), settings, store, bot)
        assert not (await reply(bot, store))[1]
    api.dispatch.assert_not_awaited()


async def test_scope_before_api(settings, store, bot, api, catalog):
    from harn.releases import project_key
    from tests.fixtures import CATALOG

    await handle_update(event(40, "repos: api\nTest"), settings, store, bot)
    await reply(bot, store)
    await handle_update(event(41, "/rel"), settings, store, bot)
    text, _ = await reply(bot, store)
    assert "api" in text and "ui" not in text
    api.history.assert_awaited_once()
    api.history.reset_mock()
    await handle_update(event(42, "/rel ui 2"), settings, store, bot)
    assert "registered" in (await reply(bot, store))[0]
    key = project_key("ui", CATALOG["ui"]["url"])
    for n, data in enumerate((f"rel:p:{key}:2", f"rel:t:{key}:{B}"), 43):
        legacy = [[dict(text="Old action", callback_data=data)]]
        await handle_update(release_event(n, data, legacy, message_id=n, topic=10), settings, store, bot)
        await wait_for_navigation(store)
        assert "registered" in (await reply(bot, store))[0]
    catalog.return_value = {"api": {"url": "https://github.com/other/app"}, "ui": CATALOG["ui"]}
    await handle_update(event(45, "/rel"), settings, store, bot)
    assert "unavailable" in (await reply(bot, store))[0]
    api.history.assert_not_awaited()
    await handle_update(event(46, "/rollback ui"), settings, store, bot)
    assert "Confirm rollback" in (await reply(bot, store))[0]


@pytest.mark.parametrize("topic,page", [(None, 1), (10, 2)])
@pytest.mark.parametrize("outcome", ["deleted", "gone", "fallback", "blocked", "transient"])
async def test_dismiss_history(settings, store, bot, api, monkeypatch, open_store, topic, page, outcome):
    from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
    from aiogram.methods import DeleteMessage

    method = DeleteMessage(chat_id=-42, message_id=800)
    settings.allowed_user_ids = frozenset({7, 8})
    api.history.return_value += [release(n, A) for n in range(5, 12)]
    await handle_update(event(100, f"/rel api {page}", thread_id=topic), settings, store, bot)
    _, keyboard = await reply(bot, store)
    if page == 2:
        assert len(keyboard) == 2 and keyboard[0][0].text == "Previous"
    cancel = button_named(keyboard, "Cancel")
    assert cancel.text == "Cancel" and cancel.callback_data.startswith("rel:h:")
    assert all(len(b.callback_data.encode()) <= 64 for row in keyboard for b in row)

    def click(n, data=cancel.callback_data, **kwargs):
        return release_event(n, data, keyboard, **{"topic": topic, "actor": 8, **kwargs})

    api.history.reset_mock()
    monkeypatch.setattr("harn.releases.load_catalog", lambda *_: pytest.fail("offline"))
    for invalid in (click(101, actor=9), click(102, message_id=799), click(103, topic=11), click(104, "rel:h:fake")):
        await handle_update(invalid, settings, store, bot)
    bot.delete_message.assert_not_awaited()
    if outcome == "transient":
        bot.delete_message.side_effect = TelegramNetworkError(method=method, message="offline")
    elif outcome != "deleted":
        reason = "message to delete not found" if outcome == "gone" else "can't delete"
        bot.delete_message.side_effect = TelegramBadRequest(method=method, message=reason)
        if outcome == "blocked":
            bot.edit_message_text.side_effect = TelegramBadRequest(method=method, message="can't edit")
    await handle_update(click(105), settings, store, bot)
    bot.delete_message.assert_awaited_once_with(chat_id=-42, message_id=800)
    store = await open_store()
    for n, row in enumerate(keyboard, 106):
        await handle_update(click(n, row[0].callback_data), settings, store, bot)
    bot.delete_message.assert_awaited_once()
    if outcome == "transient":
        bot.delete_message.side_effect = None
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE release_messages SET edit_at=0")
        assert await deliver_one(bot, store)
        assert bot.delete_message.await_count == 2
    if outcome in ("fallback", "blocked"):
        bot.edit_message_text.assert_awaited_once_with(
            chat_id=-42, message_id=800, text="Release list closed.", reply_markup=None
        )
    else:
        bot.edit_message_text.assert_not_awaited()
    if outcome == "blocked":
        assert "inactive" in (await reply(bot, store))[0]
    assert not await deliver_one(bot, store)
    api.history.assert_not_awaited()
    api.dispatch.assert_not_awaited()


async def test_dismiss_keeps_rollback_and_other_pages(settings, store, bot, api):
    yes, _ = await request(settings, store, bot)
    for n in (2, 3):
        bot.send_message.return_value = event(800+n).message
        await handle_update(event(n, "/rel api"), settings, store, bot)
        _, keyboard = await reply(bot, store)
        if n == 2:
            first = keyboard
    assert first[-1] != keyboard[-1]
    await handle_update(release_event(4, button_named(first, "Cancel").callback_data, first,
                                      message_id=802, topic=10), settings, store, bot)
    bot.delete_message.assert_awaited_once_with(chat_id=-42, message_id=802)
    await handle_update(approval_event(5, yes, topic=10), settings, store, bot)
    api.dispatch.assert_awaited_once_with(B)


async def test_tag_pages_and_policy_change_stop_rollback(settings, store, bot, api, catalog, monkeypatch):
    from harn.git_providers import TagRelease
    from harn.release_versioning import DAVO_TOOLS

    project = {"url": DAVO_TOOLS.url}
    catalog.return_value = {"davo-tools": project}
    await handle_update(event(600, "/rel davo-tools"), settings, store, bot)
    _, old = await reply(bot, store)
    await handle_update(event(601, "/rollback davo-tools"), settings, store, bot)
    _, confirmation = await reply(bot, store)
    project["release_versioning"] = "davo-tools-v1"
    api.history.reset_mock()
    items = [TagRelease(f"v1.{i}.0", A, datetime(2026, 12, 26, 19, 22, tzinfo=UTC)) for i in range(8, 2, -1)]
    history = AsyncMock(side_effect=lambda offset=0, limit=5: (items[offset:offset + limit], len(items)))
    monkeypatch.setattr(GitHub, "tag_history", history)
    await handle_update(event(602, "/rel", thread_id=None, is_topic=False), settings, store, bot)
    assert "davo-tools · Git tags · v1.8.0 · 2026-12-26 19:22:00" in (await reply(bot, store))[0]
    bot.send_message.return_value = event(803).message
    await handle_update(event(603, "/rel davo-tools"), settings, store, bot)
    text, buttons = await reply(bot, store)
    assert "v1.8.0 · aaaaaaa · Latest" in text and text.count("2026-12-26 19:22:00") == 5
    assert buttons[0][0].url.endswith("/tree/v1.8.0")
    assert [row[0].text for row in buttons[-2:]] == ["Next", "Watch: Off"]
    assert all(b.text != "Rollback" for row in buttons for b in row)
    await handle_update(release_event(604, buttons[-2][0].callback_data, buttons, topic=10, message_id=803), settings, store, bot)
    await wait_for_navigation(store)
    text, second = edited(bot, 803)
    assert "Page 2" in text and "Latest" not in text and "v1.3.0" in text
    assert [row[0].text for row in second[-2:]] == ["Previous", "Watch: Off"]
    await handle_update(event(605, "/rollback davo-tools"), settings, store, bot)
    assert "uses Git tag releases" in (await reply(bot, store))[0]
    # An earlier staging keyboard and an already issued confirmation must both stop here.
    await handle_update(release_event(606, old[0][0].callback_data, old, topic=10), settings, store, bot)
    assert "Rollback is unavailable" in (await reply(bot, store))[0]
    await handle_update(approval_event(607, confirmation[0][0].callback_data, topic=10), settings, store, bot)
    assert "Rollback is unavailable" in bot.answer_callback_query.await_args.kwargs["text"]
    history.side_effect = [([], 0), ProviderError(Host.GITHUB, "version tags", Failure.TRANSPORT)]
    for number, expected in [(608, "No stable"), (609, "API unavailable")]:
        await handle_update(event(number, "/rel davo-tools"), settings, store, bot)
        assert expected in (await reply(bot, store))[0]
    api.history.assert_not_awaited()
    api.dispatch.assert_not_awaited()


@pytest_asyncio.fixture
async def watch_ticks(store, monkeypatch):
    timers = asyncio.Queue()

    async def sleep(delay):
        resume = asyncio.Event()
        await timers.put((delay, resume))
        await resume.wait()

    async def next_tick(delay=10):
        interval, resume = await asyncio.wait_for(timers.get(), 3)
        assert interval == delay
        return resume

    monkeypatch.setattr(releases, "sleep", sleep)
    yield next_tick
    await releases.stop_watches(store)


async def wait_for_navigation(store):
    await asyncio.wait_for(asyncio.gather(*store.history_load_tasks), 3)


async def history_action(bot, settings, store, update, keyboard, name, *, wait=True, **where):
    data = button_named(keyboard, name).callback_data
    await handle_update(release_event(update, data, keyboard, **{"topic": 10, **where}), settings, store, bot)
    if wait and data.startswith("rel:p:"):
        await wait_for_navigation(store)


@pytest.mark.parametrize("outcome", ["success", "provider failure", "timeout", "restart", "cancel"])
async def test_navigation_loading_lifecycle(outcome, settings, store, open_store, bot, api, monkeypatch):
    entries = api.history.return_value + [release(index, C) for index in range(5, 15)]
    api.history.return_value = entries
    await handle_update(event(1, "/rel api 2"), settings, store, bot)
    before, first = await reply(bot, store)
    assert "Page 2" in before
    bot.send_message.return_value = event(802).message
    await handle_update(event(2, "/rel api 2"), settings, store, bot)
    _, second = await reply(bot, store)

    started, resume = asyncio.Event(), asyncio.Event()
    api.history.reset_mock()

    async def load(**kwargs):
        if kwargs["limit"] == 6:
            started.set()
            await resume.wait()
            if outcome == "provider failure":
                raise ProviderError(Host.GITHUB, "deployments", Failure.DENIED, 403)
            if outcome == "timeout":
                raise TimeoutError
        return entries

    api.history.side_effect = load
    await history_action(bot, settings, store, 3, first, "Previous", wait=False)
    await asyncio.wait_for(started.wait(), 3)
    edit = bot.edit_message_reply_markup.await_args.kwargs
    loading = edit["reply_markup"].inline_keyboard
    assert edit["message_id"] == 800
    assert button_named(loading, "⏳").callback_data == button_named(loading, "Previous").callback_data
    bot.edit_message_text.assert_not_awaited()

    await history_action(bot, settings, store, 4, loading, "⏳", wait=False)
    await history_action(bot, settings, store, 5, first, "Next", wait=False)
    assert api.history.await_count == 1
    assert bot.answer_callback_query.await_args.kwargs == {} and bot.answer_callback_query.await_args.args == ("5",)

    await history_action(bot, settings, store, 6, second, "Next", message_id=802, wait=False)
    async with asyncio.timeout(3):
        while not bot.edit_message_text.await_count:
            await asyncio.sleep(0.01)
    assert "Page 3" in edited(bot, 802)[0]
    assert api.history.await_count == 2

    if outcome == "cancel":
        await history_action(bot, settings, store, 7, loading, "Cancel")
        bot.delete_message.assert_awaited_once_with(chat_id=-42, message_id=800)
    if outcome == "restart":
        restarted = await open_store()
        await release_controls.recover(restarted)
        assert await release_controls.edit(bot, restarted, -42, 800)
    resume.set()
    await wait_for_navigation(store)
    if outcome == "cancel":
        assert "Page 3" in edited(bot, 802)[0]
        return
    current, controls = edited(bot)
    assert all(button.text != "⏳" for row in controls for button in row)
    if outcome == "success":
        assert "Page 1" in current
        return
    assert current == before
    if outcome != "restart":
        text, _ = await reply(bot, store)
        assert ("too long" if outcome == "timeout" else "access denied") in text
    api.history.side_effect = None
    await history_action(bot, settings, store, 8, controls, "Previous")
    assert "Page 1" in edited(bot)[0]


async def test_navigation_tries_custom_icon_then_uses_icon_only_fallback(settings, store, bot, api):
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import EditMessageReplyMarkup

    api.history.return_value += [release(index, C) for index in range(5, 9)]
    await handle_update(event(1, "/rel api"), settings, store, bot)
    _, keyboard = await reply(bot, store)
    store.forum_icons = {"⏳": "123"}
    method = EditMessageReplyMarkup(chat_id=-42, message_id=800)
    bot.edit_message_reply_markup.side_effect = [TelegramBadRequest(method=method, message="Invalid custom emoji"), None]
    await history_action(bot, settings, store, 2, keyboard, "Next")
    custom, fallback = [call.kwargs["reply_markup"].inline_keyboard for call in bot.edit_message_reply_markup.await_args_list]
    assert button_named(custom, "Next").icon_custom_emoji_id == "123"
    assert button_named(fallback, "⏳").callback_data == button_named(fallback, "Next").callback_data
    assert "Page 2" in edited(bot)[0]


async def test_navigation_enforces_a_deadline(settings, store, bot, api, monkeypatch):
    api.history.return_value += [release(index, C) for index in range(5, 9)]
    await handle_update(event(1, "/rel api"), settings, store, bot)
    before, keyboard = await reply(bot, store)
    monkeypatch.setattr(releases, "NAVIGATION_TIMEOUT", 0.2)
    cancelled = asyncio.Event()

    async def hang(**kwargs):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    api.history.side_effect = hang
    await history_action(bot, settings, store, 2, keyboard, "Next")
    assert cancelled.is_set()
    assert edited(bot)[0] == before
    assert "took too long" in (await reply(bot, store))[0]


async def test_watch_matches_fresh_deployments_without_optional_tag_labels(settings, store, bot, api,
                                                                           monkeypatch, watch_ticks):
    lookup = AsyncMock(return_value={A: "v1.0.0"})
    monkeypatch.setattr(GitHub, "version_tags", lookup)
    await handle_update(event(1, "/rel api"), settings, store, bot)
    previous, keyboard = await reply(bot, store)
    assert "v1.0.0" in previous
    await history_action(bot, settings, store, 2, keyboard, "Watch: Off")
    tick = await watch_ticks()
    lookup.side_effect = ProviderError(Host.GITHUB, "version tags", Failure.THROTTLED, 429, 45)
    api.history.return_value.insert(0, release(12, C))
    bot.send_message.return_value = event(802).message
    await handle_update(event(3, "/rel api"), settings, store, bot)
    fresh, fresh_buttons = await reply(bot, store)
    tick.set()
    tick = await watch_ticks(45)
    watched, watched_buttons = edited(bot)
    assert watched == fresh and "ccccccc · 2026-12-20 00:00:00 · Current" in watched
    assert [button.text for row in watched_buttons for button in row if not button.text.startswith("Watch")] == [
        button.text for row in fresh_buttons for button in row if not button.text.startswith("Watch")]
    tick.set()
    await watch_ticks(90)
    assert bot.edit_message_text.await_count == 2


async def test_tag_watch_updates_existing_message(settings, store, bot, api, catalog, monkeypatch, watch_ticks):
    from harn.git_providers import TagRelease
    from harn.release_versioning import DAVO_TOOLS

    catalog.return_value = {"davo-tools": {"url": DAVO_TOOLS.url, "release_versioning": "davo-tools-v1"}}
    items = [TagRelease("v1.0.0", A, datetime(2026, 12, 26, tzinfo=UTC))]
    monkeypatch.setattr(GitHub, "tag_history", AsyncMock(side_effect=lambda *args, **kwargs: (items, len(items))))
    await handle_update(event(1, "/rel davo-tools"), settings, store, bot)
    _, keyboard = await reply(bot, store)
    await history_action(bot, settings, store, 2, keyboard, "Watch: Off")
    tick = await watch_ticks()
    items.insert(0, TagRelease("v1.1.0", B, datetime(2026, 12, 27, tzinfo=UTC)))
    tick.set()
    await watch_ticks()
    text, _ = edited(bot)
    assert "v1.1.0 · bbbbbbb · Latest" in text and "2026-12-27 00:00:00" in text
    bot.send_message.assert_awaited_once()


async def test_watch_retries_unchanged_pending_render_after_telegram_backoff(settings, store, bot, api,
                                                                             monkeypatch, watch_ticks):
    now = 100
    monkeypatch.setattr(release_controls, "time", lambda: now)
    await handle_update(event(1, "/rel api"), settings, store, bot)
    _, keyboard = await reply(bot, store)
    await history_action(bot, settings, store, 2, keyboard, "Watch: Off")
    tick = await watch_ticks()
    api.history.return_value.insert(0, release(12, C))
    bot.edit_message_text.side_effect = TelegramRetryAfter(
        EditMessageText(chat_id=-42, message_id=800, text="History"), "Flood control", 20,
    )
    tick.set()
    tick = await watch_ticks()
    pending = bot.edit_message_text.await_args.kwargs["text"]
    assert "ccccccc · 2026-12-20 00:00:00 · Current" in pending
    assert bot.edit_message_text.await_count == 2
    now += 10
    tick.set()
    tick = await watch_ticks()
    assert bot.edit_message_text.await_count == 2
    bot.edit_message_text.side_effect = None
    now += 10
    tick.set()
    tick = await watch_ticks()
    assert edited(bot)[0] == pending and bot.edit_message_text.await_count == 3
    tick.set()
    await watch_ticks()
    assert bot.edit_message_text.await_count == 3
    bot.send_message.assert_awaited_once()


async def test_watch_updates_only_its_page_and_backs_off(settings, store, bot, api, watch_ticks):
    changed, resume = asyncio.Event(), asyncio.Event()
    api.history.return_value += [release(index, C) for index in range(5, 10)]
    for update, mid, number in [(1, 800, 2), (2, 802, 1)]:
        bot.send_message.return_value = event(mid).message
        await handle_update(event(update, f"/rel api {number}"), settings, store, bot)
        _, keyboard = await reply(bot, store)
        if number == 2:
            watched = keyboard
    api.history.reset_mock()
    await history_action(bot, settings, store, 3, watched, "Watch: Off", actor=8)
    await history_action(bot, settings, store, 4, watched, "Watch: Off", message_id=802)
    api.history.assert_not_awaited()
    await history_action(bot, settings, store, 5, watched, "Watch: Off")
    text, active = edited(bot)
    assert "Page 2" in text and button_named(active, "Watch: On")
    (await watch_ticks()).set()
    tick = await watch_ticks()
    api.history.assert_awaited_once_with(limit=11)
    bot.edit_message_text.assert_awaited_once()

    async def provider(**kwargs):
        changed.set()
        await resume.wait()
        raise ProviderError(Host.GITHUB, "deployments", Failure.THROTTLED, 429, 45)

    api.history.side_effect = provider
    tick.set()
    await asyncio.wait_for(changed.wait(), 3)
    resume.set()
    tick = await watch_ticks(45)
    bot.edit_message_text.assert_awaited_once()
    api.history.side_effect = None
    api.history.return_value = api.history.return_value[:5]
    tick.set()
    await watch_ticks()
    text, active = edited(bot)
    assert "Page 2" in text and "No releases on this page" in text
    assert button_named(active, "Watch: On") and button_named(active, "Cancel")
    assert bot.send_message.await_count == 2
    await history_action(bot, settings, store, 6, active, "Watch: On")
    assert button_named(edited(bot)[1], "Watch: Off")
    api.dispatch.assert_not_awaited()


@pytest.mark.parametrize("action", ["Next", "Cancel"])
async def test_delayed_refresh_cannot_overwrite_navigation_or_dismissal(action, settings, store, bot, api, watch_ticks):
    history = api.history.return_value + [release(index, C) for index in range(5, 10)]
    api.history.return_value = history
    await handle_update(event(1, "/rel api"), settings, store, bot)
    _, keyboard = await reply(bot, store)
    await history_action(bot, settings, store, 2, keyboard, "Watch: Off")
    _, keyboard = edited(bot)
    tick = await watch_ticks()
    started, resume = asyncio.Event(), asyncio.Event()

    async def provider(*, limit):
        if limit == 6:
            started.set()
            await resume.wait()
            return [release(18, C)] + history
        return history

    api.history.side_effect = provider
    tick.set()
    await asyncio.wait_for(started.wait(), 3)
    task = store.history_watch_workers[-42, 800]
    await history_action(bot, settings, store, 3, keyboard, action)
    resume.set()
    if action == "Next":
        (await watch_ticks()).set()
        await watch_ticks()
        text, current = edited(bot)
        assert "Page 2" in text and button_named(current, "Watch: On")
        assert api.history.await_args.kwargs == {"limit": 11}
        assert bot.edit_message_text.await_count == 2
    else:
        await asyncio.wait_for(task, 3)
        bot.delete_message.assert_awaited_once()
        bot.edit_message_text.assert_awaited_once()
        api.history.reset_mock()
        await history_action(bot, settings, store, 4, keyboard, "Rollback")
        api.history.assert_not_awaited()
    bot.send_message.assert_awaited_once()
    api.dispatch.assert_not_awaited()


async def test_watch_rechecks_scope_and_restarts_off(settings, store, open_store, bot, api, catalog, watch_ticks):
    await handle_update(event(1, "repos: api\nTest"), settings, store, bot)
    await reply(bot, store)
    bot.send_message.return_value = event(802).message
    api.history.return_value += [release(index, C) for index in range(5, 10)]
    await handle_update(event(2, "/rel api"), settings, store, bot)
    _, keyboard = await reply(bot, store)
    await history_action(bot, settings, store, 3, keyboard, "Watch: Off", message_id=802)
    _, keyboard = edited(bot, 802)
    tick = await watch_ticks()
    task = store.history_watch_workers[-42, 802]
    original = catalog.return_value
    catalog.return_value = {"api": {"url": "https://github.com/other/repo"}}
    api.history.reset_mock()
    tick.set()
    await asyncio.wait_for(task, 3)
    api.history.assert_not_awaited()
    catalog.return_value = original
    restarted = await open_store()
    await history_action(bot, settings, restarted, 4, keyboard, "Next", message_id=802)
    text, second = edited(bot, 802)
    assert "Page 2" in text and button_named(second, "Watch: Off")
    assert not restarted.history_watches
    await history_action(bot, settings, restarted, 5, second, "Cancel", message_id=802)
    bot.delete_message.assert_awaited_once_with(chat_id=-42, message_id=802)


async def test_watch_stops_when_cleanup_removes_history(settings, store, bot, api, watch_ticks):
    await handle_update(event(1, "/rel api"), settings, store, bot)
    _, keyboard = await reply(bot, store)
    await history_action(bot, settings, store, 2, keyboard, "Watch: Off")
    tick = await watch_ticks()
    task = store.history_watch_workers[-42, 800]
    await store.advance_cleanup(Cleanup(3, -42, 10, 801, 0, 0, False), [800])
    api.history.reset_mock()
    tick.set()
    await asyncio.wait_for(task, 3)
    api.history.assert_not_awaited()
    bot.edit_message_text.assert_awaited_once()
