# harn documentation

The [MVP specification](mvp.md) defines the task lifecycle, orchestrator requirements and acceptance criteria.

For member commands and manual test scenarios, see the [Telegram guide](telegram.md).

See [GitHub Actions recovery](ci-recovery.md) for failed PR checks, retries and verified Codex fixes.

For Git access, catalog settings, preparation recovery, independent verification and the EC2 acceptance procedure, see the [workspace guide](workspace.md).

See [verification images](verification-images.md) for cache keys, staging rollout and manual cleanup.

For worker mounts, model access and upgrade behavior, see the [Codex runtime](drafting.md).

[Merges into `master`](releases.md#merge-into-master) require a pull request and a merge commit (`--no-ff`).

See [GitHub HTTPS publication](staging.md#github-https-publication) for token setup and a dry run.

See [staging deployments and rollbacks](releases.md) for GitHub Actions, Telegram release history, recovery and onboarding another repository.

The [test server guide](staging.md) lists the SSH connection, active Compose configuration, database, workspaces and Telegram acceptance steps.

## Update Python dependencies

After changing dependencies in `pyproject.toml`, update the lockfile and both pip exports.

```sh
uv lock
uv export --locked --no-dev --no-emit-project -o requirements.txt
uv export --locked --only-group dev -o requirements-dev.txt
```
