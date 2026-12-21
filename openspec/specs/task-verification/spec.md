# task-verification Specification

## Purpose

Establish whether the exact local commits for a recorded approval satisfy every project's required check.

## Requirements

### Requirement: Verify a fixed set of project commits

harn SHALL bind verification to one completed implementation, its recorded approval and the saved final SHA, base, `verification_image` and `verification_command` for every selected project. It SHALL run each command from a fresh checkout of that SHA in its own Docker container without access to other projects, the live workspace, hosting credentials, model secrets, SQLite or the Docker socket.

#### Scenario: Only one project changed
- **WHEN** a task changes the first project and leaves the second at its base
- **THEN** harn checks the first local commit and the second base with their respective prepared settings even if the catalog or default branch has changed
- **AND** ignored files and installed dependencies in the implementation workspace are absent and check output cannot modify that workspace

#### Scenario: Incomplete or unavailable inputs
- **WHEN** a selected project lacks a saved head or its exact commit cannot be checked out
- **THEN** verification fails at that project without substituting a branch tip or accepting the agent's test report

### Requirement: Recover individual verification attempts

harn SHALL persist a unique `run_id` before launch and keep a separate SQLite history of project attempts with implementation reference, alias, SHA, outcome, command exit code when available and captured logs. Automatic container removal MUST stay disabled. harn SHALL commit each terminal result and its effects once before removing the container.

#### Scenario: Restart during or after execution
- **WHEN** harn restarts with a launched check
- **THEN** it finds the container by run ID and resumes monitoring it or collects its exit status and logs if it has exited
- **AND** a restart after saving the result only repeats outstanding cleanup or delivery

#### Scenario: Stale completion
- **WHEN** a late result arrives for an attempt superseded by a retry or a new implementation
- **THEN** it cannot change the current task state, count as current evidence or trigger another notification

### Requirement: Distinguish a defect from an interrupted check

A failed required check SHALL block all project publication and enter `FAILED` at `VERIFYING` with project, check, reason and retry route. A valid failing command result indicating a code defect SHALL require implementation repair. An infrastructure failure SHALL allow retry of just the interrupted check with the same inputs and a fresh run ID.

#### Scenario: The second project's test fails
- **WHEN** the first check passes and the second reports a test failure
- **THEN** both branches remain local and the failed check's log is available for code repair

#### Scenario: Infrastructure prevents a valid result
- **WHEN** checkout, image setup or network access fails, a container times out, is killed or disappears before persistence, or its result is invalid
- **THEN** harn records an infrastructure failure and preserves completed checks
- **AND** an accepted retry resumes at the affected project without invoking Codex or repeating successful checks

### Requirement: Decide the outcome for the whole task

harn SHALL require successful results for every selected SHA from the same implementation before leaving verification successfully. It SHALL atomically persist the resulting state and pending topic notice. Changed tasks SHALL enter `PUBLISHING`. An unchanged task SHALL enter `DONE` only with a saved rationale identifying existing coverage and passing checks on all bases.

#### Scenario: One or both branches advanced
- **WHEN** all checks pass and at least one head differs from its base
- **THEN** publication can consume the full set of verified SHAs, results and the associated approval

#### Scenario: Existing code satisfies the request
- **WHEN** all heads equal their bases, the rationale is present and every check passes
- **THEN** the topic receives “No changes required”, the rationale and each alias, base SHA and result
- **AND** harn creates no publication work, remote task branch or PR

#### Scenario: Unjustified unchanged task
- **WHEN** every head equals its base but the saved implementation has no rationale
- **THEN** harn reports a failure and cannot declare completion or publish code
