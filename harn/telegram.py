import asyncio
import fcntl
import json
import logging
from dataclasses import replace
from functools import partial
from hashlib import sha256
from time import time

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    ReplyParameters,
    Update,
)
from aiohttp import ClientError, ClientSession, ClientTimeout
from sqlalchemy.exc import OperationalError

from .release_versioning import tag_completion
from . import (artifact_runs, ci_recovery, decline, opening_intake, release_controls, release_progress, release_runs, releases, session_usage, spec_repair_runs,
               start_modes, status, task_releases, task_topics, topic_titles)
from .artifact_deletion import runtime_blocker
from .catalog import CatalogUnavailable, load_catalog
from .cleanup import PERMISSION, can_delete
from .commands import (
    CHAT_HINT, COMMANDS, EXAMPLE, HELP, REPOS_USAGE, TEXT_LIMIT, TOPIC_HINT,
    repository_page, task_details, task_progress,
)
from .config import Settings
from .delivery import dispatch
from .display_state import display
from .interfaces import Blocked, Delivery, ProviderError
from .intake import IncomingMessage, InvalidRequest, TaskRequest, has_repos_header
from .review import card, read_button, reader, shorten
from .revisions import RevisionError, binding
from .revision_labels import display_commits, labels
from .storage import Store

log = logging.getLogger(__name__)


async def register_menu(bot: Bot, chat_id: int) -> None:
    menu = [BotCommand(command=name, description=description) for name, description in COMMANDS]
    while True:
        try:
            await bot.set_my_commands(commands=menu, scope=BotCommandScopeChat(chat_id=chat_id))
            return
        except TelegramAPIError as exc:
            delay = exc.retry_after if isinstance(exc, TelegramRetryAfter) else 30
            if isinstance(exc, (TelegramNetworkError, TelegramServerError, TelegramRetryAfter)):
                status.retrying(delay)
            log.warning("Retrying command menu registration after %s", type(exc).__name__)
            await asyncio.sleep(delay)


def model_callback(model: str) -> str:
    # Keep the callback short and bind it to the ID even if the list is reordered.
    return "model:" + sha256(model.encode("utf-8")).hexdigest()[:32]


async def service_labels(settings, project):
    shas = {project.sha, project.candidate}
    if project.rebase and not project.broken:
        shas.update((project.rebase.master, project.rebase.candidate,
                     json.loads(project.rebase.snapshot).get("external_head")))
    return await labels(settings, project.repository, shas - {None})


