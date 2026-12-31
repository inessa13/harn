import sqlite3
from functools import partial
from unittest.mock import patch

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage

from harn import topic_titles
from harn.catalog import CatalogUnavailable
from harn.commands import EXAMPLE, REPOS_USAGE
from harn.storage import ExecutionFailure
from harn.telegram import deliver_one, edit_title, handle_update, register_menu
from tests.fixtures import event, select_draft


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("catalog")]


@pytest.mark.parametrize(("thread", "is_topic"), [(None, False), (1, True), (10, True)])
async def test_command_reply_replay_after_failed_send(thread, is_topic, settings, store, open_store, bot, catalog):
    update = event(111, "/repos@harnBOT", thread_id=thread, is_topic=is_topic)
    await handle_update(update, settings, store, bot)
    bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text="x"), "offline")
    with patch("harn.telegram.time", return_value=100):
        assert await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    catalog.assert_called_once()
    catalog.side_effect = AssertionError("Replay read the catalog")
    await store.engine.dispose()
    store = await open_store()
    await handle_update(update, settings, store, bot)
    bot.send_message.side_effect = None
    with patch("harn.telegram.time", return_value=130):
        assert await deliver_one(bot, store)
        assert not await deliver_one(bot, store)
    first, second = bot.send_message.await_args_list
    assert first == second
    args = dict(chat_id=-42, text="selfmeta (Meta-repository) | https://github.com/example/meta | Default branch\n"
                                 "api | https://github.com/example/api | Default branch\n"
                                 "ui | https://bitbucket.org/example/ui | Default branch")
    if thread == 10:
        args["message_thread_id"] = 10
    assert first.kwargs == args


@pytest.mark.parametrize("fields", [
    {"user_id": 8}, {"chat_id": -43}, {"is_bot": True}, {"user_id": None},
    {"is_forum": False}, {"sender_chat": {"id": -42, "type": "supergroup"}},
])
@pytest.mark.parametrize("command", ["/repos@HarnBot", "/repos+@HarnBot"])
async def test_command_access_precedes_catalog_and_bot_lookup(settings, store, bot, catalog, fields, command):
    await handle_update(event(1, command, **fields), settings, store, bot)
    catalog.assert_not_called()
    bot.me.assert_not_awaited()
    assert not await store.was_processed(1)


async def test_other_bot_unknown_and_arguments(settings, store, bot, catalog):
    await handle_update(event(1, "/repos@AnotherBot"), settings, store, bot)
    assert not await store.was_processed(1)
    await handle_update(event(100, "/repos+@AnotherBot"), settings, store, bot)
    assert not await store.was_processed(100)
    for number, (command, expected) in enumerate([
        ("/retry 1", "Usage: /retry"), ("/typo@HarnBot", "Unknown command."),
        ("/help 1", "Usage: /help"), ("/details a", "Usage: /details"),
        ("/clearchat 10", "Usage: /clearchat"), ("/delete 10", "Usage: /delete"), ("/status\ntwo", "Usage: /status"),
        ("/repos+ 1", "Unknown command."), ("/releases", "Unknown command."),
        ("/repos 0", REPOS_USAGE), ("/repos -2", REPOS_USAGE),
        ("/repos 1 2", REPOS_USAGE), ("/repos invalid", REPOS_USAGE),
    ], 2):
        await handle_update(event(number, command), settings, store, bot)
        assert await deliver_one(bot, store)
        assert bot.send_message.await_args.kwargs["text"].startswith(expected)
    catalog.assert_not_called()
    assert await store.next_cleanup() is None


async def test_scoped_menu_retries_and_matches_help(settings, store, bot):
    bot.set_my_commands.side_effect = [TelegramNetworkError(SendMessage(chat_id=-42, text="x"), "offline"), True]
    with patch("harn.telegram.asyncio.sleep") as sleep:
        await register_menu(bot, settings.chat_id)
    sleep.assert_awaited_once()
    first, second = bot.set_my_commands.await_args_list
    assert first == second
    menu = first.kwargs["commands"]
    assert first.kwargs["scope"].model_dump() == {"type": "chat", "chat_id": -42}
    assert [item.command for item in menu] == ["help", "repos", "status", "actions", "details", "retry", "model", "usage", "clearchat",
                                               "notes", "ask", "delete", "decline", "auto", "rel", "rollback"]
    assert next(item.description for item in menu if item.command == "repos") == "List repository names, URLs and branches"
    assert next(item.description for item in menu if item.command == "help") == "List available commands"
    for number, thread in enumerate([None, 10], 1):
        await handle_update(event(number, "/help", thread_id=thread), settings, store, bot)
        await deliver_one(bot, store)
        help_text = bot.send_message.await_args.kwargs["text"]
        assert help_text == "\n".join(f"/{item.command} — {item.description}" for item in menu)


