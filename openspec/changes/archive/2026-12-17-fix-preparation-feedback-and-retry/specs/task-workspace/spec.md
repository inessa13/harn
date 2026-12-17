# Spec Delta

## ADDED Requirements

### Requirement: Report the handoff to specification drafting

When preparation commits the transition to `SPEC_DRAFTING`, harn SHALL log the task ID and the transition from `PREPARING`, and queue one notice for the task's original topic. While automatic drafting is unavailable, the notice SHALL tell the member that the workspace is ready and this version does not start drafting automatically.

#### Scenario: The workspace is ready after a retry

- **WHEN** the last checkout and shared change are ready and the retried preparation succeeds
- **THEN** the service log identifies the task and both states, and its topic receives the handoff explanation

#### Scenario: Delivery is interrupted

- **WHEN** harn commits the handoff and restarts before the notice is sent
- **THEN** the pending notice is delivered to the original topic
- **AND** replaying the completed preparation cannot queue a second notice

### Requirement: Diagnose a remote reference lookup failure

When preparation cannot resolve a remote ref, harn SHALL identify the alias, `git ls-remote`, transport selected by harn (SSH or HTTPS), credential-free target address, requested branch or `HEAD`, and a reason supported by Git or SSH. The failure log, topic notification and active failure in `/details` SHALL carry the same diagnostic. Persisted and displayed diagnostics MUST exclude credentials, private key material and unfiltered subprocess output.

#### Scenario: The meta-repository is readable but a Bitbucket project is inaccessible

- **WHEN** the meta-repository was fetched over SSH, the catalog lists a Bitbucket project by HTTPS URL and the lookup for that project reports a missing or inaccessible repository
- **THEN** the diagnostic identifies SSH and the target project's `git@ssh.bitbucket.org:<workspace>/<repo>.git` address, alias and requested ref
- **AND** it directs the member to check both the project path and read access for the configured SSH identity when the provider leaves those causes ambiguous

#### Scenario: SSH reports a specific failure

- **WHEN** SSH reports `Permission denied (publickey)` for the lookup
- **THEN** the diagnostic reports SSH authentication failure and directs the member to check the identity used by the service
- **WHEN** SSH instead reports host key verification failure
- **THEN** the diagnostic identifies host verification and directs the member to check the service's trusted host keys

#### Scenario: A lookup uses HTTPS

- **WHEN** harn selects HTTPS for a GitHub project and the server rejects HTTPS authentication
- **THEN** the failure identifies HTTPS, the credential-free GitHub project address and the authentication error

#### Scenario: A reachable project lacks the requested branch

- **WHEN** the lookup completes successfully but returns no match for the requested branch
- **THEN** the diagnostic names the missing branch, the transport and the project where it was looked up

#### Scenario: Git returns an unfamiliar error

- **WHEN** the lookup exits with an unrecognized error, including stderr that may contain credentials
- **THEN** the diagnostic gives the Git exit code and a safe summary stating that the cause could not be determined
- **AND** credentials from the subprocess output are absent from SQLite, logs and Telegram
