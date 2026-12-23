## MODIFIED Requirements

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
