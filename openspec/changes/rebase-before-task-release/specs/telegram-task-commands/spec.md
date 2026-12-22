## MODIFIED Requirements

### Requirement: Inspect release progress in the task topic

For `DONE` tasks with published changes, `/status` SHALL include released and total service counts. `/details` SHALL show progress, each published project's release state, current rebase stage, effective verified SHA, available commit, PR and run links, safe failure or reconciliation guidance and eligible actions from saved records. This SHALL work for earlier publications without replaying completion.

#### Scenario: An older publication has no release records
- **WHEN** an allowlisted member requests `/details` in the original topic of published task 8 after upgrade
- **THEN** the bot shows the original publication data and Rebase and Release buttons for each published open PR even without the original keyboard
- **AND** viewing details performs no remote write

#### Scenario: An earlier attempt failed
- **WHEN** a member inspects a task with one released service and one failed deployment
- **THEN** status shows `DONE` and `1/2` and details offer a deployment retry only for the failed service
- **AND** `/retry` cannot release the task or restart development

### Requirement: Confirm one service in context

Only a personal account on the existing allowlist in the configured forum and original task topic SHALL be able to request a release. The bot SHALL show the task, service, staging environment, PR, branches, commit, intended action including any required rebase, applicable divergence warning and `Confirm release` and `Cancel` buttons. Confirmation and cancellation SHALL be single-use and bound to the requester, chat, topic, task, project, action and checked revisions.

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
- **THEN** harn performs no push, merge or dispatch and an unauthorized caller cannot cancel the request

#### Scenario: Release needs a branch update
- **WHEN** the verified branch lacks the current master tip
- **THEN** the preview explains that confirmation includes rebase, tests and updating the same PR, followed by automatic release on a clean replay or fresh confirmation after conflicts

## ADDED Requirements

### Requirement: Offer independent project actions

For each published open PR harn SHALL display `🔄 Rebase <alias>` beside `🚀 Release <alias>` in the completion summary and `/details`. It SHALL use saved records for display, revalidate on selection and suppress competing actions during active or unresolved work. Known merged PRs SHALL retain only applicable deployment actions.

#### Scenario: Existing task 11
- **WHEN** a member opens `/details` for previously published task #11 with open harn PR #8 and no rebase history
- **THEN** the reply includes `Task #11 · DONE`, the PR link, verified commit, `Release progress: 0/1`, `🔄 Rebase harn` and `🚀 Release harn`
- **AND** neither an original keyboard nor access to the original working copy is required

#### Scenario: Inspect a running check
- **WHEN** one of two published projects is checking a new candidate
- **THEN** details distinguish its candidate and verification stage from its last verified head and original publication and keep the other project's eligible actions available
- **AND** status continues to show `DONE` and the existing release count

### Requirement: Confirm standalone rebase in context

Only an allowlisted personal account in the configured forum and original task topic SHALL be able to request a rebase. The preview SHALL show task, project, PR, source, verified head, current master, update and check plan, and explicitly exclude merge and deployment. `Confirm rebase` and `Cancel` SHALL be single-use and bound to requester, chat, topic, task, project, action and revisions.

#### Scenario: Review before rewriting
- **WHEN** a member selects Rebase and cancels the preview
- **THEN** no rebase starts and the old confirmation cannot be reused

#### Scenario: Unauthorized or stale request
- **WHEN** a different account, wrong topic, removed requester, replay or changed revision invalidates confirmation
- **THEN** the callback starts no work and an unauthorized caller cannot cancel another member's operation

### Requirement: Route rebase questions by Reply

The bot SHALL identify the task, project and conflict, explain options and a recommendation, and request a Telegram Reply to the current question. It SHALL accept one nonblank answer from any allowlisted personal account in the same forum topic per question. The requester SHALL be able to cancel a waiting rebase. `/details` SHALL identify pending delivery or the outstanding decision.

#### Scenario: Two projects have questions
- **WHEN** a teammate replies to the second project's current prompt
- **THEN** only that project resumes and the first question remains open
- **AND** ordinary messages, replies to prior rounds, unauthorized or cross-topic answers and replayed updates cannot advance either attempt

#### Scenario: Two answers race
- **WHEN** two valid replies arrive concurrently
- **THEN** only the first accepted answer and its author are recorded for that round and only one continuation is scheduled

### Requirement: Deliver rebase results and recovery actions

harn SHALL reliably queue questions and outcomes for the original topic and expose each project's latest outcome in `/details`. Results SHALL include the PR, relevant SHAs, conflict summary when applicable, check outcome and next action. Diagnostics MUST exclude credentials and raw logs. A retry SHALL use a fresh project confirmation and MUST NOT change the meaning of `/retry` on a completed task.

#### Scenario: Standalone success or no update
- **WHEN** a standalone operation confirms a new head or finds the head already current
- **THEN** the topic reports the verified commit, distinguishes a passed check from no update required and offers Release without starting it

#### Scenario: Conflict resolved during release
- **WHEN** a verified update after conflict resolution is confirmed on the PR
- **THEN** the topic explains what changed and offers a new release confirmation for the updated revision
- **AND** the original confirmation and any clarification answers cannot start the merge

#### Scenario: Failure or uncertainty
- **WHEN** a rebase fails definitively or the outcome of its push remains unknown
- **THEN** the bot gives a safe reason and offers a retry for a definite failure or reconciliation guidance for an uncertain write
- **AND** delivery resumes after restart without replaying the operation
