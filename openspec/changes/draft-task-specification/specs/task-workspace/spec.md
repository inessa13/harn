# Spec Delta

## ADDED Requirements

### Requirement: Announce the handoff to automatic drafting

When preparation commits the transition to `SPEC_DRAFTING`, harn SHALL log the task ID and the transition from `PREPARING`, and queue one notice for the task's original topic. The notice SHALL explain that the workspace is ready and the task is queued for automatic drafting.

#### Scenario: The workspace is ready after a retry

- **WHEN** the last checkout and shared change are ready and the retried preparation succeeds
- **THEN** the service log identifies the task and both states, and its topic receives the handoff explanation

#### Scenario: Delivery is interrupted

- **WHEN** harn commits the handoff and restarts before the notice is sent
- **THEN** the pending notice is delivered to the original topic
- **AND** replaying the completed preparation cannot queue a second notice
