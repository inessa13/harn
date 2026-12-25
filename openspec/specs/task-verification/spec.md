# task-verification Specification

## Purpose

Establish whether the exact local commits for a recorded approval satisfy every project's required check.

## Requirements

### Requirement: Verify a fixed set of project commits

During development harn SHALL bind verification to one completed implementation, its recorded approval and the saved final SHA, base, `verification_image` and `verification_command` for every selected project. It SHALL run each command from a fresh checkout of that SHA in its own Docker container without access to other projects, the live workspace, hosting credentials, model secrets, SQLite or the Docker socket.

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

A failed required development check SHALL block all project publication and enter `FAILED` at `VERIFYING` with project, check, reason and retry route. A valid failing command result indicating a code defect SHALL require implementation repair. An infrastructure failure SHALL allow retry of just the interrupted check with the same inputs and a fresh run ID.

#### Scenario: The second project's test fails
- **WHEN** the first check passes and the second reports a test failure
- **THEN** both branches remain local and the failed check's log is available for code repair

#### Scenario: Infrastructure prevents a valid result
- **WHEN** checkout, image setup or network access fails, a container times out, is killed or disappears before persistence, or its result is invalid
- **THEN** harn records an infrastructure failure and preserves completed checks
- **AND** an accepted retry resumes at the affected project without invoking Codex or repeating successful checks

### Requirement: Decide the outcome for the whole task

harn SHALL require successful results for every selected SHA from the same implementation before leaving development verification successfully. It SHALL atomically persist the resulting state and pending topic notice. Changed tasks SHALL enter `PUBLISHING`. An unchanged task SHALL enter `DONE` only with a saved rationale identifying existing coverage and passing checks on all bases.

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

### Requirement: Verify each rebased candidate independently

After every actual rebase or explicit confirmation of a current external head, harn SHALL run the selected project's saved `verification_command` in its saved `verification_image` on a clean checkout of the full candidate SHA in a fresh Docker container. It MUST isolate the check from other projects, working copies, credentials, model secrets, SQLite and the Docker socket. Only a recorded successful exit for that candidate and attempt SHALL permit its acceptance or push.

#### Scenario: The catalog has changed
- **WHEN** a rebase completes after project check settings changed in the catalog
- **THEN** only that project runs with the original verification inputs and no untracked files from conflict resolution
- **AND** a missing saved setting or unavailable candidate blocks the push without substituting current defaults, a previous pass or Codex's report

#### Scenario: Restart during checks
- **WHEN** harn restarts after reserving or launching a rebase check
- **THEN** it reconciles the unique run ID and persists the attempt, SHA, outcome, available exit code and sanitized diagnostics once before cleanup
- **AND** a late result for a superseded candidate cannot authorize publication

#### Scenario: Manual resolution already includes master
- **WHEN** a user confirms a current external SHA with changes relative to master
- **THEN** harn tests that exact SHA and rechecks the live inputs before accepting it without a push

### Requirement: Retry a failed rebase check in isolation

A failing command, infrastructure failure or missing valid result SHALL stop the rebase before push, merge or dispatch. harn SHALL preserve the failure and offer a new confirmed attempt for that project without reopening development or changing other projects' results.

#### Scenario: Failed test from Release
- **WHEN** the new commit fails the required check
- **THEN** the original PR head and release counts remain unchanged and the topic receives the alias, failed SHA, reason and retry action
- **AND** retry revalidates the inputs and runs a fresh container with a new run ID before any push

#### Scenario: New input on retry
- **WHEN** the approved inputs or remote revisions no longer match the failed attempt
- **THEN** harn rejects reuse of the candidate and its results and requires a fresh eligible preview

### Requirement: Reuse dependency images
harn SHALL build local images from trusted instructions and only regular allowlisted dependency files of the clean candidate. The versioned SHA256 key SHALL include project identity, platform, pinned bases, instructions and installation inputs. Checks SHALL use the resolved image ID in a fresh restricted container without package capabilities.

#### Scenario: Source changes or a consistent harn version bump
- **WHEN** only code, tests, documentation or harn's matching project and root lock versions change
- **THEN** the cached image serves the new checkout without downloading or installing third-party packages

#### Scenario: A dependency or profile changes
- **WHEN** a required input changes and no matching image exists
- **THEN** one serialized build prepares the locked environment and the attempt records a miss, build duration and size

### Requirement: Recover and explain attempts
harn SHALL journal preparation, key, image ID, cache outcome, timings and result for each attempt and expose progress in /details. The 30 minute deadline SHALL include image preparation.

#### Scenario: Restart during preparation or tests
- **WHEN** the orchestrator recovers a pending attempt
- **THEN** it reconciles any completed image or existing container without repeating tests and removes temporary resources after recording the result

#### Scenario: Invalid dependency inputs
- **WHEN** candidate files are invalid or disagree with the lock
- **THEN** the failure identifies a defect while Docker, network and storage failures are infrastructure interruptions

### Requirement: Limit local image storage
harn SHALL normally retain the last two successfully used versions per alias and protect images for active checks and unfinished tasks. Automatic eviction SHALL only target owned labeled verification images.

#### Scenario: Low disk space
- **WHEN** less than 3 GiB is free before a build
- **THEN** harn evicts eligible images least recently used first and reports insufficient space if the threshold remains unmet
