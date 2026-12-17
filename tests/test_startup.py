import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("setting", "value", "hint"),
    [
        ("HARN_ALLOWED_USER_IDS", "[]", "например [123456789]"),
        ("HARN_ALLOWED_USER_IDS", "[invalid-json", "например [123456789]"),
        ("HARN_ALLOWED_USER_IDS", "[0]", "например [123456789]"),
        ("HARN_CHAT_ID", None, "отрицательный числовой ID форум-группы"),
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
    assert message.startswith(f"Ошибка настройки {setting}.")
    assert hint in message
    assert "Traceback" not in message
    assert token not in message
    assert not (tmp_path / "data").exists()
