"""Render saved revisions for Telegram."""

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
        return f"{text}\n\n{exc} Reply to this card to request a new revision.", None
    unreadable = [path for path, contents in files.items() if contents is None]
    buttons = [read_button(revision)]
    if revision.pending and not unreadable:
        buttons.append(button(f"Approve v{revision.revision}", f"approve:{revision.approval_key}"))
    if unreadable:
        notice = f"\n\nUnreadable as UTF-8:\n" + "\n".join(unreadable)
        text += shorten(notice, 3650)
        text += "\n\nOpen Files to see their paths. Reply to this card to request edits."
    return text, InlineKeyboardMarkup(inline_keyboard=[buttons])


def reader(revision, file_index: int, page: int) -> tuple[str, InlineKeyboardMarkup]:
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

    def action(label: str, index: int, position: int) -> InlineKeyboardButton:
        return button(label, f"view:{revision.approval_key}:{index}:{position}")

    rows = []
    if file_index == -1 and 0 <= page < len(file_pages):
        entries = file_pages[page]
        count = len(file_pages)
        text = "Files" + ("\n" + "\n".join(line for _, line in entries) if entries else "\nNo files.")
        rows.extend([action(shorten(f"{index + 1}. {paths[index]}", 55), index, 0)] for index, _ in entries)
        if revision.previous_key:
            rows.append([button("Previous revision", f"view:{revision.previous_key}:-1:0")])
    elif 0 <= file_index < len(paths):
        path = paths[file_index]
        contents = files[path]
        if contents is None:
            contents = "This file is unreadable as UTF-8."
        elif not contents:
            contents = "This file is empty."
        # 1,600 Unicode code points fit with the header even if every character
        # uses two UTF-16 units. Slicing never splits a UTF-8 sequence.
        page_size = 1600
        count = (len(contents) + page_size - 1) // page_size
        if not 0 <= page < count:
            raise RevisionError("This review page is unavailable.")
        text = shorten(path, 650) + "\n\n" + contents[page * page_size:(page + 1) * page_size]
        list_page = next(i for i, entries in enumerate(file_pages) if any(index == file_index for index, _ in entries))
        rows.append([action("Files", -1, list_page)])
    else:
        raise RevisionError("This review page is unavailable.")

    navigation = []
    if page:
        navigation.append(action("Previous", file_index, page - 1))
    if page + 1 < count:
        navigation.append(action("Next", file_index, page + 1))
    if navigation:
        rows.insert(0, navigation)
    text = f"{heading(revision)} · {page + 1}/{count}\n\n{text}"
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
