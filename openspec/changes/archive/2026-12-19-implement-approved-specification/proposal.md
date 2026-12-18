# Proposal

## Why

Recording an approval currently leaves a task idle in IMPLEMENTING. The team needs a recoverable way to implement that exact revision and identify the commits ready for verification.

## What Changes

- Resume Codex after recording and give it writable project checkouts and dependency access.
- Persist agent test reports and independently inspected local SHAs.
- Route requirement changes through another review and recording cycle.

## Capabilities

### New Capabilities

- `task-implementation` covers execution, Git checks and handoff to verification.

### Modified Capabilities

- `approved-specification-recording` queues implementation on confirmation.
- `specification-drafting` resumes after implementation questions.
- `telegram-task-commands` supports implementation inspection and recovery.

## Impact

Changes affect SQLite migrations, worker scheduling, Docker Compose networking and topic messages. Independent verification, publication and pull requests remain separate.
