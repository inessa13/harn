from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio
from aiogram import Bot

from harn.config import Settings
from harn.storage import Store
from tests.fixtures import CATALOG, event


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


@pytest.fixture
def settings(db_path):
    return Settings(
        _env_file=None,
        bot_token="test",
        chat_id=-42,
        allowed_user_ids=[7],
        meta_repo_url="https://github.com/example/meta",
        database_path=db_path,
    )


@pytest.fixture
def bot():
    bot = Mock(spec=Bot)
    bot.id = 123
    bot.me.return_value = SimpleNamespace(username="HarnBot")
    bot.get_chat_member.return_value = SimpleNamespace(status="administrator", can_delete_messages=True)
    bot.send_message.return_value = event(800).message
    bot.send_document.return_value = event(801).message
    return bot


@pytest.fixture
def catalog(monkeypatch):
    loader = Mock(return_value=CATALOG)
    monkeypatch.setattr("harn.telegram.load_catalog", loader)
    return loader


@pytest.fixture
def draft_meta(settings, tmp_path, monkeypatch):
    """An isolated default branch for tests that launch or adopt drafts."""
    from tests.test_recording import commit, git

    repo = tmp_path / "draft-meta"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "README.md", b"Empty canonical base\n")
    settings.workspace_root = tmp_path / "workspaces"
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{repo.as_uri()}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(settings.meta_repo_url))
    return repo
