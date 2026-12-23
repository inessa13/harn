# Proposal

## Why

A developer may need to resolve conflicts locally. After a manual push or a replacement PR, harn currently blocks both Telegram actions even when Git and the provider agree.

## What Changes

- Find the open task PR by registered repository and branch pair, then pin the user's selection.
- Verify external revisions with the saved check, replaying onto master only when needed.
- Show the exact steps in Telegram and carry accepted revisions and PRs through release and cleanup.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `git-providers` discovers the open PR on GitHub and Bitbucket.
- `task-release-rebase` records the verified history across PRs and external pushes.
- `task-publication` leases the confirmed input of a replay.
- `task-verification` checks current external commits independently.
- `task-releases` continues eligible releases after verification.
- `telegram-task-commands` describes the selected PR, revisions and actions.

## Impact

Provider reads, release previews, journal projection, isolated checkout and Telegram messages change. Existing SQLite records and the initial publication remain valid.
