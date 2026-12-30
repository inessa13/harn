import logging
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from harn import __main__ as startup


STARTUP_MESSAGE = "harn started. Starting Telegram polling."


@pytest.fixture
def startup_env(monkeypatch, db_path):
    monkeypatch.setenv("HARN_BOT_TOKEN", "123:offline")
    monkeypatch.setenv("HARN_ALLOWED_USER_IDS", "[7]")
    monkeypatch.setenv("HARN_CHAT_ID", "-42")
    monkeypatch.setenv("HARN_META_REPO_URL", "https://example.org/meta")
    monkeypatch.setenv("HARN_DATABASE_PATH", str(db_path))
    monkeypatch.setattr(startup, "run_cleanups", AsyncMock())
    monkeypatch.setattr(startup, "run_artifact_deletions", AsyncMock())
    monkeypatch.setattr(startup, "run_rebases", AsyncMock())
    monkeypatch.setattr(startup, "run_releases", AsyncMock())
    monkeypatch.setattr(startup, "run_rollbacks", AsyncMock())
    monkeypatch.setattr(startup, "register_menu", AsyncMock())
    monkeypatch.setattr(startup, "run_preparations", AsyncMock())
    monkeypatch.setattr(startup, "run_recordings", AsyncMock())
    monkeypatch.setattr(startup, "run_drafting", AsyncMock())
    monkeypatch.setattr(startup, "run_verification", AsyncMock())
    monkeypatch.setattr(startup, "run_publications", AsyncMock())
    monkeypatch.setattr(startup, "poll_updates", AsyncMock())
    monkeypatch.setattr(startup, "run_opening_intake", AsyncMock())
    monkeypatch.setattr(startup, "deliver_replies", AsyncMock())
    monkeypatch.setattr(startup, "run_title_sync", AsyncMock())


@pytest.mark.asyncio
async def test_successful_startup_logs_once(startup_env, caplog):
    with caplog.at_level(logging.INFO):
        await startup.main()

    startup.run_cleanups.assert_awaited_once()
    startup.run_artifact_deletions.assert_awaited_once()
    startup.run_rollbacks.assert_awaited_once()
    startup.run_rebases.assert_awaited_once()
    startup.run_releases.assert_awaited_once()
    startup.register_menu.assert_awaited_once()
    startup.poll_updates.assert_awaited_once()
    startup.run_opening_intake.assert_awaited_once()
    startup.run_preparations.assert_awaited_once()
    startup.run_recordings.assert_awaited_once()
    startup.run_drafting.assert_awaited_once()
    startup.run_verification.assert_awaited_once()
    startup.run_publications.assert_awaited_once()
    startup.deliver_replies.assert_awaited_once()
    startup.run_title_sync.assert_awaited_once()
    levels = [record.levelno for record in caplog.records if record.getMessage() == STARTUP_MESSAGE]
    assert levels == [logging.INFO]
    bot = startup.poll_updates.await_args.args[0]
    text = "Read https://example.org/guide"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Guide", url="https://example.org/guide")]])
    for method in (SendMessage(chat_id=-42, text=text, reply_markup=keyboard),
                   EditMessageText(chat_id=-42, message_id=800, text=text, reply_markup=keyboard)):
        encoded = bot.session.prepare_value(method.link_preview_options, bot=bot, files={})
        assert encoded == '{"is_disabled": true}'
        assert method.text == text and method.reply_markup == keyboard


@pytest.mark.asyncio
async def test_database_init_failure_skips_startup_log(startup_env, db_path, caplog):
    db_path.parent.touch()  # A file blocks creation of the database directory.
    with caplog.at_level(logging.INFO), pytest.raises(FileExistsError):
        await startup.main()

    assert STARTUP_MESSAGE not in caplog.messages


@pytest.mark.parametrize(
    ("setting", "value", "hint"),
    [
        ("HARN_ALLOWED_USER_IDS", "[]", "for example [123456789]"),
        ("HARN_ALLOWED_USER_IDS", "[invalid-json", "for example [123456789]"),
        ("HARN_ALLOWED_USER_IDS", "[0]", "for example [123456789]"),
        ("HARN_CHAT_ID", None, "negative numeric chat ID"),
    ],
)
def test_invalid_startup_settings(tmp_path, setting, value, hint):
    token = "secret-test-token"
    env = {key: val for key, val in os.environ.items() if not key.startswith("HARN_")}
    env.update(
        PYTHONPATH=str(Path(__file__).resolve().parents[1]),
        HARN_ALLOWED_USER_IDS="[7]",
        HARN_CHAT_ID="-42",
        HARN_BOT_TOKEN=token,
        HARN_META_REPO_URL="https://example.org/meta",
    )
    del env[setting]
    if value is not None:
        (tmp_path / ".env").write_text(f"{setting}={value}\n", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "harn"], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    [message] = result.stderr.splitlines()
    assert message.startswith(f"Invalid setting {setting}.")
    assert hint in message
    assert "Traceback" not in message
    assert token not in message
    assert not (tmp_path / "data").exists()
