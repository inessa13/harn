# Proposal

## Why

Today a registered task stays in `NEW`. Drafting its specification requires a working copy of each selected repository at a known commit and one shared OpenSpec change. A member also needs a way to continue the same task after correcting a preparation error. [MVP task lifecycle](../../../docs/mvp.md#task-lifecycle)

## What Changes

- Pick up registered tasks automatically, including existing SQLite rows. Resume interrupted preparation before starting new work.
- Read each project's `target_branch`, `verification_image` and `verification_command` from the meta-repository's `projects.toml`. Resolve a missing or blank target to the hosting provider's default branch. Record the selected branch and base SHA for each repository.
- Prepare a persistent task directory with one local `ai/task-<id>` branch per repository and one shared `task-<id>` OpenSpec change. Hand the task to `SPEC_DRAFTING` once every checkout is ready. The next change owns the first Codex invocation and its response.
- Report preparation failures in the originating topic and in `/details`. Add `/retry` to the group menu and `/help` so an authorized member can resume a failed preparation using the saved bases.

## Capabilities

### New Capabilities

- `task-workspace` covers preparation, durable repository bases, workspace layout, failure reporting and recovery up to the handoff to specification drafting.

### Modified Capabilities

- `telegram-task-commands` adds discovery, access rules and state transitions for `/retry` to the capability introduced by `add-telegram-task-commands`.

## Impact

Apply and archive `add-telegram-task-commands` first so its command routing and latest-failure record are available. This change affects the orchestrator, Git reads on GitHub.com and Bitbucket Cloud, SQLite storage, Telegram delivery and the Compose workspace mount. Operators must configure the two verification fields for projects they want to prepare, including projects in pending tasks.
