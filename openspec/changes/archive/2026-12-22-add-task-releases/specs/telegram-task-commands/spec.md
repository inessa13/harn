# Spec Delta

## MODIFIED Requirements

### Requirement: Command discovery

harn SHALL publish `/help`, `/repos`, `/status`, `/details`, `/clearchat`, `/retry`, `/model`, `/releases` and `/rollback` with English descriptions in the configured forum group's command menu. In any topic of that group, including General, `/help` SHALL explain the listed commands, where to use them and how to submit a task.

#### Scenario: A member needs their first task

- **WHEN** an authorized member opens the group's command menu and selects `/help` in General
- **THEN** the listed menu commands appear in the English help reply with a two-line example using `repos:` on the first line and a description on the second
- **AND** the reply directs the member to a dedicated topic for task registration and inspection
- **AND** help explains that `/clearchat` removes tracked messages under 48 hours old in a dedicated topic and requires the bot to have deletion rights
- **AND** help describes `/retry` as resuming failed preparation, drafting, recording, implementation or verification, or starting pre-upgrade drafting, recording, implementation or verification in its dedicated topic
- **AND** help explains where `/model` displays the current choice and where members can change it
- **AND** help explains the topic scope of `/releases [project [page]]`, `/rollback project [SHA]` and release confirmation through `/details`

## ADDED Requirements

### Requirement: Inspect release progress in the task topic

For `DONE` tasks with published changes, `/status` SHALL include released and total service counts. `/details` SHALL show each published project's release state, available commit, PR and run links, safe failure or reconciliation guidance and eligible actions from saved records. This SHALL work for earlier publications without replaying completion.

#### Scenario: An older publication has no release records
- **WHEN** an allowlisted member requests `/details` in the original topic of published task 8 after upgrade
- **THEN** the bot shows the original publication data and a release button for each confirmed change even without the original keyboard
- **AND** viewing details performs no remote write

#### Scenario: An earlier attempt failed
- **WHEN** a member inspects a task with one released service and one failed deployment
- **THEN** status shows `DONE` and `1/2` and details offer a deployment retry only for the failed service
- **AND** `/retry` cannot release the task or restart development

### Requirement: Confirm one service in context

Only a personal account on the existing allowlist in the configured forum and original task topic SHALL be able to request a release. The bot SHALL show the task, service, staging environment, PR, branches, commit, intended action, applicable divergence warning and `Confirm release` and `Cancel` buttons. Confirmation and cancellation SHALL be single-use and bound to the requester, chat, topic, task, project, action and checked revisions.

#### Scenario: A member reviews an open PR
- **GIVEN** task 42 published harn PR 15 from its verified task branch to `master`
- **WHEN** an allowlisted member selects `🚀 Release harn` for task 42
- **THEN** the preview identifies PR 15, `ai/task-42 → master` and the verified commit and explains that the resulting merge commit will be deployed to staging
- **AND** cancelling the preview invalidates it and leaves both provider and release state unchanged

#### Scenario: Deployment only
- **WHEN** a member reviews a proven manual merge or a deployment retry
- **THEN** the preview shows the precise deployment candidate and states that no merge will occur

#### Scenario: Invalid or unauthorized callback
- **WHEN** another member, a removed user, a different topic or a tampered, cancelled, stale or replayed callback attempts to authorize an action
- **THEN** harn performs no merge or dispatch and an unauthorized caller cannot cancel the request

### Requirement: Deliver release events to the original topic

For chat-initiated attempts harn SHALL queue the run link and eventual result for reliable original-topic delivery. Success SHALL identify task, service, staging, deployed commit, PR and updated progress, with `View deployment` and remaining eligible actions. The bot SHALL announce full release once all published services succeed. Provider activity outside chat MUST NOT generate unsolicited notices.

#### Scenario: Two services finish independently
- **WHEN** the first service succeeds and the second is pending
- **THEN** the bot reports `1/2` with the first deployment link and a button for the second service
- **WHEN** the second succeeds and the result is replayed after restart
- **THEN** progress is `2/2` and the bot queues one full-task release announcement

#### Scenario: Deployment fails or cannot be verified
- **WHEN** a chat-initiated deployment fails or its result is uncertain
- **THEN** the original topic receives the affected service, safe reason, available run link and appropriate retry or reconciliation guidance without claiming success

### Requirement: Restrict release history to registered projects in task topics

In General and topics without a task, `/releases` SHALL summarize the latest successful staging deployment of each available project. In task topics it SHALL use only the aliases and repository identities saved at registration, including unchanged projects. The same scope SHALL apply before any project API access on explicit history requests, page navigation and project selection from history.

#### Scenario: Global browsing
- **WHEN** a member sends `/releases` in General or a dedicated topic without a task
- **THEN** the overview covers all available catalog projects and reports unavailable deployment history per project

#### Scenario: Unchanged service in a task
- **WHEN** a task registered `harn` and `ws2` but only `harn` changed
- **THEN** `/releases` covers both projects and `/releases ws2` shows its staging history without granting a task release button
- **AND** later catalog additions or a reassigned alias cannot expand that scope

#### Scenario: Explicit or stale selection outside scope
- **WHEN** a member requests an outside project by name, page number or callback from an older unscoped listing
- **THEN** harn explains the task restriction without querying that project's API

### Requirement: Preserve deployment history and rollback

Within the permitted history scope `/releases <project> [page]` SHALL show provider history including manual deployments, ten entries per page, UTC times, navigation and the latest successful deployment marked `Current`. Existing rollback buttons and the standalone `/rollback` command SHALL retain their selection and confirmation rules subject to service-level exclusion.

#### Scenario: A manual deployment is current
- **WHEN** the latest success is manual, a newer run failed and the member navigates between history pages
- **THEN** the manual success remains current, failed deployments are ineligible and earlier distinct successes remain selectable for confirmed rollback
- **AND** the manual run generates no automatic chat notification
