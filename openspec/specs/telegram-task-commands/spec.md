# telegram-task-commands Specification

## Purpose

Authorized forum members can discover usable projects, inspect the task associated with their Telegram topic and clear recent messages from that topic.

## Requirements

### Requirement: Command discovery

harn SHALL publish `/help`, `/repos`, `/status`, `/details`, `/delete`, `/clearchat`, `/retry`, `/model`, `/releases` and `/rollback` with English descriptions in the configured forum group's command menu. In any topic of that group, including General, `/help` SHALL explain the listed commands, where to use them and how to submit a task.

#### Scenario: A member needs their first task

- **WHEN** an authorized member opens the group's command menu and selects `/help` in General
- **THEN** the listed menu commands appear in the English help reply with a two-line example using `repos:` on the first line and a description on the second
- **AND** the reply directs the member to a dedicated topic for task registration and inspection
- **AND** help explains that `/clearchat` removes tracked messages under 48 hours old in a dedicated topic and requires the bot to have deletion rights
- **AND** help describes `/retry` as resuming failed preparation, drafting, recording, implementation or verification, or starting pre-upgrade drafting, recording, implementation or verification in its dedicated topic
- **AND** help explains where `/model` displays the current choice and where members can change it
- **AND** help explains the topic scope of `/releases [project [page]]`, `/rollback project [SHA]` and release confirmation through `/details`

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

### Requirement: Discover available repository aliases

In General and dedicated topics, `/repos` SHALL list the current catalog's project aliases in alphabetical order, including only entries with a nonblank URL. Members SHALL be able to read successive pages of long lists.

#### Scenario: Available and reserved aliases

- **WHEN** a member sends `/repos` and the catalog contains usable aliases `web` and `api` plus a reserved alias with an empty entry
- **THEN** the reply lists `api` followed by `web` and omits the reserved alias

#### Scenario: A second page is available

- **WHEN** a list spans several pages
- **THEN** the first reply shows the first page and how to request `/repos 2`
- **AND** with the same catalog, following successive pages covers each usable alias exactly once

#### Scenario: Empty or unavailable catalog

- **WHEN** a member requests the list and the catalog can be read but contains no usable aliases
- **THEN** the bot reports that there are no available repositories
- **WHEN** the catalog cannot be read
- **THEN** the bot reports a temporary catalog failure and suggests trying again

### Requirement: Display all configured repository settings

In General and dedicated topics, harn SHALL accept `/repos+` and `/repos+@MyBot` addressed to this bot under the same access rules as `/repos`. It SHALL return one block per available alias, in the same alphabetical order as `/repos`, with every configured key and value from one catalog revision. The description of the `/repos` menu entry and the `/help` reply SHALL explain how to type `/repos+` manually.

#### Scenario: The catalog gains a field

- **WHEN** an authorized member types `/repos+` and an available entry has a new field and an empty verification command
- **THEN** its block includes the new field and its value, and shows the empty command as `""`
- **AND** entries without a nonblank string URL are omitted

#### Scenario: The complete listing exceeds the Telegram text limit

- **WHEN** a member requests the detailed listing and its text exceeds the Telegram message limit
- **THEN** the member receives one UTF-8 text file containing all blocks from that revision in the originating topic

#### Scenario: Extra arguments

- **WHEN** a member sends `/repos+ 2`
- **THEN** the bot replies with usage for `/repos+` without arguments

### Requirement: Inspect the current topic's task

In a dedicated topic, harn SHALL resolve `/status` and `/details` from the task registered in the originating chat and topic. Both commands SHALL work while the catalog is unavailable.

#### Scenario: One-line status

- **WHEN** a member sends `/status` in the topic for task 1 in state `NEW`
- **THEN** the bot replies with one line, `Task #1 · NEW`

#### Scenario: No task in this topic

- **WHEN** a member sends `/status` or `/details` in a dedicated topic with no task, even if a neighboring topic has one
- **THEN** the bot explains how to register a task with `repos:` and leaves the topic available for registration

#### Scenario: Task command in General

- **WHEN** a member sends `/details` in General
- **THEN** the bot replies in General with directions to open the task's dedicated topic

### Requirement: Task details from the registration record

`/details` SHALL show the task ID, current state, creation time in UTC, original description and repository aliases saved at registration. When harn has no recorded creation time it SHALL display `Created: unknown`.

