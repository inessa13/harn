## MODIFIED Requirements

### Requirement: Inspect the published pull request by identity

Both adapters SHALL read the recorded PR by provider, repository and number for rebase and release checks. They SHALL distinguish open, merged, closed without merge and uncertain states, report source and destination identities and revisions, and expose evidence for checking head and merge ancestry against `master`.

#### Scenario: The live destination differs from the saved publication
- **WHEN** someone retargeted a PR and deleted its source branch after merging
- **THEN** harn can inspect the original PR's recorded head, live destination and merge result without searching by the old target or requiring a local workspace

#### Scenario: The source is a fork
- **WHEN** a PR has the expected branch name and commit but its source identifies another repository
- **THEN** both actions fail without pushing, merging or dispatching

## ADDED Requirements

### Requirement: Distinguish ancestry from merge readiness

On GitHub.com and Bitbucket Cloud harn SHALL identify the live master tip, determine whether it is an ancestor of the task head and assess merge readiness separately. For a rebase it SHALL require the recorded open PR between the registered repository's exact task branch and master, with the expected full source SHA confirmed by Git and the provider. An inconclusive identity or ancestry check MUST block the write.

#### Scenario: Conflicted pull request
- **WHEN** an otherwise eligible PR lacks the live master tip and the provider reports a conflict
- **THEN** harn can preview and perform a confirmed rebase without treating the PR as ready for merge

#### Scenario: A readiness failure alone is insufficient
- **WHEN** the head contains master but the provider reports pending checks or an unknown merge status
- **THEN** harn cannot merge and does not rewrite the branch to clear that status

#### Scenario: Wrong destination or stale evidence
- **WHEN** an open PR targets a branch other than master, has been replaced, or its source SHA differs from the remote branch tip before replay
- **THEN** harn refuses the operation without retargeting or creating a PR

#### Scenario: Provider propagation delay
- **WHEN** Git reports the tested new head but the recorded PR still reports the previous head
- **THEN** harn repeats only read checks until it can reconcile the same PR and revision
- **AND** it neither declares success nor requests a merge while the evidence is inconclusive