async def test_actions_scope_and_empty_keyboard(settings, store, bot):
    for number, thread, expected in [(1, None, "Open the task's dedicated topic"), (2, 11, "Register a task")]:
        await handle_update(event(number, "/actions", thread_id=thread), settings, store, bot)
        assert await deliver_one(bot, store)
        assert bot.send_message.await_args.kwargs["text"].startswith(expected)
    await handle_update(event(3), settings, store, bot)
    await deliver_one(bot, store)
    for number, command in [(4, "/status"), (5, "/actions")]:
        await handle_update(event(number, command), settings, store, bot)
        assert await deliver_one(bot, store)
    assert bot.send_message.await_args_list[-1] == bot.send_message.await_args_list[-2]
    assert "reply_markup" not in bot.send_message.await_args.kwargs


async def test_catalog_pages_and_errors(settings, store, bot, catalog):
    aliases = [f"api-{n:03d}-" + "v" * 200 for n in range(46)]
    catalog.return_value = {name: {"url": " url ", "target_branch": "main", "description": f"Description for {name}",
                                   "verification_image": "private-image", "verification_command": "private-command"}
                            for name in reversed(aliases)}
    catalog.return_value.update({"reserved": {}, "spaces": {"url": " \n"}, "number": {"url": 7}})
    listing = []
    page = 1
    while True:
        await handle_update(event(page, "/repos" if page == 1 else f"/repos {page}"), settings, store, bot)
        await deliver_one(bot, store)
        text = bot.send_message.await_args.kwargs["text"]
        assert len(text) <= 4096
        rows = text.splitlines()
        assert not text.startswith("Repositories (")
        assert "url\nurl" not in text and "\nurl\n" in text
        if not rows[-1].startswith("Next:"):
            listing.extend(rows)
            break
        assert rows.pop() == f"Next: /repos {page + 1}"
        listing.extend(rows)
        page += 1
    assert page > 1
    assert [row for row in listing if row] == ["selfmeta (Meta-repository)", str(settings.meta_repo_url),
                                              "Default branch"] + [
        value for alias in aliases for value in (alias, "url", "main")]
    await handle_update(event(50, "/repos 9000"), settings, store, bot)
    await deliver_one(bot, store)
    assert "page is unavailable" in bot.send_message.await_args.kwargs["text"]
    catalog.return_value = {"empty": {}}
    await handle_update(event(51, "/repos"), settings, store, bot)
    await deliver_one(bot, store)
    text = bot.send_message.await_args.kwargs["text"]
    assert "no available project repositories" in text and "selfmeta (Meta-repository)" in text
    catalog.side_effect = CatalogUnavailable()
    await handle_update(event(52, "/repos"), settings, store, bot)
    await deliver_one(bot, store)
    assert "try again" in bot.send_message.await_args.kwargs["text"]


