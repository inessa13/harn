# approved-specification-recording Specification

## Purpose

Record every approved specification revision as an immutable commit on the deployment's meta-repository branch.

## Requirements

### Requirement: Record the approved archive

harn SHALL retain one operation per approved task revision with the configured meta-repository URL and branch. An independent loop SHALL check the archive against the approval's SHA-256, validate its paths and commit its exact bytes by replacing `openspec/changes/task-<id>/`. It SHALL preserve the parent tree outside that directory.

#### Scenario: Two revisions use the same task path

- **WHEN** a later approved revision contains changed files and omits a file from the previous revision
- **THEN** the branch contains the new revision's exact bytes and paths at the task path and the previous revision remains available by its own SHA

#### Scenario: The default branch changes

- **WHEN** the configured branch is empty
- **THEN** harn saves the branch advertised by remote HEAD before recording
- **AND** recovery and retries continue on that branch if remote HEAD changes

### Requirement: Reconcile push and recover safely

harn SHALL save the candidate and parent SHAs before an ordinary push and fetch the branch before pushing and after each push attempt. It SHALL confirm the candidate only when reachable from that branch and its task tree matches the approved archive. Conflicts, rewrites and unreconciled write errors SHALL produce `FAILED` at `RECORDING_SPEC` with a readable reason.

#### Scenario: The push succeeded but its response was lost

- **WHEN** harn restarts or receives a transport error after the remote accepted the candidate
- **THEN** it confirms and records the original candidate SHA without creating another remote commit

#### Scenario: The branch advances outside the task tree

- **WHEN** a concurrent update changes only files outside the task tree
- **THEN** harn rebuilds the candidate over the new head at most once per attempt

#### Scenario: Changes overlap the task tree

- **WHEN** a concurrent update touches the task tree after harn saved the candidate parent
- **THEN** harn reports the conflict without overwriting the update

### Requirement: Publish the confirmed revision

harn SHALL atomically save the verified full commit SHA, its permanent GitHub or Bitbucket Cloud URL supplied by the configured meta-repository's GitProvider, the transition to `IMPLEMENTING`, and a pending notice to the original Telegram topic.

#### Scenario: Telegram delivery resumes after restart

- **WHEN** the service restarts after confirming the remote commit but before delivering the notice
- **THEN** it delivers the pending notice with the revision, SHA and link from SQLite

#### Scenario: The specification and code use different providers
- **WHEN** a GitHub.com or Bitbucket Cloud meta-repository receives an approved revision for a project hosted by the other provider
- **THEN** the permalink identifies the confirmed commit in the meta-repository and remains usable after the branch advances
- **AND** recovering a lost Git push response confirms the same snapshot and link without requiring PR API access

### Requirement: Schedule a confirmed revision

harn SHALL enqueue implementation in the same transaction that records the confirmed specification commit.

#### Scenario: Confirmation is replayed
- **WHEN** recording finishes for the same approval twice
- **THEN** only one implementation is scheduled for that confirmation
