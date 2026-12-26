## ADDED Requirements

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
