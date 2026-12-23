# Design

## Context

The immutable publication supplies the first verified head and PR. The projected project follows confirmed rebase rows. Provider reconciliation and cleanup need a durable PR identity even after deletion of the source branch.

## Goals / Non-Goals

Accept manual work after explicit consent and saved verification. Preserve initial publication, rollback, protected merges and uncertain-write recovery. Do not create PRs or infer how commits were produced.

## Decisions

- Keep initial publication lookup unchanged. Search open PRs across pages for the registered repository and exact branch pair. Inspect the selected number, cross-check Git and pin the full result. Use the recorded PR for manual merge evidence and deployment retries.
- Keep the previous verified head in the snapshot. Add the external input and prior PR identity only when changed. A confirmed update projects the candidate and selected PR onto the original record. A PR-only change on an already verified current SHA needs no new check.
- Fetch the pinned input and master into isolated storage. Check the resulting commit once. An already current external commit skips the push. A replay uses the pinned input as its explicit lease. Revalidate before accepting results and normalize the snapshot for automatic release.
- Keep conflict resolution, provider readiness checks and single-use confirmations. A conflict stops automatic release.

## Risks / Trade-offs

Git cannot identify intent behind a push. Show both revisions and PRs for review. A second change invalidates consent. An inconclusive push keeps its reservation and resumes read-only reconciliation.

## Migration Plan

Existing snapshots omit the optional fields. Drain active attempts before downgrading because earlier versions cannot interpret replacement PR history.
