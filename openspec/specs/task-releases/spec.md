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

On selection and again on confirmation harn SHALL verify authorization, task and publication evidence, repository identity, PR number, source branch and effective verified head, live PR state and destination, candidate revisions, staging history, compatible deployment configuration and absence of competing operations. For open PRs it SHALL check ancestry before merge readiness. Any missing prerequisite or stale confirmation MUST block the write and give an authorized member a safe reason.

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

On a confirmed merge and deploy request harn SHALL merge an eligible open PR into `master` only if the effective verified head contains its current tip. It SHALL record `MERGING` before submitting the merge and `MERGED` only after proving the resulting merge SHA, its parents and inclusion in `master`. It SHALL select that exact commit for deployment.

#### Scenario: Normal release
- **WHEN** a member confirms a mergeable PR from an up-to-date verified task head
- **THEN** the provider creates one merge commit with the confirmed `master` tip and verified head as parents
- **AND** harn deploys that full merge SHA even if another commit subsequently lands on `master`

#### Scenario: Unsafe or inconclusive merge
- **WHEN** the PR is closed without merging, targets another branch, still conflicts at merge time, fails required checks or yields an unverified merge result
- **THEN** harn blocks deployment and distinguishes a definite refusal from an unresolved outcome

### Requirement: Verify workflow changes in GitHub task releases

Before merging a GitHub PR, harn SHALL validate the active dispatch workflow and the Deploy workflow at the final verified PR head, including any verified rebase or version preparation. Before dispatching that merge, harn SHALL require byte-identical `.github/workflows/deploy.yml` files at the verified head, proven merge SHA and live dispatch branch. It MUST preserve all other staging checks and use the saved verified head after a restart.

#### Scenario: The PR updates its own workflow
- **WHEN** a confirmed or automatic release changes the workflow compatibly and all three revisions agree after merge
- **THEN** harn dispatches the proven merge SHA once without a retry, provided all other release checks pass

#### Scenario: The proposed workflow is unavailable or incompatible
- **WHEN** the Deploy workflow at the verified head is missing, unreadable or incompatible with the deployment contract
- **THEN** harn blocks the merge and reports the workflow problem

#### Scenario: A different workflow or deployment appears after merge
- **WHEN** the merge or live workflow differs from the verified head, any required read fails, or staging history changes
- **THEN** harn blocks dispatch and identifies the failed check

### Requirement: Offer deployment after a manual merge

For a manually merged published PR harn SHALL verify the PR's original repository and effective verified head and prove the merged changes are in current `master`. It SHALL offer deployment of that exact current tip without a rebase or new merge, even when the recorded publication target differs from the live PR destination. It MUST preserve historical publication data.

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

harn SHALL admit at most one active rebase, release or rollback for the same provider repository and staging environment across aliases, tasks and topics. It MUST reject repeated or superseded confirmations and prevent a competing write while a previous outcome remains unresolved.

#### Scenario: Concurrent actions
- **WHEN** a standalone rebase, two release confirmations, a replayed update and a rollback race for the same service
- **THEN** only one operation acquires permission to write and another service can still proceed
- **AND** a stale confirmation cannot start another attempt after the winner finishes

#### Scenario: A release needs a rebase
- **WHEN** an accepted release pauses for clarification, verifies a candidate, reconciles an uncertain push or continues automatically to merge
- **THEN** the same service remains reserved across transitions and restart until the operation ends or hands control back for fresh confirmation
- **AND** competing actions through other aliases or tasks cannot write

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

### Requirement: Bring the open PR up to date before merge

If the current master tip is absent from the confirmed branch head, harn SHALL require a rebase even for a mergeable PR. Release confirmation SHALL cover that update and automatic continuation only after a clean replay, successful independent check, confirmed PR update and fresh eligibility checks. Any replay conflict SHALL invalidate automatic continuation even if Codex needed no member input.

#### Scenario: Clean rebase of a mergeable PR
- **WHEN** a member confirms Release for a behind PR and its clean rebase passes verification and updates the same PR
- **THEN** harn waits for required provider checks on the new head and automatically continues the confirmed release once eligible without another prompt
- **AND** it verifies the merge parents against the confirmed master and new head and deploys only the proven merge SHA

#### Scenario: Conflict resolved
- **WHEN** a release rebase with one or more conflicts passes verification and updates the PR
- **THEN** harn reports the resolution and new verified head and requires a fresh release preview and confirmation before merging
- **AND** declining leaves the updated PR open with release progress unchanged

#### Scenario: Eligibility changes after push
- **WHEN** master advances, the PR changes unexpectedly, staging changes or the requester loses access before merge
- **THEN** harn retains evidence of the verified update, stops automatic continuation and requires fresh eligibility and confirmation

#### Scenario: A protected merge remains blocked
- **WHEN** required checks fail or the provider refuses the updated head
- **THEN** harn reports the block without bypassing protections, deploying or repeating the rebase for an already current head

#### Scenario: Deployment retry after a rebased merge
- **WHEN** a deployment failed after the confirmed rebased head was merged and the task branch was deleted
- **THEN** a freshly confirmed eligible retry deploys the saved merge SHA without a branch update or another merge

#### Scenario: Release a manual rebase
- **WHEN** a member confirms Release on a current external head and the saved tests pass
- **THEN** harn SHALL accept the checked SHA, wait for provider readiness, merge the pinned PR and deploy the proven merge commit without a second prompt
- **AND** a failed check or changed PR or branch before acceptance MUST leave the verified history unchanged

### Requirement: Bind release consent to verified branch tips during PR refresh

For Release on an eligible behind PR, harn SHALL preview and revalidate the required rebase against independently verified live tips even when the PR reports a proven older destination. A change confined to that lagging snapshot catching up SHALL preserve consent. Merge MUST require fresh provider readiness against the confirmed live master and effective verified head, including an up-to-date PR destination.

#### Scenario: Release includes a rebase while the destination lags
- **WHEN** an authorized member selects Release for the conflicting task #11 PR with a proven older destination and all other release checks pass
- **THEN** the preview shows the actual master tip, verified source, staging revision, update plan and confirmation boundary
- **AND** confirmation may start the rebase, and any replay conflict requires fresh release confirmation after a successful update

#### Scenario: The PR snapshot catches up
- **WHEN** the PR destination catches up to the same confirmed master before confirmation, after restart or during candidate verification
- **THEN** an otherwise unchanged request remains eligible for its original action on the same revisions
- **AND** the usual verification, exact lease, authorization and staging checks still apply

#### Scenario: An authoritative input changes
- **WHEN** master advances after preview, the task head changes externally, the PR is retargeted or the confirmed staging state changes
- **THEN** harn stops before the next write and explains which check failed and how to request a fresh preview
- **AND** a previously confirmed branch update is preserved without a stale merge or deployment

#### Scenario: A clean update is visible before the provider is ready
- **WHEN** a clean rebase updates the PR and the source is confirmed but the provider still reports an older destination or pending merge checks
- **THEN** harn waits within the existing readiness window and repeats only reads while the confirmed inputs remain valid
- **AND** automatic merge requires the current destination and all existing merge checks, otherwise the topic receives the blocking reason and next step when the wait ends

#### Scenario: A current task head is unsafe to merge
- **WHEN** Release finds the task head already contains live master but the PR destination has yet to catch up
- **THEN** harn explains that the PR needs to refresh before merge and performs no rebase, merge or deployment
