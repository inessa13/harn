# Proposal

## Why

Publication ends at `DONE` with verified PRs. Members need a way to release each service from the task topic, follow the exact revision to staging and recover when deploying harn restarts the bot.

## What Changes

- Offer a separately confirmed release for each published change, including older tasks through `/details`. Keep development completion independent of release progress.
- Merge eligible PRs into `master` with a merge commit. For a proven manual merge, offer the current `master` revision for deployment only.
- Dispatch an existing staging workflow or pipeline by full SHA. Track the run and matching deployment, report progress in the original topic and recover uncertain writes without blind retries.
- Serialize releases and rollbacks per service. Allow deployment retries after a confirmed merge.
- Limit `/releases` in a task topic to all registered projects, including unchanged ones. Keep general browsing, manual history and rollback available.

## Capabilities

### New Capabilities

- `task-releases` covers release eligibility, revision selection, durable attempts, deployment evidence and recovery.

### Modified Capabilities

- `task-publication` adds per-project actions to successful publication without triggering a merge.
- `git-providers` adds release PR inspection and merge operations and permits one narrowly scoped GitHub Git-token API operation.
- `telegram-task-commands` defines release confirmation, progress, notifications and topic-scoped deployment history.

## Impact

The companion selfmeta change `use-master-for-task-branches` sets the shared catalog policy. This change extends harn's orchestrator, SQLite journals, provider adapters, Telegram delivery and release documentation. It reuses existing CI contracts and credentials. Each service needs a compatible staging deployment mechanism before release. Support for `davo-tools` remains unconfirmed. Provisioning other projects' CI, changing secrets, deploying on push and production releases are outside scope.
