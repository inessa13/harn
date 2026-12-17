# Proposal

## Why

After harn confirms a registration, a member has to inspect SQLite to check the task's state. Before registration, members also need a way to discover usable project aliases and the expected message format from Telegram.

## What Changes

- List five English commands in the configured forum group's command menu. Members can use `/help` and `/repos` in General and dedicated topics.
- Show a one-line status with `/status` and the task's creation time, description, original repository aliases and latest execution failure, when available, with `/details`.
- Preserve existing tasks across the upgrade. Display an unknown creation time for tasks registered before harn recorded it.
- Reply to ordinary conversation in a registered topic with a short hint about `/status` and `/help`. Continue handling explicit `repos:` requests there.
- Add `/clearchat` to remove recent messages harn has tracked in the current dedicated topic. The topic and its task remain available after cleanup. The help text explains Telegram's 48-hour limit and the bot's required deletion permission.

## Capabilities

### New Capabilities

- `telegram-task-commands` covers command discovery, repository listing, task inspection and message cleanup within a dedicated topic.

### Modified Capabilities

- `task-intake` distinguishes ordinary text in an occupied topic from an incomplete request in an empty one.

## Impact

This change affects Telegram routing and moderation, the command menu, project catalog reads and SQLite storage for task details, queued replies and topic message identifiers. It delivers the MVP's `/status` command. The MVP ties `/retry` to recovery from a failed execution stage, which belongs with that stage. [MVP specification](../../../docs/mvp.md#verification-and-recovery)
