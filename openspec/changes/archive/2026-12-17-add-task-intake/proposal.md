# Proposal

## Why

To start a task, the team needs to submit its description and repository list in a single Telegram topic. The orchestrator needs a task ID that survives both message redelivery and service restarts.

## What Changes

- The bot accepts a message with a `repos:` header and a description in a dedicated topic of the authorized forum group.
- The team member receives the new task ID or instructions for correcting the request in the same topic.
- Two requests in the same topic or redelivery of a Telegram update result in one task record.

## Capabilities

### New Capabilities

- `task-intake` accepts a task description, checks member access and project aliases, and associates the task record with the topic.

### Modified Capabilities

## Impact

This change covers the Telegram adapter, task registration in the core, access configuration and SQLite storage. It ends with a saved task in the `NEW` state. The next change covers repository preparation and running Codex. [MVP specification](../../../../docs/mvp.md)