async def handle_command(
    incoming: IncomingMessage, settings: Settings, store: Store, bot: Bot | None, message_id: int
) -> None:
    token, *arguments = incoming.text.split()
    command, addressed, username = token[1:].partition("@")
    markup = None
    if addressed:
        bot_username = (await bot.me()).username if bot else None
        if not bot_username or username.casefold() != bot_username.casefold():
            return
    if command not in {item.command for item in COMMANDS}:
        reply = "Unknown command. Use /help for available commands."
    elif command in ("rel", "rollback"):
        catalog = await asyncio.to_thread(load_catalog, settings)
        try:
            text, markup = await releases.browse(settings, store, incoming, catalog, command, arguments)
        except (Blocked, ProviderError) as exc:
            text, markup = str(exc), None
        await store.queue_reply(incoming, text, markup=markup, literal=bool(markup and release_controls.history_control(markup)))
        return
    elif command == "repos":
        page = arguments[0] if arguments else "1"
        if len(arguments) > 1 or not (page.isascii() and page.isdecimal() and page.strip("0")):
            reply = REPOS_USAGE
        else:
            catalog = await asyncio.to_thread(load_catalog, settings)
            reply = repository_page(catalog, page, settings)
    elif command == "delete" and incoming.thread_id == 1 and arguments:
        number = arguments[0]
        if (len(arguments) != 1 or not number.isascii() or not number.isdecimal()
                or len(number) > 19 or not 0 < int(number) < 2**63):
            reply = "Usage: /delete <task id>"
        else:
            if bot:
                await topic_titles.sync_one(store.engine, incoming.chat_id, partial(edit_title, bot),
                                            task_id=int(number))
            await artifact_runs.request(store.engine, incoming, lost_id=int(number))
            return
    elif arguments:
        reply = f"Usage: /{command}"
    elif command == "help":
        reply = HELP
    elif command == "usage":
        params = {}
        if incoming.thread_id != 1:
            task = await store.task(incoming.chat_id, incoming.thread_id)
            if task is None:
                await store.queue_reply(incoming, "Use /usage in General or a registered task topic.")
                return
            params["task_id"] = task.id
        try:
            async with ClientSession(timeout=ClientTimeout(total=5)) as session:
                async with session.get(f"{settings.model_proxy_url}/usage", params=params,
                                       allow_redirects=False) as response:
                    response.raise_for_status()
                    reply = await response.text()
        except (ClientError, TimeoutError):
            reply = "Usage is temporarily unavailable. Try /usage again later."
        if "task_id" in params:
            lines = await session_usage.report(store.engine, settings.workspace_root, task.id)
            pages = session_usage.pages(task.id, reply, lines, TEXT_LIMIT)
            await store.queue_usage(incoming, pages)
            return
    elif command == "model":
        model = await store.forum_model(incoming.chat_id, settings)
        markup = None
        if incoming.thread_id == 1:
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=choice, callback_data=model_callback(choice))]
                for choice in settings.available_models
            ])
            markup = keyboard.model_dump_json(exclude_none=True)
        await store.queue_reply(incoming, f"Forum model: {model}", markup=markup)
        return
    elif command == "clearchat":
        await store.start_cleanup(incoming, message_id)
        return
    elif command == "status" and incoming.thread_id == 1:
        await topic_titles.request_status(store, incoming)
        return
    elif command == "auto":
        await store.toggle_auto(incoming, settings)
        return
    elif incoming.thread_id == 1:
        reply = ("Use /ask in a dedicated task topic to leave Explore or Ask, or to ask about a draft awaiting approval." if command == "ask"
                 else f"Open a dedicated topic to use /{command}." if command in {"notes", "delete", "decline"} else TOPIC_HINT)
    elif command == "notes":
        await store.toggle_notes(incoming)
        return
    elif command == "ask":
        await store.toggle_ask(incoming, settings.workspace_root)
        return
    elif command == "retry":
        await store.retry_task(incoming, f"Register a task in this topic with a message like this:\n{EXAMPLE}", settings)
        return
    elif command == "delete":
        if not arguments:
            await artifact_runs.request(store.engine, incoming)
            return
        reply = "Usage: /delete"
    elif command == "decline":
        if not arguments:
            await decline.stop(store, incoming)
            return
        reply = "Usage: /decline"
    else:
        compact = command in {"status", "actions"}
        with_actions = command in {"details", "actions"}
        task = await store.task(incoming.chat_id, incoming.thread_id, settings=settings if command == "details" else None)
        if task is None:
            reply = f"Register a task in this topic with a message like this:\n{EXAMPLE}"
        elif compact:
            reply = f"Task #{task.id} · {display(task.state, task.start_mode)}"
            if task.state == "NEW" and task.start_mode == start_modes.CHOICE:
                reply += " · waiting for start selection"
            for line in task_progress(task):
                reply += "\n" + line
        else:
            reply = task_details(task)
        if task and with_actions:
            markup = release_runs.markup([], spec_url=task.spec_url, artifact_links=task.artifact_links or ())
        if task and task.state == "DECLINED":
            async with store.engine.connect() as conn:
                pending_stop = await decline.draining(conn, task.id)
            with decline.work_guard(settings.database_path, task.id) as idle:
                if pending_stop or not idle:
                    reply += "\nStopping outstanding work; artifact cleanup must wait."
        if task and task.state in {"IMPLEMENTED", "RELEASED", "CLEANING_UP", "DONE"}:
            async with store.engine.connect() as conn:
                services = await release_runs.published(conn, task.id)
                progress = await release_progress.load(conn, task.id)
            if services:
                links = []
                if progress:
                    if compact:
                        reply = progress.status(task.auto_enabled)
                        if task.progress:
                            reply += "\n" + task.progress
                    else:
                        _, separator, details = reply.partition("\n")
                        reply = progress.heading + separator + details + "\n\n" + progress.render(details=True)
                    links = [(b["text"], b["url"]) for row in progress.buttons() for b in row]
                else:
                    reply += "\n" + release_runs.progress(services)
                    if compact:
                        reply += f"\nAutomation: {'ON' if task.auto_enabled else 'OFF'}"
                        for project in services:
                            if project.rebase and project.rebase.phase not in {"DONE", "CANCELLED", "FAILED"}:
                                current = ("Answer the rebase question" if project.rebase.phase == "WAITING"
                                           else "Rebasing changes")
                            else:
                                current = {"PENDING": "waiting for release", "RELEASED": "released",
                                           "FAILED": "release failed. See /details"}.get(project.state, "See /details")
                            reply += f"\n{project.alias}: {current}."
                if with_actions:
                    ci_buttons = []
                    if task.state == "IMPLEMENTED":
                        for text, buttons in await asyncio.gather(*(ci_recovery.details(settings, store, p) for p in services)):
                            if text and not compact:
                                reply += "\n\n" + text
                            ci_buttons.extend(buttons)
                    markup = release_runs.markup(services if task.state == "IMPLEMENTED" else [],
                                                 spec_url=task.spec_url, artifact_links=[*(task.artifact_links or ()), *links])
                    if ci_buttons:
                        rows = json.loads(markup)["inline_keyboard"] if markup else []
                        markup = json.dumps(dict(inline_keyboard=ci_buttons + rows))
                if command == "details":
                    revisions = await asyncio.gather(*(service_labels(settings, p) for p in services))
                    for p, revision in zip(services, revisions):
                        reply += f"\n{p.alias} · {p.state} · PR #{p.pr_number} {p.pr_url}\nVerified commit: {revision[p.sha]}"
                        if p.original_pr:
                            reply += f"\nOriginal PR: #{p.original_pr['number']} · Merged {p.original_pr['url']}"
                            reply += f"\nRelease PR: #{p.pr_number} {p.pr_url}"
                        if p.candidate and not tag_completion(p.release_versioning):
                            reply += f"\nDeployment commit: {revision[p.candidate]}"
                        if p.broken:
                            reply += "\nInconsistent verification history. Contact an operator."
                        elif p.rebase:
                            r = p.rebase
                            info = json.loads(r.snapshot)
                            if "previous_pr" in info and not r.confirmed:
                                reply += f"\nSelected PR: #{info['number']} {info['url']}"
                            if "external_head" in info:
                                reply += f"\nBranch updated outside harn: {revision[info['external_head']]}"
                            if not info.get("current"):
                                reply += f"\nRebase: {r.phase} · master {revision[r.master]}"
                            else:
                                reply += f"\nBase: master {revision[r.master]}"
                            if r.candidate and not r.confirmed:
                                reply += f"\nCandidate: {revision[r.candidate]}"
                            if r.checked:
                                label = "CI fix" if info["action"] == "ci_fix" else "Rebase"
                                reply += f"\n{label} check: {r.checked}"
                                if r.exit_code is not None:
                                    reply += f" · exit {r.exit_code}"
                            if r.phase == "UPDATED" and not r.conflicted:
                                reply += "\nChecking PR readiness."
                            if r.reason:
                                reply += f"\n{r.reason}"
                            if r.phase == "WAITING":
                                label = "CI fix" if info["action"] == "ci_fix" else "rebase"
                                reply += (f"\nAnswer the {label} question ({r.question_run[:12]}): {r.question}" if r.delivered
                                          else "\nQuestion waiting for delivery.")
                        if p.run_url:
                            reply += f"\n{p.run_url}"
                        if p.reason:
                            reply += f"\n{p.reason}"
        if task and with_actions:
            async with store.engine.connect() as conn:
                _, controls = await spec_repair_runs.describe(conn, task.id, markup)
            if controls:
                markup = controls
    await store.queue_reply(incoming, reply, markup=markup, literal=command == "repos")


