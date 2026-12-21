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

harn SHALL accept a structured change summary or a rationale identifying existing coverage, each with test results. It SHALL independently inspect every checkout without secrets and atomically persist all final SHAs, the agent report, VERIFYING, one verification request for that implementation and a topic notice.

#### Scenario: Some projects change
- **WHEN** one or more selected branches advance
- **THEN** harn saves the inspected heads including the base SHA for every unchanged project

#### Scenario: Existing code suffices
- **WHEN** all heads match the bases
- **THEN** harn requires the rationale before handing off all base SHAs

#### Scenario: Attempt fails
- **WHEN** a worker times out, disappears, fails, returns invalid output or leaves a wrong origin, wrong branch, divergent history or dirty checkout
- **THEN** harn records FAILED at IMPLEMENTING with a reason and keeps the workspace and thread for retry

#### Scenario: The handoff is interrupted
- **WHEN** the orchestrator restarts around completion of a successful implementation
- **THEN** the report, complete head set, state, notice and verification request commit together or all remain pending for recovery
- **AND** replay of completion cannot schedule duplicate verification

### Requirement: Repair a verified defect under the recorded approval

On an accepted retry of a verification defect, harn SHALL enqueue one `IMPLEMENTING` continuation in the saved Codex session and workspace with the failed alias, SHA, command, exit code and error log. It SHALL retain the recorded approval for code fixes and require a new recorded approval only if requirements change.

#### Scenario: Code repair suffices
- **WHEN** Codex fixes the failing project without revising requirements
- **THEN** harn saves a new implementation result under the same approval and independently checks every selected project again
- **AND** an earlier success cannot satisfy the new verification request

#### Scenario: The fix requires a different requirement
- **WHEN** Codex returns the affected requirement, reason and options
- **THEN** harn enters `WAITING_CLARIFICATION` and follows the existing clarification, drafting, review and recording flow before implementation resumes
