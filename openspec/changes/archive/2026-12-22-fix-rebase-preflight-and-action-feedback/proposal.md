# Proposal

## Why

The staging preview for task #11 rejected open harn PR #8 because GitHub reported the previous master commit on the PR, even though Git and the branch API agreed on both live tips. The only explanation was a temporary Telegram notification suggesting a draft or revision issue, and the same buttons remained active.

## What Changes

- Allow standalone Rebase and the rebase step of Release to use a verified live master when the PR reports a proven older destination commit. Keep strict checks for merge, identity, authorization and remote writes.
- Remove both actions for the selected project from the clicked message immediately, including on a failed preview. Preserve other rows and links. Retire used confirmation controls too.
- Deliver specific, actionable errors in the original topic from initial selection through completion. Explain the failed check, relevant evidence, effects and safe next step. Keep diagnostics free of secrets.
- Add a separate `Cancel` button to every project history page, including `/releases harn`. Dismiss that list with its navigation and rollback controls without affecting any rollback.
- Recover pending feedback and edits after restart. A repeated click or delivery retry cannot authorize work. Use `/details` to obtain fresh eligible actions.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `git-providers` distinguishes a lagging PR destination from conflicting branch evidence on GitHub and Bitbucket Cloud.
- `task-releases` uses authoritative revisions when checking a release that needs a rebase and keeps merge readiness separate.
- `telegram-task-commands` retires used controls, gives members persistent feedback on failed task actions and lets members dismiss project history.

## Impact

Changes affect provider inspection, task preflight and recovery, Telegram callbacks, SQLite delivery records, tests and operator documentation. Existing task publications and open PRs remain usable. No new provider permissions, commands or deployment workflows are needed. Rollback selection and confirmation, Codex conflict policy and lease restrictions stay unchanged.
