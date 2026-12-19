# Spec Delta

## MODIFIED Requirements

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

## ADDED Requirements

### Requirement: Repair a verified defect under the recorded approval

On an accepted retry of a verification defect, harn SHALL enqueue one `IMPLEMENTING` continuation in the saved Codex session and workspace with the failed alias, SHA, command, exit code and error log. It SHALL retain the recorded approval for code fixes and require a new recorded approval only if requirements change.

#### Scenario: Code repair suffices
- **WHEN** Codex fixes the failing project without revising requirements
- **THEN** harn saves a new implementation result under the same approval and independently checks every selected project again
- **AND** an earlier success cannot satisfy the new verification request

#### Scenario: The fix requires a different requirement
- **WHEN** Codex returns the affected requirement, reason and options
- **THEN** harn enters `WAITING_CLARIFICATION` and follows the existing clarification, drafting, review and recording flow before implementation resumes
