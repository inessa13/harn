# task-releases Specification

## Purpose

Let a team release one published service at a time and verify which revision reached staging, even across orchestrator restarts.

## Requirements

### Requirement: Track published changes independently

For each confirmed changed project of a `DONE` task, harn SHALL maintain one release state independent of development and other projects. It SHALL start at `PENDING`, use `MERGING`, `MERGED` and `DEPLOYING` for progress, `RELEASED` for proven success, `FAILED` for a definite failure and `UNKNOWN` for an uncertain outcome. Progress SHALL count released projects over published changes.

#### Scenario: Partial success
- **WHEN** two projects publish changes, a third is unchanged and the second deployment fails after the first succeeds
- **THEN** the task stays `DONE` with progress `1/2`, the first service stays `RELEASED` and only the second shows `FAILED`
- **AND** the unchanged project has no release attempt

#### Scenario: No changes or incomplete publication
- **WHEN** a task ends without changes or publication fails after one PR
- **THEN** no service can be released from that task and no full release is announced

### Requirement: Check eligibility before remote writes

On selection and again on confirmation harn SHALL verify authorization, task and publication evidence, repository identity, PR number, source branch and verified head, live PR state and destination, candidate revisions, staging history, compatible deployment configuration and absence of competing operations. Any missing prerequisite or stale confirmation MUST block the write and give an authorized member a safe reason.

#### Scenario: Deployment unavailable
- **WHEN** a published project such as `davo-tools` lacks a confirmed compatible dispatch and staging reporting mechanism
- **THEN** harn explains the missing prerequisite before merging or dispatching and keeps the project in the progress total

#### Scenario: The proposal becomes stale
- **WHEN** the catalog alias moves to another repository, the verified head changes, `master` advances, staging changes or the PR becomes merged after preview
- **THEN** confirmation starts no write and the member needs a fresh preview of an eligible action

#### Scenario: Staging includes other work
- **WHEN** the current staging SHA is outside the candidate history
- **THEN** the preview warns that deployment could remove changes and identifies the current and proposed revisions before accepting confirmation

### Requirement: Merge the verified head once

On a confirmed merge and deploy request harn SHALL merge only an eligible open PR into `master`. It SHALL record `MERGING` before submitting the merge and `MERGED` only after proving the resulting merge SHA, its parents and inclusion in `master`. It SHALL select that exact commit for deployment.

#### Scenario: Normal release
- **WHEN** a member confirms a mergeable PR from the verified task head
- **THEN** the provider creates one merge commit with the confirmed `master` tip and verified head as parents
- **AND** harn deploys that full merge SHA even if another commit subsequently lands on `master`

#### Scenario: Unsafe or inconclusive merge
- **WHEN** the PR is closed without merging, targets another branch, conflicts, fails required checks or yields an unverified merge result
- **THEN** harn blocks deployment and distinguishes a definite refusal from an unresolved outcome

### Requirement: Offer deployment after a manual merge

For a manually merged published PR harn SHALL verify the PR's original repository and verified head and prove the merged changes are in current `master`. It SHALL offer deployment of that exact current tip without a new merge, even when the recorded publication target differs from the live PR destination. It MUST preserve historical publication data.

#### Scenario: Task 8 was retargeted manually
- **GIVEN** task 8 was published to `develop` before upgrade and its PR was retargeted to `master` and merged manually
- **WHEN** a member chooses its service from `/details` and the verified merge is in `master` with newer commits
- **THEN** the preview names the current `master` SHA and explains that it includes later changes
- **AND** confirming the unchanged preview dispatches that SHA once without merging or republishing

#### Scenario: Missing ancestry
- **WHEN** the provider marks a PR merged but harn cannot prove the verified changes are present in `master`
- **THEN** the bot explains why deployment is blocked and makes no write

### Requirement: Confirm the exact staging deployment

harn SHALL request one existing GitHub Actions workflow or Bitbucket Pipeline for the selected full SHA and track its run in `DEPLOYING`. It SHALL require both successful CI and a successful `staging` deployment attributable to that run, repository and SHA before recording `RELEASED`. It MUST NOT infer success from a branch tip or unrelated deployment.

#### Scenario: Deployment reporting lags
- **WHEN** CI succeeds while the matching deployment is pending and an older deployment of the same SHA succeeded
- **THEN** harn waits for the matching deployment before announcing success
- **AND** a conflicting SHA, wrong environment or unresolvable correlation cannot count as released

#### Scenario: Retry a failed deployment
- **WHEN** a run definitively fails after the merge and a member freshly confirms a retry for the still eligible saved deployment SHA
- **THEN** a new attempt dispatches that SHA once without another merge and the prior failure remains in history

### Requirement: Serialize service operations across tasks

harn SHALL admit at most one active release or rollback for the same provider repository and staging environment across aliases, tasks and topics. It MUST reject repeated or superseded confirmations and prevent a competing write while a previous outcome remains unresolved.

#### Scenario: Concurrent actions
- **WHEN** two confirmations, a replayed update and a rollback race for the same service
- **THEN** only one operation acquires permission to write and another service can still proceed
- **AND** a stale confirmation cannot start another attempt after the winner finishes

### Requirement: Recover attempts from durable evidence

harn SHALL journal attempts in SQLite with task, project, repository, PR, initiator, topic, revisions, operation state and available CI and deployment identifiers and links. It SHALL resume tracking and pending notices on restart. When a write may have succeeded, harn SHALL reconcile with the provider before any retry and MUST NOT repeat an unresolved write.

#### Scenario: harn deploys itself
- **WHEN** a chat-initiated deployment replaces the running orchestrator after it saves the run ID
- **THEN** startup resumes polling that run, verifies the staging result and queues the outcome once in the original topic without a second dispatch

#### Scenario: A merge response is lost
- **WHEN** harn restarts after submitting a merge and the provider confirms the expected result
- **THEN** it records the verified merge and resumes the authorized deployment after revalidation without another merge

#### Scenario: Dispatch acceptance is uncertain
- **WHEN** a dispatch response is lost and no unique run can be attributed to the attempt
- **THEN** the attempt remains `UNKNOWN` with instructions to check CI and neither release nor rollback can submit a duplicate
- **AND** later conclusive evidence binds the original run for tracking or establishes a definite failure eligible for fresh confirmation
