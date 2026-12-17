# Spec Delta

## MODIFIED Requirements

### Requirement: Command discovery

harn SHALL publish `/help`, `/repos`, `/status`, `/details`, `/clearchat` and `/retry` with English descriptions in the configured forum group's command menu. In any topic of that group, including General, `/help` SHALL explain the six commands, where to use them and how to submit a task.

#### Scenario: A member needs their first task

- **WHEN** an authorized member opens the group's command menu and selects `/help` in General
- **THEN** the six menu commands appear in the English help reply with a two-line example using `repos:` on the first line and a description on the second
- **AND** the reply directs the member to a dedicated topic for task registration and inspection
- **AND** help explains that `/clearchat` removes tracked messages under 48 hours old in a dedicated topic and requires the bot to have deletion rights
- **AND** help describes `/retry` as resuming failed preparation in the task's dedicated topic

### Requirement: Command access and addressing

harn SHALL answer commands only from authorized personal accounts in the configured forum group. It SHALL recognize both a bare slash command and one addressed to this bot and send the reply to its originating topic. Commands SHALL preserve task records except for the preparation transition authorized by an eligible `/retry`.

#### Scenario: Addressed command

- **WHEN** an authorized member sends `/help@MyBot` to the bot named MyBot in a dedicated topic
- **THEN** the member receives the same help in that topic as for `/help`

#### Scenario: Other bot or unauthorized sender

- **WHEN** a command names a different bot, comes from outside the configured group, or comes from an unauthorized sender
- **THEN** harn stays silent and leaves the task records unchanged

#### Scenario: Unknown command

- **WHEN** an authorized member sends an unrecognized slash command addressed to harn or without a bot name
- **THEN** the reply identifies it as an unknown command and points to `/help`

## ADDED Requirements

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

- **WHEN** a member sends `/retry` while the task is preparing, ready for drafting or failed at another stage
- **THEN** harn explains why preparation cannot be retried in the current state and leaves the task unchanged
- **WHEN** a member supplies arguments to `/retry`
- **THEN** harn replies with usage and leaves the task unchanged
