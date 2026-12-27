from uuid import uuid4


SCOPE = "Use /auto in a registered task's original topic."
ON = "Automation: on for this task. Questions and manual-only decisions still require a reply or action."


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS automation_grants (
            id TEXT PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
            user_id INTEGER NOT NULL, enabled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            disabled_at TEXT
        )
    """)
    await conn.exec_driver_sql("""
        CREATE UNIQUE INDEX IF NOT EXISTS active_automation ON automation_grants(task_id) WHERE disabled_at IS NULL
    """)
    for table in ("draft_runs", "draft_approvals", "release_previews"):
        if "automation_id" not in {row.name for row in await conn.exec_driver_sql(f"PRAGMA table_info({table})")}:
            await conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN automation_id TEXT REFERENCES automation_grants(id)")


async def grant(conn, task_id):
    return (await conn.exec_driver_sql("""
        SELECT id,user_id,enabled_at FROM automation_grants WHERE task_id=? AND disabled_at IS NULL
    """, (task_id,))).first()


async def enable(conn, task_id, user_id):
    grant_id = uuid4().hex
    await conn.exec_driver_sql("INSERT INTO automation_grants(id,task_id,user_id) VALUES (?,?,?)",
                               (grant_id, task_id, user_id))
    return grant_id


async def authorized(conn, task_id, settings):
    current = await grant(conn, task_id)
    if current and current.user_id in settings.allowed_user_ids and (await conn.exec_driver_sql("""
        SELECT 1 FROM task_topics WHERE id=? AND chat_id=? AND thread_id>1 AND NOT missing
    """, (task_id, settings.chat_id))).first():
        return current
    return None