async def show_revision(client: Bot, store: Store, message: Message, data: str) -> None:
    action, key, *position = data.split(":")
    opening = action == "read"
    compact = not opening and position[-1:] == ["c"]
    try:
        file_index, page = (-2, 0) if opening else map(int, position[:-1] if compact else position)
        if compact and file_index < 0:
            raise ValueError
    except ValueError:
        raise RevisionError("This review page is unavailable.") from None
    saved = await store.read_revision(message.chat.id, message.message_thread_id, message.message_id, key,
                                      opening=opening)
    if saved is None or binding(saved.run_id, saved.revision, saved.sha256) != key:
        raise RevisionError("This review page is unavailable.")
    text, keyboard = reader(saved, file_index, page, compact=compact)
    payload = {"chat_id": message.chat.id, "text": text, "reply_markup": keyboard,
               "link_preview_options": LinkPreviewOptions(is_disabled=True)}
    if opening:
        sent = await client.send_message(**payload, message_thread_id=message.message_thread_id)
        await store.track_reader(saved.task_id, message.chat.id, message.message_thread_id,
                                 sent.message_id, int(sent.date.timestamp()), saved.revision)
    else:
        try:
            await client.edit_message_text(**payload, message_id=message.message_id)
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                raise


async def handle_release_click(client, settings, store, incoming, query):
    message = query.message
    sender = message.from_user
    if (not client or not sender or not sender.is_bot or sender.id != client.id or message.forward_origin
            or await store.was_processed(incoming.update_id)):
        return False
    click = await release_controls.claim(store, incoming, message, query.data)
    if not click:
        return False
    try:
        await client.answer_callback_query(query.id)
    except TelegramAPIError:
        log.info("Could not acknowledge release click for update %s", incoming.update_id)
    if click is release_controls.HISTORY_BUSY:
        return True
    _, action, key, *_ = query.data.split(":")
    if action == "p":
        releases.start_navigation(client, settings, store, incoming, click, query.data)
        return True
    if action in ("r", "t"):
        click = await releases.reconcile_watch(client, store, click)
        if not click:
            return True
    if action == "r":
        try:
            response = await releases.reveal(settings, store, incoming, query.data, click)
        except (Blocked, ProviderError, CatalogUnavailable, ValueError):
            response = "Release history is unavailable. Reopen the project history."
        if response:
            await store.queue_reply(incoming, response)
        else:
            await release_controls.edit(client, store, incoming.chat_id, message.message_id)
    elif action in ("t", "w", "q"):
        response = await releases.history_click(client, settings, store, incoming, click, query.data)
        if response:
            await store.queue_reply(incoming, response)
    else:
        if action == "h":
            releases.stop_watch(store, incoming.chat_id, message.message_id)
        if action not in ("e0", "e1"):
            await release_controls.edit(client, store, incoming.chat_id, message.message_id)
        if action != "h":
            await task_releases.callback(settings, store, incoming, action, key, click=click)
        if action in ("e0", "e1"):
            await release_controls.edit(client, store, incoming.chat_id, message.message_id)
    return True


