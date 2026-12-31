"""Durable, task-scoped Codex session telemetry, independent of billed usage."""

import asyncio
import json
import os
import re
from itertools import islice
from stat import S_ISREG
from uuid import UUID


TAIL_BYTES = 512 * 1024
SCOPES = {"rebase": ".rebases", "spec repair": ".spec-repairs"}


async def migrate(conn):
    existed = (await conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name='codex_session_runs'")).first()
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS codex_session_runs (
            run_id TEXT PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id), kind TEXT NOT NULL,
            scope TEXT NOT NULL, token TEXT, thread TEXT, percent INTEGER, live INTEGER NOT NULL
        )
    """)
    await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS session_usage_task ON codex_session_runs(task_id)")
    await conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS legacy_session_tasks (task_id INTEGER PRIMARY KEY)")
    if existed:
        for table, scope in (("draft_runs", "task"), ("rebase_turns", "rebase"), ("spec_repair_turns", "spec repair")):
            await conn.exec_driver_sql(f"""
                UPDATE codex_session_runs AS s SET live=0 WHERE s.live AND s.scope=? AND NOT EXISTS (
                    SELECT 1 FROM {table} r WHERE r.run_id=s.run_id AND r.state IN ('reserved','launched') AND NOT r.cleaned
                )
            """, (scope,))
        return
    await conn.exec_driver_sql("INSERT INTO legacy_session_tasks SELECT id FROM tasks")
    await conn.exec_driver_sql("""
        INSERT INTO codex_session_runs
        SELECT run_id,task_id,lower(replace(stage,'_',' ')),'task',NULL,thread_id,context_percent,0
        FROM draft_runs WHERE thread_id IS NOT NULL ORDER BY rowid
    """)
    await conn.exec_driver_sql("""
        INSERT INTO codex_session_runs
        SELECT q.run_id,r.task_id,'spec repair','spec repair',r.token,q.session,NULL,0
        FROM spec_repair_turns q JOIN spec_repairs r USING(token)
        WHERE q.state='finished' AND q.session IS NOT NULL ORDER BY q.rowid
    """)
    await conn.exec_driver_sql("""
        INSERT INTO codex_session_runs
        SELECT 'legacy-rebase:'||token,task_id,'rebase','rebase',token,session,NULL,0
        FROM rebases WHERE session IS NOT NULL ORDER BY rowid
    """)


def thread_id(value):
    try:
        return value if str(UUID(value)) == value else None
    except (ValueError, TypeError, AttributeError):
        return None


def percent(used, capacity):
    if type(used) is int and type(capacity) is int and 0 <= used <= capacity and capacity > 0:
        return (used * 200 + capacity) // (2 * capacity)
    return None


def output_sample(output):
    thread = None
    occupancy = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
            if event.get("type") == "thread.started":
                thread = thread_id(event.get("thread_id")) or thread
            if event.get("type") == "thread.token_usage.updated":
                usage = event["token_usage"]
                value = percent(usage["last"]["total_tokens"], usage["model_context_window"])
                if value is not None:
                    occupancy = value
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            continue
    return thread, occupancy


def read_tail(root, relative):
    flags = os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(root, flags | os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in relative.parts[:-1]:
            parent = os.open(component, flags | os.O_RDONLY | os.O_DIRECTORY, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = parent
        with os.fdopen(os.open(relative.name, flags | os.O_RDONLY | os.O_NONBLOCK, dir_fd=descriptor), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not S_ISREG(info.st_mode):
                return b""
            offset = max(0, info.st_size - TAIL_BYTES)
            stream.seek(offset)
            tail = stream.read(TAIL_BYTES)
            return tail.partition(b"\n")[2] if offset else tail
    finally:
        os.close(descriptor)


def rollout_sample(workspace, task_id, scope, token, thread):
    if not thread_id(thread):
        return None
    try:
        root = workspace.resolve()
        if scope == "task":
            folder = root / str(task_id)
        elif scope in SCOPES and token and re.fullmatch(r"[0-9a-f]{32}", token):
            folder = root / SCOPES[scope] / token
        else:
            return None
        sessions = folder / ".codex" / "sessions"
        if sessions.is_symlink() or sessions.resolve() != sessions:
            return None
        paths = list(islice(sessions.glob(f"*/*/*/rollout-*-{thread}.jsonl"), 2))
        if len(paths) != 1:
            return None
        tail = read_tail(root, paths[0].relative_to(root))
        for line in reversed(tail.split(b"\n")[:-1]):
            try:
                event = json.loads(line)
                payload = event.get("payload", {})
                if event.get("type") == "event_msg" and payload.get("type") == "token_count":
                    info = payload.get("info") or {}
                    value = percent(info["last_token_usage"]["total_tokens"], info["model_context_window"])
                    if value is not None:
                        return value
            except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
                continue
    except (OSError, ValueError, RuntimeError):
        pass
    return None


async def record(engine, workspace, run, scope="task", *, output=b"", live=True):
    expected = thread_id(run.resume_thread) or thread_id(getattr(run, "thread_id", None))
    observed, value = output_sample(output) if output else (None, None)
    thread = expected or observed
    if expected and observed and observed != expected:
        value = None
    kind = run.stage.lower().replace("_", " ") if scope == "task" else scope
    token = None if scope == "task" else run.token
    async with engine.connect() as conn:
        saved = (await conn.exec_driver_sql("SELECT thread,percent,live FROM codex_session_runs WHERE run_id=?",
                                            (run.run_id,))).first()
    if saved:
        thread = expected or saved.thread or thread
    if thread and workspace is not None:
        measured = await asyncio.to_thread(rollout_sample, workspace, run.task_id, scope, token, thread)
        if measured is not None:
            value = measured
    if saved and saved.thread == thread and (value is None or saved.percent == value) and saved.live == live:
        return
    async with engine.begin() as conn:
        await conn.exec_driver_sql("""
            INSERT INTO codex_session_runs(run_id,task_id,kind,scope,token,thread,percent,live) VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(run_id) DO UPDATE SET thread=COALESCE(codex_session_runs.thread,excluded.thread),
                percent=COALESCE(excluded.percent,codex_session_runs.percent),live=excluded.live
        """, (run.run_id, run.task_id, kind, scope, token, thread, value, int(live)))


async def observe(engine, workspace, runtime, run, scope="task", *, closing=False):
    event = await asyncio.to_thread(runtime.observe, run)
    if event.status in {"running", "finished"}:
        await record(engine, workspace, run, scope, output=event.output, live=event.status == "running" and not closing)
    else:
        await stop_tracking(engine, run)
    return event


async def start(engine, workspace, runtime, run, scope="task"):
    await asyncio.to_thread(runtime.start, run)
    await record(engine, workspace, run, scope)


async def stop_tracking(engine, run):
    async with engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE codex_session_runs SET live=0 WHERE run_id=? AND live", (run.run_id,))


async def report(engine, workspace, task_id):
    async with engine.connect() as conn:
        rows = (await conn.exec_driver_sql("""
            SELECT * FROM codex_session_runs WHERE task_id=? ORDER BY rowid
        """, (task_id,))).all()
        legacy = (await conn.exec_driver_sql("SELECT 1 FROM legacy_session_tasks WHERE task_id=?", (task_id,))).first()
    sessions = {}
    for row in rows:
        key = thread_id(row.thread) or row.run_id
        first_kind, value, live = sessions.get(key, (row.kind, None, False))
        if row.percent is not None:
            value = row.percent
        if row.live or (legacy and value is None):
            current = await asyncio.to_thread(rollout_sample, workspace, task_id, row.scope, row.token, row.thread)
            if current is not None:
                value = current
        sessions[key] = first_kind, value, live or row.live
    lines = [f"Codex sessions: {len(sessions)}"]
    if legacy:
        lines.append("Session tracking predates some task history; older sessions may be missing.")
    for index, (kind, value, live) in enumerate(sessions.values(), 1):
        occupancy = f"{value}% context occupied" if value is not None else "context occupancy unavailable"
        lines.append(f"Session {index} ({kind}): {occupancy} · {'In progress' if live else 'Not running'}")
    return lines


def pages(task_id, totals, lines, limit):
    parts = [totals + "\n"]
    heading = f"Task #{task_id} usage · Session details continued"
    for line in lines:
        if len(f"{parts[-1]}\n{line}".encode("utf-16-le")) > limit * 2:
            parts.append(heading)
        parts[-1] += "\n" + line
    return parts
