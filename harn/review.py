"""Render saved revisions for Telegram."""

import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .commands import TEXT_LIMIT
from .revisions import RevisionError, snapshot_files


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def heading(revision) -> str:
    return f"Task #{revision.task_id} · revision v{revision.revision}"


def read_button(revision) -> InlineKeyboardButton:
    return button(f"Read v{revision.revision}", f"read:{revision.approval_key}")


def shorten(text: str, limit: int) -> str:
    encoded = text.encode("utf-16-le")
    if len(encoded) <= limit * 2:
        return text
    return encoded[:(limit - 1) * 2].decode("utf-16-le", errors="ignore") + "…"


def card(revision) -> tuple[str, InlineKeyboardMarkup | None]:
    text = f"{heading(revision)}\nSHA-256: {revision.sha256}"
    try:
        files = snapshot_files(revision.archive, revision.sha256)
    except RevisionError as exc:
        return f"{text}\n\n{exc} Send feedback in this topic to request a new revision.", None
    unreadable = [path for path, contents in files.items() if contents is None]
    buttons = [read_button(revision)] if getattr(revision, "readable", True) else []
    if revision.pending and not unreadable:
        buttons.append(button(f"Approve v{revision.revision}", f"approve:{revision.approval_key}"))
    if unreadable:
        notice = f"\n\nUnreadable as UTF-8:\n" + "\n".join(unreadable)
        text += shorten(notice, 3650)
        text += "\n\nOpen Files to see their paths. Send feedback in this topic to request edits."
    return text, InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None


def paginate(contents: str, budget: int) -> list[str]:
    """Keep paragraphs whole when possible, with lossless fallback splits."""
    paragraphs = re.split(r"(\r?\n[ \t]*\r?\n(?:[ \t]*\r?\n)*)", contents)
    pages = []
    current = ""
    def units(value):
        return len(value.encode("utf-16-le")) // 2
    for paragraph in filter(None, paragraphs):
        if current and units(current + paragraph) > budget:
            pages.append(current)
            current = ""
        while units(paragraph) > budget:
            used = 0
            end = 0
            last_space = 0
            for index, char in enumerate(paragraph):
                size = 2 if ord(char) > 0xffff else 1
                if used + size > budget:
                    break
                used += size
                end = index + 1
                if char.isspace():
                    last_space = end
            cut = last_space or end
            pages.append(paragraph[:cut])
            paragraph = paragraph[cut:]
        current += paragraph
    if current or not pages:
        pages.append(current)
    return pages


def reader(revision, file_index: int, page: int, *, compact: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    files = snapshot_files(revision.archive, revision.sha256)
    paths = list(files)
    file_pages = [[]]
    used = 0
    for index, (path, contents) in enumerate(files.items()):
        line = f"{index + 1}. {path}" + (" (unreadable)" if contents is None else "")
        line = shorten(line, TEXT_LIMIT - 150)
        size = len(line.encode("utf-16-le")) // 2 + 1
        if len(file_pages[-1]) == 8 or used + size > TEXT_LIMIT - 120:
            file_pages.append([])
            used = 0
        file_pages[-1].append((index, line))
        used += size

    def action(label: str, index: int, position: int, *, shortcut: bool = False) -> InlineKeyboardButton:
        suffix = ":c" if shortcut else ""
        return button(label, f"view:{revision.approval_key}:{index}:{position}{suffix}")

    rows = []
    if file_index == -2 and page == 0:
        text, count = "Choose a file", 1
        rows.append([action(label, paths.index(path), 0, shortcut=True) for label, path in
                     (("Proposal", "proposal.md"), ("Design", "design.md"), ("Tasks", "tasks.md")) if path in files])
        rows = [row for row in rows if row]
        rows.append([action("More", -1, 0)])
    elif file_index == -1 and 0 <= page < len(file_pages):
        entries = file_pages[page]
        count = len(file_pages)
        text = "Files" + ("\n" + "\n".join(line for _, line in entries) if entries else "\nNo files.")
        rows.extend([action(shorten(f"{index + 1}. {paths[index]}", 55), index, 0)] for index, _ in entries)
        rows.append([action("Review menu", -2, 0)])
        if revision.previous_key:
            rows.append([button("Previous revision", f"view:{revision.previous_key}:-1:0")])
    elif 0 <= file_index < len(paths):
        path = paths[file_index]
        contents = files[path]
        if contents is None:
            contents = "This file is unreadable as UTF-8."
        elif not contents:
            contents = "This file is empty."
        # Reserve space for heading, page counters and the displayed path.
        path_text = shorten(path, 650)
        budget = TEXT_LIMIT - len((heading(revision) + " · 999999/999999\n\n" + path_text + "\n\n").encode("utf-16-le")) // 2
        pages = paginate(contents, budget)
        count = len(pages)
        if not 0 <= page < count:
            raise RevisionError("This review page is unavailable.")
        text = path_text + "\n\n" + pages[page]
        list_page = next(i for i, entries in enumerate(file_pages) if any(index == file_index for index, _ in entries))
        rows.append([action("Files", -2, 0) if compact else action("Files", -1, list_page)])
    else:
        raise RevisionError("This review page is unavailable.")

    navigation = []
    if page:
        navigation.append(action("Previous", file_index, page - 1, shortcut=compact))
    if page + 1 < count:
        navigation.append(action("Next", file_index, page + 1, shortcut=compact))
    if navigation:
        rows.insert(0, navigation)
    rows.append([button("Cancel", "reader:cancel")])
    text = f"{heading(revision)} · {page + 1}/{count}\n\n{text}"
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
