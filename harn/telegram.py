import asyncio
import logging
from time import time

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import Update
from sqlalchemy.exc import OperationalError

from .catalog import CatalogUnavailable, load_catalog
from .config import Settings
from .intake import IncomingMessage, InvalidRequest, TaskRequest
from .storage import Store

log = logging.getLogger(__name__)


async def handle_update(update: Update, settings: Settings, store: Store) -> None:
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
    if message.sender_chat is not None:
        reason = "sent on behalf of a chat"
    elif message.from_user is None:
        reason = "missing sender"
    elif message.from_user.is_bot:
        reason = "sent by a bot"
    elif message.text is None:
        reason = "message has no text"
    elif not message.chat.is_forum or not message.is_topic_message:
        reason = "outside a dedicated forum topic"
    else:
        reason = incoming.access_denial_reason(settings.chat_id, settings.allowed_user_ids)
    if reason is None and await store.was_processed(incoming.update_id):
        reason = "update already processed"
    if reason is not None:
        log.info("Skipped message update_id=%s — %s", incoming.update_id, reason)
        return

    try:
        request = TaskRequest.parse(incoming.text)
        catalog = await asyncio.to_thread(load_catalog, str(settings.meta_repo_url))
        projects = request.projects(catalog)
    except InvalidRequest as exc:
        await store.reject(incoming, str(exc))
        log.info("Request rejected update_id=%s — %s", incoming.update_id, exc.log_reason)
    except CatalogUnavailable:
        log.warning("Project catalog unavailable update_id=%s", incoming.update_id)
        await store.reject(
            incoming, "The project catalog is temporarily unavailable. Please try again later."
        )
    else:
        task_id = await store.register(incoming, request.description, projects)
        if task_id is None:
            log.info("Skipped message update_id=%s — update already processed", incoming.update_id)
        else:
            log.info("Request accepted update_id=%s task_id=%s", incoming.update_id, task_id)


async def poll_updates(bot: Bot, settings: Settings, store: Store) -> None:
    offset = None
    while True:
        try:
            updates = await bot.get_updates(offset=offset, timeout=25, allowed_updates=["message"])
            for update in updates:
                await handle_update(update, settings, store)
                # The next getUpdates call with this offset acknowledges the update.
                offset = update.update_id + 1
            if not updates:
                offset = None
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
        except (TelegramNetworkError, TelegramServerError, OperationalError) as exc:
            log.warning("Retrying polling after %s", type(exc).__name__)
            await asyncio.sleep(3)


async def deliver_one(bot: Bot, store: Store) -> bool:
    reply = await store.next_reply(int(time()))
    if reply is None:
        return False

    try:
        await bot.send_message(
            chat_id=reply.chat_id, message_thread_id=reply.thread_id, text=reply.text
        )
    except TelegramAPIError as exc:
        delay = exc.retry_after if isinstance(exc, TelegramRetryAfter) else 30
        log.warning(
            "Retrying delivery for update_id=%s in %s seconds (%s)",
            reply.update_id,
            delay,
            type(exc).__name__,
        )
        await store.set_next_attempt(reply.update_id, int(time()) + delay)
    else:
        await store.set_next_attempt(reply.update_id, None)
    return True


async def deliver_replies(bot: Bot, store: Store) -> None:
    while True:
        try:
            if not await deliver_one(bot, store):
                await asyncio.sleep(1)
        except OperationalError:
            log.warning("SQLite temporarily unavailable for reply delivery")
            await asyncio.sleep(3)
