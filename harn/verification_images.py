"""Local verification image journal, build recovery and bounded retention."""

import asyncio
import json
import os
import re
import shutil
import sys
from time import time

from docker.errors import APIError, ImageNotFound

from . import release_progress
from .status import working
from .verification_profiles import (
    DependencyError, ImageError, build_context, candidate_file, image_key, load_profile,
)

OWNER = "harn.verification.image"
KEY = "harn.verification.key"
PROJECT = "harn.verification.project"
MIN_FREE = 3 * 1024**3


async def migrate(conn):
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS verification_profiles (
            task_id INTEGER NOT NULL, alias TEXT NOT NULL, snapshot TEXT NOT NULL,
            PRIMARY KEY(task_id, alias),
            FOREIGN KEY(task_id, alias) REFERENCES project_bases(task_id, alias)
        )
    """)
    # Both verification_runs and rebase_checks allocate unique UUIDs.
    await conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS verification_environments (
            run_id TEXT PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id),
            alias TEXT NOT NULL, phase TEXT NOT NULL, started REAL NOT NULL,
            image_key TEXT, cache TEXT, build_started REAL, ready REAL, image_id TEXT,
            size INTEGER, test_seconds REAL, finished REAL, failure_kind TEXT
        )
    """)


async def record_result(conn, check, failure, seconds):
    await conn.exec_driver_sql("""
        UPDATE verification_environments SET phase=?, finished=?, failure_kind=?, test_seconds=?
        WHERE run_id=?
    """, ("failed" if failure else "passed", time(), failure, seconds, check.run_id))


def describe(row):
    lines = []
    if row.image_key:
        lines.append(f"Image: harn-verify-{row.alias}:{row.image_key[:8]}")
    if row.cache:
        lines.append(f"Cache: {row.cache}")
    end = row.ready or row.finished or time()
    lines.append(f"Environment preparation: {max(0, end - row.started):.1f}s")
    if row.build_started:
        size = f" · {row.size / 1024**2:.1f} MiB" if row.size else ""
        lines.append(f"Build: {max(0, end - row.build_started):.1f}s{size}")
    if row.test_seconds is not None:
        lines.append(f"Tests: {row.test_seconds:.1f}s")
    lines.append(f"Result: {row.phase.upper()}")
    return "\n".join(lines)


async def details(conn, implementation):
    rows = await conn.exec_driver_sql("""
        SELECT e.*, r.alias AS rebased FROM verification_environments e
        LEFT JOIN verification_runs v USING(run_id)
        LEFT JOIN rebase_checks c USING(run_id)
        LEFT JOIN rebases r ON r.token=c.token
        WHERE v.implementation_id=? OR r.implementation=? ORDER BY e.rowid
    """, (implementation, implementation))
    return {(row.alias, bool(row.rebased)): describe(row) for row in rows}


def lookup(client, tag, labels):
    try:
        image = client.images.get(tag)
    except ImageNotFound:
        return None
    if any(image.labels.get(k) != v for k, v in labels.items()):
        raise ImageError("Verification image ownership mismatch.")
    return image


def evict(client, path, history, before_build):
    """Only the scheduler calls this while holding the host verification lock."""
    images = client.images.list(filters={"label": f"{OWNER}=1"})
    usage = {row.image_key: row for row in history}
    available = {image.labels.get(KEY) for image in images}
    keep = set()
    recent = {}
    for row in history:
        if row.protected:
            keep.add(row.image_key)
        if row.success and row.image_key in available:
            recent.setdefault(row.alias, []).append(row.image_key)
    retained = {key for keys in recent.values() for key in keys[:2]}

    def low():
        return before_build and shutil.disk_usage(path).free < MIN_FREE

    def age(image):
        row = usage.get(image.labels.get(KEY))
        return row.last_used if row else 0

    for image in sorted(images, key=age):
        key, alias = image.labels.get(KEY, ""), image.labels.get(PROJECT)
        if (image.labels.get(OWNER) != "1" or not alias or not re.fullmatch("[a-f0-9]{64}", key)
                or key not in usage or usage[key].alias != alias
                or image.tags != [f"harn-verify-{alias}:{key}"] or key in keep
                or (key in retained and not low())):
            continue
        try:
            # Let Docker release unreferenced intermediate layers of this build.
            client.images.remove(image.id, force=False)
        except APIError as exc:
            if exc.status_code not in (404, 409):
                raise
    if low():
        raise ImageError("Insufficient Docker space after cache cleanup. At least 3 GiB free is required.")


