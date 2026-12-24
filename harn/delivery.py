"""Apply a delivery result without replaying the operation that queued it."""

from .interfaces import ChatNotifier, TaskTracker


async def dispatch(tracker: TaskTracker, notifier: ChatNotifier, now: int, *, prepare=None) -> bool:
    reply = await tracker.next_reply(now)
    if reply is None:
        return False
    if prepare:
        reply = await prepare(reply)
    result = await notifier.deliver(reply)
    if result.retry_after is not None:
        await tracker.set_next_attempt(reply, now + result.retry_after)
    elif result.message_id is None:
        await tracker.set_next_attempt(reply, None)
    else:
        await tracker.finish_delivery(reply, result.message_id, result.sent_at)
    return True
