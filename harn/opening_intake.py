import asyncio
import json
import logging
from time import time

from sqlalchemy.exc import OperationalError

from . import status
from .catalog import CatalogUnavailable, load_catalog
from .intake import IncomingMessage, InvalidRequest, TaskRequest, title_header


log = logging.getLogger(__name__)
CATALOG_ERROR = "The project catalog is temporarily unavailable. Please try again later."
QUIET_SECONDS = 3


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS opening_intake (
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, title TEXT NOT NULL,
            messages TEXT NOT NULL, deadline REAL NOT NULL, latest_update INTEGER NOT NULL,
            PRIMARY KEY(chat_id,thread_id)
        )
    """)


async def discard(conn, chat_id, thread_id):
    await conn.exec_driver_sql("DELETE FROM opening_intake WHERE chat_id=? AND thread_id=?", (chat_id, thread_id))


async def collect(store, message, message_id, *, catalog=None):
    coordinates = message.chat_id, message.thread_id
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        if (await conn.exec_driver_sql("SELECT 1 FROM processed_updates WHERE update_id=?",
                                       (message.update_id,))).first():
            return True, False, None
        if (await conn.exec_driver_sql("SELECT notes FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                       coordinates)).scalar():
            await store.save_topic_update(conn, message)
            return True, False, None
        if (await conn.exec_driver_sql("SELECT 1 FROM tasks WHERE chat_id=? AND thread_id=?", coordinates)).first():
            return False, False, None
        batch = (await conn.exec_driver_sql("SELECT * FROM opening_intake WHERE chat_id=? AND thread_id=?",
                                           coordinates)).first()
        title = batch.title if batch else (await conn.exec_driver_sql(
            "SELECT base_title FROM topic_titles WHERE chat_id=? AND thread_id=?", coordinates
        )).scalar()
        if not batch and (not title or not title_header(title, catalog)):
            return False, True, title
        entries = json.loads(batch.messages) if batch else []
        await store.save_topic_update(conn, message)
        if any(entry[0] == message_id for entry in entries):
            return True, False, None
        entries.append((message_id, message.update_id, message.user_id, message.text))
        await conn.exec_driver_sql("""
            INSERT INTO opening_intake(chat_id,thread_id,title,messages,deadline,latest_update) VALUES(?,?,?,?,?,?)
            ON CONFLICT(chat_id,thread_id) DO UPDATE SET messages=excluded.messages,
                deadline=excluded.deadline,latest_update=excluded.latest_update
        """, (*coordinates, title, json.dumps(entries), time() + QUIET_SECONDS,
              message.update_id))
        return True, False, None


async def finalize_one(store, settings):
    async with store.engine.connect() as conn:
        batch = (await conn.exec_driver_sql("""
            SELECT * FROM opening_intake WHERE chat_id=? AND deadline<=? ORDER BY deadline LIMIT 1
        """, (settings.chat_id, time()))).first()
    if not batch:
        return False
    entries = sorted(json.loads(batch.messages))
    _, update_id, user_id, _ = entries[0]
    message = IncomingMessage(update_id, batch.chat_id, batch.thread_id, user_id, "")
    error = None
    try:
        request = TaskRequest.parse("repos:" + batch.title + "\n" + "\n".join(entry[3] for entry in entries))
        projects, notice = request.selection(await asyncio.to_thread(load_catalog, settings))
    except InvalidRequest as exc:
        error = str(exc)
    except CatalogUnavailable:
        error = CATALOG_ERROR
    coordinates = batch.chat_id, batch.thread_id
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        current = (await conn.exec_driver_sql("SELECT latest_update FROM opening_intake WHERE chat_id=? AND thread_id=?",
                                              coordinates)).scalar()
        if current != batch.latest_update:
            return True
        await discard(conn, *coordinates)
        if (await conn.exec_driver_sql("SELECT notes FROM topic_modes WHERE chat_id=? AND thread_id=?",
                                       coordinates)).scalar() or (await conn.exec_driver_sql(
            "SELECT 1 FROM tasks WHERE chat_id=? AND thread_id=?", coordinates
        )).first():
            return True
        if error:
            await conn.exec_driver_sql("UPDATE processed_updates SET reply=?,next_attempt_at=0 WHERE update_id=?",
                                       (error, update_id))
        else:
            await store.finish_registration(conn, message, request.description, projects, notice)
    return True


async def run(store, settings):
    while True:
        try:
            changed = await finalize_one(store, settings)
            status.checkpoint()
            if not changed:
                await asyncio.sleep(0.25)
        except OperationalError:
            status.retrying(3)
            log.warning("SQLite temporarily unavailable for opening intake")
            await asyncio.sleep(3)
