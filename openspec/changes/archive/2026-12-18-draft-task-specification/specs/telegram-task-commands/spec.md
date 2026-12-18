# Spec Delta

## MODIFIED Requirements

### Requirement: Command discovery

harn SHALL publish `/help`, `/repos`, `/status`, `/details`, `/clearchat`, `/retry` and `/model` with English descriptions in the configured forum group's command menu. In any topic of that group, including General, `/help` SHALL explain the listed commands, where to use them and how to submit a task.

#### Scenario: A member needs their first task

- **WHEN** an authorized member opens the group's command menu and selects `/help` in General
- **THEN** the listed menu commands appear in the English help reply with a two-line example using `repos:` on the first line and a description on the second
- **AND** the reply directs the member to a dedicated topic for task registration and inspection
- **AND** help explains that `/clearchat` removes tracked messages under 48 hours old in a dedicated topic and requires the bot to have deletion rights
- **AND** help describes `/retry` as resuming failed preparation or specification drafting, or starting a pre-upgrade prepared task in its dedicated topic
- **AND** help explains where `/model` displays the current choice and where members can change it

### Requirement: Command access and addressing

harn SHALL answer commands only from authorized personal accounts in the configured forum group. It SHALL recognize both a bare slash command and one addressed to this bot and send the reply to its originating topic. Commands SHALL preserve task records except for the stage transition authorized by an eligible `/retry`.

#### Scenario: Addressed command

- **WHEN** an authorized member sends `/help@MyBot` to the bot named MyBot in a dedicated topic
- **THEN** the member receives the same help in that topic as for `/help`

#### Scenario: Other bot or unauthorized sender

- **WHEN** a command names a different bot, comes from outside the configured group, or comes from an unauthorized sender
- **THEN** harn stays silent and leaves the task records unchanged

#### Scenario: Unknown command

- **WHEN** an authorized member sends an unrecognized slash command addressed to harn or without a bot name
- **THEN** the reply identifies it as an unknown command and points to `/help`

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

- **WHEN** a member sends `/retry` while the task is preparing, already queued for drafting or failed at a stage other than preparation or specification drafting
- **THEN** harn explains why preparation cannot be retried in the current state and leaves the task unchanged
- **WHEN** a member supplies arguments to `/retry`
- **THEN** harn replies with usage and leaves the task unchanged

## ADDED Requirements

### Requirement: Start a previously prepared task from its topic

An allowlisted member SHALL be able to start drafting with `/retry` in the dedicated topic of a task that reached `SPEC_DRAFTING` before the upgrade and has no drafting run.

#### Scenario: A member retries one of two waiting tasks

- **WHEN** two prepared tasks have no drafting run and a member sends `/retry` twice in one task's topic
- **THEN** only that task enters the queue, with one initial run across redelivery and service restart

### Requirement: Inspect automatic drafting and review

For a task in `SPEC_DRAFTING`, `/details` SHALL explain that its workspace is ready and indicate whether drafting is queued or running. In `WAITING_CLARIFICATION` or `WAITING_APPROVAL` it SHALL identify the pending member action.

#### Scenario: A task reached drafting before the upgrade

- **WHEN** a member requests details for an existing prepared task with a failure recorded by an older release
- **THEN** the reply describes its current drafting state and omits the old failure

#### Scenario: A member inspects a revision awaiting review

- **WHEN** the member sends `/details` in a task's topic while its current revision is waiting for approval
- **THEN** harn identifies the revision and explains how to read the saved files, approve an eligible revision or reply with feedback

### Requirement: Retry failed specification drafting

An allowlisted member SHALL be able to send `/retry` without arguments in the dedicated task topic to resume a failure at `SPEC_DRAFTING`. harn SHALL acknowledge one accepted retry and schedule a drafting attempt with the saved task inputs and workspace.

#### Scenario: Retry an interrupted continuation

- **WHEN** the failed run followed an answer to a clarification and two members send `/retry`
- **THEN** one drafting attempt resumes the task with the accepted answer and its saved session
- **AND** the recorded project bases and revision history are preserved

### Requirement: Show and select the forum model

`/model` SHALL show one effective model for the configured forum. In General it SHALL offer buttons to select a model and in dedicated task topics it SHALL show the choice. harn SHALL accept changes only through General from a personal account on the existing allowlist. It SHALL validate each button against the currently configured models and persist the selection in SQLite. A repeated callback update SHALL have no additional effect.

#### Scenario: A member changes the model in General

- **WHEN** an allowlisted member selects an available model in General
- **THEN** `/model` shows that model in General and in task topics, including after restart
- **AND** replaying the same callback update after a later selection cannot restore the earlier choice

#### Scenario: A stale button or unauthorized caller attempts selection

- **WHEN** a callback comes from a task topic, another forum or a sender outside the allowlist, or selects a model no longer available
- **THEN** the callback cannot change the forum selection

### Requirement: Configure available forum models

`HARN_DRAFT_MODELS` SHALL accept a JSON array of available model IDs containing the default in `HARN_DRAFT_MODEL`. When the array is omitted, the default SHALL be the sole available model.

#### Scenario: No available-model list is configured

- **WHEN** the deployment sets `HARN_DRAFT_MODEL` and omits `HARN_DRAFT_MODELS`
- **THEN** the configured default is the only available model

#### Scenario: A previously selected model is removed

- **WHEN** the active configuration no longer includes the saved selection
- **THEN** harn displays and reserves future operations with `HARN_DRAFT_MODEL`
- **AND** operations with an existing model reservation continue with their saved model
