import subprocess
from dataclasses import replace

import pytest
from pydantic import ValidationError

from harn.catalog import CatalogUnavailable, load_catalog
from harn.config import Settings
from harn.intake import IncomingMessage


def test_deployment_settings_and_access(monkeypatch):
    monkeypatch.setenv("HARN_CHAT_ID", "-42")
    monkeypatch.setenv("HARN_ALLOWED_USER_IDS", "[7, 9]")
    monkeypatch.setenv("HARN_BOT_TOKEN", "test")
    monkeypatch.setenv("HARN_META_REPO_URL", "https://example.org/meta")
    settings = Settings(_env_file=None)
    message = IncomingMessage(1, -42, 10, 7, "repos: api\nЗадача")
    assert message.is_allowed(settings.chat_id, settings.allowed_user_ids)
    for fields in (
        {"chat_id": -43},
        {"thread_id": None},
        {"thread_id": 1},
        {"user_id": 8},
        {"user_id": None},
    ):
        assert not replace(message, **fields).is_allowed(settings.chat_id, settings.allowed_user_ids)


def test_reads_committed_catalog_from_repository(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    with pytest.raises(CatalogUnavailable):
        load_catalog(tmp_path.as_uri())

    catalog_file = tmp_path / "projects.toml"
    catalog_file.write_text('[projects]\napi = { url = "https://github.com/test/api" }\nui = {}\n')
    subprocess.run(["git", "add", "projects.toml"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "catalog"],
        cwd=tmp_path,
        check=True,
    )
    catalog_file.unlink()
    assert load_catalog(tmp_path.as_uri()) == {
        "api": {"url": "https://github.com/test/api"},
        "ui": {},
    }


@pytest.mark.parametrize(
    "url",
    [
        "https://bitbucket.org/example/meta.git",
        "ssh://git@example.org:2222/team/meta.git",
        "git@example.org:team/meta.git",
    ],
)
def test_git_repository_transports(url):
    settings = Settings(
        _env_file=None, chat_id=-42, allowed_user_ids=[7], bot_token="test", meta_repo_url=url
    )
    assert str(settings.meta_repo_url) == url


@pytest.mark.parametrize("url", ["http://example.org/meta", "file:///tmp/meta", "/tmp/meta"])
def test_rejects_unsupported_repository_transports(url):
    with pytest.raises(ValidationError, match="meta_repo_url"):
        Settings(
            _env_file=None, chat_id=-42, allowed_user_ids=[7], bot_token="test", meta_repo_url=url
        )
