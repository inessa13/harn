"""Durable Telegram message bindings, one-use task controls and pending edits."""

import json
from time import time

from aiogram.exceptions import (
    TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardMarkup


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_messages (
            chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
            markup TEXT NOT NULL, close_update INTEGER, revision INTEGER NOT NULL DEFAULT 0,
            edit_at INTEGER, PRIMARY KEY(chat_id,message_id)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS release_clicks (
            update_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
            control TEXT NOT NULL, operation TEXT NOT NULL, task_id INTEGER NOT NULL,
            alias TEXT NOT NULL, pr_number INTEGER NOT NULL, token TEXT UNIQUE,
            pending INTEGER NOT NULL DEFAULT 1, UNIQUE(chat_id,message_id,control)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS pending_release_edits ON release_messages(edit_at) WHERE edit_at IS NOT NULL
    """)


def callbacks(markup):
    return {b.get("callback_data") for row in json.loads(markup)["inline_keyboard"] for b in row}


async def bind(conn, chat, thread, mid, markup):
    if markup and any((data or "").startswith("rel:") for data in callbacks(markup)):
        await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO release_messages(chat_id,thread_id,message_id,markup) VALUES(?,?,?,?)
        """, (chat, thread, mid, markup))


def group(data):
    parts = (data or "").split(":")
    if len(parts) == 3 and parts[0] == "rel":
        if parts[1] in ("b", "s"):
            return "project:" + parts[2]
        if parts[1] in ("c", "x"):
            return "preview:" + parts[2]


async def claim(store, msg, source, data):
    """Only the bot's actual keyboard can establish a legacy task binding."""
    if not source.reply_markup or source.message_id <= 0:
        return None
    markup = source.reply_markup.model_dump_json(exclude_none=True)
    if data not in callbacks(markup):
        return None
    chat, thread, mid = msg.chat_id, msg.thread_id, source.message_id
    _, action, key, *_ = data.split(":")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        saved = (await conn.exec_driver_sql("""
            SELECT * FROM release_messages WHERE chat_id=? AND message_id=?
        """, (chat, mid))).first()
        if saved and (saved.thread_id != thread or saved.close_update is not None or data not in callbacks(saved.markup)):
            return None
        if action in ("h", "p", "t"):
            if not saved:
                # Pages sent before the upgrade had navigation but no dismissal token.
                if action == "h" or any((d or "").startswith("rel:h:") for d in callbacks(markup)):
                    return None
                await bind(conn, chat, thread, mid, markup)
                return True
            if action != "h":
                return saved
            if not await store.save_topic_update(conn, msg):
                return None
            await conn.exec_driver_sql("""
                UPDATE release_messages SET close_update=?,edit_at=0,revision=revision+1
                WHERE chat_id=? AND message_id=?
            """, (msg.update_id, chat, mid))
            return saved
        control = group(data)
        if not control or thread <= 1:
            return None
        token = None
        if action in ("c", "x"):
            token = key
            preview = (await conn.exec_driver_sql("""
                SELECT * FROM release_previews WHERE token=? AND chat_id=? AND thread_id=? AND user_id=?
            """, (token, chat, thread, msg.user_id))).first()
            if not preview:
                return None
            if not saved and (await conn.exec_driver_sql("""
                SELECT 1 FROM release_messages WHERE chat_id=? AND instr(markup,?)>0 LIMIT 1
            """, (chat, data))).first():
                return None
            snapshot = json.loads(preview.snapshot)
            task, alias, number = preview.task_id, preview.alias, snapshot["number"]
            standalone = snapshot["action"] == "rebase"
        else:
            project = (await conn.exec_driver_sql("""
                SELECT p.task_id,p.alias,COALESCE((
                    SELECT json_extract(v.snapshot,'$.number') FROM rebases r JOIN release_previews v USING(token)
                    WHERE r.task_id=p.task_id AND r.alias=p.alias AND r.confirmed=1 ORDER BY r.rowid DESC LIMIT 1
                ),p.pr_number) FROM publications p JOIN tasks t ON t.id=p.task_id
                WHERE p.rowid=? AND t.chat_id=? AND t.thread_id=? AND p.phase='confirmed'
            """, (key, chat, thread))).first()
            if not project:
                return None
            task, alias, number = project
            standalone = action == "b"
        if (await conn.exec_driver_sql("SELECT 1 FROM processed_updates WHERE update_id=?", (msg.update_id,))).first():
            return None
        click = (await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO release_clicks(update_id,chat_id,message_id,control,operation,task_id,alias,pr_number,token)
            VALUES(?,?,?,?,?,?,?,?,?) RETURNING *
        """, (msg.update_id, chat, mid, control, "Rebase" if standalone else "Release", task, alias, number, token))).first()
        if click:
            await store.save_topic_update(conn, msg)
            await bind(conn, chat, thread, mid, markup)
            await conn.exec_driver_sql("""
                UPDATE release_messages SET revision=revision+1,edit_at=0 WHERE chat_id=? AND message_id=?
            """, (chat, mid))
        return click


async def finish(conn, click, text, markup=None):
    changed = await conn.exec_driver_sql("""
        UPDATE release_clicks SET pending=0 WHERE update_id=? AND pending=1
    """, (click.update_id,))
    if changed.rowcount:
        await conn.exec_driver_sql("""
            UPDATE processed_updates SET reply=?,markup=?,next_attempt_at=0 WHERE update_id=?
        """, (text, markup, click.update_id))


async def refuse(conn, click, reason, stage=None):
    if click.token:
        await conn.exec_driver_sql("UPDATE release_previews SET consumed=1 WHERE token=? AND consumed=0", (click.token,))
    stage = stage or ("Checking confirmation" if click.token else "Checking preview")
    await finish(conn, click, (
        f"❌ Task #{click.task_id} · {click.operation} failed\n\nProject: {click.alias}\n"
        f"Pull request: #{click.pr_number}\nStage: {stage}\n\n{reason}\n\n"
        "No branch update, merge or deployment started from this click.\nUse /details for fresh actions."
    ))


async def recover(store):
    # A committed attempt or preview always clears pending in its own transaction.
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        for click in (await conn.exec_driver_sql("SELECT * FROM release_clicks WHERE pending=1")).all():
            await refuse(conn, click, "The bot restarted before completing this request.")


async def dismiss(bot, target):
    try:
        await bot.delete_message(**target)
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        if "message to delete not found" not in exc.message.lower():
            await bot.edit_message_text(**target, text="Release list closed.", reply_markup=None)


async def edit(bot, store, chat=None, mid=None):
    # Serialize immediate edits with the delivery loop. A concurrent claim increments
    # revision, so completing an older request cannot clear a newer pending edit.
    async with store.release_edit_lock:
        async with store.engine.connect() as conn:
            row = (await conn.exec_driver_sql("""
                SELECT * FROM release_messages r WHERE edit_at<=?
                AND NOT EXISTS (SELECT 1 FROM missing_topics WHERE chat_id=r.chat_id AND thread_id=r.thread_id)
                AND (? IS NULL OR (chat_id=? AND message_id=?)) ORDER BY edit_at LIMIT 1
            """, (int(time()), chat, chat, mid))).first()
            if not row:
                return False
            retired = set((await conn.exec_driver_sql("""
                SELECT control FROM release_clicks WHERE chat_id=? AND message_id=?
            """, (row.chat_id, row.message_id))).scalars())
        target = dict(chat_id=row.chat_id, message_id=row.message_id)
        retry, error = None, False
        try:
            if row.close_update is not None:
                await dismiss(bot, target)
            else:
                rows = [[b for b in line if group(b.get("callback_data")) not in retired]
                        for line in json.loads(row.markup)["inline_keyboard"]]
                rows = [line for line in rows if line]
                keyboard = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
                await bot.edit_message_reply_markup(**target, reply_markup=keyboard)
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            error = not any(s in exc.message.lower() for s in ("message is not modified", "message to edit not found"))
        except TelegramAPIError as exc:
            retry = int(time()) + (exc.retry_after if isinstance(exc, TelegramRetryAfter) else 30)
        async with store.engine.begin() as conn:
            result = await conn.exec_driver_sql("""
                UPDATE release_messages SET edit_at=? WHERE chat_id=? AND message_id=? AND revision=?
            """, (retry, row.chat_id, row.message_id, row.revision))
            if result.rowcount and error and row.close_update is not None:
                await conn.exec_driver_sql("""
                    UPDATE processed_updates SET reply=?,next_attempt_at=0 WHERE update_id=?
                """, ("Telegram could not remove this release list. Its buttons are inactive.", row.close_update))
        return True
