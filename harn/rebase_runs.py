"""Durable post-publication evidence. Never change the development batch."""

import json
from types import SimpleNamespace

from .interfaces import full_sha


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS rebases (
            token TEXT PRIMARY KEY REFERENCES release_previews(token),
            task_id INTEGER NOT NULL, alias TEXT NOT NULL, implementation TEXT NOT NULL,
            head TEXT NOT NULL, master TEXT NOT NULL, candidate TEXT,
            phase TEXT NOT NULL, conflicted INTEGER NOT NULL DEFAULT 0, model TEXT,
            session TEXT, context TEXT, reason TEXT, remote_tip TEXT, pr_tip TEXT,
            confirmed INTEGER NOT NULL DEFAULT 0, merge_snapshot TEXT,
            cleaned INTEGER NOT NULL DEFAULT 0,
            created INTEGER DEFAULT (unixepoch()), updated INTEGER DEFAULT (unixepoch())
        )
    """)
    await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS rebase_project ON rebases(task_id,alias)")
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS rebase_turns (
            run_id TEXT PRIMARY KEY, token TEXT NOT NULL REFERENCES rebases(token),
            context TEXT NOT NULL, state TEXT NOT NULL, deadline INTEGER, thread TEXT,
            result TEXT, message_id INTEGER, answer TEXT, actor INTEGER, update_id INTEGER UNIQUE,
            answered INTEGER, cleaned INTEGER NOT NULL DEFAULT 0
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS rebase_checks (
            run_id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL REFERENCES rebases(token),
            sha TEXT NOT NULL, image TEXT NOT NULL, command TEXT NOT NULL,
            state TEXT NOT NULL, deadline INTEGER, exit_code INTEGER, reason TEXT, log TEXT,
            cleaned INTEGER NOT NULL DEFAULT 0
        )
    """)


async def project(conn, publication, implementation):
    history = (
        await conn.exec_driver_sql(
            """
        SELECT r.*,p.snapshot,c.state AS checked,c.exit_code,c.sha AS tested,c.reason AS failure,
            (SELECT message_id FROM rebase_turns WHERE token=r.token ORDER BY rowid DESC LIMIT 1) AS delivered
        FROM rebases r JOIN release_previews p USING(token) LEFT JOIN rebase_checks c USING(token)
        WHERE r.task_id=? AND r.alias=? ORDER BY r.rowid
    """,
            (publication.task_id, publication.alias),
        )
    ).all()
    p = SimpleNamespace(
        **publication._mapping,
        implementation=implementation,
        original=publication.sha,
        rebase=history[-1] if history else None,
        broken=False,
    )
    for r in history:
        if not r.confirmed:
            continue
        data = json.loads(r.snapshot)
        if (
            r.implementation != implementation
            or r.head != p.sha
            or not full_sha(r.candidate)
            or r.candidate != r.remote_tip
            or r.candidate != r.pr_tip
            or r.tested != r.candidate
            or r.checked != "passed"
            or r.exit_code != 0
            or r.failure
            or any(
                data.get(k) != v
                for k, v in (
                    ("task", p.task_id),
                    ("alias", p.alias),
                    ("repository", p.repository),
                    ("number", p.pr_number),
                    ("url", p.pr_url),
                    ("source", p.source),
                    ("approval", p.approval),
                    ("head", p.sha),
                    ("master", r.master),
                )
            )
        ):
            p.broken = True
            break
        p.sha = r.candidate
    return p


async def begin(conn, preview, project, data):
    await conn.exec_driver_sql(
        """
        INSERT INTO rebases(token,task_id,alias,implementation,head,master,phase)
        VALUES (?,?,?,?,?,?,'PREPARING')
    """,
        (preview.token, project.task_id, project.alias, project.implementation, project.sha, data["master"]),
    )


async def move(conn, row, phase, **values):
    """Compare the prior phase before authorizing a side effect."""
    fields = "".join(f",{key}=?" for key in values)
    return (
        await conn.exec_driver_sql(
            f"""
        UPDATE rebases SET phase=?,updated=unixepoch(){fields} WHERE token=? AND phase=?
        AND EXISTS (SELECT 1 FROM service_claims WHERE owner=rebases.token) RETURNING *
    """,
            (phase, *values.values(), row.token, row.phase),
        )
    ).first()


async def notice(conn, row, text, markup=None, key=None):
    await conn.exec_driver_sql(
        """
        INSERT OR IGNORE INTO release_events(event_key,task_id,reply,markup) VALUES (?,?,?,?)
    """,
        (
            key or f"rebase:{row.token}:{row.phase}",
            row.task_id,
            f"Task #{row.task_id} · DONE · {row.alias}\n{text}",
            markup,
        ),
    )


async def answer(conn, message, reply_to):
    turn = (
        await conn.exec_driver_sql(
            """
        SELECT q.run_id,r.token,r.task_id FROM rebase_turns q JOIN rebases r USING(token)
        JOIN tasks t ON t.id=r.task_id WHERE t.chat_id=? AND t.thread_id=? AND t.state='DONE'
            AND r.phase='WAITING' AND q.message_id=? AND q.answer IS NULL
    """,
            (message.chat_id, message.thread_id, reply_to),
        )
    ).first()
    if not turn:
        return False
    inserted = await conn.exec_driver_sql(
        """
        INSERT OR IGNORE INTO processed_updates(update_id,task_id,chat_id,thread_id,reply,next_attempt_at)
        VALUES(?,?,?,?,?,0)
    """,
        (message.update_id, turn.task_id, message.chat_id, message.thread_id, "Continuing rebase."),
    )
    if inserted.rowcount:
        await conn.exec_driver_sql(
            """
            UPDATE rebase_turns SET answer=?,actor=?,update_id=?,answered=unixepoch() WHERE run_id=?
        """,
            (message.text, message.user_id, message.update_id, turn.run_id),
        )
        await conn.exec_driver_sql("UPDATE rebases SET phase='ANSWERED' WHERE token=?", (turn.token,))
    return True