def missing_topic(exc: TelegramAPIError) -> bool:
    if not isinstance(exc, TelegramBadRequest):
        return False
    reason = exc.message.lower().removeprefix("bad request: ").replace("_", " ").strip()
    # Telegram rejects a previously registered thread ID this way after manual topic deletion.
    return reason in {"topic deleted", "topic not found", "message thread not found", "forum topic not found",
                      "topic id invalid"}


async def delete_topic(client, store, incoming, message, data):
    sender = message.from_user
    unavailable = "This action is unavailable."
    if (not sender or not sender.is_bot or sender.id != client.id or message.forward_origin
            or not message.reply_markup or not any(button.callback_data == data
                for line in message.reply_markup.inline_keyboard for button in line)):
        return unavailable
    try:
        if not await can_delete(client, incoming.chat_id):
            return PERMISSION
    except TelegramAPIError:
        return "Could not check bot permissions. Try again."
    if not await task_topics.claim(store, incoming, message.message_id, data):
        return unavailable
    reason = "button"
    try:
        await client.delete_forum_topic(chat_id=incoming.chat_id, message_thread_id=incoming.thread_id)
    except TelegramAPIError as exc:
        if not missing_topic(exc):
            return "Topic deletion failed or could not be confirmed. Use /delete to try again."
        reason = "detected"
    async with store.engine.begin() as conn:
        await task_topics.mark_missing(conn, incoming.chat_id, incoming.thread_id, reason)
    return "Topic deleted."


