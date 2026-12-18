# task-implementation Specification

## Purpose

Implement a recorded approval in the task workspace and identify the local commits for independent verification.

## Requirements

### Requirement: Resume the approved revision

harn SHALL share one agent slot across drafting and implementation, bind each implementation attempt to a run ID, forum model, revision, approved digest and confirmed specification SHA, and resume the task thread. Before first use of a revision it SHALL verify and restore the SQLite archive into a writable working copy. Codex SHALL receive project aliases, base SHAs and check commands, mark completed tasks in tasks.md, install dependencies, run tests and commit locally as harn on ai/task-<id>.

#### Scenario: Worker access
- **WHEN** implementation starts
- **THEN** the worker has internet and proxy access and can write selected checkouts, the working change, its Codex home and temporary files
- **AND** the approved snapshot, Git credentials, API key, database and Docker socket stay outside the worker

#### Scenario: Restart during implementation
- **WHEN** harn restarts after creating a worker or before saving its result
- **THEN** it reconciles the same container and reservation without overwriting progress or starting a second agent

### Requirement: Check and save local results

harn SHALL accept a structured change summary or a rationale identifying existing coverage, each with test results. It SHALL independently inspect every checkout without secrets and atomically persist all final SHAs, the agent report, VERIFYING and a topic notice.

#### Scenario: Some projects change
- **WHEN** one or more selected branches advance
- **THEN** harn saves the inspected heads including the base SHA for every unchanged project

#### Scenario: Existing code suffices
- **WHEN** all heads match the bases
- **THEN** harn requires the rationale before handing off all base SHAs

#### Scenario: Attempt fails
- **WHEN** a worker times out, disappears, fails, returns invalid output or leaves a wrong origin, wrong branch, divergent history or dirty checkout
- **THEN** harn records FAILED at IMPLEMENTING with a reason and keeps the workspace and thread for retry
