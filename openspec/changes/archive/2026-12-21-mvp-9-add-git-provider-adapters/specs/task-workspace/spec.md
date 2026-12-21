# Spec Delta

## MODIFIED Requirements

### Requirement: Record the repository base and verification settings

For each registered alias and URL, harn SHALL read its project entry from the meta-repository's `projects.toml`, require nonblank string values for `verification_image` and `verification_command`, and use the project's GitProvider to identify the repository and resolve the target branch to an existing commit. It SHALL persist the repository URL, branch name and base commit SHA in SQLite. A missing or blank `target_branch` selects the provider's default branch.

#### Scenario: A task spans both supported providers

- **WHEN** a GitHub project specifies `develop` and a Bitbucket Cloud project omits `target_branch`
- **THEN** each saved base identifies the tip of its own selected branch at resolution time, even if the Bitbucket default has a different name
- **AND** the same default-branch rule applies when `target_branch` contains only whitespace

#### Scenario: A project fails preflight

- **WHEN** any selected project has a missing target branch, an absent or blank verification image, or an absent or blank verification command
- **THEN** preparation fails for the task and identifies the project and the missing branch or setting

#### Scenario: A retry follows a default branch change
- **WHEN** a prepared project is retried after its provider changes the default branch
- **THEN** harn validates the registered repository identity and reuses its recorded branch and base SHA without resolving a new default
