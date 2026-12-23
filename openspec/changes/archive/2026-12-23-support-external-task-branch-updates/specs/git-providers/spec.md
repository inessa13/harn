## MODIFIED Requirements

### Requirement: Inspect the published pull request by identity

Both adapters SHALL read the selected PR by provider, repository and number for rebase and release checks. They SHALL distinguish open, merged, closed without merge and uncertain states, report source and destination identities and revisions, and expose evidence for checking head and merge ancestry against `master`.

#### Scenario: The live destination differs from the saved publication
- **WHEN** someone retargeted a PR and deleted its source branch after merging
- **THEN** harn can inspect the original PR's recorded head, live destination and merge result without searching by the old target or requiring a local workspace

#### Scenario: The source is a fork
- **WHEN** a PR has the expected branch name and commit but its source identifies another repository
- **THEN** both actions fail without pushing, merging or dispatching

#### Scenario: A replacement PR exists
- **WHEN** a task branch has a closed PR and one open PR to master within its registered repository
- **THEN** both providers SHALL select the open PR across all pages and verify its identity and head
- **AND** harn SHALL pin the number and URL for the confirmed operation and its recovery

#### Scenario: No unique open PR
- **WHEN** no eligible open PR exists for an unmerged task or multiple open PRs match
- **THEN** harn SHALL ask the user to open a PR or resolve ambiguity without creating one

### Requirement: Distinguish ancestry from merge readiness

On GitHub.com and Bitbucket Cloud harn SHALL identify the live master tip, determine whether it is an ancestor of the task head and assess merge readiness separately. For a rebase it SHALL require the selected open PR between the registered repository's exact task branch and master, with the expected full source SHA confirmed by Git and the provider. An inconclusive identity or ancestry check MUST block the write.

#### Scenario: Conflicted pull request
- **WHEN** an otherwise eligible PR lacks the live master tip and the provider reports a conflict
- **THEN** harn can preview and perform a confirmed rebase without treating the PR as ready for merge

#### Scenario: A readiness failure alone is insufficient
- **WHEN** the head contains master but the provider reports pending checks or an unknown merge status
- **THEN** harn cannot merge and does not rewrite the branch to clear that status

#### Scenario: Wrong destination or stale evidence
- **WHEN** an open PR targets a branch other than master, has been replaced after preview, or its source SHA differs from the remote branch tip before replay
- **THEN** harn refuses the operation without retargeting or creating a PR

#### Scenario: Provider propagation delay
- **WHEN** Git reports the tested new head but the recorded PR still reports the previous head
- **THEN** harn repeats only read checks until it can reconcile the same PR and revision
- **AND** it neither declares success nor requests a merge while the evidence is inconclusive

### Requirement: Verify the live destination independently of the PR snapshot

For an open PR on GitHub.com or Bitbucket Cloud, harn SHALL distinguish the destination commit reported on the PR from the live master tip. A lagging destination SHALL permit rebase evaluation only when it is a proven ancestor of the live tip, Git and the branch API agree on master, and Git and the selected PR agree on the task head pinned for the operation. Repository, branch, PR identity and draft checks MUST still pass.

#### Scenario: Task 11 can reach a standalone preview
- **GIVEN** open, non-draft harn PR #8 targets master from the registered `ai/task-11` at verified head `cba1b3c`
- **AND** its destination snapshot is `dc3bd3e`, a parent of live master `97ef66c`, which Git and the branch API both confirm
- **WHEN** a member selects Rebase and the verified head lacks live master
- **THEN** the preview names the live tip and explains that the PR reports an older destination, even if the provider reports conflicts
- **AND** selection performs no remote write and only confirmation can start replay onto the exact live tip

#### Scenario: The destination cannot be explained by lag
- **WHEN** the reported destination is missing, malformed, ahead of or unrelated to live master, or ancestry cannot be established
- **THEN** harn blocks both actions with a reason distinguishing missing evidence from contradictory revisions

#### Scenario: A live ref is inconsistent
- **WHEN** Git disagrees with the master branch API or the source differs from the PR or confirmed input
- **THEN** neither action may use the PR destination as a fallback or proceed to a write
- **AND** the failure identifies the affected branch and which sources disagree

#### Scenario: A current branch has a lagging PR snapshot
- **WHEN** the verified task head already contains the verified live tip and the PR reports a proven older destination
- **THEN** standalone Rebase can report an already current branch after confirmation without replay, tests or push
- **AND** an outdated destination cannot establish merge readiness
