"""Journal opt-in canonical spec repairs, prompts, and message bindings."""

import json
from uuid import uuid4


CANCELABLE = ("preparing", "running", "waiting", "ready")
ACTIVE = (*CANCELABLE, "publishing")
PREFIX = "specrepair:"


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS spec_repairs (
            token TEXT PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
            head TEXT NOT NULL, branch TEXT NOT NULL, recording TEXT NOT NULL, diagnostic TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'offered', requester INTEGER, model TEXT, detail TEXT,
            disposed INTEGER NOT NULL DEFAULT 0
        )
    """)
    await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS spec_repair_task ON spec_repairs(task_id)")
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS spec_repair_turns (
            run_id TEXT PRIMARY KEY, token TEXT NOT NULL REFERENCES spec_repairs(token),
            state TEXT NOT NULL DEFAULT 'queued', deadline INTEGER, session TEXT, prompt TEXT,
            question TEXT, answer TEXT, author INTEGER, message_id INTEGER, cleaned INTEGER NOT NULL DEFAULT 0
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS spec_repair_buttons (
            chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
            data TEXT NOT NULL, PRIMARY KEY(chat_id,message_id,data)
        )
    """)


async def latest(conn, task_id):
    return (await conn.exec_driver_sql("SELECT * FROM spec_repairs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                                      (task_id,))).first()


async def offer(conn, task_id, recording, rejection):
    token = uuid4().hex
    await conn.exec_driver_sql("""
        INSERT INTO spec_repairs(token,task_id,head,branch,recording,diagnostic)
        VALUES(?,?,?,?,?,?)
    """, (token, task_id, rejection.head, recording.branch, recording.commit_sha, rejection.diagnostic))
    return token


def keyboard(token, action="start", markup=None):
    result = json.loads(markup) if markup else {"inline_keyboard": []}
    label = "Repair specs with Codex" if action == "start" else "Cancel spec repair"
    result["inline_keyboard"].append([{"text": label, "callback_data": f"{PREFIX}{action}:{token}"}])
    return json.dumps(result)


async def bind(conn, reply, message_id):
    if reply.markup and PREFIX in reply.markup:
        for row in json.loads(reply.markup)["inline_keyboard"]:
            for button in row:
                data = button.get("callback_data", "")
                if data.startswith(PREFIX):
                    await conn.exec_driver_sql("INSERT OR IGNORE INTO spec_repair_buttons VALUES(?,?,?,?)",
                                               (reply.chat_id, reply.thread_id, message_id, data))
    if reply.source == "release":
        await conn.exec_driver_sql("""
            UPDATE spec_repair_turns SET message_id=? WHERE message_id IS NULL AND question IS NOT NULL
            AND 'spec-repair-question:'||run_id=(SELECT event_key FROM release_events WHERE id=?)
        """, (message_id, reply.id))


async def notice(conn, row, event, detail, markup=None):
    from .finalization_runs import announce

    await announce(conn, row.task_id)
    if not event.startswith("spec-repair-question:"):
        return
    await conn.exec_driver_sql("""
        INSERT OR IGNORE INTO release_events(event_key,task_id,reply,markup) VALUES(?,?,?,?)
    """, (event, row.task_id, f"Task #{row.task_id} · Spec repair\n{detail}", markup))


async def callback(settings, store, message, message_id, data):
    from .draft_runs import effective_model

    parts = data.split(":")
    if (len(parts) != 3 or parts[1] not in ("start", "cancel")
            or not message.is_allowed(settings.chat_id, settings.allowed_user_ids)):
        return "This repair action is unavailable."
    action = parts[1]
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        row = (await conn.exec_driver_sql("""
            SELECT r.* FROM spec_repair_buttons b JOIN tasks t USING(chat_id,thread_id)
            JOIN spec_repairs r ON r.task_id=t.id AND b.data=?||r.token
            JOIN finalization_steps f ON f.task_id=t.id AND f.step='spec' AND f.state='blocked'
            WHERE b.chat_id=? AND b.thread_id=? AND b.message_id=? AND b.data=?
            AND NOT EXISTS (SELECT 1 FROM missing_topics m WHERE m.chat_id=t.chat_id AND m.thread_id=t.thread_id)
        """, (f"{PREFIX}{action}:", message.chat_id, message.thread_id, message_id, data))).first()
        if not row or (action == "start" and row.state != "offered") or (
            action == "cancel" and (row.requester != message.user_id or row.state not in CANCELABLE)
        ) or not await store.save_topic_update(conn, message, task_id=row.task_id):
            return "This repair action is unavailable."
        if action == "cancel":
            await finish(conn, row, "canceled", "Canceled before publication. Use /delete to retry cleanup.")
            return "Spec repair canceled."
        model = await effective_model(conn, message.chat_id, settings)
        await conn.exec_driver_sql("""
            UPDATE spec_repairs SET state='preparing',requester=?,model=? WHERE token=?
        """, (message.user_id, model, row.token))
        await notice(conn, row, "spec-repair-start:" + row.token, "Preparing the isolated repair.",
                     keyboard(row.token, "cancel"))
        return "Spec repair requested."


async def queue(conn, row, session=None, prompt=None):
    from .finalization_runs import announce

    await conn.exec_driver_sql("UPDATE spec_repairs SET state='running' WHERE token=?", (row.token,))
    await conn.exec_driver_sql("INSERT INTO spec_repair_turns(run_id,token,session,prompt) VALUES(?,?,?,?)",
                               (uuid4().hex, row.token, session, prompt))
    await announce(conn, row.task_id)


async def answer(conn, store, message, reply_to):
    row = (await conn.exec_driver_sql("""
        SELECT r.*,q.run_id,q.session,q.question FROM spec_repairs r JOIN spec_repair_turns q USING(token)
        JOIN tasks t ON t.id=r.task_id WHERE r.state='waiting' AND q.message_id=? AND q.answer IS NULL
        AND t.chat_id=? AND t.thread_id=?
    """, (reply_to, message.chat_id, message.thread_id))).first()
    if not row:
        return False
    text = message.text.strip()
    if not text:
        return False
    if await store.save_topic_update(conn, message, task_id=row.task_id):
        await conn.exec_driver_sql("UPDATE spec_repair_turns SET answer=?,author=? WHERE run_id=?",
                                   (text, message.user_id, row.run_id))
        await queue(conn, row, row.session, json.dumps({"question": row.question, "member_answer": text}))
    return True


async def finish(conn, row, state, detail):
    await conn.exec_driver_sql("UPDATE spec_repairs SET state=?,detail=? WHERE token=?", (state, detail, row.token))
    if state != "done":
        await notice(conn, row, f"spec-repair-{state}:" + row.token, detail)


async def describe(conn, task_id, markup=None):
    row = await latest(conn, task_id)
    if not row or row.state == "expired":
        return None, None
    labels = {"offered": "available on request", "preparing": "preparing", "running": "running",
              "ready": "waiting for validation", "publishing": "validating or publishing"}
    text = row.detail or labels.get(row.state, row.state)
    if row.state == "waiting":
        prompt = (await conn.exec_driver_sql("""
            SELECT run_id,message_id,question FROM spec_repair_turns WHERE token=? ORDER BY rowid DESC LIMIT 1
        """, (row.token,))).first()
        text = (f"Answer the repair question ({prompt.run_id[:12]}): {prompt.question}"
                if prompt and prompt.message_id else "Question waiting for delivery.")
    controls = keyboard(row.token, markup=markup) if row.state == "offered" else None
    if row.state in CANCELABLE:
        controls = keyboard(row.token, "cancel", markup)
    return text, controls