#### Scenario: A new registration survives restart

- **WHEN** a task is registered with two projects, another valid request arrives in the same topic, and a member sends `/details` after a restart
- **THEN** the reply gives the original ID, creation time, description and both original aliases, even if the catalog has since changed

#### Scenario: Existing deployment upgrades

- **WHEN** a member requests details for a task created before timestamps were recorded
- **THEN** its original details are available and the creation field reads `Created: unknown`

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

### Requirement: Recover command replies

harn SHALL queue one reply per accepted command update, preserve pending replies across restarts and retry failed delivery to the original destination until delivery succeeds or Telegram confirms that the topic is missing.

#### Scenario: Redelivery after a failed send

- **WHEN** a send fails, harn restarts and Telegram redelivers the same command update
- **THEN** the original queued reply remains available for delivery in the same dedicated topic or General
- **AND** the duplicate update queues no additional reply

### Requirement: Delete a task topic after complete cleanup

harn SHALL offer **Delete topic** with a permanent deletion warning in the successful artifact or final release cleanup report and on a subsequent `/delete` in that task topic. Only a completed discard or fully completed release cleanup including workspace removal SHALL qualify. The bot MUST preserve existing links and MUST NOT automatically delete a topic.

#### Scenario: Delete a cleaned topic

- **WHEN** an allowlisted member presses the original bot button in its dedicated topic and the bot has deletion rights
- **THEN** harn rechecks cleanup and deletes the topic and its entire conversation without another confirmation
- **AND** task records, Git and deployment history and rollback remain available

#### Scenario: Reject an invalid or repeated request

- **WHEN** a click is unauthorized, forwarded, forged, replayed or bound to another message or topic, or cleanup is incomplete
- **THEN** harn issues no deletion request
- **WHEN** deletion is uncertain after an interruption
- **THEN** harn checks topic availability without replaying the destructive request

### Requirement: Reconcile missing topics in General

Every General `/status` SHALL recheck the title of each uncleaned task in that forum unless its topic is already known to be missing. The bot SHALL bound concurrency, coalesce simultaneous requests and report a timeout with partial results without blocking command intake. A dedicated-topic `/status` MUST NOT trigger a scan.

#### Scenario: A member manually removes an up-to-date topic

- **WHEN** title synchronization, delivery or a targeted check confirms a topic is missing
- **THEN** harn persists its absence, stops title and delivery retries, and preserves the task and any ongoing work
- **AND** General lists the task ID and state once under missing topics while cleanup is outstanding
- **AND** fully cleaned failures no longer count as failed tasks

#### Scenario: A title cannot be verified

- **WHEN** Telegram reports unchanged content, a closed topic, insufficient permissions, throttling or a temporary failure
- **THEN** harn does not infer topic loss or enable cleanup from General

### Requirement: Recover cleanup from General

An allowlisted member SHALL be able to request `/delete <id>` in General for a missing task topic in the same group. harn MUST verify absence, retain the task's existing cleanup eligibility rules and require confirmation from the requester on the original General prompt within ten minutes.

#### Scenario: Recover an eligible task

- **WHEN** the requester confirms a discard or full release cleanup for an eligible missing topic
- **THEN** harn runs the corresponding cleanup, reports its outcome in General and removes the problem on success
- **AND** no unrelated topic messages are forwarded to General

#### Scenario: Protect live or unresolved work

- **WHEN** the topic still exists, its absence is uncertain, or the task is active or has a partial or unresolved release
- **THEN** harn refuses to discard its artifacts from General

### Requirement: Clear messages in the current dedicated topic

Any allowlisted member SHALL be able to run `/clearchat` in a dedicated topic of the configured group, with or without a registered task. With Telegram deletion rights, harn SHALL clear eligible messages from members and the bot tracked in that topic through the command, including the command itself. The topic, its task and messages sent after the command SHALL remain available.

#### Scenario: Member clears a task topic

- **WHEN** an allowlisted member with an ordinary group account sends `/clearchat` in a topic with tracked messages younger than 48 hours
- **THEN** harn requests deletion of the eligible tracked messages in that topic and posts a short result there
- **AND** a neighboring topic retains its messages and `/status` still shows the original task and state

#### Scenario: Dedicated topic without a task

- **WHEN** a member clears a dedicated topic that has messages but no registered task
- **THEN** the cleanup runs and the topic remains available for its first registration

