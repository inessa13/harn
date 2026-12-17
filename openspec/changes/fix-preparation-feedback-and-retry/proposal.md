# Proposal

## Why

After correcting a project setting, a member had to run `/repos` before retrying. The task then reached `SPEC_DRAFTING` in silence while `/details` still showed the earlier failure. In another preparation failure, the member could read the Bitbucket meta-repository over SSH, but the error for the selected project gave neither the transport nor the reason Git failed.

## What Changes

- Show the active failure in `/details` while the task is `FAILED`. An accepted retry removes the old reason from view immediately.
- Refresh the selected catalog branch for each accepted preparation retry. Use one revision for every registered project, including existing checkouts, and keep each recorded branch and base SHA.
- Log the handoff to `SPEC_DRAFTING` and notify the task topic that the workspace is ready and automatic drafting is unavailable in this version. Make that explanation available through `/details` for tasks already at this stage.
- When `git ls-remote` fails, identify the project, operation, transport selected by harn, destination, requested ref and diagnostic in the log, topic and `/details`. Limit the diagnostic to information safe to store and display.

## Capabilities

### Modified Capabilities

- `telegram-task-commands` changes when members see the latest failure and explains the drafting state in task details.
- `project-catalog` requires a refresh for accepted preparation retries even when every selected project has a checkout.
- `task-workspace` gains requirements for handoff notifications and remote reference diagnostics. [Workspace preparation specification](../../specs/task-workspace/spec.md)

## Impact

This change builds on the existing preparation worker, SQLite task and notification records, Telegram delivery and Git transport selection. The first Codex invocation belongs to the subsequent drafting change.
