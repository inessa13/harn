# Spec Delta

## MODIFIED Requirements

### Requirement: Separate GitHub HTTPS publication from API access

The orchestrator SHALL accept an optional absolute file path in `HARN_GITHUB_GIT_TOKEN_PATH`. Compose SHALL provide a read-only mount for that file exclusively in the orchestrator. Git subprocesses MUST NOT receive `HARN_GITHUB_TOKEN`. Only the confirmed PR merge PUT to GitHub may use the file token for API access. Neither secret may appear in URLs, process arguments, logs, task workspaces, model proxy or worker containers.

#### Scenario: Publish a verified GitHub commit over HTTPS
- **WHEN** a Git token file is configured and the verified task branch needs a push
- **THEN** Git requests credentials from an isolated helper in the trusted temporary bare repository
- **AND** the helper returns the file token only for an HTTPS credential `get` request for exactly `github.com` and the expected repository path
- **AND** the push disables redirects and inherited helpers, URL rewrites and interactive prompts

#### Scenario: A credential is missing or rejected
- **WHEN** the configured token file is unavailable or invalid, or an API or Git credential fails
- **THEN** the failing operation does not substitute the other credential
- **AND** no external helper receives the file token

#### Scenario: Preserve other Git access
- **WHEN** no file is configured or the operation is a read, specification recording, GitHub SSH push or Bitbucket operation
- **THEN** harn retains the existing Git transport and service credentials without invoking the file helper

#### Scenario: A member confirms a GitHub merge
- **WHEN** harn submits the authorized merge for the registered repository and PR
- **THEN** only `PUT https://api.github.com/repos/{owner}/{repo}/pulls/{number}/merge` receives the Git credential with `Contents: write`
- **AND** the separate `HARN_GITHUB_TOKEN` handles PR lookup and creation, deployment history, workflow dispatch and tracking
- **AND** a redirect, missing Git token or denial stops the merge without forwarding credentials or switching tokens

## ADDED Requirements

### Requirement: Inspect the published pull request by identity

Both adapters SHALL read the recorded PR by provider, repository and number for release checks. They SHALL distinguish open, merged, closed without merge and uncertain states, report source and destination identities and revisions, and expose evidence for verifying merge ancestry against `master`.

#### Scenario: The live destination differs from the saved publication
- **WHEN** someone retargeted a PR and deleted its source branch after merging
- **THEN** harn can inspect the original PR's recorded head, live destination and merge result without searching by the old target or requiring a local workspace

#### Scenario: The source is a fork
- **WHEN** a PR has the expected branch name and commit but its source identifies another repository
- **THEN** the release check fails without merging or dispatching

### Requirement: Request a protected merge commit

Both adapters SHALL request an explicit merge commit through the provider's PR merge API, honor required checks and branch protections, recheck the verified source and target immediately before submission and validate the resulting commit. They MUST NOT bypass checks, push to `master` or automatically repeat an inconclusive merge.

#### Scenario: GitHub detects a changed head
- **WHEN** harn sends `merge_method=merge` with the verified `sha` and the head has moved
- **THEN** harn treats the conflict as a blocked merge and makes no deployment request

#### Scenario: Bitbucket accepts an asynchronous merge
- **WHEN** the Bitbucket Cloud PR merge endpoint accepts `merge_strategy=merge_commit` with the existing PR permissions and returns a pending result
- **THEN** harn follows the operation or rereads the PR until it can verify the merged revision and its parents
- **AND** an unexpected source or target revision prevents deployment even if the provider reports a successful merge
