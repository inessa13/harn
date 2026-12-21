from dataclasses import replace

import pytest
from pydantic import ValidationError

from harn.config import Settings
from harn.intake import IncomingMessage


def test_deployment_settings_and_access(monkeypatch):
    monkeypatch.setenv("HARN_CHAT_ID", "-42")
    monkeypatch.setenv("HARN_ALLOWED_USER_IDS", "[7, 9]")
    monkeypatch.setenv("HARN_BOT_TOKEN", "test")
    monkeypatch.setenv("HARN_META_REPO_URL", "https://example.org/meta")
    settings = Settings(_env_file=None)
    message = IncomingMessage(1, -42, 10, 7, "repos: api\nTask")
    assert message.is_allowed(settings.chat_id, settings.allowed_user_ids)
    for fields in (
        {"chat_id": -43},
        {"thread_id": None},
        {"thread_id": 1},
        {"user_id": 8},
        {"user_id": None},
    ):
        assert not replace(message, **fields).is_allowed(settings.chat_id, settings.allowed_user_ids)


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


@pytest.mark.parametrize("url", [
    "https://private-marker@github.com/team/meta",
    "https://github.com/team/meta?token=private-marker",
    "ssh://git:private-marker@bitbucket.org/team/meta",
])
def test_url_credentials_never_enter_settings_or_task_replies(url):
    from harn.catalog import project_url
    from harn.commands import repository_details

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, chat_id=-42, allowed_user_ids=[7], bot_token="test", meta_repo_url=url)
    assert "private-marker" not in str(error.value)
    assert project_url({"url": url}) is None
    assert "private-marker" not in repository_details({"project": {"url": url}})
