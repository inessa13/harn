## Why

Bitbucket currently needs an SSH identity for Git and a separate email and token for API operations. A single orchestrator credential lets staging retire its Git key while keeping existing task records usable.

## What Changes

- Select HTTPS and Bearer authentication whenever the Bitbucket token is configured. Ignore the legacy email.
- Keep SSH for tokenless Git and preserve GitHub's separate credentials.
- Isolate Git credentials, retain remote identity and ref checks and report safe transport failures.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `git-providers` covers token selection, helper isolation and API access.
- `task-workspace` covers existing origins and safe HTTPS diagnostics.

## Impact

The orchestrator, deployment instructions and tests change in v0.6.0. No database, project catalog or worker credential migration is required.