async def handle_update(update: Update, settings: Settings, store: Store, bot: Bot | None = None) -> None:
    query = update.callback_query
    if query is not None:
        message = query.message
        data = query.data or ""
        client = bot or update.bot
        response = "This action is unavailable."
        if (isinstance(message, Message) and message.chat.is_forum and message.chat.id == settings.chat_id
                and not query.from_user.is_bot and query.from_user.id in settings.allowed_user_ids):
            dedicated = message.is_topic_message and (message.message_thread_id or 0) > 1
            if dedicated and data.startswith("start:"):
                parts = data.split(":")
                incoming = IncomingMessage(update.update_id, message.chat.id,
                                           message.message_thread_id, query.from_user.id, "")
                trusted = (client and message.from_user and message.from_user.is_bot
                           and message.from_user.id == client.id and not message.forward_origin)
                if (len(parts) == 3 and (parts[2] != start_modes.AUTO or trusted)
                        and await store.select_start(incoming, parts[1], parts[2], settings, message.message_id)):
                    response = "Start mode selected."
                    if client:
                        try:
                            await client.edit_message_reply_markup(chat_id=message.chat.id, message_id=message.message_id,
                                                                   reply_markup=None)
                        except TelegramAPIError as exc:
                            log.info("Could not remove start buttons for update_id=%s (%s)", update.update_id, type(exc).__name__)
                else:
                    response = "This choice is no longer available or a conversation turn is pending."
            elif data.startswith("clear:"):
                try:
                    _, prompt_id, action = data.split(":")
                    incoming = IncomingMessage(update.update_id, message.chat.id,
                                               message.message_thread_id if dedicated else 1, query.from_user.id, "")
                    response = await store.resolve_cleanup(incoming, int(prompt_id), action, message.message_id)
                except (ValueError, TypeError):
                    pass
            elif (dedicated and client and data.startswith("ci:") and message.from_user
                  and message.from_user.is_bot and message.from_user.id == client.id and not message.forward_origin):
                incoming = IncomingMessage(update.update_id, message.chat.id, message.message_thread_id,
                                           query.from_user.id, "")
                response = await ci_recovery.callback(settings, store, incoming, data, message.message_id)
                if data.startswith("ci:fix:") and response.startswith("Fix with Codex requested"):
                    await release_controls.edit(client, store, incoming.chat_id, message.message_id)
            elif data.startswith("rel:"):
                incoming = IncomingMessage(update.update_id, message.chat.id,
                                           message.message_thread_id if dedicated else 1, query.from_user.id, "")
                if data.startswith(("rel:e0:", "rel:e1:", "rel:go:", "rel:b:", "rel:s:", "rel:c:", "rel:z:", "rel:v:", "rel:x:",
                                    "rel:q:", "rel:h:", "rel:p:", "rel:r:", "rel:t:", "rel:w:")):
                    if await handle_release_click(client, settings, store, incoming, query):
                        return
                elif data.startswith("rel:n:"):
                    if (client and message.from_user and message.from_user.is_bot and message.from_user.id == client.id
                            and not message.forward_origin and message.reply_markup
                            and data in release_controls.callbacks(message.reply_markup.model_dump_json(exclude_none=True))):
                        if await releases.cancel_rollback(store, incoming, data, message.message_id):
                            response = None
                            await release_controls.edit(client, store, incoming.chat_id, message.message_id)
                else:
                    response = await releases.callback(settings, store, incoming, data)
            elif (dedicated and client and data.startswith(spec_repair_runs.PREFIX) and message.from_user
                  and message.from_user.is_bot and message.from_user.id == client.id and not message.forward_origin):
                incoming = IncomingMessage(update.update_id, message.chat.id, message.message_thread_id,
                                           query.from_user.id, "")
                response = await spec_repair_runs.callback(settings, store, incoming, message.message_id, data)
            elif data.startswith("model:") and message.message_thread_id in (None, 1):
                chosen = next((model for model in settings.available_models if model_callback(model) == data), None)
                if chosen is not None:
                    changed = await store.select_model(update.update_id, message.chat.id, chosen)
                    response = shorten(f"Forum model: {chosen}", 200) if changed else "This selection was already handled."
                    if changed and client:
                        try:
                            await client.edit_message_text(chat_id=message.chat.id, message_id=message.message_id,
                                                           text=f"Selected forum model: {chosen}", reply_markup=None)
                        except TelegramAPIError as exc:
                            log.info("Could not update model picker update_id=%s (%s)",
                                     update.update_id, type(exc).__name__)
            elif dedicated and data.startswith("approve:"):
                accepted = await store.approve(update.update_id, query.from_user.id, message.chat.id,
                                               message.message_thread_id, message.message_id, data[8:], settings)
                response = (accepted if isinstance(accepted, str) else
                            "Revision approved." if accepted else "This approval is unavailable.")
            elif dedicated and client and data.startswith(task_topics.DELETE_PREFIX):
                incoming = IncomingMessage(update.update_id, message.chat.id, message.message_thread_id,
                                           query.from_user.id, "")
                response = await delete_topic(client, store, incoming, message, data)
            elif data.startswith("del:") and (dedicated or message.message_thread_id in (None, 1)):
                incoming = IncomingMessage(update.update_id, message.chat.id, message.message_thread_id if dedicated else 1,
                                           query.from_user.id, "")
                response = await artifact_runs.confirm(store.engine, incoming, message.message_id, data[4:],
                                                       lambda task_id: runtime_blocker(settings, task_id))
            elif dedicated and data == "reader:cancel":
                closed = await store.close_reader(message.chat.id, message.message_thread_id, message.message_id)
                response = None if closed else "This review page is unavailable."
            elif dedicated and client and data.startswith(("read:", "view:")):
                try:
                    await show_revision(client, store, message, data)
                    response = None
                except RevisionError as exc:
                    response = str(exc)
                except TelegramAPIError as exc:
                    log.info("Could not display review update_id=%s (%s)", update.update_id, type(exc).__name__)
                    response = "This review page is unavailable."
        if client:
            try:
                await client.answer_callback_query(query.id, text=display_commits(response) if response else None)
            except TelegramAPIError as exc:
                log.info("Could not answer callback update_id=%s (%s)", update.update_id, type(exc).__name__)
        return
    message = update.message
    if message is None:
        log.info("Skipped update update_id=%s — no message", update.update_id)
        return
    incoming = IncomingMessage(
        update.update_id,
        message.chat.id,
        message.message_thread_id,
        message.from_user.id if message.from_user else None,
        message.text or "",
    )
    log.info(
        "Received message update_id=%s chat_id=%s thread_id=%s user_id=%s",
        incoming.update_id, incoming.chat_id, incoming.thread_id, incoming.user_id,
    )
    command = incoming.text.startswith("/")
    dedicated = bool(message.is_topic_message and incoming.thread_id and incoming.thread_id > 1)
    topic_change = message.forum_topic_created or message.forum_topic_edited
    if (dedicated and message.chat.is_forum and incoming.chat_id == settings.chat_id
            and topic_change and topic_change.name and message.from_user
            and (not message.from_user.is_bot or (message.sender_chat and message.sender_chat.id == incoming.chat_id))):
        await topic_titles.observe(store.engine, incoming.chat_id, incoming.thread_id, message.message_id,
                                   topic_change.name)
    if message.sender_chat is not None:
        reason = "sent on behalf of a chat"
    elif message.from_user is None:
        reason = "missing sender"
    elif message.from_user.is_bot:
        reason = "sent by a bot"
    elif message.text is None:
        reason = "message has no text"
    elif not message.chat.is_forum or (not dedicated and not command):
        reason = "outside a dedicated forum topic"
    else:
        reason = incoming.access_denial_reason(settings.chat_id, settings.allowed_user_ids, allow_general=command)
    if reason is None and await store.was_processed(incoming.update_id):
        reason = "update already processed"
    elif (
        message.chat.is_forum and incoming.chat_id == settings.chat_id
        and message.forum_topic_created is None
    ):
        await store.track_message(
            incoming.chat_id, incoming.thread_id if dedicated else 1, message.message_id, int(message.date.timestamp())
        )
    if reason is not None:
        log.info("Skipped message update_id=%s — %s", incoming.update_id, reason)
        return

    try:
        if command:
            if not dedicated:
                incoming = replace(incoming, thread_id=1)
            await handle_command(incoming, settings, store, bot or update.bot, message.message_id)
            return
        reply_to = message.reply_to_message.message_id if message.reply_to_message else None
        catalog = None
        if not incoming.text.strip():
            return
        handled, empty_topic, title = await opening_intake.collect(store, incoming, message.message_id)
        if handled:
            return
        if empty_topic:
            if title and ":" in title:
                catalog = await asyncio.to_thread(load_catalog, settings)
                handled, _, _ = await opening_intake.collect(store, incoming, message.message_id, catalog=catalog)
                if handled:
                    return
        else:
            if await store.route_topic_text(incoming, message.message_id, reply_to):
                return
            if not has_repos_header(incoming.text):
                await store.queue_reply(incoming, CHAT_HINT)
                return
        request = TaskRequest.parse(incoming.text)
        if catalog is None:
            catalog = await asyncio.to_thread(load_catalog, settings)
        projects, notice = request.selection(catalog)
    except InvalidRequest as exc:
        await store.queue_reply(incoming, str(exc))
        log.info("Request rejected update_id=%s — %s", incoming.update_id, exc.log_reason)
    except CatalogUnavailable:
        log.warning("Project catalog unavailable update_id=%s", incoming.update_id)
        await store.queue_reply(incoming, opening_intake.CATALOG_ERROR)
    else:
        task_id = await store.register(incoming, request.description, projects, notice)
        if task_id is None:
            log.info("Skipped message update_id=%s — update already processed", incoming.update_id)
        else:
            log.info("Request accepted update_id=%s task_id=%s", incoming.update_id, task_id)


