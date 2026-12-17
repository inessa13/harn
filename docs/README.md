# harn documentation

The [MVP specification](mvp.md) defines the task lifecycle, orchestrator requirements and acceptance criteria.

For member commands and manual test scenarios, see the [Telegram guide](telegram.md).

## Update Python dependencies

After changing dependencies in `pyproject.toml`, update the lockfile and both pip exports.

```sh
uv lock
uv export --locked --no-dev --no-emit-project -o requirements.txt
uv export --locked --only-group dev -o requirements-dev.txt
```
