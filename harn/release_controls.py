"""Durable Telegram message bindings, one-use task controls and pending edits."""

import json
from time import time
from uuid import uuid4

from aiogram.exceptions import (
    TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramNotFound, TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardMarkup, Message

from . import release_progress

HISTORY_BUSY = object()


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
    columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(release_messages)")}
    if "restore_update" not in columns:
        await conn.exec_driver_sql("ALTER TABLE release_messages ADD COLUMN restore_update INTEGER")
        await conn.exec_driver_sql("ALTER TABLE release_messages ADD COLUMN restore_markup TEXT")
    if "history_text" not in columns:
        await conn.exec_driver_sql("ALTER TABLE release_messages ADD COLUMN history_text TEXT")
        await conn.exec_driver_sql("ALTER TABLE release_messages ADD COLUMN history_render TEXT")
        await conn.exec_driver_sql("ALTER TABLE release_messages ADD COLUMN history_unavailable INTEGER NOT NULL DEFAULT 0")
    if "loading_control" not in columns:
        await conn.exec_driver_sql("ALTER TABLE release_messages ADD COLUMN loading_control TEXT")
    if "started" not in {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(release_clicks)")}:
        await conn.exec_driver_sql("ALTER TABLE release_clicks ADD COLUMN started INTEGER")


def callbacks(markup):
    return {b.get("callback_data") for row in json.loads(markup)["inline_keyboard"] for b in row}


def history_control(markup):
    return next((data for data in callbacks(markup) if (data or "").startswith("rel:w:")), None)


def history_render(text, markup):
    rows = []
    for row in json.loads(markup)["inline_keyboard"]:
        buttons = []
        for button in row:
            data = button.get("callback_data", "")
            if data.startswith(("rel:h:", "rel:w:")):
                continue
            if data.startswith("rel:p:"):
                button["callback_data"] = ":".join(data.split(":")[:4])
            if data.startswith("rel:r:"):
                button["callback_data"] = ":".join(data.split(":")[:5])
            buttons.append(button)
        if buttons:
            rows.append(buttons)
    return json.dumps([text, rows], sort_keys=True)


async def bind(conn, chat, thread, mid, markup, text=None):
    if markup and any((data or "").startswith(("rel:", "ci:")) for data in callbacks(markup)):
        history = text is not None and history_control(markup)
        await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO release_messages(chat_id,thread_id,message_id,markup,history_text,history_render)
            VALUES(?,?,?,?,?,?)
        """, (chat, thread, mid, markup, text if history else None, history_render(text, markup) if history else None))


def group(data):
    parts = (data or "").split(":")
    if len(parts) >= 3 and parts[0] == "rel":
        if parts[1] in ("b", "s") and len(parts) in (3, 4):
            return "project:" + ":".join(parts[2:])
        if parts[1] in ("c", "z", "v", "x", "e0", "e1", "go") and len(parts) == 3:
            return "preview:" + parts[2]


async def claim(store, msg, source, data):
    """Only the bot's actual keyboard can establish a legacy task binding."""
    if not source.reply_markup or source.message_id <= 0:
        return None
    markup = source.reply_markup.model_dump_json(exclude_none=True)
    if data not in callbacks(markup):
        return None
    chat, thread, mid = msg.chat_id, msg.thread_id, source.message_id
    _, action, key, *nonce = data.split(":")
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        saved = (await conn.exec_driver_sql("""
            SELECT * FROM release_messages WHERE chat_id=? AND message_id=?
        """, (chat, mid))).first()
        if saved and (saved.thread_id != thread or saved.close_update is not None or data not in callbacks(saved.markup)
                      or (action != "h" and saved.history_unavailable)):
            return None
        if action in ("h", "p", "r", "t", "w", "q"):
            if not saved:
                # Pages sent before the upgrade had navigation but no dismissal token.
                if action in ("h", "r", "w") or any((d or "").startswith("rel:h:") for d in callbacks(markup)):
                    return None
                await bind(conn, chat, thread, mid, markup)
                saved = (await conn.exec_driver_sql("""
                    SELECT * FROM release_messages WHERE chat_id=? AND message_id=?
                """, (chat, mid))).first()
            if action != "h":
                if saved.loading_control:
                    return HISTORY_BUSY if action == "p" else None
                if history_control(markup) != history_control(saved.markup):
                    return None
                if action == "p":
                    if not await store.save_topic_update(conn, msg):
                        return None
                    return (await conn.exec_driver_sql("""
                        UPDATE release_messages SET loading_control=?,revision=revision+1,edit_at=COALESCE(edit_at,0)
                        WHERE chat_id=? AND message_id=? RETURNING *
                    """, (data, chat, mid))).first()
                return saved
            if not await store.save_topic_update(conn, msg):
                return None
            await conn.exec_driver_sql("""
                UPDATE release_messages SET close_update=?,loading_control=NULL,edit_at=COALESCE(edit_at,0),revision=revision+1
                WHERE chat_id=? AND message_id=?
            """, (msg.update_id, chat, mid))
            return saved
        control = group(data)
        if not control or thread <= 1:
            return None
        token = None
        if action in ("c", "z", "v", "x", "e0", "e1", "go"):
            token = key
            preview = (await conn.exec_driver_sql("""
                SELECT * FROM release_previews WHERE token=? AND chat_id=? AND thread_id=? AND user_id=? AND NOT consumed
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
            if nonce and not saved:
                return None
            project = (await conn.exec_driver_sql("""
                SELECT p.task_id,p.alias,COALESCE((
                    SELECT COALESCE(json_extract(r.release_pull,'$.number'),json_extract(v.snapshot,'$.number'))
                    FROM rebases r JOIN release_previews v USING(token)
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
            INSERT OR IGNORE INTO release_clicks(update_id,chat_id,message_id,control,operation,task_id,alias,pr_number,token,started)
            VALUES(?,?,?,?,?,?,?,?,?,?) RETURNING *
        """, (msg.update_id, chat, mid, control, "Rebase" if standalone else "Release", task, alias, number, token,
              int(time()) if not standalone and action in ("s", "go", "c", "z", "v") else None))).first()
        if click:
            await store.save_topic_update(conn, msg)
            await bind(conn, chat, thread, mid, markup)
            await conn.exec_driver_sql("""
                UPDATE release_messages SET revision=revision+1,edit_at=0 WHERE chat_id=? AND message_id=?
            """, (chat, mid))
            if click.started is not None:
                await release_progress.schedule(conn, task)
        return click


async def restore(conn, click, preview, markup):
    if not markup:
        return None
    origin = (await conn.exec_driver_sql("""
        SELECT m.*,c.control FROM release_clicks c JOIN release_messages m USING(chat_id,message_id)
        WHERE c.update_id=? AND m.close_update IS NULL
    """, (preview.origin_update,))).first()
    if not origin:
        return markup
    nonce = uuid4().hex[:12]
    replacement = json.loads(markup)["inline_keyboard"]
    for line in replacement:
        for button in line:
            if (button.get("callback_data") or "").startswith(("rel:b:", "rel:s:")):
                button["callback_data"] += ":" + nonce
    rows = [[button for button in line if group(button.get("callback_data")) != origin.control]
            for line in json.loads(origin.markup)["inline_keyboard"]]
    await conn.exec_driver_sql("""
        UPDATE release_messages SET markup=?,revision=revision+1,edit_at=0,restore_update=?,restore_markup=?
        WHERE chat_id=? AND message_id=?
    """, (json.dumps(dict(inline_keyboard=[line for line in rows if line] + replacement)), click.update_id, markup,
          origin.chat_id, origin.message_id))
    return None


async def finish(conn, click, text, markup=None, *, notify=True):
    changed = await conn.exec_driver_sql("""
        UPDATE release_clicks SET pending=0 WHERE update_id=? AND pending=1
    """, (click.update_id,))
    if changed.rowcount:
        await conn.exec_driver_sql("""
            UPDATE processed_updates SET reply=?,markup=?,next_attempt_at=? WHERE update_id=?
        """, (text, markup, 0 if notify else None, click.update_id))
        if click.started is not None:
            await release_progress.end_preflight(conn, click.task_id)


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
    from .releases import watch_keyboard

    # A committed attempt or preview always clears pending in its own transaction.
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        for click in (await conn.exec_driver_sql("SELECT * FROM release_clicks WHERE pending=1")).all():
            await refuse(conn, click, "The bot restarted before completing this request.")
        for row in (await conn.exec_driver_sql("SELECT * FROM release_messages WHERE loading_control IS NOT NULL")).all():
            await conn.exec_driver_sql("""
                UPDATE release_messages SET loading_control=NULL,revision=revision+1,edit_at=COALESCE(edit_at,0),markup=?
                WHERE chat_id=? AND message_id=?
            """, (watch_keyboard(row.markup, False), row.chat_id, row.message_id))


async def dismiss(bot, target, *, rollback=False):
    try:
        await bot.delete_message(**target)
    except (TelegramBadRequest, TelegramForbiddenError, TelegramNotFound) as exc:
        if "message to delete not found" not in exc.message.lower():
            if rollback:
                await bot.edit_message_reply_markup(**target, reply_markup=None)
            else:
                await bot.edit_message_text(**target, text="Release list closed.", reply_markup=None)


def loading_keyboard(rows, selected, icon=None):
    decorated = []
    for row in rows:
        buttons = []
        for button in row:
            if button.get("callback_data") == selected:
                if icon:
                    button = dict(button, icon_custom_emoji_id=icon)
                else:
                    buttons.append({"text": "⏳", "callback_data": selected})
            buttons.append(button)
        decorated.append(buttons)
    return InlineKeyboardMarkup(inline_keyboard=decorated)


async def show_loading(bot, target, rows, selected, icon):
    if icon:
        try:
            result = await bot.edit_message_reply_markup(**target, reply_markup=loading_keyboard(rows, selected, icon))
        except TelegramBadRequest:
            pass
        else:
            if not isinstance(result, Message) or (result.reply_markup and any(
                button.callback_data == selected and button.icon_custom_emoji_id == icon
                for row in result.reply_markup.inline_keyboard for button in row
            )):
                return
    await bot.edit_message_reply_markup(**target, reply_markup=loading_keyboard(rows, selected))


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
        rollback = any((data or "").startswith("rel:n:") for data in callbacks(row.markup))
        retry, error = None, False
        try:
            if row.close_update is not None:
                await dismiss(bot, target, rollback=rollback)
            else:
                rows = [[b for b in line if group(b.get("callback_data")) not in retired]
                        for line in json.loads(row.markup)["inline_keyboard"]]
                rows = [line for line in rows if line]
                keyboard = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
                if row.loading_control:
                    icon = store.forum_icons.get("⏳") or store.forum_icons.get("⌛")
                    await show_loading(bot, target, rows, row.loading_control, icon)
                elif row.history_text is not None:
                    await bot.edit_message_text(**target, text=row.history_text, reply_markup=keyboard)
                else:
                    await bot.edit_message_reply_markup(**target, reply_markup=keyboard)
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            error = ("message is not modified" not in exc.message.lower() and
                     (row.history_text is not None or row.restore_update is not None
                      or "message to edit not found" not in exc.message.lower()))
        except TelegramNotFound:
            if row.history_text is None or row.close_update is not None:
                retry = int(time()) + 30
            else:
                error = True
        except TelegramAPIError as exc:
            retry = int(time()) + (exc.retry_after if isinstance(exc, TelegramRetryAfter) else 30)
        async with store.engine.begin() as conn:
            result = await conn.exec_driver_sql("""
                UPDATE release_messages SET edit_at=?,restore_update=CASE WHEN ? IS NOT NULL THEN restore_update END,
                    history_unavailable=CASE WHEN history_text IS NOT NULL AND loading_control IS NULL AND ?
                                             THEN 1 ELSE history_unavailable END,
                    restore_markup=CASE WHEN ? IS NOT NULL THEN restore_markup END
                WHERE chat_id=? AND message_id=? AND revision=?
            """, (retry, retry, error, retry, row.chat_id, row.message_id, row.revision))
            if not result.rowcount and retry:
                await conn.exec_driver_sql("""
                    UPDATE release_messages SET edit_at=MAX(edit_at,?) WHERE chat_id=? AND message_id=?
                """, (retry, row.chat_id, row.message_id))
            if result.rowcount and error and row.restore_update is not None:
                await conn.exec_driver_sql("""
                    INSERT INTO release_events(event_key,task_id,reply,markup)
                    SELECT 'restored:'||update_id,task_id,'Current release actions:',?
                    FROM release_clicks WHERE update_id=? ON CONFLICT(event_key) DO NOTHING
                """, (row.restore_markup, row.restore_update))
            if result.rowcount and error and row.close_update is not None and not rollback:
                await conn.exec_driver_sql("""
                    UPDATE processed_updates SET reply=?,next_attempt_at=0 WHERE update_id=?
                """, ("Telegram could not remove this release list. Its buttons are inactive.", row.close_update))
        return True
