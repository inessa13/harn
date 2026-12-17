# harn

harn coordinates spec-driven development with Codex and Telegram. In a Telegram topic, a team submits a task for one or more repositories and approves its specification. Codex implements the change. harn verifies the result and posts links to the pull requests in the same topic. The MVP specification covers GitHub.com and Bitbucket Cloud.

## Meta-repository

The harn project's meta-repository is [selfmeta on Bitbucket](https://bitbucket.org/davo/selfmeta).

Each deployment sets its meta-repository URL through `HARN_META_REPO_URL`. The orchestrator reads project aliases, repository URLs and target branches from `projects.toml` in that repository. It stores approved task specifications in the same repository.

## Project structure

- [Project documentation](docs/README.md) covers the MVP and Telegram workflows.
- [openspec/](openspec/) contains the specifications and proposed changes for harn itself.

## Deploy with Docker Compose

On a server with Docker Engine and Docker Compose, run the following commands from the root of `harn`. When the editor opens, fill in `.env` using the table below.

```sh
cp -n .env.example .env
vi .env
docker compose config --quiet
docker compose up -d --build
docker compose logs -f harn
```

| Setting | Value |
| --- | --- |
| `HARN_BOT_TOKEN` | Bot token from @BotFather |
| `HARN_CHAT_ID` | Negative numeric chat ID of the authorized forum group |
| `HARN_ALLOWED_USER_IDS` | JSON array of personal Telegram user IDs for members who can register tasks and issue commands. Enter at least one positive integer. For a single member, replace the example ID in `[123456789]` with their actual ID. |
| `HARN_META_REPO_URL` | HTTPS or SSH Git URL, for example `git@bitbucket.org:davo/selfmeta.git` or `ssh://git@bitbucket.org/davo/selfmeta.git`. The default branch must contain `projects.toml` at its root. |
| `HARN_SSH_KEY_PATH` | For SSH, the absolute path on the server to a private key with read access to the meta-repository |
| `HARN_SSH_KNOWN_HOSTS_PATH` | For SSH, the absolute path on the server to the `known_hosts` file containing the verified host key of the Git server |

For SSH, prepare both files before starting the service. Set the private key's permissions with `chmod 600` and use a key that works without an interactive passphrase prompt. Compose mounts both files read-only. For HTTPS, leave both path settings empty.

The container runs a single `python -m harn` process. Compose stores the SQLite database at `/var/lib/harn/orchestrator.db` in the named volume `harn-data`. Recreating the container under the same Compose project preserves the database. The restart policy is `unless-stopped`.

To run without Docker, install Python 3.12 and Git, configure the application in `.env` and run `uv run --locked --no-dev python -m harn`. Set the SQLite file path with `HARN_DATABASE_PATH`. For SSH, local Git uses your account's SSH configuration.

The service polls Telegram for incoming requests. If the bot already has a webhook, disable it and retain pending updates before starting the service. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Run tests locally

Run these commands from the root of `harn`. The catalog test requires Git.

**With uv**

```sh
uv sync --locked --python 3.12 --group dev
uv run --locked pytest -v
```

**With pip**

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -v
```
