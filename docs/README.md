# harn documentation

The [MVP specification](mvp.md) defines the task lifecycle, orchestrator requirements and acceptance criteria.

For member commands and manual test scenarios, see the [Telegram guide](telegram.md).

For Git access, catalog settings, preparation recovery, independent verification and the EC2 acceptance procedure, see the [workspace guide](workspace.md).

For worker mounts, model access and upgrade behavior, see the [Codex runtime](drafting.md).

All [merges into `master`](releases.md#merge-into-master) must use `git merge --no-ff`.

See [staging deployments and rollbacks](releases.md) for GitHub Actions, Telegram release history, recovery and onboarding another repository.

The [test server guide](staging.md) lists the SSH connection, active Compose configuration, database, workspaces and Telegram acceptance steps.

## Update Python dependencies

After changing dependencies in `pyproject.toml`, update the lockfile and both pip exports.

```sh
uv lock
uv export --locked --no-dev --no-emit-project -o requirements.txt
uv export --locked --only-group dev -o requirements-dev.txt
```
