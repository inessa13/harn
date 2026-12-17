# Spec Delta

## Purpose

Let forum members ask questions in a task topic using the task's saved specification and prior exchanges.

## ADDED Requirements

### Requirement: Answer questions in the originating task topic

harn SHALL include `/ask` in the forum menu and help. It SHALL accept `/ask <text>` from an allowlisted personal account in a registered task's dedicated topic and reply there using ordinary Telegram text messages. It SHALL preserve the task's workflow state and existing handling of ordinary conversation, clarification replies and review feedback.

#### Scenario: A member asks before the first revision

- **WHEN** an allowlisted member uses `/ask <text>` in a registered topic with no saved revision
- **THEN** harn answers in the same topic using the task description and available question history

#### Scenario: A command is incomplete or outside a registered topic

- **WHEN** an allowlisted member sends a bare `/ask` in a registered topic
- **THEN** harn shows the required syntax
- **WHEN** a member uses it in General or an unregistered topic
- **THEN** harn directs the member to a registered task topic without submitting a model request

### Requirement: Freeze task context at acceptance

When harn accepts a question, it SHALL retain the task description, the latest saved revision at that point if present, and up to five most recent successful question–answer pairs from the same task topic. The request SHALL include at most 64 KiB of UTF-8 file text from that saved revision. If context is shortened to fit, the bot SHALL disclose that in the reply.

#### Scenario: The specification changes after a question is queued

- **WHEN** a member asks a follow-up after v1 is saved and v2 is saved before dispatch
- **THEN** the request uses v1, the description and up to five earlier pairs available when that question was accepted
- **AND** the request contains no exchanges from other topics

#### Scenario: The saved files exceed the model context budget

- **WHEN** the selected snapshot contains more than 64 KiB of UTF-8 file text
- **THEN** the request respects the limit and the topic reply says the file context was shortened

### Requirement: Fix the model at question reservation

harn SHALL persist the effective forum model when reserving a question and use it for that provider request.

#### Scenario: The forum model changes while a question is pending

- **WHEN** an authorized member changes the model before harn reserves a queued question
- **THEN** the reservation uses the newly selected model
- **AND** another selection after reservation leaves the reserved model in effect for that request

### Requirement: Recover an accepted question and its answer

harn SHALL persist the question and its answer in SQLite and associate one operation with each accepted Telegram update. It SHALL resume pending delivery of a saved answer after a restart. If a request may have reached the provider and its answer was not saved, harn SHALL report the failure in the original topic and invite the member to send `/ask` again.

#### Scenario: A Telegram update is redelivered

- **WHEN** Telegram redelivers an accepted `/ask` update before or after a restart
- **THEN** the update creates no additional model operation

#### Scenario: The service restarts around answer persistence

- **WHEN** harn restarts after saving an answer and before delivering all of it
- **THEN** it delivers the pending messages from SQLite
- **WHEN** harn restarts after the request may have been sent and before saving the answer
- **THEN** it reports the failure and does not automatically resubmit the request