#### Scenario: General and unauthorized callers

- **WHEN** an allowlisted member sends `/clearchat` in General
- **THEN** harn directs the member to a dedicated topic and issues no deletion request
- **WHEN** a sender outside the allowlist or configured group invokes the command
- **THEN** harn stays silent and issues no deletion request

#### Scenario: History outside the deletion window

- **WHEN** a topic also contains messages from before tracking began, messages at least 48 hours old or the topic-creation service message
- **THEN** those messages remain and the result describes the cleanup as covering eligible tracked messages

#### Scenario: Missing permissions or partial cleanup

- **WHEN** the bot lacks the `can_delete_messages` right
- **THEN** it reports the required permission in the topic and leaves the conversation intact
- **WHEN** Telegram rejects part of a cleanup after some eligible messages have been processed
- **THEN** the result identifies the partial cleanup without claiming the entire history was cleared

#### Scenario: A cleanup is retried after restart

- **WHEN** harn restarts during cleanup and the command update is redelivered after new messages arrive
- **THEN** harn finishes the original selection and queues one result for the command
- **AND** later messages and other topics stay outside the selection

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

### Requirement: Inspect automatic drafting and review

For a task in `SPEC_DRAFTING`, `/details` SHALL explain that its workspace is ready and indicate whether drafting is queued or running. In `WAITING_CLARIFICATION` or `WAITING_APPROVAL` it SHALL identify the pending member action.

#### Scenario: A task reached drafting before the upgrade

- **WHEN** a member requests details for an existing prepared task with a failure recorded by an older release
- **THEN** the reply describes its current drafting state and omits the old failure

#### Scenario: A member inspects a revision awaiting review

- **WHEN** the member sends `/details` in a task's topic while its current revision is waiting for approval
- **THEN** harn identifies the revision and explains how to read the saved files, approve an eligible revision or reply with feedback

### Requirement: Start a previously prepared task from its topic

An allowlisted member SHALL be able to start drafting with `/retry` in the dedicated topic of a task that reached `SPEC_DRAFTING` before the upgrade and has no drafting run.

#### Scenario: A member retries one of two waiting tasks

- **WHEN** two prepared tasks have no drafting run and a member sends `/retry` twice in one task's topic
- **THEN** only that task enters the queue, with one initial run across redelivery and service restart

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

### Requirement: Inspect and retry specification recording

An allowlisted member SHALL be able to send `/retry` without arguments in the dedicated topic to start recording an existing approval from before the upgrade or retry a failure at `RECORDING_SPEC`. A replay or overlapping retry SHALL preserve one operation for the same task and revision. `/status` SHALL show the task state and `/details` SHALL show recording progress, its confirmed link or the recorded failure.

#### Scenario: A previously approved task is upgraded

- **WHEN** an allowlisted member sends `/retry` twice in the task's original topic and harn restarts
- **THEN** harn resumes one recording operation using the saved approval and archive

#### Scenario: The approved commit is confirmed

- **WHEN** a member inspects a task after recording
- **THEN** `/status` shows `IMPLEMENTING` and `/details` includes the confirmed revision SHA and commit link

### Requirement: Inspect and retry implementation

harn SHALL show the current state in /status and the recorded revision, implementation progress and available report, final SHAs or failure reason in /details. Authorized members SHALL be able to use /retry in the dedicated topic to start pre-upgrade IMPLEMENTING tasks and retry failures at that stage.

#### Scenario: Overlapping retries
- **WHEN** two members retry one eligible task and Telegram replays an update after restart
- **THEN** one attempt resumes the saved session and workspace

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

### Requirement: Inspect publication and receive partial results

`/status` SHALL show the current state during publication, failure and completion. `/details` SHALL show the recorded revision link, each project's verification result, verified SHA, publication progress, saved target and available PR links from SQLite. On publication failure harn SHALL immediately queue the available links, affected project when known, operation, safe reason and retry guidance for the original topic.

#### Scenario: Publication conflicts after one PR
- **WHEN** the second remote task branch differs from its verified SHA after the first PR opens
- **THEN** the failure notice and details include the first link, second alias and full expected and actual SHAs
- **AND** status shows `FAILED` even while the provider is unreachable

#### Scenario: Mixed task completes
- **WHEN** two projects pass and only one changes
- **THEN** status shows `DONE` and both the summary and details include two verification results and one PR link

