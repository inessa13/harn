from __future__ import annotations

from dataclasses import dataclass

from .catalog import project_url


@dataclass(frozen=True)
class IncomingMessage:
    update_id: int
    chat_id: int
    thread_id: int | None
    user_id: int | None
    text: str

    def is_allowed(self, chat_id: int, allowed_users: frozenset[int]) -> bool:
        return self.access_denial_reason(chat_id, allowed_users) is None

    def access_denial_reason(
        self, chat_id: int, allowed_users: frozenset[int], *, allow_general: bool = False
    ) -> str | None:
        if self.chat_id != chat_id:
            return "chat ID does not match HARN_CHAT_ID"
        if not allow_general and (self.thread_id is None or self.thread_id <= 1):
            return "outside a dedicated forum topic"
        if self.user_id not in allowed_users:
            return "user is not in HARN_ALLOWED_USER_IDS"
        return None


class InvalidRequest(ValueError):
    def __init__(self, message: str, *, log_reason: str) -> None:
        super().__init__(message)
        self.log_reason = log_reason


REPOS_HEADER = "repos:"


def has_repos_header(text: str) -> bool:
    return text[:len(REPOS_HEADER)].lower() == REPOS_HEADER


@dataclass(frozen=True)
class TaskRequest:
    aliases: tuple[str, ...]
    description: str

    @classmethod
    def parse(cls, text: str) -> TaskRequest:
        header, newline, body = text.partition("\n")
        legacy = has_repos_header(header)
        if legacy:
            header = header[len(REPOS_HEADER):]
        aliases_text, colon, inline = header.partition(":")
        if not (legacy or colon or newline):
            raise InvalidRequest(
                "Enter project aliases followed by a description, for example 'api: Verify the API response'.",
                log_reason="missing alias or description separator",
            )
        aliases = [item.strip() for item in aliases_text.split(",")]
        description = (inline.lstrip() + (newline + body if newline else "")).lstrip("\n") if colon else body
        if not all(aliases):
            raise InvalidRequest("Enter a project alias before the description and after each comma.", log_reason="empty project alias")
        if not description.strip():
            raise InvalidRequest("Add a task description after a colon or on the next line.", log_reason="missing task description")
        return cls(tuple(dict.fromkeys(aliases)), description)

    def projects(self, catalog: dict[str, dict]) -> dict[str, str]:
        selected = {}
        for alias in self.aliases:
            if alias not in catalog:
                raise InvalidRequest(f"Unknown project alias '{alias}'.", log_reason="unknown project alias")
            url = project_url(catalog[alias])
            if url is None:
                raise InvalidRequest(f"Project '{alias}' has no URL.", log_reason="project has no URL")
            selected[alias] = url
        return selected
