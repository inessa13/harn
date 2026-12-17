from contextlib import AsyncExitStack

import pytest
import pytest_asyncio

from harn.storage import Store


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "data" / "harn.db"


@pytest_asyncio.fixture
async def open_store(db_path):
    async with AsyncExitStack() as cleanup:
        async def open_database():
            store = await Store.open(db_path)
            cleanup.push_async_callback(store.engine.dispose)
            return store

        yield open_database


@pytest_asyncio.fixture
async def store(open_store):
    return await open_store()
