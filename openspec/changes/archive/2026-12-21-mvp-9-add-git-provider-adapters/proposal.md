# Proposal

## Why

harn already uses Git to prepare projects and record approved specifications. Publishing a mixed GitHub.com and Bitbucket Cloud task requires consistent repository identities and a way to find or open a PR on either host after an interrupted request.

## What Changes

- Give the core one `GitProvider` interface for repository identification, branch selection, permanent commit links and PR operations.
- Add separate GitHub.com and Bitbucket Cloud adapters with orchestrator-only API authentication. Keep Git transport for clones, commits and pushes.
- Match PRs by repository and both branches. Include the approved specification permalink when opening a PR and return its number and URL.
- Distinguish confirmed absence, ambiguous reads and uncertain writes so callers can reconcile safely.

## Capabilities

### New Capabilities

- `git-providers` defines provider selection, PR operations, authentication and error handling.

### Modified Capabilities

- `task-workspace` uses the provider contract to resolve project identity, target branch and base.
- `approved-specification-recording` obtains the confirmed permalink from the meta-repository's own provider.

## Impact

This work depends on existing Git preparation and recording. It can proceed independently of `mvp-8-verify-task-commits`. Both are prerequisites for `mvp-10-publish-verified-changes`. Settings, Compose, Git helpers, API clients, contract tests and staging instructions change. No SQLite migration, lifecycle transition or automatic project publication is needed here.