### Requirement: Retry interrupted publication in the dedicated topic

`/help` SHALL explain publication retries. An allowlisted member SHALL be able to send `/retry` without arguments in the original topic after a `PUBLISHING` failure. harn SHALL acknowledge one accepted transition to `PUBLISHING`, clear the active failure and retain prior results. A retry MUST NOT start work for an active or completed publication.

#### Scenario: Two members retry after an API failure
- **WHEN** two members retry the same failure and Telegram replays an accepted update after restart
- **THEN** harn queues one continuation of the saved publication and preserves the already available links

#### Scenario: Retry after completion
- **WHEN** an authorized member sends `/retry` for a task in `DONE`
- **THEN** harn explains the current state without repeating any remote operation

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

#### Scenario: Invalid or unauthorized callback
- **WHEN** another member, a removed user, a different topic or a tampered, cancelled, stale or replayed callback attempts to authorize an action
- **THEN** harn performs no push, merge or dispatch and an unauthorized caller cannot cancel the request

#### Scenario: Release needs a branch update
- **WHEN** the verified branch lacks the current master tip
- **THEN** the preview explains that confirmation includes rebase, tests and updating the same PR, followed by automatic release on a clean replay or fresh confirmation after conflicts

### Requirement: Abbreviate revisions in release previews

Every `Confirm release` preview SHALL show only the first seven characters of each SHA and show behind/ahead counts for external changes when available. harn SHALL retain full SHAs in the saved snapshot and use full SHAs for confirmation checks and provider requests.

#### Scenario: Release preview includes an older PR destination
- **WHEN** a release requires a rebase and the PR reports a verified older destination
- **THEN** the preview abbreviates the verified head, current master, older destination and current staging SHA

#### Scenario: Deployment only
- **WHEN** a member reviews a proven manual merge or a deployment retry
- **THEN** the preview shows the first seven characters of the deployment candidate's SHA and states that no merge will occur

#### Scenario: Master changes without changing its displayed prefix
- **WHEN** master moves to a different commit with the same first seven SHA characters before release confirmation
- **THEN** harn rejects the confirmation and performs no push, merge or deployment

#### Scenario: Preview an external change
- **WHEN** Rebase or Release discovers a new SHA or PR
- **THEN** harn SHALL show both revisions or both PR links as applicable and list the planned steps in order
- **AND** Rebase SHALL direct users to Release for deployment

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

### Requirement: Show task branch divergence in the standalone rebase preview

The standalone rebase preview SHALL display the first seven characters of each SHA and include `Old dest` only when the PR destination is a proven older ancestor of live master. It SHALL show the counts of commits unique to live master and to the live task head as `N behind / M ahead`, including zero values. Counts SHALL be informational. Confirmation MUST revalidate full revisions independently of the counts.

#### Scenario: Diverged task branch and lagging PR destination
- **WHEN** live master has ten commits absent from the verified task branch, the task branch has one commit absent from master and the PR reports a proven older destination
- **THEN** the preview shows the abbreviated verified head, current master and `Old dest`, followed by `10 behind / 1 ahead`

#### Scenario: Identical tips
- **WHEN** the verified head and PR destination both equal live master
- **THEN** the preview omits `Old dest`, shows `0 behind / 0 ahead` and explains that no update or tests are needed

#### Scenario: Commit counts unavailable
- **WHEN** all required checks pass but either exact count is unavailable
- **THEN** the preview shows `behind/ahead unavailable` and the requester can still confirm
- **AND** a changed full revision invalidates confirmation even if its first seven characters match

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

### Requirement: Retire selected project controls on the originating message

On the first valid selection of Rebase or Release for a project, harn SHALL immediately retire both actions for that project on the clicked message and request the keyboard edit before external preflight. It SHALL preserve the message body, other projects and unrelated controls. Consumed confirmation and cancellation controls SHALL also disappear. Removing controls MUST NOT authorize any remote write.

#### Scenario: Select an action while the provider is slow
- **WHEN** an allowed member selects either action for harn on a completion summary, a result or a `/details` message listing two services
- **THEN** the bot promptly acknowledges the click and requests removal of the harn pair before waiting for catalog or provider reads
- **AND** the other service and any deployment link remain available, and a successful preview has its own confirmation and cancellation buttons

