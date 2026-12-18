# Proposal

## Why

Telegram approval currently leaves tasks in `RECORDING_SPEC`. Persist the approved snapshot on the configured meta-repository branch so implementation can refer to a verified, immutable revision.

## What Changes

- Queue a durable recording operation when a member approves a revision.
- Commit the archive bytes under `openspec/changes/task-<id>/` and confirm the commit in the remote branch history before entering `IMPLEMENTING`.
- Report the outcome in the original topic and let members resume a failed or pre-upgrade recording there.

## Capabilities

### New Capabilities

- `approved-specification-recording` covers the Git destination, exact snapshot commit and recovery.

### Modified Capabilities

- `specification-drafting` hands approved revisions to the recorder atomically.
- `telegram-task-commands` exposes recording progress, results and retries.

## Impact

The orchestrator adds a SQLite migration and a Git recording loop. The existing Git identity needs write access to the selected branch. Implementation execution belongs to a later change.
