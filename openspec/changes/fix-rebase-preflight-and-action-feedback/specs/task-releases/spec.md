## ADDED Requirements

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