async def test_topic_routing_and_inspection(settings, store, bot, catalog, open_store):
    description = "  First line\n\n**literal** <tag>  \n"
    await handle_update(event(1, f"repos: api, ui\n{description}"), settings, store)
    await deliver_one(bot, store)
    original = await store.task(-42, 10)
    await handle_update(event(2, "repos: ui\nOther"), settings, store)
    await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs["text"] == "Task #1 registered. How would you like to start?"
    catalog.side_effect = AssertionError("Unexpected catalog read")
    await store.engine.dispose()
    store = await open_store()
    await handle_update(event(3, "тест", thread_id=None, is_topic=False), settings, store)
    assert not await deliver_one(bot, store)
    created = original.created_at[:19].replace("T", " ")
    for number, (command, thread, expected) in enumerate([
        ("тест", 10, "Choose Explore or Ask."), ("тест", 11, "Enter project aliases"),
        ("repos: api", 10, "Add a task description"), ("Repos:\nTest", 10, "Enter a project alias"),
        ("/status", 10, "Task #1 · NEW · waiting for start selection"), ("/details", 10, f"Task #1 · NEW\nCreated: {created}"),
        ("/status", 11, EXAMPLE), ("/details", 11, EXAMPLE),
        ("/status", None, "In-progress tasks: 1"), ("/details", None, "dedicated topic"),
    ], 4):
        await handle_update(event(number, command, thread_id=thread), settings, store, bot)
        if command == "/status" and thread is None:
            assert await topic_titles.refresh_status(store, settings.chat_id, partial(edit_title, bot))
        await deliver_one(bot, store)
        args = bot.send_message.await_args.kwargs
        assert expected in args["text"]
        assert args.get("message_thread_id") == thread
        if thread == 10 and command == "/status":
            assert args["text"] == expected
        if thread == 10 and command == "/details":
            assert f"Repositories: api, ui\nDescription:\n{description}" in args["text"]
            assert "failure" not in args["text"].lower()
    assert await store.task(-42, 10) == original
    assert await store.task(-42, 11) is None and await store.task(-42, 1) is None


async def test_details_legacy_and_failures(settings, store, bot, catalog):
    await handle_update(event(1), settings, store)
    await deliver_one(bot, store)
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE tasks SET created_at = NULL, state = 'FAILED' WHERE id = 1")
    catalog.side_effect = CatalogUnavailable()
    await store.record_failure(1, "prepare", "original failure")
    for number, project in enumerate(["api", None], 2):
        await store.record_failure(1, "verify", "latest reason", project)
        await handle_update(event(number, "/details"), settings, store)
        await deliver_one(bot, store)
        text = bot.send_message.await_args.kwargs["text"]
        assert "Task #1 · FAILED\nCreated: unknown" in text
        assert "original failure" not in text
        assert "Stage: verify" in text and "Reason: latest reason" in text
        assert ("Repository: api" in text) == bool(project)
    await handle_update(event(4, "/status"), settings, store)
    await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs["text"] == "Task #1 · FAILED\nBlocked at verify: latest reason"
    # Earlier releases left latest_failure populated after a successful retry.
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE tasks SET state = 'SPEC_DRAFTING' WHERE id = 1")
    await handle_update(event(5, "/details"), settings, store)
    await deliver_one(bot, store)
    text = bot.send_message.await_args.kwargs["text"]
    assert "Task #1 · Spec\nCreated: unknown" in text
    assert "workspace is ready" in text and "Use /retry" in text
    assert "Latest execution failure" not in text and "latest reason" not in text


async def test_details_follow_state_across_retry_and_restart(settings, store, open_store, bot):
    async def details(update_id):
        await handle_update(event(update_id, "/details"), settings, store)
        assert await deliver_one(bot, store)
        return bot.send_message.await_args.kwargs["text"]

    await handle_update(event(1), settings, store)
    await deliver_one(bot, store)
    await select_draft(store, 10)
    job = await store.claim_preparation()
    await store.finish_preparation(job, ExecutionFailure("PREPARING", "First failure", "api"))
    assert "Reason: First failure" in await details(2)

    await handle_update(event(3, "/retry"), settings, store)
    await deliver_one(bot, store)
    for update_id in (4, 5):
        if update_id == 5:
            await store.engine.dispose()
            store = await open_store()
        text = await details(update_id)
        assert "Task #1 · Spec" in text
        assert "Latest execution failure" not in text and "First failure" not in text

    job = await store.claim_preparation()
    await store.finish_preparation(job, ExecutionFailure("PREPARING", "Second failure"))
    text = await details(6)
    assert "Reason: Second failure" in text and "First failure" not in text
    await handle_update(event(7, "/retry"), settings, store)
    await deliver_one(bot, store)
    await store.finish_preparation(await store.claim_preparation(), None)
    text = await details(8)
    assert "Task #1 · Spec" in text
    assert "Latest execution failure" not in text and "Second failure" not in text


