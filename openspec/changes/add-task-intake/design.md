# Design

## Context

harn starts with one polling process and a local SQLite database. A topic can receive many messages, and Telegram can redeliver an update. The [task intake specification](specs/task-intake/spec.md) defines the registration criteria.

## Goals / Non-Goals

The task record and its ID must survive a process restart. This change saves the task in the `NEW` state and confirms it in the chat. The next stage of the state machine will read accepted tasks from storage.

## Decisions

- The aiogram adapter extracts numeric IDs and text. The registration handler checks the group and sender against the access settings. The core accepts plain Python values so tests and other adapters can submit requests directly.
- `HARN_META_REPO_URL` specifies the meta-repository. The `[projects]` table in its root `projects.toml` file defines the aliases.
- The `repos:` header accepts one alias or a comma-separated list. The handler trims surrounding whitespace and checks every alias before creating a task record. If an entry is missing or has no `url`, the bot identifies the alias and the reason. The topic remains available for a corrected request. On success, SQLite stores the selected projects and the original description starting on the second line.
- SQLite enforces uniqueness for both the `(chat_id, message_thread_id)` pair and the Telegram `update_id`. One transaction saves the task record, marks the update as processed and queues the confirmation. On a topic conflict, the handler reads the existing task ID. This also handles two concurrent handlers.
- The handler calls Telegram after the transaction commits. If delivery fails, it retries the notification with the stored task ID. The polling offset advances once the accepted request has been committed.

## Risks / Trade-offs

- To receive ordinary text messages, the operator disables the bot's privacy mode and verifies a request in a dedicated topic of a test forum group. [Telegram Bots FAQ](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get)
- If Telegram accepts a confirmation and the connection drops before the response arrives, a retry can send a duplicate message. Both confirmations must refer to the same task.
