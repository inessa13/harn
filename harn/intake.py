from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class IncomingMessage:
    update_id: int
    chat_id: int
    thread_id: int | None
    user_id: int | None
    text: str

    def is_allowed(self, chat_id: int, allowed_users: frozenset[int]) -> bool:
        return (
            self.chat_id == chat_id
            and self.thread_id is not None
            and self.thread_id > 1
            and self.user_id in allowed_users
        )


class InvalidRequest(ValueError):
    pass


@dataclass(frozen=True)
class TaskRequest:
    aliases: tuple[str, ...]
    description: str

    @classmethod
    def parse(cls, text: str) -> TaskRequest:
        header, _, description = text.partition("\n")
        if not header.startswith("repos:"):
            raise InvalidRequest("Укажите в первой строке repos: и алиасы проектов через запятую.")
        aliases = [item.strip() for item in header.removeprefix("repos:").split(",")]
        if not all(aliases):
            raise InvalidRequest("Укажите алиас каждого проекта после repos:.")
        if not description.strip():
            raise InvalidRequest("Добавьте описание задачи со второй строки.")
        return cls(tuple(dict.fromkeys(aliases)), description)

    def projects(self, catalog: dict[str, dict]) -> dict[str, str]:
        selected = {}
        for alias in self.aliases:
            if alias not in catalog:
                raise InvalidRequest(f"Неизвестный алиас «{alias}».")
            url = catalog[alias].get("url")
            if not isinstance(url, str) or not url.strip():
                raise InvalidRequest(f"Для алиаса «{alias}» не задан URL.")
            selected[alias] = url.strip()
        return selected
