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
    if (
        message is None
        or message.text is None
        or not message.chat.is_forum
        or not message.is_topic_message
        or message.from_user is None
        or message.from_user.is_bot
        or message.sender_chat is not None
    ):
        return
    incoming = IncomingMessage(
        update.update_id,
        message.chat.id,
        message.message_thread_id,
        message.from_user.id,
        message.text,
    )
    if not incoming.is_allowed(settings.chat_id, settings.allowed_user_ids):
        return
    if await store.was_processed(incoming.update_id):
        return

    try:
        request = TaskRequest.parse(incoming.text)
        catalog = await asyncio.to_thread(load_catalog, str(settings.meta_repo_url))
        projects = request.projects(catalog)
    except InvalidRequest as exc:
        await store.reject(incoming, str(exc))
    except CatalogUnavailable:
        log.warning("Каталог проектов недоступен для update %s", incoming.update_id)
        await store.reject(
            incoming, "Каталог проектов временно недоступен. Повторите заявку позже."
        )
    else:
        await store.register(incoming, request.description, projects)


async def poll_updates(bot: Bot, settings: Settings, store: Store) -> None:
    offset = None
    while True:
        try:
            updates = await bot.get_updates(offset=offset, timeout=25, allowed_updates=["message"])
            for update in updates:
                await handle_update(update, settings, store)
                # Telegram подтвердит update при следующем getUpdates с этим смещением.
                offset = update.update_id + 1
            if not updates:
                offset = None
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
        except (TelegramNetworkError, TelegramServerError, OperationalError) as exc:
            log.warning("Повтор polling после %s", type(exc).__name__)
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
            "Повтор доставки для update %s через %s с (%s)",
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
            log.warning("SQLite временно недоступна для доставки")
            await asyncio.sleep(3)
