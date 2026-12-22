## ADDED Requirements

### Requirement: Verify the live destination independently of the PR snapshot

For an open PR on GitHub.com or Bitbucket Cloud, harn SHALL distinguish the destination commit reported on the PR from the live master tip. A lagging destination SHALL permit rebase evaluation only when it is a proven ancestor of the live tip, Git and the branch API agree on master, and Git, the recorded PR and the effective verified source agree on the task head. Repository, branch, PR identity and draft checks MUST still pass.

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
- **WHEN** Git disagrees with the master branch API or the source differs from the PR or last verified head
- **THEN** neither action may use the PR destination as a fallback or proceed to a write
- **AND** the failure identifies the affected branch and which sources disagree

#### Scenario: A current branch has a lagging PR snapshot
- **WHEN** the task head already contains the verified live tip and the PR reports a proven older destination
- **THEN** standalone Rebase can report an already current branch after confirmation without replay, tests or push
- **AND** an outdated destination cannot establish merge readiness
