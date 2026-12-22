# Proposal

## Why

A task can reach `DONE` with a verified PR and then fall behind `master`. Staging task #11 ([harn PR #8](https://github.com/inessa13/harn/pull/8)) illustrates the gap: a conflict blocks release, and a manual rewrite would leave harn without verification evidence for the new head.

## What Changes

- Offer **🔄 Rebase** and **🚀 Release** per published open PR at completion and in `/details`. A confirmed standalone rebase updates the same PR and stops. An up-to-date branch needs no rewrite.
- Require the current `master` in the verified head before merging. A confirmed release continues automatically after a clean, verified rebase. After conflict resolution, show the result and require fresh release confirmation.
- Resolve conflicts with Codex against the recorded approval and both sides of the change. Ask for decisions by Telegram Reply when needed, with follow-up questions and cancellation.
- Independently test each rewritten head before an exact-lease update of its task branch. Keep attempts, decisions, checks and recovery evidence separate from the original publication and release progress.
- Preserve `DONE`, existing publications, manual merge deployment, deployment retry and rollback. Exclude changes to approval, initial publication push permissions, PR targets, protected merge policy and deployment infrastructure.

## Capabilities

### New Capabilities

- `task-release-rebase` governs isolated replay, conflict resolution, clarification, verified head history and restart recovery.

### Modified Capabilities

- `task-releases` requires a current head, scopes release consent and shares service reservations with rebases.
- `git-providers` supplies consistent ancestry, identity and readiness checks for GitHub.com and Bitbucket Cloud.
- `task-publication` separates initial publication from guarded updates and offers both completion actions.
- `task-verification` independently checks the selected project's rebased commit with saved settings.
- `telegram-task-commands` presents previews, progress, decisions, cancellation, results and retry actions.

## Impact

The change touches Telegram handlers and delivery, SQLite migrations and journals, the release coordinator, Git transport and provider adapters, the Codex worker and model proxy integration, and Docker verification. It needs recovery tests, a disposable task #11 reproduction and updated operator and member guides. No live PR or staging operation is part of this proposal.
