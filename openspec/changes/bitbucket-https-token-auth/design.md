## Context

Git runs through synchronous workspace and publication commands, a catalog cache, tag checks and an asynchronous bare repository used for specification changes. The recorder checks the advertised parent in its own pre-push hook.

## Goals / Non-Goals

Share credential selection across those runners while retaining cancellation, timeouts, reconciliation and lease checks. Leave project CI, release policy, server SSH and GitHub authorization unchanged.

## Decisions

- Pass settings from each orchestrator entry point. Reading the process environment directly would miss dotenv configuration and make credentials global.
- Derive the HTTPS URL and exact helper scope from the parsed repository identity. Keep the original URL in task records to avoid a migration.
- Use an isolated Git environment and a short-lived file outside mounted workspaces. A token in a URL or an environment variable would also reach child processes.
- Keep the asynchronous runner and its trusted hook so cancellation still stops the process group and a remote rewind still blocks recording.

## Risks / Trade-offs

- A shared credential can expire for both protocols. Report fixed causes and keep tokenless SSH available through explicit configuration.
- Worker-controlled origins could redirect writes. Inspect effective fetch and push URLs offline and authenticate only from trusted repositories.
- A URL change selects a different catalog cache. Verify a fresh load and its last-good ref before removing Git key mounts.

## Migration Plan

After checks and a user merge, deploy the exact v0.6.0 tag with rollback SSH settings intact. Verify Bitbucket reads, API access and temporary branch creation and deletion, switch the meta URL, then remove Git SSH settings and repeat. Restore the previous environment and v0.5.0 on failure.