async def poll_updates(bot: Bot, settings: Settings, store: Store) -> None:
    offset = None
    while True:
        try:
            updates = await bot.get_updates(offset=offset, timeout=25, allowed_updates=["message", "callback_query"])
            for update in updates:
                await handle_update(update, settings, store, bot)
                status.checkpoint()
                # The next getUpdates call with this offset acknowledges the update.
                offset = update.update_id + 1
            if not updates:
                offset = None
            status.checkpoint()
        except TelegramRetryAfter as exc:
            status.retrying(exc.retry_after)
            await asyncio.sleep(exc.retry_after)
        except (TelegramNetworkError, TelegramServerError, OperationalError) as exc:
            status.retrying(3)
            log.warning("Retrying polling after %s", type(exc).__name__)
            await asyncio.sleep(3)


class TelegramNotifier:
    def __init__(self, bot: Bot, store: Store):
        self.bot = bot
        self.store = store

    async def deliver(self, reply) -> Delivery:
        bot, store = self.bot, self.store
        text = reply.text if reply.literal else display_commits(reply.text)
        try:
            if reply.source in {"release_cleanup", "release_progress"} and reply.reply_to is not None:
                keyboard = InlineKeyboardMarkup.model_validate_json(reply.markup) if reply.markup else None
                try:
                    await bot.edit_message_text(chat_id=reply.chat_id, message_id=reply.reply_to, text=text,
                                                reply_markup=keyboard)
                except TelegramBadRequest as exc:
                    reason = exc.message.lower().removeprefix("bad request: ").strip()
                    if reason == "message to edit not found":
                        await store.replace_announcement(reply)
                        return Delivery(retry_after=0)
                    if not reason.startswith("message is not modified"):
                        raise
                return Delivery(reply.reply_to, 0)
            if reply.source == "close_reader":
                try:
                    await bot.delete_message(chat_id=reply.chat_id, message_id=reply.reply_to)
                except TelegramBadRequest as exc:
                    if "message to delete not found" not in exc.message.lower():
                        raise
                return Delivery()
            destination = {"chat_id": reply.chat_id}
            if reply.thread_id != 1:
                destination["message_thread_id"] = reply.thread_id
            if reply.reply_to is not None:
                destination["reply_parameters"] = ReplyParameters(message_id=reply.reply_to,
                                                                   allow_sending_without_reply=True)
            if reply.source in {"retire", "retire_card"}:
                revision = await store.revision_delivery(reply.id)
                keyboard = None
                if reply.source == "retire_card" and revision.readable:
                    keyboard = InlineKeyboardMarkup(inline_keyboard=[[read_button(revision)]])
                try:
                    await bot.edit_message_reply_markup(chat_id=reply.chat_id, message_id=revision.message_id,
                                                        reply_markup=keyboard)
                except TelegramBadRequest as exc:
                    if not any(reason in exc.message.lower() for reason in ("message is not modified", "message to edit not found")):
                        raise
                return Delivery()
            if reply.source == "card":
                revision = await store.revision_delivery(reply.id)
                text, keyboard = card(revision)
                sent = await bot.send_message(**destination, text=text, reply_markup=keyboard,
                                              link_preview_options=LinkPreviewOptions(is_disabled=True))
            elif len(text.encode("utf-16-le")) > TEXT_LIMIT * 2:
                document = BufferedInputFile(text.encode("utf-8"), filename="harn-reply.txt")
                if reply.markup:
                    destination["reply_markup"] = InlineKeyboardMarkup.model_validate_json(reply.markup)
                if reply.markup and task_topics.DELETE_PREFIX in reply.markup:
                    destination["caption"] = task_topics.WARNING
                sent = await bot.send_document(**destination, document=document)
            else:
                if reply.markup:
                    destination["reply_markup"] = InlineKeyboardMarkup.model_validate_json(reply.markup)
                sent = await bot.send_message(**destination, text=text)
        except TelegramAPIError as exc:
            if reply.thread_id > 1 and missing_topic(exc):
                async with store.engine.begin() as conn:
                    await task_topics.mark_missing(conn, reply.chat_id, reply.thread_id)
                return Delivery()
            delay = exc.retry_after if isinstance(exc, TelegramRetryAfter) else 30
            log.warning(
                "Retrying delivery for reply %s in %s seconds (%s)",
                reply.id,
                delay,
                type(exc).__name__,
            )
            return Delivery(retry_after=delay)
        status.checkpoint()
        return Delivery(sent.message_id, int(sent.date.timestamp()))