async def test_long_details_queued_in_full_across_restart(settings, store, open_store, bot):
    description = "é\n" * 2020 + " <tag> "
    await handle_update(event(1, "repos: api\n" + description), settings, store)
    await deliver_one(bot, store)
    update = event(2, "/details")
    await handle_update(update, settings, store)
    snapshot = (await store.next_reply(0)).text
    assert len(snapshot) > 4096 and f"Description:\n{description}\n" in snapshot
    bot.send_document.side_effect = TelegramNetworkError(SendMessage(chat_id=-42, text="x"), "offline")
    with patch("harn.telegram.time", return_value=100):
        await deliver_one(bot, store)
    await store.engine.dispose()
    store = await open_store()
    await store.record_failure(1, "verify", "later")
    await handle_update(update, settings, store)
    bot.send_document.side_effect = None
    await deliver_one(bot, store)
    for call in bot.send_document.await_args_list:
        assert call.kwargs["chat_id"] == -42 and call.kwargs["message_thread_id"] == 10
        assert call.kwargs["document"].data.decode() == snapshot
    assert not await deliver_one(bot, store)


async def test_oversized_catalog_entry_is_a_lossless_attachment(settings, store, bot, catalog):
    alias = "a" * 5000
    value = "f" * 40
    catalog.return_value = {alias: {"url": "url", "target_branch": value, "verification_image": "private-image",
                                    "verification_command": "private-command"}}
    await handle_update(event(1, "/repos"), settings, store)
    assert await deliver_one(bot, store)
    assert "Next: /repos 2" in bot.send_message.await_args.kwargs["text"]
    await handle_update(event(2, "/repos 2"), settings, store)
    assert await deliver_one(bot, store)
    assert bot.send_document.await_args.kwargs["document"].data.decode() == f"{alias}\nurl\n{value}"


async def test_catalog_filters_before_layout(settings, store, bot, catalog):
    settings.meta_repo_branch = "catalog"
    catalog.return_value = {"api": {"url": "https://github.com/example/api", "target_branch": "main",
                                    "verification_command": "secret\n" * 1000, "description": "hide"},
                            "reserved": {}, "unsafe": {"url": "https://user:secret@github.com/example/api"},
                            "scp-secret": {"url": "secret@github.com:example/api"}}
    await handle_update(event(1, "/repos"), settings, store, bot)
    assert await deliver_one(bot, store)
    assert bot.send_message.await_args.kwargs["text"].splitlines() == [
        "selfmeta (Meta-repository) | https://github.com/example/meta | catalog",
        "api | https://github.com/example/api | main",
    ]
    bot.send_document.assert_not_awaited()


@pytest.mark.parametrize(("command", "fields", "expected"), [
    ("/retry", {"user_id": 8}, None),
    ("/retry", {"chat_id": -43}, None),
    ("/retry@AnotherBot", {}, None),
    ("/retry", {"thread_id": None, "is_topic": False}, "dedicated topic"),
    ("/retry", {"thread_id": 11}, EXAMPLE),
    ("/retry extra", {}, "Usage: /retry"),
])
async def test_retry_routing(command, fields, expected, settings, store, bot):
    await handle_update(event(1), settings, store)
    await deliver_one(bot, store)
    with sqlite3.connect(settings.database_path) as db:
        db.execute("""UPDATE tasks SET state='FAILED', latest_failure='{"stage":"PREPARING","reason":"test"}'""")
    await handle_update(event(2, command, **fields), settings, store, bot)
    if expected:
        assert await deliver_one(bot, store)
        assert expected in bot.send_message.await_args.kwargs["text"]
        assert bot.send_message.await_args.kwargs.get("message_thread_id") == fields.get("thread_id", 10)
    else:
        assert not await store.was_processed(2)
    assert (await store.task(-42, 10)).state == "FAILED"


@pytest.mark.parametrize("state", ["NEW", "PREPARING", "WAITING_APPROVAL", "FAILED"])
async def test_ineligible_retry(settings, store, bot, state):
    await handle_update(event(1), settings, store)
    await deliver_one(bot, store)
    with sqlite3.connect(settings.database_path) as db:
        db.execute("UPDATE tasks SET state=?", (state,))
    await store.record_failure(1, "VERIFYING", "Earlier error")
    await handle_update(event(2, "/retry"), settings, store, bot)
    assert await deliver_one(bot, store)
    assert state in bot.send_message.await_args.kwargs["text"]
    if state == "FAILED":
        assert "VERIFYING" in bot.send_message.await_args.kwargs["text"]
    assert (await store.task(-42, 10)).state == state
