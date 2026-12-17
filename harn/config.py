from pathlib import Path
from typing import Annotated

from pydantic import Field, HttpUrl, NegativeInt, PositiveInt, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    meta_repo_url: HttpUrl
    database_path: Path = Path("data/orchestrator.db")

    @field_validator("meta_repo_url")
    @classmethod
    def check_repository_url(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme != "https":
            raise ValueError("Для метарепозитория требуется HTTPS-адрес")
        return value
