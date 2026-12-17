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
)
from pydantic_settings import BaseSettings, SettingsConfigDict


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
