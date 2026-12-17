# Spec Delta

## MODIFIED Requirements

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
