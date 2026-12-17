# Spec Delta

## Purpose

Turn a prepared workspace and the team's replies into a validated shared specification whose exact revision can be approved in the original task topic.

## ADDED Requirements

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

Before offering approval, harn SHALL require a successful run, a valid drafting result, `proposal.md`, `design.md`, nonempty delta specs under `specs/` and `tasks.md` for the shared change. It SHALL require a successful `openspec validate task-<id> --strict`. It SHALL retain the validated file paths and bytes as an immutable numbered revision, enter `WAITING_APPROVAL` and send the revision summary, complete snapshot and bound “Approve vN” button to the topic.

#### Scenario: A revision is larger than a text message

- **WHEN** validation passes and the snapshot exceeds the Telegram message limit
- **THEN** members can retrieve the complete files with their relative paths and see the summary and approval for the same revision
- **AND** delivery retry uses the saved snapshot even if the workspace changes

#### Scenario: A member requests an edit

- **WHEN** an allowlisted member replies to the current revision with feedback before approval
- **THEN** harn immediately invalidates its approval button and schedules a continuation with the feedback
- **AND** a subsequent validated draft is displayed as the next revision with a summary of the changes

### Requirement: Accept approval of the displayed snapshot

harn SHALL accept approval only from an authorized personal account in the original group and topic for the current review. It SHALL bind the action to the task, revision number and snapshot hash. A single SQLite transaction SHALL record the revision, hash, member ID and UTC approval time and enter `RECORDING_SPEC` for the later meta-repository write.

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
