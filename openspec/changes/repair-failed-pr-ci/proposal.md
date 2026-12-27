# Proposal

## Why

A failed Actions job can leave a verified PR waiting for merge readiness for half an hour. Members need the cause and a safe way to recover without replacing the PR or repeating an uncertain write.

## What Changes

- Detect failed runs for the current GitHub PR, head and master, and report a short sanitized diagnosis.
- Offer member-initiated failed-job retries and verified Codex fixes from the task topic, including older failures.
- Resume from SQLite and require fresh release confirmation after recovery.

## Capabilities

### New Capabilities

- `pr-ci-recovery` covers diagnosis, member actions, verification and recovery for published PRs.

### Modified Capabilities

None.

## Impact

The GitHub adapter, release checks, post-publication journal, Codex turns, verification and Telegram controls change. Retrying requires Actions write permission. Scope is limited to inessa13/harn and inessa13/davo-tools.
