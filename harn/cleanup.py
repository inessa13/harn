import asyncio
import logging
from time import monotonic

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
)
from sqlalchemy.exc import OperationalError

from .storage import Cleanup, Store
from .status import checkpoint, retrying


log = logging.getLogger(__name__)
PERMISSION = "The bot needs the Delete messages administrator right (can_delete_messages) in this group."


async def can_delete(bot: Bot, chat_id: int) -> bool:
    member = await bot.get_chat_member(chat_id=chat_id, user_id=bot.id)
    return member.status == "creator" or (
        member.status == "administrator" and member.can_delete_messages
    )


async def process_batch(bot: Bot, store: Store, job: Cleanup) -> None:
    try:
        allowed = await can_delete(bot, job.chat_id)
    except (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound):
        allowed = False
    if not allowed:
        prefix = "Partial cleanup or uncertain outcome. " if job.cursor or job.partial else ""
        await store.finish_cleanup(job, prefix + PERMISSION)
        return

    ids = await store.cleanup_batch(job)
    if not ids:
        reply = (
            "Partial cleanup or uncertain outcome. Some eligible tracked messages may remain."
            if job.partial else "Cleanup complete for eligible tracked messages in this topic."
        )
        await store.finish_cleanup(job, reply)
        return
    try:
        await bot.delete_messages(chat_id=job.chat_id, message_ids=ids)
    except TelegramForbiddenError:
        prefix = "Partial cleanup or uncertain outcome. " if job.cursor or job.partial else ""
        await store.finish_cleanup(job, prefix + PERMISSION)
    except (TelegramBadRequest, TelegramNotFound):
        if len(ids) == 1:
            await store.advance_cleanup(job, ids, rejected=True)
        else:
            await store.isolate_batch(job, ids[-1])
    else:
        await store.advance_cleanup(job, ids)


async def cleanup_one(bot: Bot, store: Store) -> bool:
    prompt = await store.next_cleanup_prompt_edit()
    if prompt:
        try:
            await bot.edit_message_text(chat_id=prompt.chat_id, message_id=prompt.message_id,
                                        text=prompt.result or f"Cleanup {prompt.state}.", reply_markup=None)
        except (TelegramBadRequest, TelegramNotFound, TelegramForbiddenError) as exc:
            if "message is not modified" not in exc.message.lower():
                log.warning("Cannot edit cleanup prompt update_id=%s message_id=%s (%s)",
                            prompt.update_id, prompt.message_id, type(exc).__name__)
        except TelegramAPIError as exc:
            delay = exc.retry_after if isinstance(exc, TelegramRetryAfter) else 30
            await store.retry_cleanup_prompt_edit(prompt.update_id, delay)
            log.warning("Retrying cleanup prompt edit for update_id=%s after %s", prompt.update_id, type(exc).__name__)
            return True
        await store.finish_cleanup_prompt_edit(prompt.update_id)
        return True
    job = await store.next_cleanup()
    if job is None:
        return False
    try:
        await process_batch(bot, store, job)
    except TelegramAPIError as exc:
        delay = exc.retry_after if isinstance(exc, TelegramRetryAfter) else 30
        log.warning("Retrying cleanup for update_id=%s after %s", job.update_id, type(exc).__name__)
        await store.retry_cleanup(job, delay)
    return True


async def run_cleanups(bot: Bot, store: Store) -> None:
    next_expiry = 0
    while True:
        try:
            if monotonic() >= next_expiry:
                await store.expire_messages()
                next_expiry = monotonic() + 3600
            cleaned = await cleanup_one(bot, store)
            checkpoint()
            if not cleaned:
                await asyncio.sleep(1)
        except OperationalError:
            retrying(3)
            log.warning("SQLite temporarily unavailable for topic cleanup")
            await asyncio.sleep(3)
