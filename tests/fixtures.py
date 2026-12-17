from time import time

from aiogram.types import Update


CATALOG = {
    "api": {"url": "https://github.com/example/api"},
    "ui": {"url": "https://bitbucket.org/example/ui"},
    "local": {},
}
GIT_URLS = {"api": CATALOG["api"]["url"], "ui": "git@ssh.bitbucket.org:example/ui.git"}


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
