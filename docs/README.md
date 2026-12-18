# harn documentation

The [MVP specification](mvp.md) defines the task lifecycle, orchestrator requirements and acceptance criteria.

For member commands and manual test scenarios, see the [Telegram guide](telegram.md).

For Git access, catalog settings, preparation recovery and the EC2 acceptance procedure, see the [workspace guide](workspace.md).

For worker mounts, model access and upgrade behavior, see the [drafting runtime](drafting.md).

For SSH, live proxy checks and restart acceptance, see the [test server guide](staging.md).

## Update Python dependencies

After changing dependencies in `pyproject.toml`, update the lockfile and both pip exports.

```sh
uv lock
uv export --locked --no-dev --no-emit-project -o requirements.txt
uv export --locked --only-group dev -o requirements-dev.txt
```
