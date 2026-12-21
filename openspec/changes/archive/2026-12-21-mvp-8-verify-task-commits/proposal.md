# Proposal

## Why

Implementation ends at `VERIFYING` with local commits and Codex's own report. The team needs independent evidence for every selected project before harn can publish any code or conclude that existing code suffices.

## What Changes

- Queue checks with each new implementation result. Let members start verification for earlier results with `/retry` in the original topic.
- Check each saved SHA in a fresh checkout and a separate Docker container using the project's saved settings. Keep results and logs across restarts.
- Route a failed check back to the saved implementation session on retry. Retry interrupted infrastructure work in place.
- Report progress and failures in Telegram. Advance to `PUBLISHING` only on complete success, or finish a justified unchanged task with the results for all bases.

## Capabilities

### New Capabilities

- `task-verification` covers independent checks, durable recovery, failure classification and task-wide decisions.

### Modified Capabilities

- `task-implementation` schedules verification atomically and resumes code fixes under the recorded approval.
- `telegram-task-commands` extends inspection, help, retry eligibility and topic feedback for verification.

## Impact

Builds on the archived `implement-approved-specification` change. Extends SQLite, Docker orchestration, task scheduling, Telegram delivery and staging guidance. The publication handoff will be consumed by `mvp-10-publish-verified-changes`. This change performs no project pushes or PR operations.
