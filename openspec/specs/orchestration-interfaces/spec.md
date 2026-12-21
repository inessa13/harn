# orchestration-interfaces Specification

## Purpose

Keep task transitions and recovery consistent when the underlying execution, chat, tracking or hosting adapter changes.

## Requirements

### Requirement: Keep lifecycle decisions in the core

The core SHALL apply events, task transitions and retry decisions using provider-independent values. `RuntimeRunner` SHALL manage run execution and recovery by ID, `ChatNotifier` SHALL deliver messages and buttons, `TaskTracker` SHALL expose task records and history, and `GitProvider` SHALL supply repository data, commit links and PR operations. Telegram, Docker and hosting SDK or wire types MUST stay inside adapters.

#### Scenario: Substitute a hosting adapter
- **WHEN** identical verification and publication events are replayed with GitHub and Bitbucket adapters
- **THEN** the core takes the same state transitions and recovery decisions without inspecting provider response formats

#### Scenario: Run without live infrastructure
- **WHEN** test adapters simulate a container exit during restart, an interrupted PR request and a failed delivery
- **THEN** the core can reconcile the run, find the accepted PR and request redelivery without a Docker daemon, bot session or hosting API connection

### Requirement: Separate task history from operational progress

harn SHALL keep run attempts and publication operations separately from the task record. The core SHALL use durable operation identities to apply each result once while preserving task history across retries.

#### Scenario: Delivery is replayed after a retry
- **WHEN** the same completion event is received twice after a restart
- **THEN** task history and the operational records reflect one completion and one pending notification for that outcome
