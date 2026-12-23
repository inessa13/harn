## MODIFIED Requirements

### Requirement: Abbreviate revisions in release previews

Every `Confirm release` preview SHALL show only the first seven characters of each SHA and show behind/ahead counts for external changes when available. harn SHALL retain full SHAs in the saved snapshot and use full SHAs for confirmation checks and provider requests.

#### Scenario: Release preview includes an older PR destination
- **WHEN** a release requires a rebase and the PR reports a verified older destination
- **THEN** the preview abbreviates the verified head, current master, older destination and current staging SHA

#### Scenario: Deployment only
- **WHEN** a member reviews a proven manual merge or a deployment retry
- **THEN** the preview shows the first seven characters of the deployment candidate's SHA and states that no merge will occur

#### Scenario: Master changes without changing its displayed prefix
- **WHEN** master moves to a different commit with the same first seven SHA characters before release confirmation
- **THEN** harn rejects the confirmation and performs no push, merge or deployment

#### Scenario: Preview an external change
- **WHEN** Rebase or Release discovers a new SHA or PR
- **THEN** harn SHALL show both revisions or both PR links as applicable and list the planned steps in order
- **AND** Rebase SHALL direct users to Release for deployment

### Requirement: Show task branch divergence in the standalone rebase preview

The standalone rebase preview SHALL display the first seven characters of each SHA and include `Old dest` only when the PR destination is a proven older ancestor of live master. It SHALL show the counts of commits unique to live master and to the live task head as `N behind / M ahead`, including zero values. Counts SHALL be informational. Confirmation MUST revalidate full revisions independently of the counts.

#### Scenario: Diverged task branch and lagging PR destination
- **WHEN** live master has ten commits absent from the verified task branch, the task branch has one commit absent from master and the PR reports a proven older destination
- **THEN** the preview shows the abbreviated verified head, current master and `Old dest`, followed by `10 behind / 1 ahead`

#### Scenario: Identical tips
- **WHEN** the verified head and PR destination both equal live master
- **THEN** the preview omits `Old dest`, shows `0 behind / 0 ahead` and explains that no update or tests are needed

#### Scenario: Commit counts unavailable
- **WHEN** all required checks pass but either exact count is unavailable
- **THEN** the preview shows `behind/ahead unavailable` and the requester can still confirm
- **AND** a changed full revision invalidates confirmation even if its first seven characters match
