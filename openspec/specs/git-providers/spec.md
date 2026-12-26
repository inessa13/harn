# git-providers Specification

## Purpose

Give harn consistent repository, commit and pull request operations across GitHub.com and Bitbucket Cloud.

## Requirements

### Requirement: Resolve supported repositories independently

`GitProvider` SHALL identify GitHub.com repositories by `owner/repo` and Bitbucket Cloud repositories by `workspace/repo_slug`. Each adapter SHALL resolve the selected branch and base SHA and produce permanent HTTPS commit links. The meta-repository and every code repository SHALL select their own provider. Standard Git SHALL continue to handle clone, commit and push operations.

#### Scenario: Transport differs from the repository page
- **WHEN** the same Bitbucket repository appears as an HTTPS page URL and a supported SSH remote including `ssh.bitbucket.org`
- **THEN** both identities resolve to the same Bitbucket workspace and slug and the commit URL uses `https://bitbucket.org/<workspace>/<repo_slug>/commits/<sha>`

#### Scenario: GitHub code with a Bitbucket specification
- **WHEN** the code repository is on GitHub.com and the meta-repository is on Bitbucket Cloud
- **THEN** the code commit URL uses `https://github.com/<owner>/<repo>/commit/<sha>` and the specification retains its Bitbucket permalink

#### Scenario: Unsupported address
- **WHEN** a URL contains embedded HTTPS credentials, an invalid repository path or an unsupported host
- **THEN** harn rejects it before any authenticated request and omits secrets from the error

### Requirement: Find an existing pull request precisely

Both adapters SHALL locate a PR by repository identity, source branch and target branch, checking the source repository as well as the destination. They SHALL report its provider, number and web URL for a unique match, distinguish its state and return absence only after a complete successful search.

#### Scenario: Matching names in other repositories
- **WHEN** a fork and a different target branch have similarly named PRs and the exact match occurs on a later page
- **THEN** lookup returns only the exact same-repository match and its number and URL

#### Scenario: No unique usable result
- **WHEN** the search finds multiple exact matches, only a closed or merged match, or cannot read all required pages
- **THEN** the caller can distinguish the situation from confirmed absence and avoid blindly creating another PR

### Requirement: Open a pull request for the recorded approval

Each adapter SHALL accept the same repository, source, target, title and approved specification commit link contract. It SHALL open the PR with that link in the description and return a validated provider, PR number and human-readable URL.

#### Scenario: Create then find
- **WHEN** harn opens a PR from `ai/task-42` to the saved branch using a specification hosted by either provider
- **THEN** the PR links to that exact approved commit and looking up the same branches returns the same number and URL

#### Scenario: The write outcome is unknown
- **WHEN** a create request may have reached the provider but the response is lost, malformed or inconclusive
- **THEN** the adapter reports an uncertain outcome without automatically repeating the write and permits reconciliation by lookup

### Requirement: Isolate credentials and report safe failures

harn SHALL configure API credentials independently for each provider in the orchestrator. Requests SHALL send them only to the intended provider API. Workers, verification containers, SQLite diagnostics, logs and topic messages MUST exclude credentials and raw API payloads. Failures SHALL identify the provider, operation and safe cause.

#### Scenario: API access is unavailable
- **WHEN** credentials are absent or invalid, access is denied, requests are throttled or the provider is unreachable
- **THEN** the affected operation reports a safe error distinct from a missing PR
- **AND** Git-only recording and preparation remain usable with valid Git access

#### Scenario: A provider returns an unexpected redirect
- **WHEN** an authenticated request or a pagination link points outside the configured provider API
- **THEN** harn fails the operation without forwarding the credential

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

### Requirement: Inspect the published pull request by identity

Both adapters SHALL read the selected PR by provider, repository and number for rebase and release checks. They SHALL distinguish open, merged, closed without merge and uncertain states, report source and destination identities and revisions, and expose evidence for checking head and merge ancestry against `master`.

#### Scenario: The live destination differs from the saved publication
- **WHEN** someone retargeted a PR and deleted its source branch after merging
- **THEN** harn can inspect the original PR's recorded head, live destination and merge result without searching by the old target or requiring a local workspace

#### Scenario: The source is a fork
- **WHEN** a PR has the expected branch name and commit but its source identifies another repository
- **THEN** both actions fail without pushing, merging or dispatching

#### Scenario: A replacement PR exists
- **WHEN** a task branch has a closed PR and one open PR to master within its registered repository
- **THEN** both providers SHALL select the open PR across all pages and verify its identity and head
- **AND** harn SHALL pin the number and URL for the confirmed operation and its recovery

#### Scenario: No unique open PR
- **WHEN** no eligible open PR exists for an unmerged task or multiple open PRs match
- **THEN** harn SHALL ask the user to open a PR or resolve ambiguity without creating one

### Requirement: Request a protected merge commit

Both adapters SHALL request an explicit merge commit through the provider's PR merge API, honor required checks and branch protections, recheck the verified source and target immediately before submission and validate the resulting commit. They MUST NOT bypass checks, push to `master` or automatically repeat an inconclusive merge.

#### Scenario: GitHub detects a changed head
- **WHEN** harn sends `merge_method=merge` with the verified `sha` and the head has moved
- **THEN** harn treats the conflict as a blocked merge and makes no deployment request

