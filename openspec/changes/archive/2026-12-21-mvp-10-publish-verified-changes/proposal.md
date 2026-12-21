# Proposal

## Why

A successful verification leaves changed commits local. The team needs PRs for exactly those commits and a safe way to finish publication when only some remote operations succeed.

## What Changes

- Automatically process `PUBLISHING`, including verified tasks waiting from an earlier release. Validate the complete project set before the first push.
- Push each changed project's verified SHA to `ai/task-<id>` and open or reuse a PR to the saved target with the final approved specification link.
- Journal publication separately in SQLite. Reconcile remote branch tips and existing PRs on restart and retry, and report conflicts without overwriting remote work.
- Send available links immediately on partial failure and finish in `DONE` with all verification results and PR links.
- Verify the core's four adapter boundaries and exercise the entire mixed-provider workflow on staging.

## Capabilities

### New Capabilities

- `task-publication` covers preflight, verified pushes, PR reconciliation, durable recovery and completion.
- `orchestration-interfaces` defines the division of responsibilities between the core and runtime, messaging, tracking and hosting adapters.

### Modified Capabilities

- `telegram-task-commands` exposes publication progress, partial results, completion and publication-only retries.

## Impact

Requires `mvp-8-verify-task-commits` for the verified inputs and `mvp-9-add-git-provider-adapters` for hosting operations. Affects the orchestration loop, SQLite migrations, Git write access, Telegram delivery, tests and operator guides. Merge decisions remain with the team.
