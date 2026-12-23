from time import time

from aiogram.types import Update

from harn.intake import IncomingMessage, has_repos_header


CATALOG = {
    "api": {"url": "https://github.com/example/api"},
    "ui": {"url": "https://bitbucket.org/example/ui"},
    "local": {},
}
GIT_URLS = {"api": CATALOG["api"]["url"], "ui": "git@ssh.bitbucket.org:example/ui.git"}


def write_change(task_root, task_id):
    change = task_root / "openspec" / "changes" / f"task-{task_id}"
    capability = change / "specs/shared/spec-workflow"
    capability.mkdir(parents=True, exist_ok=True)
    (task_root / "openspec/config.yaml").write_text("schema: spec-driven\n")
    (change / "proposal.md").write_text("## Why\n\nSupport release review.\n\n## What Changes\n\n- Publish revisions.\n")
    (change / "design.md").write_text("## Decisions\n\nStore numbered revisions.\n")
    (change / "tasks.md").write_text("## 1. Review\n\n- [ ] 1.1 Publish the review.\n")
    (capability / "spec.md").write_text(
        "## ADDED Requirements\n\n### Requirement: Publish a revision\n"
        "The system SHALL publish a review.\n\n#### Scenario: Ready\n"
        "- **WHEN** a draft is ready\n- **THEN** the team receives a revision\n"
    )
    return change


def approval_event(number, key, *, message_id=801, topic=55, chat=-42, actor=7, is_bot=False):
    return Update.model_validate({
        "update_id": number,
        "callback_query": {
            "id": str(number), "chat_instance": "forum",
            "from": {"id": actor, "is_bot": is_bot, "first_name": "Reviewer"},
            "data": key, "message": event(message_id, thread_id=topic, chat_id=chat).message,
        },
    })


def event(
    number, text="repos: api\nSample request", *, chat_id=-42, user_id=7, thread_id=10, is_topic=True,
    is_forum=True, is_bot=False, sender_chat=None, message_id=None, date=None, **fields,
):
    return Update.model_validate(
        {
            "update_id": number,
            "message": {
                **fields,
                "message_id": number if message_id is None else message_id,
                "date": int(time()) if date is None else date,
                "text": text,
                "chat": {"id": chat_id, "type": "supergroup", "is_forum": is_forum},
                "from": {"id": user_id, "is_bot": is_bot, "first_name": "Test"} if user_id else None,
                "sender_chat": sender_chat,
                "is_topic_message": is_topic,
                "message_thread_id": thread_id,
            },
        }
    )


def release_event(number, data, keyboard, *, message_id=800, **kwargs):
    from aiogram.types import InlineKeyboardMarkup

    update = approval_event(number, data, message_id=message_id, **kwargs)
    source = update.callback_query.message
    source = source.model_copy(update={
        "from_user": source.from_user.model_copy(update={"id": 123, "is_bot": True}),
        "reply_markup": InlineKeyboardMarkup(inline_keyboard=keyboard),
    })
    return update.model_copy(update={"callback_query": update.callback_query.model_copy(update={"message": source})})


async def select_draft(store, topic, *, chat_id=-42):
    async with store.engine.connect() as conn:
        task = (await conn.exec_driver_sql("SELECT id, start_token FROM tasks WHERE chat_id=? AND thread_id=? "
                                           "AND state='NEW' AND start_mode='CHOICE'", (chat_id, topic))).first()
    if task:
        await store.select_start(IncomingMessage(-task.id, chat_id, topic, 7, ""), task.start_token, "DRAFT")


async def handle_draft_update(update, settings, store, bot=None):
    from harn.telegram import handle_update

    await handle_update(update, settings, store, bot)
    message = update.message
    if (message and message.text and has_repos_header(message.text) and message.is_topic_message
            and (message.message_thread_id or 0) > 1 and message.from_user
            and message.from_user.id in settings.allowed_user_ids and not message.from_user.is_bot
            and message.chat.id == settings.chat_id):
        await select_draft(store, message.message_thread_id, chat_id=message.chat.id)
