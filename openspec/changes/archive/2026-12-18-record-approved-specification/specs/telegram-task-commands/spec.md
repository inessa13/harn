## MODIFIED Requirements

### Requirement: Command discovery

harn SHALL publish `/help`, `/repos`, `/status`, `/details`, `/clearchat`, `/retry` and `/model` with English descriptions in the configured forum group's command menu. In any topic of that group, including General, `/help` SHALL explain the listed commands, where to use them and how to submit a task.

#### Scenario: A member needs their first task

- **WHEN** an authorized member opens the group's command menu and selects `/help` in General
- **THEN** the listed menu commands appear in the English help reply with a two-line example using `repos:` on the first line and a description on the second
- **AND** the reply directs the member to a dedicated topic for task registration and inspection
- **AND** help explains that `/clearchat` removes tracked messages under 48 hours old in a dedicated topic and requires the bot to have deletion rights
- **AND** help describes `/retry` as resuming failed preparation, drafting or recording, or starting pre-upgrade drafting or recording in its dedicated topic
- **AND** help explains where `/model` displays the current choice and where members can change it

### Requirement: Retry failed workspace preparation

Any allowlisted member SHALL be able to use `/retry` without arguments in a task's dedicated topic to resume the same task from `FAILED` when its failed stage is `PREPARING`. harn SHALL acknowledge the accepted retry in the topic and schedule one preparation attempt using the saved bases.

#### Scenario: An authorized member resumes another member's task

- **WHEN** an allowlisted member sends `/retry` or `/retry@MyBot` to the bot named MyBot in the topic of another member's failed preparation
- **THEN** harn returns the same task to `PREPARING` and queues a confirmation with its ID in that topic

#### Scenario: Redelivery or overlapping requests

- **WHEN** Telegram redelivers an accepted retry after restart, or two members request a retry while the same failure is eligible
- **THEN** the same failure starts at most one further attempt and the replay of an update queues no additional reply

#### Scenario: Wrong topic

- **WHEN** an authorized member sends `/retry` in General
- **THEN** the reply directs the member to the task's dedicated topic
- **WHEN** the member sends it in a dedicated topic without a task
- **THEN** the reply explains how to register there, and neither request starts preparation

#### Scenario: Ineligible state or arguments

- **WHEN** a member sends `/retry` while the task is preparing, already queued for drafting or failed at a stage other than preparation, specification drafting or specification recording
- **THEN** harn explains why preparation cannot be retried in the current state and leaves the task unchanged
- **WHEN** a member supplies arguments to `/retry`
- **THEN** harn replies with usage and leaves the task unchanged

## ADDED Requirements

### Requirement: Inspect and retry specification recording

An allowlisted member SHALL be able to send `/retry` without arguments in the dedicated topic to start recording an existing approval from before the upgrade or retry a failure at `RECORDING_SPEC`. A replay or overlapping retry SHALL preserve one operation for the same task and revision. `/status` SHALL show the task state and `/details` SHALL show recording progress, its confirmed link or the recorded failure.

#### Scenario: A previously approved task is upgraded

- **WHEN** an allowlisted member sends `/retry` twice in the task's original topic and harn restarts
- **THEN** harn resumes one recording operation using the saved approval and archive

#### Scenario: The approved commit is confirmed

- **WHEN** a member inspects a task after recording
- **THEN** `/status` shows `IMPLEMENTING` and `/details` includes the confirmed revision SHA and commit link
