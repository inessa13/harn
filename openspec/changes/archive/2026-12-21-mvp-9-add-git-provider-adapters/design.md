# Design

## Context

`harn/workspace.py` already normalizes repository identities and resolves branches with `git ls-remote`. `harn/git_urls.py` maps Bitbucket remote addresses and builds commit links. `harn/recording.py` reconciles ordinary Git pushes of approved snapshots. These paths serve deployments where the meta-repository and project hosts differ. See [the proposal](proposal.md).

## Goals / Non-Goals

Expose the same inputs, outputs and errors to the caller for both hosts. Keep Git access independent of PR API access. MVP 10 owns the decision to push, create, retry or finish a task. This change does not schedule publication or add merge operations.

## Decisions

### Select a provider per URL

Move the existing identity rules behind a provider resolver. Retain credential-free HTTPS, SSH and scp-style forms already supported for Git. Normalize the host, optional `.git` suffix and Bitbucket SSH alias for identity comparison while retaining the registered transport address. Validate two path segments, reject unsupported authorities and construct API paths from encoded components on fixed origins. A deployment-wide provider setting would break mixed tasks.

Define `GitProvider` with operations for repository identification, branch resolution, commit permalink, PR lookup and PR creation. Use plain values for provider, repository path, branch, full SHA, PR number, web URL, state, source commit and description. Keep provider JSON, HTTP response objects and exceptions inside each adapter. Share the Git-based branch resolver so explicit targets and remote HEAD retain the existing preparation diagnostics and saved-base behavior. Route recording links through the meta-repository provider after remote tree confirmation. Keep the current snapshot reconciliation and branch pinning.

### Use separate HTTP clients and credentials

Use orchestrator-owned `httpx` clients with bounded timeouts and fixed HTTPS origins. Configure `HARN_GITHUB_TOKEN` as a secret for [GitHub bearer authentication](https://docs.github.com/en/rest/authentication/authenticating-to-the-rest-api) and `HARN_BITBUCKET_EMAIL` with `HARN_BITBUCKET_API_TOKEN` for [Bitbucket Cloud API token authentication](https://support.atlassian.com/bitbucket-cloud/docs/using-api-tokens/) via HTTP Basic. Require credentials only for the corresponding API operation. Keep Git SSH keys and HTTPS helper configuration separate. Do not derive API credentials from repository URLs.

Pass the settings only to the orchestrator in Compose. Exclude them from Git subprocess environments, worker definitions, proxy configuration, SQLite and diagnostic text. Validate pagination origins before requesting the next page and disable automatic redirects. A single client with shared default authorization could send a token to the wrong host.

### Translate requests at the adapter boundary

| Operation | [GitHub.com pulls](https://docs.github.com/en/rest/pulls/pulls) | [Bitbucket Cloud pull requests](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-pullrequests/) |
| --- | --- | --- |
| Collection | `api.github.com/repos/{owner}/{repo}/pulls` | `api.bitbucket.org/2.0/repositories/{workspace}/{repo_slug}/pullrequests` |
| Search | GET with owner-qualified `head`, `base` and `state=all`, follow next links | GET with explicit states covering open and terminal PRs, follow `next` |
| Create | POST `title`, `head`, `base` and `body` | POST `title`, source and destination branch objects and `description` |
| Result | `number` and `html_url` | `id` and `links.html.href` |

Use the same description containing the supplied immutable approval link. Check both repository identities and exact branch names locally across pages. Validate the positive number, HTTPS web URL and repository path. Load PR details if necessary for state, full head SHA and description. Reject incomplete responses. Distinguish one exact open match, a terminal match, multiple matches and a completed empty search. Never treat a failed read or a repository access error as absence.

### Make uncertain writes recoverable

Return safe typed outcomes for unavailable credentials, denied access, throttling, validation conflicts, transport errors, malformed reads and indeterminate writes. Include provider, operation, safe status and retry hints when available. A timeout after dispatch, invalid success payload or ambiguous server error can hide a successful creation. Disable transparent POST retries. On a duplicate response or uncertain outcome the caller must look up the tuple again before considering another write. This avoids relying on provider-specific idempotency support.

## Risks / Trade-offs

- Delayed PR visibility or incomplete pagination → distinguish unknown from absence and test a match on a later page with competing fork names.
- Divergent Git and API permissions → test Git read/write and PR read/write separately on both hosts, including Git-only recording.
- Inconsistent identities in older rows → compare normalized identities while preserving persisted URLs, branch names, commit SHAs and existing links.

## Migration Plan

No SQLite migration is needed. Extend Settings, `.env.example`, Compose and setup documentation with optional per-host values. Validate existing configurations with neither token and verify recording on each provider before enabling publication. Roll back by reverting adapter wiring and removing the optional environment settings. Test PRs are external artifacts and require separate cleanup on the disposable repositories.
