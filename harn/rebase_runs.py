"""Durable post-publication evidence. Never change the development batch."""

import json
from types import SimpleNamespace

from . import release_progress
from .git_urls import Host, Repository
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
    columns = {row.name for row in await conn.exec_driver_sql("PRAGMA table_info(rebases)")}
    if "release_pull" not in columns:
        await conn.exec_driver_sql("ALTER TABLE rebases ADD COLUMN release_pull TEXT")
    if "release_conflicts" not in columns:
        await conn.exec_driver_sql("ALTER TABLE rebases ADD COLUMN release_conflicts INTEGER NOT NULL DEFAULT 0")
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


def matches_pull(project, data):
    """Link a replacement to the prior PR without rewriting publication evidence."""
    prior = dict(number=project.pr_number, url=project.pr_url)
    number, url = data.get("number"), data.get("url")
    if "previous_pr" not in data:
        return number == project.pr_number and url == project.pr_url
    repo = Repository.parse(project.repository)
    path = "pull" if repo.host == Host.GITHUB else "pull-requests"
    return (
        data["previous_pr"] == prior
        and type(number) is int and number > 0
        and number != project.pr_number
        and isinstance(url, str) and url.lower() == f"https://{repo.host}/{repo.path}/{path}/{number}"
        and data.get("target") == "master"
    )


def original_pull(data):
    return dict(number=data["number"], url=data["url"], head=data["head"], source=data["source"],
                merge=data["merge"], base=data["master"])


def verified_update(row, data):
    source = data.get("external_head", row.head)
    if not full_sha(source) or ("external_head" in data and source == row.head):
        return False
    if data.get("action") == "ci_fix":
        return (row.candidate != row.head and row.tested == row.candidate and row.checked == "passed"
                and row.exit_code == 0 and not row.failure)
    if data.get("action") == "ci_retry":
        return False
    if data.get("versioning"):
        return (row.tested == row.candidate and row.checked == "passed" and row.exit_code == 0 and not row.failure
                and (data["current"] or row.candidate != source))
    if "current" in data and (row.candidate == source) != data["current"]:
        return False
    if data.get("current") and source == row.head:
        # A replacement PR can reuse the exact verified revision.
        return "previous_pr" in data and row.checked is None and not row.conflicted
    return row.tested == row.candidate and row.checked == "passed" and row.exit_code == 0 and not row.failure


async def project(conn, publication, implementation):
    history = (
        await conn.exec_driver_sql(
            """
        SELECT r.*,p.snapshot,c.state AS checked,c.exit_code,c.sha AS tested,c.reason AS failure,
            q.message_id AS delivered, q.run_id AS question_run, json_extract(q.result,'$.question') AS question
        FROM rebases r JOIN release_previews p USING(token) LEFT JOIN rebase_checks c USING(token)
        LEFT JOIN rebase_turns q ON q.rowid=(SELECT rowid FROM rebase_turns WHERE token=r.token ORDER BY rowid DESC LIMIT 1)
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
        original_pr=None,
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
            or not matches_pull(p, data)
            or not verified_update(r, data)
            or any(
                data.get(k) != v
                for k, v in (
                    ("task", p.task_id),
                    ("alias", p.alias),
                    ("repository", p.repository),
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
        p.pr_number, p.pr_url = data["number"], data["url"]
        if data.get("supplement"):
            pull = json.loads(r.release_pull or "{}")
            number = pull.get("number")
            repo = Repository.parse(p.repository)
            if (not full_sha(data.get("merge")) or not full_sha(r.master)
                    or p.original_pr or repo.host != Host.BITBUCKET
                    or type(number) is not int or number <= 0 or number == p.pr_number
                    or pull.get("url") != f"https://{repo.host}/{repo.path}/pull-requests/{number}"
                    or data["supplement"]["source"] != f"ai/release-task-{p.task_id}"):
                p.broken = True
                break
            p.original_pr = original_pull(data)
            p.pr_number, p.pr_url = number, pull["url"]
            p.source = data["supplement"]["source"]
    return p


async def begin(conn, preview, project, data, *, release_conflicts=False):
    await conn.exec_driver_sql(
        """
        INSERT INTO rebases(token,task_id,alias,implementation,head,master,phase,release_conflicts)
        VALUES (?,?,?,?,?,?,'PREPARING',?)
    """,
        (preview.token, project.task_id, project.alias, project.implementation, project.sha, data["master"],
         release_conflicts),
    )


async def move(conn, row, phase, **values):
    """Compare the prior phase before authorizing a side effect."""
    fields = "".join(f",{key}=?" for key in values)
    moved = (
        await conn.exec_driver_sql(
            f"""
        UPDATE rebases SET phase=?,updated=unixepoch(){fields} WHERE token=? AND phase=?
        AND EXISTS (SELECT 1 FROM service_claims WHERE owner=rebases.token) RETURNING *
    """,
            (phase, *values.values(), row.token, row.phase),
        )
    ).first()
    if moved and not moved.merge_snapshot:
        await release_progress.refresh(conn, row.token)
    return moved


async def notice(conn, row, text, markup=None, key=None):
    state = (await conn.exec_driver_sql("SELECT state FROM tasks WHERE id=?", (row.task_id,))).scalar_one()
    label = "DECLINED" if state == "DECLINED" else "IMPLEMENTED"
    automatic = (await conn.exec_driver_sql("SELECT automation_id FROM release_previews WHERE token=?",
                                            (row.token,))).scalar_one_or_none()
    if automatic:
        text = "Automatic release\n" + text
    await conn.exec_driver_sql(
        """
        INSERT OR IGNORE INTO release_events(event_key,task_id,reply,markup) VALUES (?,?,?,?)
    """,
        (
            key or f"rebase:{row.token}:{row.phase}",
            row.task_id,
            f"Task #{row.task_id} · {label} · {row.alias}\n{text}",
            markup,
        ),
    )


async def answer(conn, message, reply_to):
    turn = (
        await conn.exec_driver_sql(
            """
        SELECT q.run_id,r.token,r.task_id,r.context FROM rebase_turns q JOIN rebases r USING(token)
        JOIN tasks t ON t.id=r.task_id WHERE t.chat_id=? AND t.thread_id=? AND t.state='IMPLEMENTED'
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
        (message.update_id, turn.task_id, message.chat_id, message.thread_id,
         "Continuing CI fix." if "ci" in json.loads(turn.context or "{}") else "Continuing rebase."),
    )
    if inserted.rowcount:
        await conn.exec_driver_sql(
            """
            UPDATE rebase_turns SET answer=?,actor=?,update_id=?,answered=unixepoch() WHERE run_id=?
        """,
            (message.text, message.user_id, message.update_id, turn.run_id),
        )
        await conn.exec_driver_sql("UPDATE rebases SET phase='ANSWERED' WHERE token=?", (turn.token,))
        await release_progress.refresh(conn, turn.token)
    return True
