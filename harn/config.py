from json import JSONDecodeError, loads
from pathlib import Path
from typing import Annotated

from pydantic import (
    AnyUrl,
    BeforeValidator,
    Field,
    NegativeInt,
    PositiveInt,
    SecretStr,
    StringConstraints,
    UrlConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict, SettingsError

from .git_urls import credential_free_url


RepositoryUrl = Annotated[
    AnyUrl, UrlConstraints(allowed_schemes=["https", "ssh"], host_required=True)
]
ScpRepository = Annotated[
    str,
    StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*:[^\s:][^\s]*$"),
]


DEFAULT_DRAFT_MODEL = "gpt-5.5"
ModelId = Annotated[str, StringConstraints(pattern=r"^\S+$", max_length=200)]


def decode_models(value):
    if isinstance(value, str):
        if not value.strip():
            return None
        value = loads(value)
        if not isinstance(value, list):
            raise ValueError("Expected a JSON array of model IDs.")
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HARN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    github_token: SecretStr = SecretStr("")
    github_git_token_path: Path | None = None
    bitbucket_email: SecretStr = SecretStr("")
    bitbucket_api_token: SecretStr = SecretStr("")
    bot_token: Annotated[SecretStr, Field(min_length=1)]
    chat_id: NegativeInt
    allowed_user_ids: Annotated[frozenset[PositiveInt], Field(min_length=1)]
    meta_repo_url: Annotated[RepositoryUrl | ScpRepository, BeforeValidator(lambda url: credential_free_url(str(url)))]
    meta_repo_branch: str = ""
    workspace_root: Path = Path("/opt/agent-workspaces")
    host_workspace_root: Path | None = None
    worker_network: str = "harn_drafting"
    implementation_network: str = "harn_implementation"
    implementation_memory_mib: Annotated[int, Field(ge=6)] = 768
    verification_package_projects: frozenset[str] = frozenset()
    worker_image: str = "harn-drafting:local"
    model_proxy_url: str = "http://model-proxy:8080"
    draft_model: ModelId = DEFAULT_DRAFT_MODEL
    draft_models: Annotated[tuple[ModelId, ...] | None, NoDecode, BeforeValidator(decode_models)] = None
    database_path: Path = Path("data/orchestrator.db")

    @field_validator("github_git_token_path", mode="before")
    @classmethod
    def validate_git_token_path(cls, value):
        if value is None or value == "":
            return None
        if not Path(value).is_absolute():
            raise ValueError("Expected an absolute Git token file path.")
        return value

    @model_validator(mode="after")
    def validate_model_list(self):
        if self.draft_models is not None:
            if self.draft_model not in self.draft_models or len(set(self.draft_models)) != len(self.draft_models):
                raise ValueError("HARN_DRAFT_MODELS must list unique model IDs and include HARN_DRAFT_MODEL.")
        return self

    @property
    def available_models(self) -> tuple[str, ...]:
        return self.draft_models if self.draft_models is not None else (self.draft_model,)


_SETTING_HINTS = {
    "allowed_user_ids": "Set at least one Telegram user ID in .env, for example [123456789].",
    "github_token": "Set the GitHub API token or leave it empty.",
    "github_git_token_path": "Set the absolute path to the GitHub Git token file or leave it empty.",
    "bitbucket_email": "Set the Atlassian account email or leave it empty.",
    "bitbucket_api_token": "Set the Bitbucket Git and API token or leave it empty.",
    "bot_token": "Set the Telegram bot token from @BotFather in .env.",
    "chat_id": "Set the forum group's negative numeric chat ID in .env.",
    "meta_repo_url": "Set the meta-repository's HTTPS or SSH URL in .env.",
    "meta_repo_branch": "Set a Git branch name or leave it blank for the remote HEAD.",
    "workspace_root": "Set a writable directory for task workspaces in .env.",
    "implementation_memory_mib": "Set a worker memory limit in MiB, at least 6.",
    "verification_package_projects": "Set HARN_VERIFICATION_PACKAGE_PROJECTS to a JSON array of trusted project aliases.",
    "draft_model": "Set a model ID enabled for the deployment project.",
    "draft_models": "Set a JSON array of unique model IDs containing HARN_DRAFT_MODEL, or leave it blank.",
    "database_path": "Set the path to the SQLite database file in .env.",
}


def settings_error_message(error: Exception) -> str:
    if isinstance(error, ValidationError):
        issue = error.errors(include_input=False, include_context=False, include_url=False)[0]
        field = issue["loc"][0] if issue["loc"] else "draft_models"
    elif isinstance(error, SettingsError) and isinstance(error.__cause__, JSONDecodeError):
        # The models field handles its own JSON decoding for the optional Compose value.
        field = "allowed_user_ids"
    else:
        return "Could not read settings. Check that .env is readable and uses UTF-8."

    return f"Invalid setting HARN_{field.upper()}. {_SETTING_HINTS[field]}"
