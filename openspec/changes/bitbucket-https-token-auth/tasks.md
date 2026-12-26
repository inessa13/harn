## 1. Authentication

- [x] 1.1 Implement isolated HTTPS transport and Bearer API access, document settings and verify helper scope, cleanup, rejection and GitHub compatibility with tests.

## 2. Repository workflows

- [x] 2.1 Route catalog, workspace, publication, replay, version and cleanup operations through shared authentication. Test legacy origins, diagnostics, leases and container isolation and document workspace behavior.
- [x] 2.2 Connect the asynchronous recording, sync, repair and deletion paths. Test authenticated writes, cancellation and parent protection and document staging checks.

## 3. Release checks

- [x] 3.1 Set version 0.6.0 in project and lock metadata and verify the version policy.
- [x] 3.2 Run full pytest, strict OpenSpec validation and both Docker builds.

## Workflow follow-up

- Push feat/bitbucket-https-token-auth for the user's PR and merge.
- After required checks and merge, release the exact tag and follow the staged migration and rollback guide.
