# project-catalog Specification

## Purpose

Repository listing, task registration and workspace preparation use the project settings published in the deployment's meta-repository.

## Requirements

### Requirement: Read the selected meta-repository branch

harn SHALL fetch the branch named by `HARN_META_REPO_BRANCH` from `HARN_META_REPO_URL` before reading the root `projects.toml` for a repository listing, a task registration or a preparation attempt that needs catalog settings. An empty or omitted branch setting SHALL select the remote HEAD. Each operation SHALL read all its project entries from one revision.

#### Scenario: A named branch advances between operations

- **WHEN** the deployment selects `develop` and a new catalog is committed there after registration
- **THEN** the next preparation attempt that needs settings reads the updated catalog from `develop`
- **AND** a later commit during that attempt cannot change the settings used for its remaining projects

#### Scenario: Follow the remote default

- **WHEN** the branch setting is empty or omitted and the remote changes its default branch
- **THEN** the next successful refresh reads the catalog from the newly advertised HEAD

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
