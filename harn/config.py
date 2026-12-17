from json import JSONDecodeError
from pathlib import Path
from typing import Annotated

from pydantic import (
    AnyUrl,
    Field,
    NegativeInt,
    PositiveInt,
    SecretStr,
    StringConstraints,
    UrlConstraints,
    ValidationError,
)
from pydantic_settings import BaseSettings, SettingsConfigDict, SettingsError


RepositoryUrl = Annotated[
    AnyUrl, UrlConstraints(allowed_schemes=["https", "ssh"], host_required=True)
]
ScpRepository = Annotated[
    str,
    StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*:[^\s:][^\s]*$"),
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HARN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    bot_token: Annotated[SecretStr, Field(min_length=1)]
    chat_id: NegativeInt
    allowed_user_ids: Annotated[frozenset[PositiveInt], Field(min_length=1)]
    meta_repo_url: RepositoryUrl | ScpRepository
    database_path: Path = Path("data/orchestrator.db")


_SETTING_HINTS = {
    "allowed_user_ids": "Укажите хотя бы один личный Telegram ID в .env, например [123456789].",
    "bot_token": "Укажите в .env токен Telegram-бота от @BotFather.",
    "chat_id": "Укажите в .env отрицательный числовой ID форум-группы.",
    "meta_repo_url": "Укажите в .env HTTPS- или SSH-адрес метарепозитория.",
    "database_path": "Укажите в .env путь к файлу SQLite.",
}


def settings_error_message(error: Exception) -> str:
    if isinstance(error, ValidationError):
        issue = error.errors(include_input=False, include_context=False, include_url=False)[0]
        field = issue["loc"][0]
    elif isinstance(error, SettingsError) and isinstance(error.__cause__, JSONDecodeError):
        # Единственная настройка, которую источник окружения декодирует как JSON.
        field = "allowed_user_ids"
    else:
        return "Ошибка чтения настроек. Проверьте доступ к .env и кодировку UTF-8."

    return f"Ошибка настройки HARN_{field.upper()}. {_SETTING_HINTS[field]}"
