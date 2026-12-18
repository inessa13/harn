# specification-drafting Specification

## Purpose

Turn a prepared workspace and the team's replies into a validated shared specification whose exact revision can be approved in the original task topic.

## Requirements

### Requirement: Start a task-scoped drafting session

harn SHALL enqueue new drafting work atomically with successful preparation. Tasks already in `SPEC_DRAFTING` on upgrade SHALL wait for a topic `/retry`. It SHALL run at most one agent at a time by default. Each run SHALL have a durable run ID, a task-specific Codex session and a stable workspace path. Drafting SHALL use the task description and read-only project sources. The worker SHALL have access to the shared change and the model through the internal proxy.

#### Scenario: A prepared task survives an upgrade

- **WHEN** harn starts with two existing prepared tasks in `SPEC_DRAFTING`
- **THEN** both tasks wait with their registered bases and no runs
- **WHEN** a member sends `/retry` twice in one task’s topic and harn restarts
- **THEN** only that task gets one initial run using its original workspace, and harn records its thread ID
- **AND** the agent can edit the shared specification and cannot write either checkout or access the Docker socket, SQLite, Git hosting credentials or upstream model key

### Requirement: Continue a clarification in the task topic

When the agent returns questions, harn SHALL enter `WAITING_CLARIFICATION`, post them in one message in the original topic and release the worker. An authorized member's reply to the current question message SHALL schedule one continuation of the same Codex thread with the answer.

#### Scenario: Two members respond after a restart

- **WHEN** two allowlisted members reply to the same current question after a restart
- **THEN** the first accepted reply returns the task to `SPEC_DRAFTING` and one run receives the answer
- **AND** redelivery, a reply to an older question or a reply outside the authorized topic cannot start another run

#### Scenario: Another task can run

- **WHEN** the first task awaits clarification or approval and a second prepared task is ready
- **THEN** the second task can start drafting with its own session and workspace

### Requirement: Display a validated revision

harn SHALL capture a numbered immutable SQLite snapshot after a successful run, valid drafting result and successful `openspec validate task-<id> --strict`. The shared change SHALL contain `proposal.md`, `design.md`, `tasks.md` and nonempty delta specs under `specs/`. Every newly captured file SHALL be readable as UTF-8.

#### Scenario: A draft passes validation

- **WHEN** a completed draft passes validation
- **THEN** harn saves the relative paths and exact file bytes, summary and SHA-256 as the next revision and enters `WAITING_APPROVAL`

### Requirement: Read a saved review in Telegram

harn SHALL send the revision summary and a card showing its number, SHA-256, **Read vN** and, when eligible, **Approve vN** in the original topic. The reader SHALL use the saved SQLite snapshot bound to the card.

#### Scenario: A member reads a long specification on a phone

- **WHEN** an allowlisted member taps **Read vN** on a review card in the task's topic
- **THEN** the bot opens a file list with relative paths in that topic
- **AND** selecting a path displays the file in pages, with **Previous**, **Next** and **Files** as applicable
- **AND** navigation edits the same reader message and uses the SQLite snapshot identified by the card's revision and hash, even if the workspace has changed
- **AND** an unauthorized member or a callback in another topic cannot retrieve the snapshot

#### Scenario: A member requests an edit

- **WHEN** an allowlisted member replies to the current revision's summary or review card with feedback before approval
- **THEN** harn immediately invalidates approval, withdraws its button and schedules one continuation with the feedback
- **AND** the earlier revision remains readable and a subsequent validated draft is displayed as the next revision with a summary of the changes

#### Scenario: A pending ZIP review survives an upgrade

- **WHEN** harn upgrades with a task in `WAITING_APPROVAL` and its pending review was published as a ZIP or awaits delivery
- **THEN** harn publishes a card with the saved revision number and hash without starting another Codex run
- **AND** the prior ZIP button cannot approve the revision, existing approvals remain recorded, and an interrupted card delivery resumes from SQLite

#### Scenario: A saved revision contains an unreadable file

- **WHEN** a saved legacy snapshot contains a file that cannot be read as UTF-8
- **THEN** the review card identifies its relative path and allows members to request an edit
- **AND** readable files remain available and approval is offered only once a readable revision is published

### Requirement: Accept approval of the displayed snapshot

harn SHALL accept approval only from an authorized personal account in the original group and topic from the current review card. It SHALL bind the action to the task, revision number and snapshot hash. A single SQLite transaction SHALL record the revision, hash, member ID and UTC approval time, enter `RECORDING_SPEC` and enqueue one recording operation for the approved revision.

#### Scenario: Approval races with feedback or a repeated click

- **WHEN** an approval and feedback arrive concurrently, or an approval update is redelivered
- **THEN** only the first eligible action changes the review state and at most one approval exists
- **AND** a superseded button, wrong hash, wrong topic or unauthorized member cannot approve any revision

### Requirement: Recover an interrupted run or delivery

harn SHALL recover the active run by its persisted ID, save its terminal result and the resulting state and pending topic notice once, then remove its container. A timeout, missing launched container, unsuccessful exit, malformed result or failed artifact validation SHALL produce a member-readable drafting failure. Retrying SHALL repeat only the interrupted drafting operation for that task.

#### Scenario: The orchestrator restarts around completion

- **WHEN** harn restarts while a worker is running or after it exits
- **THEN** it resumes monitoring or collects that run's result, and replay cannot create a second revision or question
- **AND** pending delivery resumes in the original topic

#### Scenario: An invalid draft needs another attempt

- **WHEN** the worker claims a completed draft but required files are missing or strict validation fails
- **THEN** the task enters `FAILED`, the topic and details identify the drafting failure, and approval is unavailable
- **AND** an accepted retry uses the saved workspace and resumes the thread when one was recorded

### Requirement: Fix the model at drafting reservation

harn SHALL resolve the effective forum model when reserving a drafting run and persist it with the reservation. It SHALL use that model when dispatching or recovering the run, including a Codex continuation or a drafting attempt queued by `/retry`.

#### Scenario: A member changes the model during drafting

- **WHEN** a member changes the forum model while a run is reserved or running
- **THEN** that run finishes using its saved model, including across a restart
- **AND** the next reservation resolves the new selection even if its inputs were queued earlier

### Requirement: Reopen requirements during implementation

Codex SHALL fix code and tests under the current approval. When an approved requirement must change, harn SHALL accept a structured reason, affected requirement and options, enter WAITING_CLARIFICATION and deliver them to the task topic.

#### Scenario: A daily report replaces an hourly report
- **WHEN** only daily totals exist and an authorized member replies to the current question accepting daily reports
- **THEN** the first valid reply resumes SPEC_DRAFTING in the same session with read-only sources and preserves partial implementation
- **AND** implementation resumes under the same task ID only after validation, review, approval and a separate recorded commit for the new revision
