## ADDED Requirements

### Requirement: Preserve prepared Bitbucket workspaces across transport changes

harn SHALL accept supported Bitbucket SSH and HTTPS origins for the same registered workspace and slug without replacing the saved branch or commit. Publication MUST reject a different repository, URL rewrites or a divergent push URL.

#### Scenario: Enable the token after preparation
- **WHEN** a prepared checkout still names its original SSH origin
- **THEN** publication and rebase can use HTTPS without preparing the task again

#### Scenario: Replace the checkout remote
- **WHEN** the origin points to another repository or the effective push URL differs
- **THEN** preflight blocks publication before any push

### Requirement: Explain Bitbucket HTTPS failures safely

harn SHALL identify the affected repository, transport and Git operation in logs and task failure details. It SHALL distinguish recognized authentication, access, missing branch and network errors without reproducing raw diagnostics.

#### Scenario: Authentication fails
- **WHEN** Bitbucket rejects authentication during preparation
- **THEN** the failure identifies HTTPS and directs the operator to check HARN_BITBUCKET_API_TOKEN and repository permissions

#### Scenario: Network failure
- **WHEN** the connection fails or times out
- **THEN** the failure describes a connectivity issue without claiming a branch is absent
