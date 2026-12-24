import json
from dataclasses import dataclass
from time import time
from uuid import uuid4

from . import finalization_runs, release_runs, task_topics
from .decline import DELETE_HINT, draining, permitted
from .draft_runs import ASK_PENDING, questions_pending
from .git_urls import Repository
from .interfaces import full_sha


UNAVAILABLE = "This deletion confirmation is unavailable. Use /delete for a new prompt."
BUSY = "Artifact deletion requires an idle task eligible for cleanup."
PROTECTED = "Plain deletion is unavailable while a release is active, unresolved, or only partially complete."


@dataclass(frozen=True)
class Target:
    repo_url: str
    branch: str
    recordings: list[str]

    @property
    def label(self):
        return f"{self.repo_url} · {self.branch}"


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS artifact_prompts (
            token TEXT PRIMARY KEY, update_id INTEGER NOT NULL UNIQUE REFERENCES processed_updates(update_id),
            task_id INTEGER NOT NULL REFERENCES tasks(id), user_id INTEGER NOT NULL, targets TEXT NOT NULL,
            message_id INTEGER, expires INTEGER
        )
    """)
    columns = await conn.exec_driver_sql("PRAGMA table_info(artifact_prompts)")
    if "release_cleanup" not in {column.name for column in columns}:
        await conn.exec_driver_sql("ALTER TABLE artifact_prompts ADD COLUMN release_cleanup INTEGER NOT NULL DEFAULT 0")
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS artifact_jobs (
            task_id INTEGER PRIMARY KEY REFERENCES tasks(id), state TEXT NOT NULL,
            accepted_at INTEGER NOT NULL, failure TEXT
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS artifact_targets (
            task_id INTEGER NOT NULL REFERENCES artifact_jobs(task_id), position INTEGER NOT NULL,
            repo_url TEXT NOT NULL, branch TEXT NOT NULL, recordings TEXT NOT NULL,
            parent_sha TEXT, candidate_sha TEXT, outcome TEXT,
            PRIMARY KEY(task_id, position)
        )
    """)
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS artifact_events (
            id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
            reply TEXT NOT NULL, next_attempt_at INTEGER DEFAULT 0, markup TEXT
        )
    """)
    columns = await conn.exec_driver_sql("PRAGMA table_info(artifact_events)")
    if "markup" not in {column.name for column in columns}:
        await conn.exec_driver_sql("ALTER TABLE artifact_events ADD COLUMN markup TEXT")


async def recording_targets(conn, task_id):
    rows = await conn.exec_driver_sql("""
        SELECT repo_url, branch, commit_sha, candidate_sha FROM spec_recordings
        WHERE task_id=? AND (commit_sha IS NOT NULL OR candidate_sha IS NOT NULL)
        ORDER BY revision DESC
    """, (task_id,))
    by_target = {}
    for row in rows:
        try:
            identity = Repository.parse(row.repo_url)
        except ValueError:
            raise ValueError("A saved meta-repository address is invalid.") from None
        if not row.branch:
            raise ValueError("A saved specification recording has no resolved branch.")
        target = by_target.setdefault((identity, row.branch), Target(row.repo_url, row.branch, []))
        for sha in (row.commit_sha, row.candidate_sha):
            if sha and sha not in target.recordings:
                target.recordings.append(sha)
    return list(by_target.values())


async def eligible(conn, task_id):
    state = (await conn.exec_driver_sql("""
        SELECT state FROM tasks WHERE id=? AND state IN ('IMPLEMENTED','DONE','FAILED','RELEASED','CLEANING_UP','DECLINED')
            AND NOT EXISTS (SELECT 1 FROM draft_runs WHERE task_id=tasks.id
                            AND state IN ('queued','reserved','launched'))
            AND NOT EXISTS (SELECT 1 FROM verification_requests q WHERE q.task_id=tasks.id AND
                (q.state='queued' OR EXISTS (SELECT 1 FROM verification_runs r
                    WHERE r.implementation_id=q.implementation_id AND r.state IN ('reserved','launched'))))
            AND NOT EXISTS (SELECT 1 FROM publication_batches WHERE task_id=tasks.id AND state IN ('queued','active'))
    """, (task_id,))).scalar_one_or_none()
    return state is not None and (state != "DECLINED" or not await draining(conn, task_id))


async def job_state(conn, task_id):
    return (await conn.exec_driver_sql("SELECT state FROM artifact_jobs WHERE task_id=?", (task_id,))).scalar_one_or_none()


def release_targets(projects):
    if not projects or any(p.state != "RELEASED" or p.broken for p in projects):
        return None
    return json.dumps({"releases": [(p.alias, p.attempt_id, p.sha) for p in projects]})


async def request(engine, incoming, *, lost_id=None):
    async with engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        if (await conn.exec_driver_sql("SELECT 1 FROM processed_updates WHERE update_id=?",
                                       (incoming.update_id,))).first():
            return
        general = incoming.thread_id == 1
        task = (await conn.exec_driver_sql("""
            SELECT id, complete, state FROM task_topics WHERE chat_id=? AND thread_id>1
              AND ((?=1 AND id=? AND missing) OR (thread_id=? AND NOT missing))
        """, (incoming.chat_id, incoming.thread_id, lost_id, incoming.thread_id))).first()
        task_id = task.id if task else None
        markup = token = packed = None
        release_cleanup = False
        if task is None:
            reply = ("No confirmed missing topic for this task. Use /status in General to check topics."
                     if general else "No task is registered in this topic.")
        elif task.complete:
            reply = f"Task #{task_id} artifact cleanup: complete."
            if not general:
                reply, markup = await task_topics.offer(conn, task_id, reply)
        elif await finalization_runs.protects_change(conn, task_id):
            projects = await release_runs.published(conn, task_id)
            if general:
                packed = release_targets(projects)
                if not packed:
                    reply = PROTECTED
                else:
                    release_cleanup = True
                    labels = ", ".join(p.alias for p in projects)
                    reply = (f"Finish release cleanup for task #{task_id}?\n"
                             f"Check merged branches ({labels}), sync and archive the recorded change "
                             "and remove the workspace. Confirm within 10 minutes.")
            elif any(project.state == "RELEASED" for project in projects):
                await finalization_runs.schedule(conn, task_id, projects)
                reply = await finalization_runs.retry(conn, task_id)
                if not all(project.state == "RELEASED" for project in projects):
                    reply += " The shared change and workspace remain until all changed projects are released."
            else:
                reply = PROTECTED
        elif (state := await job_state(conn, task_id)) in {"queued", "running", "done"}:
            reply = f"Task #{task_id} artifact cleanup: {state if state != 'done' else 'complete'}."
        elif state == "protected":
            reply = PROTECTED
        elif await questions_pending(conn, task_id):
            reply = ASK_PENDING
        elif not await eligible(conn, task_id):
            reply = BUSY
        else:
            try:
                targets = await recording_targets(conn, task_id)
            except ValueError as exc:
                reply = str(exc)
            else:
                packed = json.dumps([target.__dict__ for target in targets])
                labels = "\n".join(target.label for target in targets) or "None recorded."
                reply = (f"Delete artifacts for task #{task_id}?\n"
                         "This removes its local workspace and recorded OpenSpec change from the saved branch tips.\n"
                         f"Meta-repository branches:\n{labels}\n\n"
                         "Local-only work will be lost and the task can no longer be retried. "
                         "Git and task history, Telegram messages, project branches and pull requests are retained. "
                         "Confirm within 10 minutes.")
        if task and not general and reply in (PROTECTED, BUSY, ASK_PENDING) and await permitted(conn, task_id, task.state):
            reply += " " + DELETE_HINT
        if packed:
            token = uuid4().hex
            label = "Finish release cleanup" if release_cleanup else "Delete task artifacts"
            markup = json.dumps({"inline_keyboard": [[{"text": label, "callback_data": f"del:{token}"}]]})
        inserted = await conn.exec_driver_sql("""
            INSERT INTO processed_updates(update_id,task_id,chat_id,thread_id,reply,markup)
            VALUES (?,?,?,?,?,?) ON CONFLICT(update_id) DO NOTHING
        """, (incoming.update_id, task_id, incoming.chat_id, incoming.thread_id, reply, markup))
        if inserted.rowcount and token:
            await conn.exec_driver_sql("""
                INSERT INTO artifact_prompts(token,update_id,task_id,user_id,targets,release_cleanup) VALUES (?,?,?,?,?,?)
            """, (token, incoming.update_id, task_id, incoming.user_id, packed, release_cleanup))


async def prompt(conn, incoming, message_id, token):
    return (await conn.exec_driver_sql("""
        SELECT p.task_id, p.targets, p.release_cleanup FROM artifact_prompts p JOIN task_topics t ON t.id=p.task_id
        JOIN processed_updates u ON u.update_id=p.update_id AND u.chat_id=t.chat_id
        WHERE p.token=? AND p.user_id=? AND p.message_id=? AND p.expires>?
        AND t.chat_id=? AND u.thread_id=? AND NOT t.complete
        AND ((u.thread_id=t.thread_id AND NOT t.missing) OR (u.thread_id=1 AND t.missing))
    """, (token, incoming.user_id, message_id, int(time()), incoming.chat_id, incoming.thread_id))).first()


async def confirm_release(conn, incoming, pending):
    projects = await release_runs.published(conn, pending.task_id)
    if incoming.thread_id != 1 or release_targets(projects) != pending.targets:
        return PROTECTED
    await finalization_runs.schedule(conn, pending.task_id, projects)
    reply = await finalization_runs.retry(conn, pending.task_id)
    await conn.exec_driver_sql("""
        INSERT INTO processed_updates(update_id,task_id,chat_id,thread_id,reply) VALUES (?,?,?,1,?)
    """, (incoming.update_id, pending.task_id, incoming.chat_id, reply))
    await task_topics.expect_receipt(conn, incoming, pending.task_id)
    await conn.exec_driver_sql("DELETE FROM artifact_prompts WHERE task_id=?", (pending.task_id,))
    return "Release cleanup queued."


async def confirm(engine, incoming, message_id, token, check_runtime):
    async with engine.connect() as conn:
        pending = await prompt(conn, incoming, message_id, token)
        if pending is None:
            return UNAVAILABLE
        if not pending.release_cleanup and await finalization_runs.protects_change(conn, pending.task_id):
            return PROTECTED
        if await questions_pending(conn, pending.task_id):
            return ASK_PENDING
        if not await eligible(conn, pending.task_id):
            return BUSY
    if reason := await check_runtime(pending.task_id):
        return reason
    async with engine.begin() as conn:
        await conn.exec_driver_sql("BEGIN IMMEDIATE")
        if await prompt(conn, incoming, message_id, token) != pending:
            return UNAVAILABLE
        if await questions_pending(conn, pending.task_id):
            return ASK_PENDING
        if not await eligible(conn, pending.task_id):
            return BUSY
        if (await conn.exec_driver_sql("SELECT 1 FROM processed_updates WHERE update_id=?",
                                       (incoming.update_id,))).first():
            return UNAVAILABLE
        if pending.release_cleanup:
            return await confirm_release(conn, incoming, pending)
        if await finalization_runs.protects_change(conn, pending.task_id):
            return PROTECTED
        state = await job_state(conn, pending.task_id)
        if state not in (None, "failed"):
            return UNAVAILABLE
        try:
            targets = await recording_targets(conn, pending.task_id)
        except ValueError as exc:
            return str(exc)
        if json.dumps([target.__dict__ for target in targets]) != pending.targets:
            await conn.exec_driver_sql("DELETE FROM artifact_prompts WHERE token=?", (token,))
            return "Saved recording targets changed. Use /delete for a new prompt."
        await conn.exec_driver_sql("""
            INSERT INTO processed_updates(update_id,task_id,chat_id,thread_id,reply) VALUES (?,?,?,?,?)
        """, (incoming.update_id, pending.task_id, incoming.chat_id, incoming.thread_id,
              f"Task #{pending.task_id} artifact cleanup queued."))
        await task_topics.expect_receipt(conn, incoming, pending.task_id)
        if state == "failed":
            await conn.exec_driver_sql("UPDATE artifact_jobs SET state='queued',failure=NULL WHERE task_id=?",
                                       (pending.task_id,))
        else:
            await conn.exec_driver_sql("INSERT INTO artifact_jobs VALUES (?,'queued',?,NULL)",
                                       (pending.task_id, int(time())))
            if targets:
                await conn.exec_driver_sql("""
                    INSERT INTO artifact_targets(task_id,position,repo_url,branch,recordings) VALUES (?,?,?,?,?)
                """, [(pending.task_id, position, target.repo_url, target.branch, json.dumps(target.recordings))
                      for position, target in enumerate(targets)])
        await conn.exec_driver_sql("DELETE FROM artifact_prompts WHERE task_id=?", (pending.task_id,))
        await conn.exec_driver_sql("UPDATE tasks SET state='CLEANING_UP' WHERE id=? AND state!='DECLINED'",
                                   (pending.task_id,))
    return "Artifact cleanup queued."


async def describe(conn, task_id):
    state, report = await finalization_runs.describe(conn, task_id)
    if state:
        return state, report, []
    return await describe_discard(conn, task_id)


async def describe_discard(conn, task_id):
    job = (await conn.exec_driver_sql("SELECT state,failure FROM artifact_jobs WHERE task_id=?", (task_id,))).first()
    if job is None:
        return None, None, []
    state = "complete" if job.state == "done" else job.state
    targets = (await conn.exec_driver_sql("""
        SELECT repo_url,branch,outcome FROM artifact_targets WHERE task_id=? ORDER BY position
    """, (task_id,))).all()
    local = ("deleted or already absent" if job.state == "done" else
             "not complete" if job.failure and job.failure.startswith("Workspace:") else "pending")
    lines = [f"Artifact cleanup: {state}", f"Workspace: {local}."]
    links = []
    for row in targets:
        outcome = row.outcome or "pending"
        prefix = "deleted in "
        if outcome.startswith(prefix):
            url = outcome.removeprefix(prefix)
            sha = url.rsplit("/", 1)[-1]
            if full_sha(sha):
                outcome = f"{prefix}{sha[:7]}"
                links.append((f"View deletion commit {sha[:7]}", url))
        lines.append(f"Meta-repository {row.repo_url} · {row.branch}: {outcome}")
    if not targets:
        lines.append("Meta-repository: skipped (no saved recordings).")
    if job.failure:
        lines.append(job.failure)
        if job.state != "protected":
            lines.append("Send and confirm /delete to retry incomplete cleanup.")
    return state, "\n".join(lines), links


async def finish(engine, task_id, failure, *, protected=False):
    async with engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE artifact_jobs SET state=?,failure=? WHERE task_id=?",
                                   ("protected" if protected else "failed" if failure else "done", failure, task_id))
        if not failure and not protected:
            await conn.exec_driver_sql("UPDATE tasks SET state='DONE' WHERE id=? AND state!='DECLINED'", (task_id,))
        _, details, links = await describe_discard(conn, task_id)
        markup = json.dumps(dict(inline_keyboard=[[dict(text=text, url=url)] for text, url in links])) if links else None
        text, markup = await task_topics.offer(conn, task_id, f"Task #{task_id}\n{details}", markup)
        outcome = "blocked" if protected else "failed" if failure else "complete"
        await task_topics.finish_receipt(conn, task_id, outcome)
        await conn.exec_driver_sql("INSERT INTO artifact_events(task_id,reply,markup) VALUES (?,?,?)",
                                   (task_id, text, markup))