#### Scenario: The preview fails or is cancelled
- **WHEN** selection fails preflight or the requester cancels the preview
- **THEN** the used controls remain retired and the topic explains how to get eligible actions from a fresh `/details`
- **AND** the original message text remains visible even if its last keyboard row is removed

#### Scenario: Two clicks race or a message cannot be edited
- **WHEN** members tap opposite buttons on the same project row, an update is replayed or Telegram delays or refuses the edit
- **THEN** at most one selection wins for that message and project, and a visible retired button cannot start a second preview
- **AND** a delayed edit cannot restore other retired controls or suppress the winning preview or error

#### Scenario: Confirmation is consumed
- **WHEN** a requester confirms, cancels or encounters a stale confirmation after a valid preview
- **THEN** the preview loses both controls and replay cannot initiate work or create duplicate outcomes
- **AND** a valid confirmation remains subject to the existing single-use authorization and service reservation

#### Scenario: Someone tries another member's confirmation
- **WHEN** a callback is forged, from an unauthorized account or another topic, or uses someone else's confirmation
- **THEN** the bot leaves valid controls and authorization intact and posts no task information to the caller's topic

### Requirement: Report actionable failures in the task topic

For authorized Rebase and Release interactions, harn SHALL reliably post a readable error in the original topic for failures during selection, confirmation or execution, including refusals before an attempt exists. It SHALL identify the task, project, action, stage, known PR, specific cause, available evidence, effects and safe next step. A transient callback notification alone MUST NOT serve as the error report.

#### Scenario: Live master readings conflict
- **WHEN** the branch API and Git report different master tips for task #11 while preparing Rebase
- **THEN** the message names harn, PR #8, the preview stage, master and each source's revision, states that no branch update started and directs the member to refresh with `/details` once the tips agree
- **AND** the message remains readable after the callback expires and no attempt, push, merge or deployment is created

#### Scenario: A different check fails
- **WHEN** the PR is a draft, the source moved, a service is busy, a catalog read fails, staging changed or provider access is denied
- **THEN** the message distinguishes the actual failed check and gives a corresponding remedy, including expected and observed values or provider operation and status where safe
- **AND** harn excludes credentials, raw provider responses, callback secrets, stack traces, unfiltered logs and unrelated task information

#### Scenario: A later step fails
- **WHEN** verification fails, a push outcome is uncertain or a merge or deployment is blocked after a verified update
- **THEN** the topic distinguishes completed, skipped and uncertain steps and provides the relevant commit, check result or run link when available
- **AND** a definite failure explains how to retry safely while uncertainty directs the member to reconciliation without inviting a duplicate write

#### Scenario: Delivery is interrupted
- **WHEN** a valid click is accepted and the process restarts or Telegram temporarily rejects the error message
- **THEN** delivery resumes in the same topic without repeating a write, losing the explanation or scheduling a second report for a replayed update
- **AND** failure to answer the callback or edit the keyboard cannot prevent delivery

### Requirement: Dismiss a project release history page

Every nonempty `/releases <project> [page]` history page SHALL include a separate `Cancel` button. An allowlisted personal account in the original chat and topic SHALL be able to dismiss that bot message, including the release list, rollback controls and navigation. Dismissal MUST NOT query deployment providers, alter deployment history or create, confirm, cancel or interrupt a rollback.

#### Scenario: Close the harn release list
- **WHEN** a member selects Cancel on `/releases harn` in General or a permitted topic
- **THEN** the bot removes that history message with all its buttons, without deleting the command, other pages or an existing rollback confirmation
- **AND** repeated clicks and delayed navigation or rollback selections from the dismissed message have no effect

#### Scenario: Close a subsequent page
- **WHEN** a member opens a page using Previous, Next or an explicit page number, including a page without eligible rollback targets
- **THEN** that page has its own Cancel button that works even if the catalog or provider is unavailable
- **AND** opening a new history list remains possible and the existing Cancel on a rollback confirmation retains its requester-only meaning

#### Scenario: Deletion is unavailable
- **WHEN** Telegram rejects deletion of an existing history page but allows editing
- **THEN** the bot replaces the list with a short dismissal notice and clears the keyboard
- **AND** if removal and editing are both impossible, it reports the limitation in the original topic and keeps the dismissed controls inactive

#### Scenario: Invalid dismissal
- **WHEN** a caller is unauthorized or the callback does not belong to the original bot history message in that chat and topic
- **THEN** no message is removed or changed and no rollback or deployment operation starts
