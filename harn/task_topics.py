"""Persistent topic availability, deletion controls and General cleanup receipts."""

import json
from time import time
from uuid import uuid4


DELETE_PREFIX = "topicdel:"
WARNING = "Deleting this topic will permanently remove all messages."


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS missing_topics (
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL CHECK(thread_id > 1),
            detected_at INTEGER NOT NULL, reason TEXT NOT NULL,
            PRIMARY KEY(chat_id, thread_id)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS topic_buttons (
            token TEXT PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
            message_id INTEGER NOT NULL
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS forum_checks (
            update_id INTEGER PRIMARY KEY REFERENCES processed_updates(update_id), chat_id INTEGER NOT NULL
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS cleanup_receipts (
            update_id INTEGER PRIMARY KEY REFERENCES processed_updates(update_id),
            task_id INTEGER NOT NULL REFERENCES tasks(id), reply TEXT, next_attempt_at INTEGER
        )
    """)
    await conn.exec_driver_sql("""
        CREATE VIEW IF NOT EXISTS task_topics AS
        SELECT t.id, t.chat_id, t.thread_id, t.state, t.latest_failure,
               m.reason IS NOT NULL AS missing,
               CASE WHEN EXISTS (SELECT 1 FROM finalization_steps WHERE task_id=t.id)
                    THEN EXISTS (SELECT 1 FROM finalization_steps WHERE task_id=t.id AND step='workspace')
                         AND NOT EXISTS (SELECT 1 FROM finalization_steps WHERE task_id=t.id AND state!='done')
                    ELSE EXISTS (SELECT 1 FROM artifact_jobs WHERE task_id=t.id AND state='done')
               END AS complete
        FROM tasks t LEFT JOIN missing_topics m USING(chat_id,thread_id)
    """)


async def mark_missing(conn, chat, thread, reason="detected"):
    if thread <= 1:
        return
    await conn.exec_driver_sql("""
        INSERT OR IGNORE INTO missing_topics(chat_id,thread_id,detected_at,reason)
        SELECT chat_id,thread_id,?,? FROM tasks WHERE chat_id=? AND thread_id=?
    """, (int(time()), reason, chat, thread))
    await conn.exec_driver_sql("""
        UPDATE topic_titles SET failed=0, next_attempt_at=0 WHERE chat_id=? AND thread_id=?
    """, (chat, thread))
    await conn.exec_driver_sql("""
        DELETE FROM topic_buttons WHERE task_id IN (SELECT id FROM tasks WHERE chat_id=? AND thread_id=?)
    """, (chat, thread))


async def offer(conn, task_id, text, markup=None, *, token=None):
    ready = (await conn.exec_driver_sql("""
        SELECT 1 FROM task_topics WHERE id=? AND thread_id>1 AND complete AND NOT missing
          AND state IN ('DONE','FAILED','DECLINED')
    """, (task_id,))).first()
    if not ready:
        return text, markup
    keyboard = json.loads(markup) if markup else {"inline_keyboard": []}
    keyboard["inline_keyboard"].append([{"text": "🗑 Delete topic", "callback_data": DELETE_PREFIX + (token or uuid4().hex)}])
    return f"{text}\n\n{WARNING}", json.dumps(keyboard)


async def bind(conn, reply, message_id):
    if not reply.markup or DELETE_PREFIX not in reply.markup:
        return
    for line in json.loads(reply.markup)["inline_keyboard"]:
        for button in line:
            data = button.get("callback_data", "")
            if data.startswith(DELETE_PREFIX):
                await conn.exec_driver_sql("""
                    INSERT OR IGNORE INTO topic_buttons(token,task_id,message_id)
                    SELECT ?,id,? FROM task_topics WHERE chat_id=? AND thread_id=? AND complete AND NOT missing
                """, (data, message_id, reply.chat_id, reply.thread_id))


async def claim(store, incoming, message_id, token):
    """Consume all outstanding offers for this task before the irreversible API call."""
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        task_id = (await conn.exec_driver_sql("""
            SELECT t.id FROM topic_buttons b JOIN task_topics t ON t.id=b.task_id
            WHERE b.token=? AND b.message_id=? AND t.chat_id=? AND t.thread_id=? AND t.thread_id>1
              AND t.complete AND NOT t.missing AND t.state IN ('DONE','FAILED','DECLINED')
              AND NOT EXISTS (SELECT 1 FROM rollbacks r WHERE r.chat_id=t.chat_id AND r.thread_id=t.thread_id
                              AND r.state IN ('dispatching','running','unknown'))
        """, (token, message_id, incoming.chat_id, incoming.thread_id))).scalar_one_or_none()
        if task_id is None or not await store.save_topic_update(conn, incoming, task_id=task_id):
            return False
        await conn.exec_driver_sql("DELETE FROM topic_buttons WHERE task_id=?", (task_id,))
        # A crash or lost response must trigger a presence check, never a second deletion.
        await conn.exec_driver_sql("""
            INSERT INTO topic_titles(chat_id,thread_id,next_attempt_at) VALUES(?,?,?)
            ON CONFLICT(chat_id,thread_id) DO UPDATE SET applied_state=NULL, next_attempt_at=excluded.next_attempt_at
        """, (incoming.chat_id, incoming.thread_id, int(time()) + 60))
        return True


async def expect_receipt(conn, incoming, task_id):
    if incoming.thread_id == 1:
        await conn.exec_driver_sql("INSERT INTO cleanup_receipts(update_id,task_id) VALUES(?,?)",
                                   (incoming.update_id, task_id))


async def finish_receipt(conn, task_id, outcome):
    # Only send a brief result for an explicitly confirmed General request.
    await conn.exec_driver_sql("""
        UPDATE cleanup_receipts SET reply=?, next_attempt_at=0 WHERE task_id=? AND reply IS NULL
    """, (f"Task #{task_id} cleanup: {outcome}.", task_id))
