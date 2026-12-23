# task-release-rebase Specification

## Purpose

Keep a published task branch current with master while preserving its approved scope, verification history and pull request.

## Requirements

### Requirement: Rebase one published project in isolation

For a confirmed standalone or release request on a `DONE` task, harn SHALL compare the confirmed branch head with live `master`. If the head lacks that tip, harn SHALL rebase the task changes onto that exact tip in an isolated checkout. A standalone operation MUST NOT merge, dispatch a deployment or require staging configuration.

#### Scenario: Standalone update
- **WHEN** a member confirms Rebase for one of two published projects whose task commits replay cleanly
- **THEN** harn independently checks the new head, updates the same PR on success and stops with a Release action
- **AND** the original workspace, other project, task state and release counts remain unchanged

#### Scenario: Repeat after success
- **WHEN** the verified task head already contains the current master tip, including after a previous rebase
- **THEN** standalone Rebase reports that no update is needed without creating commits, running Codex, testing or pushing

#### Scenario: No safe replay
- **WHEN** the histories are unrelated or replay would leave no task changes to review
- **THEN** harn explains the condition and stops without replacing the remote head or claiming a release

#### Scenario: External input is behind
- **WHEN** a confirmed external commit lacks master
- **THEN** harn replays that input and verifies the final candidate before a leased push

### Requirement: Resolve conflicts within the recorded approval

On a replay conflict harn SHALL use Codex through the existing model proxy with the effective forum model reserved for the attempt. Codex SHALL consider the verified approved specification, the common base, both changes and accepted decisions. It SHALL resolve unambiguous conflicts automatically and request clarification for ambiguous choices. harn MUST retain the fact that a conflict occurred through all continuations.

#### Scenario: Task 11 conflicts with master
- **GIVEN** a disposable repository with open harn PR #8 from `ai/task-11` and overlapping edits to the same lines on master
- **WHEN** the approved behavior and the independent master change can both be preserved
- **THEN** Codex resolves the conflict without asking a member and harn verifies a candidate containing both changes
- **AND** a successful update retains PR #8 and cannot automatically authorize its merge

#### Scenario: Unsafe resolution
- **WHEN** the approval cannot be verified, the answer would change its scope, or the worker leaves unresolved conflicts or edits outside the conflict scope
- **THEN** harn stops with a safe reason and preserves the remote branch and approval

### Requirement: Resume a decision in the original topic

For each ambiguity harn SHALL persist the conflict context and ask a question in the task topic with alternatives and a recommendation. It SHALL resume with the first valid Reply to that question, support further rounds and allow the requester to cancel while waiting. A question or answer MUST NOT authorize release.

#### Scenario: Another member helps after restart
- **WHEN** an authorized teammate answers the first question, harn restarts and Codex needs a second decision
- **THEN** the same attempt resumes with its saved model, input revisions and first decision and accepts an answer only for the current question
- **AND** another service can proceed while the question is pending

#### Scenario: Cancellation wins a race
- **WHEN** cancellation is accepted before a pending answer
- **THEN** the attempt ends, the question becomes inactive and any late answer or worker result cannot trigger a push, merge or deployment

### Requirement: Preserve a verified history for each PR

harn SHALL journal rebase attempts in SQLite separately from initial publication and release, including identity, initiating action and actor, input and candidate SHAs, conflict decisions, check results and outcome. The effective verified head SHALL start at the original published SHA and advance only through verified updates confirmed on the same branch and the PR selected for each attempt. Rebasing MUST preserve `DONE`, original evidence and release progress.

#### Scenario: Multiple rewrites
- **WHEN** two rebases succeed and a third fails its check
- **THEN** the next operation uses the second confirmed head and all three attempts remain traceable to the original approval, PR and verification

#### Scenario: Unrecognized head
- **WHEN** the remote task branch or PR head differs from the effective head without explicit confirmation and successful verification
- **THEN** harn reports the mismatch without adopting, overwriting or releasing the unexpected commit

#### Scenario: PR replacement without a code change
- **WHEN** a member confirms the unique replacement PR for a current verified SHA
- **THEN** harn records the new PR without another test or push and preserves the original publication

### Requirement: Recover the same attempt

harn SHALL resume pending operations and notices from durable checkpoints, applying each result once. It MUST revalidate authorization, repository, PR and both remote revisions after a wait or restart and before a write. A change to the confirmed inputs MUST invalidate further writes under that confirmation, except for the attempt's own proven update.

#### Scenario: Master advances during verification
- **WHEN** the candidate passes but master has moved before push
- **THEN** harn discards the stale authorization, requests a fresh preview and makes no push or merge

#### Scenario: Restart during conflict resolution
- **WHEN** a worker has started or a question is pending at restart
- **THEN** harn recovers the same run or pending question without launching a duplicate or applying a decision twice
- **AND** if the exact operation cannot be recovered safely it reports the interruption and requires a fresh confirmed attempt before any new write

#### Scenario: Restart after a confirmed update
- **WHEN** the verified head was recorded but result delivery or release continuation is pending
- **THEN** harn resumes the saved next action exactly once without repeating the push or losing the requirement for fresh confirmation after a conflict
