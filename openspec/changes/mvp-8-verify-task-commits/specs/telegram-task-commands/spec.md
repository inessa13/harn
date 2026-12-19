# Spec Delta

## MODIFIED Requirements

### Requirement: Command discovery

harn SHALL publish `/help`, `/repos`, `/status`, `/details`, `/clearchat`, `/retry` and `/model` with English descriptions in the configured forum group's command menu. In any topic of that group, including General, `/help` SHALL explain the listed commands, where to use them and how to submit a task.

#### Scenario: A member needs their first task

- **WHEN** an authorized member opens the group's command menu and selects `/help` in General
- **THEN** the listed menu commands appear in the English help reply with a two-line example using `repos:` on the first line and a description on the second
- **AND** the reply directs the member to a dedicated topic for task registration and inspection
- **AND** help explains that `/clearchat` removes tracked messages under 48 hours old in a dedicated topic and requires the bot to have deletion rights
- **AND** help describes `/retry` as resuming failed preparation, drafting, recording, implementation or verification, or starting pre-upgrade drafting, recording, implementation or verification in its dedicated topic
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

- **WHEN** a member sends `/retry` while the task is preparing, already queued for drafting or failed at a stage with no supported retry
- **THEN** harn explains why preparation cannot be retried in the current state and leaves the task unchanged
- **WHEN** a member supplies arguments to `/retry`
- **THEN** harn replies with usage and leaves the task unchanged

## ADDED Requirements

### Requirement: Inspect verification in the original topic

`/status` SHALL show the current state. `/details` SHALL distinguish Codex's report from independent results and show each alias, SHA, progress, available exit code and applicable next action. harn SHALL queue verification outcomes and failures for reliable delivery in the task topic with a safe explanation and no raw logs.

#### Scenario: A check fails
- **WHEN** verification fails on the second project
- **THEN** the notice and details identify the verification stage, alias, failed check and reason and explain whether `/retry` resumes coding or verification
- **AND** status shows `FAILED` and details retain the first project's result

#### Scenario: Successful delivery is interrupted
- **WHEN** Telegram is unavailable during the transition to `PUBLISHING` or unchanged `DONE`
- **THEN** status and details reflect the saved outcome and harn retries the original notice after restart without rerunning checks

### Requirement: Start or retry verification from the topic

An allowlisted member SHALL be able to use argument-free `/retry` in the task topic to start a pre-upgrade `VERIFYING` task without a verification request or resume a `FAILED` verification. harn SHALL acknowledge the selected route and accept at most one transition per eligible result or failure across concurrent requests, update replay and restart.

#### Scenario: Two tasks await upgrade
- **WHEN** two existing tasks have implementation results in `VERIFYING` and harn upgrades
- **THEN** both wait with `/details` explaining how to start verification
- **WHEN** a member sends `/retry` twice in one of the two topics
- **THEN** only that task starts one verification sequence using its saved inputs

#### Scenario: Retry after failure
- **WHEN** an authorized member retries a defect or infrastructure failure
- **THEN** the task returns to `IMPLEMENTING` for a defect or `VERIFYING` for infrastructure and the old failure ceases to be active

#### Scenario: Verification is already queued or running
- **WHEN** a member requests another retry while verification is active
- **THEN** harn explains the current state without scheduling a duplicate
