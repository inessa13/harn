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
        db.execute("ALTER TABLE publication_events DROP COLUMN markup")
        db.execute("ALTER TABLE rollbacks DROP COLUMN service")
        db.execute("DROP TABLE service_claims")
        for i, state in enumerate(("pending", "running", "unknown", "dispatching")):
            db.execute("INSERT INTO rollbacks VALUES (?,-42,10,7,'app',?,'1',?,'1','success',?,?,NULL,NULL,NULL,NULL)",
                       (str(i), f"https://github.com/team/app{i}", A, B, state))
    for _ in range(2):
        store = await open_store()
        async with store.engine.connect() as conn:
            assert await journal.published(conn, 3) == rows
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
    tokens = [await journal.preview(store, actor, p, 0, data) for _ in range(2)]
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
