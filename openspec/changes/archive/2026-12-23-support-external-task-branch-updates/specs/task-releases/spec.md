## MODIFIED Requirements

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
