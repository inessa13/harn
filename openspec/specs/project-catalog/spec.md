# project-catalog Specification

## Purpose

Repository listing, task registration and workspace preparation use the project settings published in the deployment's meta-repository.

## Requirements

### Requirement: Read the selected meta-repository branch

harn SHALL fetch the branch named by `HARN_META_REPO_BRANCH` from `HARN_META_REPO_URL` for repository listings, registrations, preparation attempts needing catalog settings and every accepted preparation retry. An empty or omitted branch setting SHALL select the remote HEAD. Each operation SHALL read its project entries from one revision. Each retry SHALL revalidate all registered projects against that catalog, apply current verification settings and reuse recorded branches and base SHAs.

#### Scenario: A named branch advances between operations

- **WHEN** the deployment selects `develop` and a new catalog is committed there after registration
- **THEN** the next preparation attempt that needs settings reads the updated catalog from `develop`
- **AND** a later commit during that attempt cannot change the settings used for its remaining projects

#### Scenario: Follow the remote default

- **WHEN** the branch setting is empty or omitted and the remote changes its default branch
- **THEN** the next successful refresh reads the catalog from the newly advertised HEAD

#### Scenario: All checkouts already exist at retry

- **WHEN** preparation fails after checkout, the operator corrects verification settings on the selected catalog branch and a member issues `/retry` without an intervening `/repos`
- **THEN** the retried attempt refreshes the catalog and applies that revision's verification image and command for every registered project
- **AND** each checkout uses its recorded branch and SHA even if the branch tip advanced or the catalog now selects another target

#### Scenario: A checked-out project has an invalid catalog entry

- **WHEN** a member retries after a registered alias disappears, its URL identifies a different repository or a required verification setting is blank
- **THEN** preparation reports that alias and the invalid setting or identity even if its saved checkout exists

### Requirement: Retain the last readable catalog

harn SHALL keep a persistent Git copy beside SQLite for each meta-repository URL and branch selection, on the `harn-data` volume in Compose. It SHALL serialize refreshes of the same copy and atomically record the fetched SHA only after successfully parsing the catalog and validating the project table. If refreshing fails, harn SHALL log a warning identifying the selected branch or HEAD and the reason, then use the last readable revision for that selection if available.

#### Scenario: Invalid update followed by a restart

- **WHEN** a fetched commit has an unreadable or invalid catalog and the previous revision was readable
- **THEN** the operation uses the previous revision, which remains available after a restart during a remote outage
- **AND** the next successful refresh uses the corrected catalog

#### Scenario: No readable revision for this selection

- **WHEN** fetching or reading fails and only a different URL or branch selection has a readable revision
- **THEN** the operation reports that the catalog is unavailable

#### Scenario: Overlapping reads

- **WHEN** a listing and a preparation attempt refresh the same copy concurrently
- **THEN** each refresh completes or falls back before the next refresh begins
- **AND** each caller receives entries from a single revision when a readable revision is available

### Requirement: Freeze trusted image profiles
For build:// profiles harn SHALL retain the catalog revision, trusted Dockerfiles, dependency file names and installation options at preparation. Plain tags SHALL retain their existing behavior.

#### Scenario: Catalog changes after preparation
- **WHEN** a task reaches development verification, rebase or release after a catalog update
- **THEN** the saved profile still applies and only newly prepared tasks see the update
