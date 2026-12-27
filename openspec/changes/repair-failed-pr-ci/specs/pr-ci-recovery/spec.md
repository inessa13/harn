# Spec Delta

## Purpose

Help members recover a published task branch after GitHub Actions fails before release.

## ADDED Requirements

### Requirement: Identify current failed checks
Harn SHALL stop waiting for merge readiness on a definitive Actions failure for the open harn or davo-tools PR, verified head and current target. It SHALL preserve the pending timeout and distinguish access problems and merge restrictions from failed CI.

#### Scenario: Current failure
- **WHEN** a current workflow finishes with a failure
- **THEN** the next release poll blocks merge and reports the job, bounded sanitized evidence when available, run and PR links and recovery actions

#### Scenario: Older task
- **WHEN** a member opens /details for an eligible task after a failure that predates this feature
- **THEN** Harn checks live Actions evidence and offers the same actions even if logs have expired

### Requirement: Retry the selected workflow
Harn SHALL accept an authorized Retry CI action only for a still-current failed attempt and request its failed jobs once, retaining the verified SHA and tracking a newer attempt.

#### Scenario: Ambiguous response
- **WHEN** GitHub loses the response or Harn restarts during submission
- **THEN** Harn reads the run before deciding the outcome and never automatically resends the request

### Requirement: Verify Codex repairs
Harn SHALL isolate the pinned PR checkout, give Codex the approval, history, environment and diagnosis, request a root cause fix and regression test within scope, support Reply, and independently verify the candidate with saved settings. Only an ordinary child commit may advance the unchanged task branch.

#### Scenario: Verified update
- **WHEN** verification succeeds and the authorized inputs still match
- **THEN** Harn updates the same PR, confirms both remote tips and records the new head without replacing the original approval or publication

#### Scenario: Drift
- **WHEN** the branch changes before submission
- **THEN** Harn refuses the push and retains the previous verified head

### Requirement: Serialize and recover member actions
Harn SHALL persist diagnostics, progress, decisions and outcomes in SQLite, exclude concurrent release, rebase and discard, and reconcile uncertain writes after restart. Status and details SHALL expose phase, duration, result and next steps. The task stays IMPLEMENTED and automation MUST require fresh release confirmation after recovery.

#### Scenario: Completion
- **WHEN** checks finish after a member action
- **THEN** Harn offers recovery on another failure or a manual Release on success without an automatic loop
