# Design

## Context

Release preparation already journals verified PR changes and serializes all service writes. A boolean readiness flag cannot identify a terminal failed workflow.

## Goals / Non-Goals

Keep release eligibility independent of recovery. Preserve existing Bitbucket and deployment behavior. No automatic retries, new PRs, merges or version bumps during recovery.

## Decisions

- Query pull_request runs for the head and verify both sides of the association. Use the latest run per workflow and attempt-specific jobs. Store only bounded filtered diagnostics. Provider merge flags alone can reflect unrelated restrictions.
- Bind topic actions to a diagnostic and service generation. Reuse the release reservation and post-publication journal, worker, question and verification queues to keep a single ordered chain of verified heads.
- Accept a constrained repair from a read-only worker in a pinned checkout. Verify the child commit independently and push with exact old-tip protection. Reconcile through Git and PR reads.
- Write a retry checkpoint before POST. Wait for a higher attempt before accepting results. End both paths outside automatic release continuation.

## Risks / Trade-offs

- Expired logs reduce detail. Fall back to job or run information.
- Lost responses can leave an unresolved operation. Prefer read-only reconciliation and explicit operator guidance to duplicate writes.
- Repository content and diagnostics are untrusted. Keep credentials out of the worker and log downloads.

## Migration Plan

Create additive SQLite storage on startup and discover legacy failures on demand. Grant Actions access before rollout. Drain active operations before downgrading and retain the journal.