async def maintain(queue, runtime, *, before_build=False):
    async with queue.engine.connect() as conn:
        rows = (await conn.exec_driver_sql("""
            SELECT e.alias, e.image_key, max(e.rowid) AS last_used,
                   max(CASE WHEN e.phase='passed' THEN e.rowid END) AS success,
                   max(t.state NOT IN ('DONE','DECLINED') AND NOT t.complete
                       OR coalesce(v.cleaned,c.cleaned,1)=0) AS protected
            FROM verification_environments e JOIN task_topics t ON e.task_id=t.id
            LEFT JOIN verification_runs v USING(run_id)
            LEFT JOIN rebase_checks c USING(run_id)
            WHERE e.image_key IS NOT NULL GROUP BY e.alias,e.image_key ORDER BY success DESC
        """)).all()
    # Compose stores the journal in a local Docker volume on the staging Docker filesystem.
    await asyncio.to_thread(evict, runtime.client, runtime.settings.database_path.parent, rows, before_build)


async def build(context, tag, labels, options, memory, deadline, lock_fd):
    """A cancellable API client closes the Docker build stream even on a silent timeout."""
    remaining = deadline - time()
    if remaining <= 0:
        raise ImageError("Verification timed out before image build.")
    working(remaining)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "harn.verification_build", tag, json.dumps(labels), options,
        str(memory), str(remaining), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        # An orphaned client retains the slot until its build stream closes.
        pass_fds=() if lock_fd is None else (lock_fd,),
        env={key: value for key, value in os.environ.items() if key in ("PATH", "DOCKER_HOST")},
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(context.getvalue()), remaining)
    except TimeoutError:
        raise ImageError("Verification timed out building the image.") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode == 42:
        raise DependencyError("Candidate dependencies do not match the locked environment.")
    if process.returncode:
        if output == b"space":
            raise ImageError("Docker ran out of disk space building the verification image.")
        raise ImageError("Verification image build failed. Check Docker, package network access and disk space.")


def inputs(client, helper, check, profile, config):
    files = {name: candidate_file(helper, name) for name in config["inputs"]}
    info = client.version()
    key = image_key(check.alias, (info["Os"], info["Arch"]), profile, files)
    return key, files


async def resolve_image(queue, runtime, check, helper):
    """Persist intent before a build and its immutable result before container creation."""
    async with queue.engine.begin() as conn:
        await conn.exec_driver_sql("""
            INSERT OR IGNORE INTO verification_environments(run_id, task_id, alias, phase, started)
            VALUES (?, ?, ?, 'preparing', ?)
        """, (check.run_id, check.task_id, check.alias, time()))
        saved = (await conn.exec_driver_sql(
            "SELECT * FROM verification_environments WHERE run_id=?", (check.run_id,)
        )).one()
    if saved.image_id:
        return saved.image_id
    profile, config = load_profile(check.profile, check.image)
    key, files = await asyncio.to_thread(inputs, runtime.client, helper, check, profile, config)
    if saved.image_key and key != saved.image_key:
        raise ImageError("Verification inputs changed during preparation.")
    tag = f"harn-verify-{check.alias}:{key}"
    labels = {OWNER: "1", KEY: key, PROJECT: check.alias}
    image = await asyncio.to_thread(lookup, runtime.client, tag, labels)
    if not image:
        async with queue.engine.begin() as conn:
            await conn.exec_driver_sql("""
                UPDATE verification_environments SET phase='building', image_key=?, cache='MISS',
                    build_started=coalesce(build_started,?) WHERE run_id=?
            """, (key, time(), check.run_id))
            if check.rebase:
                await release_progress.refresh(conn, check.rebase)
        await maintain(queue, runtime, before_build=True)
        if not await queue.active(check):
            return None
        try:
            await build(build_context(profile, files), tag, labels, config.get("sync_options", ""),
                        runtime.settings.implementation_memory_mib, check.deadline, runtime.lock_fd)
        except OSError:
            raise ImageError("Cannot start the Docker image builder.") from None
        image = await asyncio.to_thread(lookup, runtime.client, tag, labels)
        if not image:
            raise ImageError("Docker did not retain the verification image.")
    async with queue.engine.begin() as conn:
        await conn.exec_driver_sql("""
            UPDATE verification_environments SET phase='ready', image_key=?, cache=coalesce(cache,'HIT'),
                ready=?, image_id=?, size=? WHERE run_id=?
        """, (key, time(), image.id, image.attrs["Size"], check.run_id))
        if check.rebase:
            await release_progress.refresh(conn, check.rebase)
    return image.id