async def prepare_release_keyboard(settings, store, reply):
    if not reply.markup or '"rel:s:' not in reply.markup:
        return reply
    keyboard = json.loads(reply.markup)
    selections = {button["callback_data"].split(":")[2] for row in keyboard["inline_keyboard"] for button in row
                  if (button.get("callback_data") or "").startswith("rel:s:")}
    async with store.engine.connect() as conn:
        task_id = (await conn.exec_driver_sql("""
            SELECT id FROM tasks WHERE chat_id=? AND thread_id=? AND state='IMPLEMENTED'
        """, (reply.chat_id, reply.thread_id))).scalar_one_or_none()
        projects = [] if await release_runs.discard_accepted(conn, task_id) else await release_runs.published(conn, task_id)
    eligible = {str(project.selection): project for project in projects if str(project.selection) in selections
                and not project.broken and not project.busy and project.state in {"FAILED", "PENDING"}}
    check = {key: project for key, project in eligible.items() if not project.candidate and not project.merge_sha}
    needed = await asyncio.gather(*(task_releases.rebase_needed(settings, project) for project in check.values()))
    behind = {key for key, result in zip(check, needed) if result}
    rows = []
    for row in keyboard["inline_keyboard"]:
        buttons = []
        for button in row:
            data = button.get("callback_data") or ""
            if data.startswith("rel:b:"):
                continue
            if data.startswith("rel:s:"):
                selection = data.split(":")[2]
                if selection not in eligible:
                    continue
                if selection in behind:
                    buttons.append(dict(text=f"🔄 Rebase {eligible[selection].alias}", callback_data="rel:b:" + data[6:]))
            buttons.append(button)
        if buttons:
            rows.append(buttons)
    return replace(reply, markup=json.dumps(dict(inline_keyboard=rows)) if rows else None)


