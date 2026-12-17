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
    meta_repo_branch: str = ""
    workspace_root: Path = Path("/opt/agent-workspaces")
    host_workspace_root: Path | None = None
    worker_network: str = "harn_drafting"
    worker_image: str = "harn-drafting:local"
    draft_model: str = "gpt-5.5"
    database_path: Path = Path("data/orchestrator.db")


_SETTING_HINTS = {
    "allowed_user_ids": "Set at least one Telegram user ID in .env, for example [123456789].",
    "bot_token": "Set the Telegram bot token from @BotFather in .env.",
    "chat_id": "Set the forum group's negative numeric chat ID in .env.",
    "meta_repo_url": "Set the meta-repository's HTTPS or SSH URL in .env.",
    "meta_repo_branch": "Set a Git branch name or leave it blank for the remote HEAD.",
    "workspace_root": "Set a writable directory for task workspaces in .env.",
    "database_path": "Set the path to the SQLite database file in .env.",
}


def settings_error_message(error: Exception) -> str:
    if isinstance(error, ValidationError):
        issue = error.errors(include_input=False, include_context=False, include_url=False)[0]
        field = issue["loc"][0]
    elif isinstance(error, SettingsError) and isinstance(error.__cause__, JSONDecodeError):
        # The environment settings source decodes only this field as JSON.
        field = "allowed_user_ids"
    else:
        return "Could not read settings. Check that .env is readable and uses UTF-8."

    return f"Invalid setting HARN_{field.upper()}. {_SETTING_HINTS[field]}"