#### Scenario: Bitbucket accepts an asynchronous merge
- **WHEN** the Bitbucket Cloud PR merge endpoint accepts `merge_strategy=merge_commit` with the existing PR permissions and returns a pending result
- **THEN** harn follows the operation or rereads the PR until it can verify the merged revision and its parents
- **AND** an unexpected source or target revision prevents deployment even if the provider reports a successful merge

### Requirement: Distinguish ancestry from merge readiness

On GitHub.com and Bitbucket Cloud harn SHALL identify the live master tip, determine whether it is an ancestor of the task head and assess merge readiness separately. For a rebase it SHALL require the selected open PR between the registered repository's exact task branch and master, with the expected full source SHA confirmed by Git and the provider. An inconclusive identity or ancestry check MUST block the write.

#### Scenario: Conflicted pull request
- **WHEN** an otherwise eligible PR lacks the live master tip and the provider reports a conflict
- **THEN** harn can preview and perform a confirmed rebase without treating the PR as ready for merge

#### Scenario: A readiness failure alone is insufficient
- **WHEN** the head contains master but the provider reports pending checks or an unknown merge status
- **THEN** harn cannot merge and does not rewrite the branch to clear that status

#### Scenario: Wrong destination or stale evidence
- **WHEN** an open PR targets a branch other than master, has been replaced after preview, or its source SHA differs from the remote branch tip before replay
- **THEN** harn refuses the operation without retargeting or creating a PR

#### Scenario: Provider propagation delay
- **WHEN** Git reports the tested new head but the recorded PR still reports the previous head
- **THEN** harn repeats only read checks until it can reconcile the same PR and revision
- **AND** it neither declares success nor requests a merge while the evidence is inconclusive

### Requirement: Verify the live destination independently of the PR snapshot

For an open PR on GitHub.com or Bitbucket Cloud, harn SHALL distinguish the destination commit reported on the PR from the live master tip. A lagging destination SHALL permit rebase evaluation only when it is a proven ancestor of the live tip, Git and the branch API agree on master, and Git and the selected PR agree on the task head pinned for the operation. Repository, branch, PR identity and draft checks MUST still pass.

#### Scenario: Task 11 can reach a standalone preview
- **GIVEN** open, non-draft harn PR #8 targets master from the registered `ai/task-11` at verified head `cba1b3c`
- **AND** its destination snapshot is `dc3bd3e`, a parent of live master `97ef66c`, which Git and the branch API both confirm
- **WHEN** a member selects Rebase and the verified head lacks live master
- **THEN** the preview names the live tip and explains that the PR reports an older destination, even if the provider reports conflicts
- **AND** selection performs no remote write and only confirmation can start replay onto the exact live tip

#### Scenario: The destination cannot be explained by lag
- **WHEN** the reported destination is missing, malformed, ahead of or unrelated to live master, or ancestry cannot be established
- **THEN** harn blocks both actions with a reason distinguishing missing evidence from contradictory revisions

#### Scenario: A live ref is inconsistent
- **WHEN** Git disagrees with the master branch API or the source differs from the PR or confirmed input
- **THEN** neither action may use the PR destination as a fallback or proceed to a write
- **AND** the failure identifies the affected branch and which sources disagree

#### Scenario: A current branch has a lagging PR snapshot
- **WHEN** the verified task head already contains the verified live tip and the PR reports a proven older destination
- **THEN** standalone Rebase can report an already current branch after confirmation without replay, tests or push
- **AND** an outdated destination cannot establish merge readiness

### Requirement: Use one Bitbucket credential

With HARN_BITBUCKET_API_TOKEN configured, the orchestrator SHALL use Git HTTPS for every Bitbucket Cloud remote and Bearer authorization only at api.bitbucket.org for REST. HARN_BITBUCKET_EMAIL SHALL remain optional and ignored. GitHub authentication MUST remain independent.

#### Scenario: Use a catalog with mixed address formats
- **WHEN** a token is set and a meta or project URL uses supported SSH or HTTPS syntax
- **THEN** all Git reads and writes use https://bitbucket.org/<workspace>/<slug>.git and API calls work without email

#### Scenario: Missing credential
- **WHEN** no Bitbucket token is set
- **THEN** Bitbucket Git retains SSH and API operations report missing credentials

#### Scenario: Rejected credential
- **WHEN** Bitbucket rejects a configured token
- **THEN** harn reports failure without retrying via SSH or another credential

### Requirement: Scope authenticated Git operations

Bitbucket Git SHALL use a temporary orchestrator-only 0600 token file, removed on success, failure or cancellation. Git URLs, arguments, environment, repository configuration, persistent records, diagnostics, worker and verification containers and model proxy MUST exclude the token. Authenticated Git SHALL disable inherited helpers and URL rewrites, prompts and redirects.

#### Scenario: Request credentials
- **WHEN** Git requests credentials for the exact expected HTTPS host bitbucket.org and repository path
- **THEN** the helper returns x-bitbucket-api-token-auth and the token only for a get request

#### Scenario: Change credential destination
- **WHEN** a request changes protocol, host, port or path
- **THEN** the helper returns no credential

#### Scenario: A specification branch rewinds
- **WHEN** the advertised parent changes before an authenticated specification push
- **THEN** the push is blocked even if Git could fast-forward the branch