async def deliver_one(bot: Bot, store: Store, settings: Settings | None = None) -> bool:
    async def prepare(reply):
        return await prepare_release_keyboard(settings, store, reply) if settings is not None else reply

    return await release_controls.edit(bot, store) or await dispatch(
        store, TelegramNotifier(bot, store), int(time()), prepare=prepare)


async def deliver_replies(bot: Bot, store: Store, settings: Settings | None = None) -> None:
    while True:
        try:
            delivered = await deliver_one(bot, store, settings)
            status.checkpoint(recover=False)
            if not delivered:
                await asyncio.sleep(1)
        except OperationalError:
            log.warning("SQLite temporarily unavailable for reply delivery")
            await asyncio.sleep(3)


async def edit_title(bot: Bot, chat_id: int, thread_id: int, name: str) -> int | None:
    try:
        await bot.edit_forum_topic(chat_id=chat_id, message_thread_id=thread_id, name=name)
    except TelegramAPIError as exc:
        if missing_topic(exc):
            return None
        message = exc.message.lower().replace("_", " ")
        if not (isinstance(exc, TelegramBadRequest)
                and any(reason in message for reason in ("topic not modified", "topic is not modified"))):
            log.warning("Topic %s title edit will retry after %s", thread_id, type(exc).__name__)
            return max(1, exc.retry_after) if isinstance(exc, TelegramRetryAfter) else 30
    return 0


async def run_title_sync(bot: Bot, store: Store, settings: Settings) -> None:
    async with asyncio.TaskGroup() as group:
        group.create_task(run_topic_sync(settings, ".titles.lock", partial(sync_titles, bot, store, settings.chat_id)))
        group.create_task(run_topic_sync(settings, ".icons.lock", partial(
            topic_titles.sync_icon, store.engine, settings.chat_id, partial(edit_icon, bot, store))))


async def sync_titles(bot, store, chat_id):
    edit = partial(edit_title, bot)
    refreshed = await topic_titles.refresh_status(store, chat_id, edit)
    changed = await topic_titles.sync_one(store.engine, chat_id, edit)
    return changed or refreshed


async def edit_icon(bot, store, chat_id, thread_id, group):
    try:
        if not store.forum_icons:
            stickers = await bot.get_forum_topic_icon_stickers()
            store.forum_icons = {sticker.emoji.replace("\ufe0f", ""): sticker.custom_emoji_id
                                 for sticker in stickers if sticker.emoji and sticker.custom_emoji_id}
        if not store.forum_icons:
            return 30
        icons = store.forum_icons
        choices = [next((icons[emoji] for emoji in preferred if emoji in icons), None)
                   for preferred in topic_titles.ICON_CHOICES]
        available = sorted(set(icons.values()) - set(choices)) or sorted(set(icons.values()))
        for index, choice in enumerate(choices):
            if choice is None:
                choices[index] = available[0]
                available = available[1:] or sorted(set(icons.values()))
        await bot.edit_forum_topic(chat_id=chat_id, message_thread_id=thread_id, icon_custom_emoji_id=choices[group])
    except TelegramAPIError as exc:
        message = exc.message.lower().replace("_", " ")
        if isinstance(exc, TelegramBadRequest) and any(reason in message for reason in
                                                       ("topic not modified", "topic is not modified")):
            return 0
        store.forum_icons = {}
        log.warning("Topic %s icon edit will retry after %s", thread_id, type(exc).__name__)
        return max(1, exc.retry_after) if isinstance(exc, TelegramRetryAfter) else 30
    return 0


async def run_topic_sync(settings, suffix, sync):
    lock_path = settings.database_path.with_suffix(suffix)
    with lock_path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        while True:
            try:
                changed = await sync()
                status.checkpoint()
                if not changed:
                    await asyncio.sleep(1)
            except OperationalError:
                status.retrying(3)
                log.warning("SQLite temporarily unavailable for topic presentation synchronization")
                await asyncio.sleep(3)
