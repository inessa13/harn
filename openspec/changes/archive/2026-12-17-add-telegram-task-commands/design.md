# Design

## Context

Polling currently passes every authorized text message in a dedicated topic to the intake parser. The task row already holds the description and the alias-to-URL mapping accepted at registration. The same SQLite table that deduplicates incoming updates queues the corresponding Telegram replies. [Proposal](proposal.md)

## Goals / Non-Goals

Command reads must work with the deployed database, including pending registration confirmations. This change provides a place to record a task's latest execution failure. Future execution stages own writing that failure when it happens and implementing recovery.

## Decisions

### Route a command before parsing a task request

Check the forum group, personal sender and allowlist first. Recognize slash commands at the start of the message and check any bot username against the running bot. Handle commands for this bot before applying the dedicated-topic restriction for intake. In particular, an unknown command receives help and a command addressed to a different bot receives no reply. Only `/repos` accepts an argument, a positive page number. For unexpected arguments, reply with usage for the command.

Keep the five command names and English summaries in one list used by both `/help` and the chat-scoped Telegram menu. Register the menu on startup for the configured group. If Telegram is temporarily unavailable, retry registration without blocking polling or reply delivery. [Telegram command registration](https://core.telegram.org/bots/api#setmycommands)

For non-command text in a dedicated topic, a leading `repos:` always enters the existing registration path. For other text, look up the task by chat and thread ID. Its presence selects the short command hint. Its absence selects the existing intake correction. General accepts commands and otherwise keeps the current silent behavior.

### Read each answer from its source

Use a single task lookup by `(chat_id, thread_id)` for task inspection. Render the stored state for both commands and use the saved project keys for `/details`. Read the current catalog only for `/repos` and explicit valid intake requests. Use the same nonblank-URL eligibility rule in listing and registration.

Sort eligible aliases before paginating them. Keep each page within Telegram's text limit, reserve room for the page number and next command, and return valid page numbers for an out-of-range request. A page reads the current catalog, so an operator edit can change page boundaries between requests. Reply with the full details as a UTF-8 text attachment when the original description and other fields together exceed the single-message limit. This keeps the details readable in full and preserves one queued reply per update. [Telegram text messages](https://core.telegram.org/bots/api#sendmessage)

### Preserve task and reply records

Add a nullable UTC creation timestamp to the task row. Set it from the registration clock in the transaction that first inserts the task. A topic conflict or a replay keeps the original value. Store the optional latest failure as one record per task containing stage, optional project alias and a member-readable reason. Replacing it is atomic. Detailed run logs continue to belong to the execution stage. Use a storage fixture to exercise this read path until a stage can produce a real failure.

Queue command replies through the existing processed-update insert with conflict handling on `update_id`. Persist the rendered response so a failed send can reuse the original result after restart. Keep dedicated topic IDs as stored today. Reserve the existing General topic ID `1` in the reply queue for General, normalizing incoming General messages that omit a topic ID. Omit `message_thread_id` when delivering to General. This preserves the queue's non-null column and pending replies. Task creation still requires a dedicated topic.

### Clear tracked messages in one topic

Any sender on the existing allowlist can invoke `/clearchat` in a dedicated topic. The bot itself needs the `can_delete_messages` administrator right. Check its membership before deleting the first message. In General, return directions to a dedicated topic. The cleanup uses the topic from the command and takes no arguments.

Track only the chat ID, dedicated topic ID, Telegram message ID and send time for observed incoming messages and successfully sent replies. Include media and ordinary messages from other speakers in the configured topic even when the intake handler ignores them. The sender allowlist controls who can issue commands. Exclude the topic-creation service message. Use the outgoing message ID returned by Telegram, including for attachments. Expire entries once their messages are 48 hours old. The old database contains update IDs, which cannot identify messages for deletion.

Persist the cleanup's command update ID, chat, topic and command message ID before acknowledging the update. This fixes the upper bound of the cleanup across retries. Select tracked message IDs from that chat and topic up to the command ID, rechecking age before each batch. Send at most 100 IDs per `deleteMessages` call. Never infer IDs from a numeric range or delete the topic. A successful batch can include messages that were already absent. Describe the result in terms of eligible tracked messages and avoid reporting exact deletion counts. [Telegram batch deletion](https://core.telegram.org/bots/api#deletemessages) · [Deletion limits](https://core.telegram.org/bots/api#deletemessage)

Record completed batches. Retry transient failures with the original cutoff, including after restart. If Telegram rejects a batch permanently, isolate rejected IDs so other eligible messages can still be cleared. Stop on lost deletion rights. Complete the operation and queue its result atomically, with one result per command update. Send the result to the same topic after deletion. Its message ID falls outside the cutoff. Registration, task history and pending task notifications continue independently.

## Risks / Trade-offs

- A task description can contain line breaks or Telegram formatting characters. Send plain text and preserve the original description in both delivery formats.
- Telegram can accept a message before harn receives the acknowledgement. Retrying that send can display the same answer twice. Deduplication guarantees one queued reply for the incoming update.

## Migration Plan

Run the schema upgrade transactionally on store startup before polling. Apply it once to an existing schema and create the same schema on a fresh deployment. Leave historical creation times unknown. Verify task IDs, project snapshots and pending deliveries across two starts. A rollback to the earlier service can continue reading the original task columns. Drain command replies before rollback because the earlier delivery code expects a dedicated topic.
