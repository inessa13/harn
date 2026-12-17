# Spec Delta

## MODIFIED Requirements

### Requirement: Latest execution failure

`/details` SHALL show the active execution failure only while the task is `FAILED` and has a recorded failure. The reply SHALL include its stage, a member-readable reason and the project alias when known.

#### Scenario: A later failure replaces the earlier failure

- **WHEN** a task fails a second time and the current failure concerns project `api` during verification
- **THEN** the reply shows the verification stage, `api` and the latest failure reason

#### Scenario: Failure applies to the whole task

- **WHEN** the current failure has a stage and reason but no associated repository
- **THEN** the reply gives the stage and reason and omits the repository field for that failure

#### Scenario: Only an intake or delivery error occurred

- **WHEN** a registration attempt was rejected or a reply needed redelivery, and the task has no recorded execution failure
- **THEN** the task details omit the failure section

#### Scenario: An accepted retry supersedes the previous failure

- **WHEN** a member requests `/details` immediately after harn accepts `/retry`, before the worker runs
- **THEN** the reply shows `PREPARING` and omits the old failure
- **AND** subsequent requests after a restart or successful preparation also omit that failure

## ADDED Requirements

### Requirement: Explain why a task is waiting for drafting

While automatic drafting is unavailable in the deployed version, `/details` for a task in `SPEC_DRAFTING` SHALL explain that its workspace is ready and automatic specification drafting is unavailable in this version.

#### Scenario: A task reached drafting before the upgrade

- **WHEN** a member requests details for an existing task in `SPEC_DRAFTING` with a failure recorded by an older release
- **THEN** the reply shows the state and explains the wait, with no failure section
