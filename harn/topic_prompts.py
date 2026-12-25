import re


TARGET = re.compile(r"answer\s+([^:\s]+)\s*:\s*(.*)\Z", re.IGNORECASE | re.DOTALL)


def identifier(run_id):
    return run_id[:12]


def instruction(run_id):
    return f"Send your answer here, or use answer {identifier(run_id)}: <text> to target this question."


async def current(conn, chat_id, thread_id):
    return (await conn.exec_driver_sql("""
        WITH topic AS (SELECT id,state FROM tasks WHERE chat_id=? AND thread_id=?)
        SELECT 'draft' AS kind, r.run_id, e.message_id, t.id, r.stage, e.reply, 'Specification' AS label
        FROM topic t JOIN draft_runs r ON r.task_id=t.id JOIN draft_events e USING(run_id)
        WHERE t.state='WAITING_CLARIFICATION' AND e.kind='question' AND e.message_id IS NOT NULL
            AND r.run_id=(SELECT run_id FROM draft_runs WHERE task_id=t.id AND stage!='ASK' ORDER BY rowid DESC LIMIT 1)
        UNION ALL
        SELECT 'rebase',q.run_id,q.message_id,t.id,NULL,NULL,r.alias
        FROM topic t JOIN rebases r ON r.task_id=t.id JOIN rebase_turns q USING(token)
        WHERE t.state='IMPLEMENTED' AND r.phase='WAITING' AND q.message_id IS NOT NULL AND q.answer IS NULL
            AND q.run_id=(SELECT run_id FROM rebase_turns WHERE token=r.token ORDER BY rowid DESC LIMIT 1)
        UNION ALL
        SELECT 'repair',q.run_id,q.message_id,t.id,NULL,NULL,'Spec repair'
        FROM topic t JOIN spec_repairs r ON r.task_id=t.id JOIN spec_repair_turns q USING(token)
        WHERE r.state='waiting' AND q.message_id IS NOT NULL AND q.answer IS NULL
            AND q.run_id=(SELECT run_id FROM spec_repair_turns WHERE token=r.token ORDER BY rowid DESC LIMIT 1)
    """, (chat_id, thread_id))).all()


async def known_reply(conn, chat_id, message_id):
    return (await conn.exec_driver_sql("""
        WITH known(chat_id,message_id,kind,run_id,task_id,stage) AS (
            SELECT t.chat_id,e.message_id,e.kind,e.run_id,t.id,r.stage FROM draft_events e
            JOIN draft_runs r USING(run_id) JOIN tasks t ON t.id=r.task_id
            WHERE e.kind IN ('question','summary','card','snapshot') OR e.kind LIKE 'summary:%'
               OR e.kind LIKE 'conversation:%'
            UNION ALL SELECT chat_id,message_id,'retired',NULL,NULL,NULL FROM retired_draft_messages
            UNION ALL SELECT t.chat_id,q.message_id,'rebase',q.run_id,t.id,NULL FROM rebase_turns q
            JOIN rebases r USING(token) JOIN tasks t ON t.id=r.task_id
            UNION ALL SELECT t.chat_id,q.message_id,'repair',q.run_id,t.id,NULL FROM spec_repair_turns q
            JOIN spec_repairs r USING(token) JOIN tasks t ON t.id=r.task_id
        ) SELECT kind,run_id,task_id,stage FROM known WHERE chat_id=? AND message_id=? LIMIT 1
    """, (chat_id, message_id))).first()
