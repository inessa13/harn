# Design

## Context

The preparation worker already has a persistent attempt number, per-project bases and a notification queue keyed by task and attempt. An accepted retry increments the attempt. Today the worker skips reading catalog settings for a project when it has both a base and a checkout. The success path writes only the task state, and the task detail formatter renders any saved failure. [Reported symptoms](proposal.md)

## Goals / Non-Goals

Use the existing task state, notification delivery and catalog refresh paths to make recovery visible. This change covers the handoff to drafting. Starting Codex and handling a draft remain part of the drafting workflow.

## Decisions

1. **Make failure visibility follow task state.** Keep the latest failure record for existing consumers. Render it in `/details` only for `FAILED`. This works immediately after a committed retry and also handles old rows whose latest failure predates their current state. A later failure already replaces the record.
2. **Read one catalog snapshot at the start of a retried preparation.** Use the persisted attempt number in the worker (the first attempt is 1). For a retry, call the existing loader and use its result to validate the alias, repository identity and verification settings for every registered project, including completed checkouts. Reuse the saved branch and SHA when updating the verification fields. Resolve a base only for projects without one. Running the refresh in the worker also covers a restart between accepting the Telegram update and starting work. First-attempt crash recovery can still finish from prepared checkouts.
3. **Queue the handoff with the state transition.** When the guarded success update for the current attempt affects a row, insert its notice in `preparation_events` in the same transaction. Emit an INFO log with the task ID and both states after commit. The existing delivery loop handles a failed send or a restart. Use the same explanation for the notice and for `/details` in `SPEC_DRAFTING`, which also covers tasks that reached drafting before deployment.
4. **Build one safe diagnostic at branch resolution.** Derive the destination and transport from the URL passed to `git ls-remote` after harn's Bitbucket conversion. Combine the validated host and repository path, requested ref, and a fixed English summary selected from recognized Git or SSH messages. Preserve a timeout or a successfully queried ref with no matching branch as distinct outcomes. For unrecognized stderr, return the exit code and a neutral lookup summary. Attach the project alias through the existing preparation failure and reuse that diagnostic in SQLite, logs and Telegram. Raw stderr and exception command lines can contain credentials and must stay out of all three.

## Risks / Trade-offs

- A fetch can fail even when a readable catalog is cached. Reuse the existing warning and last-readable-revision policy. A successful refresh must pick up a correction without a separate listing command.
- Bitbucket can return the same response for an incorrect project path and insufficient read permission. Report both possibilities for the named target. Reading a different repository on the same host does not establish access to that target.

## Migration Plan

These decisions use the existing SQLite columns and event uniqueness constraint. On upgrade, existing tasks receive the drafting explanation on demand through `/details`.
