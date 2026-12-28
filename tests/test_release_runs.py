import asyncio
import sqlite3

import pytest

from harn import release_runs as journal
from harn import rollback_runs
from harn.git_urls import Repository
from harn.intake import IncomingMessage
from tests.test_publication import Remotes, verified
from tests.test_recording import TOPIC
from tests.test_releases import A, B, release

pytestmark = pytest.mark.asyncio
actor = IncomingMessage(500, -42, TOPIC, 7, "")


async def publish(settings, store, tmp_path):
    await verified(settings, store, tmp_path)
    await Remotes().run(store)
    async with store.engine.connect() as conn:
        return await journal.published(conn, 3)


async def test_upgrade(store, settings, tmp_path, open_store, db_path):
    rows = await publish(settings, store, tmp_path)
    assert journal.progress(rows) == "Release progress: 0/2"
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        for table in ("publication_events", "draft_events", "artifact_events"):
            db.execute(f"ALTER TABLE {table} DROP COLUMN markup")
        db.execute("ALTER TABLE rollbacks DROP COLUMN service")
        db.execute("ALTER TABLE rollbacks DROP COLUMN environment")
        db.execute("DROP TABLE service_claims")
        for table in ("rebase_checks", "rebase_turns", "rebases"):
            db.execute(f"DROP TABLE {table}")
        for i, state in enumerate(("pending", "running", "unknown", "dispatching")):
            db.execute("INSERT INTO rollbacks VALUES (?,-42,10,7,'app',?,'1',?,'1','success',?,?,NULL,NULL,NULL,NULL)",
                       (str(i), f"https://github.com/team/app{i}", A, B, state))
    for _ in range(2):
        store = await open_store()
        async with store.engine.connect() as conn:
            assert await journal.published(conn, 3) == rows
            for table in ("publication_events", "draft_events", "artifact_events"):
                await conn.exec_driver_sql(f"SELECT markup FROM {table} LIMIT 1")
            assert [await journal.generation(conn, f"github.com/team/app{i}/staging")
                    for i in range(4)] == [0, None, None, None]
        await store.engine.dispose()
    async with store.engine.begin() as conn:
        for query in ("UPDATE publications SET phase='creating'", "DELETE FROM publications",
                      "UPDATE verification_runs SET exit_code=1", "UPDATE tasks SET state='FAILED'"):
            transaction = await conn.begin_nested()
            await conn.exec_driver_sql(query)
            assert not await journal.published(conn, 3)
            await transaction.rollback()
            assert await journal.published(conn, 3) == rows


async def test_shared_claim(store, settings, tmp_path, open_store):
    p, other = await publish(settings, store, tmp_path)
    data = dict(action="merge", candidate=None, merge=None)
    tokens = [await journal.preview(store, actor, p, 0, dict(data, action=action, master=A, head=p.sha))
              for action in ("merge", "rebase", "update")]
    rollback = await rollback_runs.propose(store, actor, "alias", Repository.parse("git@github.com:Example/API.git"),
                                           release(2, A), release(2, A), B)
    results = await asyncio.gather(*(journal.consume(store, actor, token, True) for token in tokens),
                                   rollback_runs.claim(store, rollback, "dispatching"))
    assert sum(map(bool, results)) == 1
    store = await open_store()
    async with store.engine.connect() as conn:
        assert await journal.generation(conn, journal.service(p.repository)) is None
    assert await journal.consume(store, actor, await journal.preview(store, actor, other, 0, data), True)
    for token in tokens:
        assert not await journal.consume(store, actor, token, True)
    assert not await rollback_runs.claim(store, rollback, "dispatching")


async def test_verified_chain(store, settings, tmp_path, open_store):
    p, other = await publish(settings, store, tmp_path)
    original = p.sha
    for i, candidate in enumerate(("a"*40, "b"*40, "c"*40)):
        data = dict(action="rebase", head=p.sha, master="d"*40, task=3, alias=p.alias,
                    repository=p.repository, source=p.source, number=p.pr_number, url=p.pr_url, approval=p.approval)
        key = await journal.preview(store, actor, p, i, data)
        assert await journal.consume(store, actor, key, True)
        async with store.engine.begin() as conn:
            await conn.exec_driver_sql("""
                UPDATE rebases SET candidate=?,remote_tip=?,pr_tip=?,phase=?,confirmed=? WHERE token=?
            """, (candidate, candidate, candidate, "FAILED" if i==2 else "DONE", i!=2, key))
            await conn.exec_driver_sql("""
                INSERT INTO rebase_checks(run_id,token,sha,image,command,state,exit_code,cleaned)
                VALUES (?,?,?,'image','command',?,?,1)
            """, (key, key, candidate, "failed" if i==2 else "passed", int(i==2)))
            await journal.free(conn,key)
            p, second = await journal.published(conn,3)
            assert p.original == original and not p.broken and second == other
            assert p.sha == ("a" if i==0 else "b")*40
    key = await journal.preview(store, actor, other, 0, dict(action="merge", candidate=None, merge=None))
    assert await journal.consume(store, actor, key, True)
    store = await open_store()
    assert (await journal.active(store, -42))[0].token == key
    async with store.engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE rebase_checks SET exit_code=1")
        first, second = await journal.published(conn,3)
        assert first.broken and not second.broken and journal.progress([first,second]).endswith("0/2")


async def test_upgrade_with_active_release(store, settings, tmp_path, open_store, db_path):
    p, other = await publish(settings, store, tmp_path)
    data = dict(action="merge", candidate=None, merge=None)
    key = await journal.preview(store, actor, p, 0, data)
    pending = await journal.preview(store, actor, other, 0, data)
    assert await journal.consume(store, actor, key, True)
    await store.engine.dispose()
    with sqlite3.connect(db_path) as db:
        db.execute("DROP TABLE release_clicks")
        db.execute("DROP TABLE release_messages")
    for _ in range(2):
        store = await open_store()
        assert (await journal.pending(store, actor, pending)).alias == other.alias
        assert (await journal.active(store, -42))[0].token == key
        async with store.engine.connect() as conn:
            assert len(await journal.published(conn, 3)) == 2
            assert await journal.generation(conn, journal.service(p.repository)) is None
            assert not (await conn.exec_driver_sql("SELECT * FROM release_clicks")).first()
