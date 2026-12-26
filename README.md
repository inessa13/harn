# harn

harn coordinates spec-driven development with Codex and Telegram. In a Telegram topic, a team submits a task for one or more repositories. Members can explore the code or ask questions before starting the specification draft. Codex implements the recorded revision and runs tests. harn independently verifies every local commit in a fresh Docker checkout. After all checks pass, harn pushes each changed project’s verified commit and opens or reuses a pull request on GitHub.com or Bitbucket Cloud. Each PR links to the approved specification. The team decides when to merge.

## Meta-repository

The harn project's meta-repository is [selfmeta on Bitbucket](https://bitbucket.org/davo/selfmeta).

Each deployment sets its meta-repository URL through `HARN_META_REPO_URL`. The orchestrator reads project aliases, repository URLs, target branches and verification settings from `projects.toml` at the root of the selected branch. The recorder commits approved specifications to that branch. The orchestrator's Git identity needs direct write access to it.

**Before upgrading**, [inventory waiting publications](docs/staging.md#upgrade-to-automatic-publication). Startup automatically processes existing `PUBLISHING` tasks.

Before starting the service, set `verification_image` and `verification_command` for each project selected by pending tasks. Pre-pull the [verification images](docs/workspace.md#independent-verification) on the worker host. Legacy `NEW` tasks enter preparation automatically. Newly registered tasks wait for a [start choice](docs/telegram.md#start-a-task). [Example catalog](docs/workspace.md#configure-the-catalog-and-git-access)

## Project structure

- [Staging deployments and rollbacks](docs/releases.md) covers GitHub Actions and release management in Telegram.
- [Project documentation](docs/README.md) covers the MVP and Telegram workflows.
- [Workspace preparation and recovery](docs/workspace.md) covers Git access and `/retry`.
- [openspec/](openspec/) contains the specifications and proposed changes for harn itself.

## Deploy with Docker Compose

On a server with Docker Engine and Docker Compose, run the following commands from the root of `harn`. When the editor opens, fill in `.env` using the table below.

```sh
cp -n .env.example .env
vi .env
# Create the host directory selected in .env (the default is shown here).
sudo install -d -m 0750 /opt/agent-workspaces
docker compose config --quiet
docker compose build worker
docker compose up -d --build
docker compose logs -f harn
```

| Setting | Value |
| --- | --- |
| `HARN_STAGING_SENTRY_DSN` | Optional public DSN for [staging error reporting](docs/staging.md#sentry-error-reporting). Leave blank to disable it. |
| `HARN_BOT_TOKEN` | Bot token from @BotFather |
| `HARN_CHAT_ID` | Negative numeric chat ID of the authorized forum group |
| `HARN_ALLOWED_USER_IDS` | JSON array of personal Telegram user IDs for members who can register tasks and issue commands. Enter at least one positive integer. For a single member, replace the example ID in `[123456789]` with their actual ID. |
| `HARN_META_REPO_URL` | HTTPS or SSH Git URL, for example `git@ssh.bitbucket.org:davo/selfmeta.git` or `ssh://git@ssh.bitbucket.org/davo/selfmeta.git`. |
| `HARN_META_REPO_BRANCH` | Meta-repository branch, for example `develop` for selfmeta. Leave it empty or unset to follow the remote HEAD. |
| `HARN_GITHUB_TOKEN` | Optional GitHub API token for PRs and release management. Grant Contents and Deployments read, Pull requests and Actions read and write. |
| `HARN_GITHUB_GIT_TOKEN_PATH` | Optional absolute server path to a [separate GitHub HTTPS push token file](docs/staging.md#github-https-publication) with Contents read and write. Required for confirmed GitHub merges. A blank path keeps existing Git push credentials. |
| `HARN_BITBUCKET_EMAIL` | Legacy setting, accepted and ignored. |
| `HARN_BITBUCKET_API_TOKEN` | One orchestrator token for HTTPS Git and Bearer API access. Grant repository read and write (`read:repository:bitbucket`, `write:repository:bitbucket`). Grant `read:pullrequest:bitbucket` and `write:pullrequest:bitbucket` for lookup, creation and merge. Release management uses `read:pipeline:bitbucket` and `write:pipeline:bitbucket`. |
| `HARN_SSH_KEY_PATH` | For SSH, the absolute path on the server to a private key with read access to the meta-repository and the selected private projects served over SSH |
| `HARN_SSH_KNOWN_HOSTS_PATH` | For SSH, the absolute path on the server to the `known_hosts` file containing the verified host keys of all SSH Git servers |
| `OPENAI_API_KEY` | Project API key used by the internal model proxy. |
| `HARN_DRAFT_MODEL` | Responses API model accessible to the project, default `gpt-5.5`. |
| `HARN_WORKER_IMAGE` | Local worker image tag, default `harn-drafting:local`. |
| `HARN_IMPLEMENTATION_MEMORY_MIB` | Memory limit for each implementation and verification container in MiB, default 768. |
| `HARN_VERIFICATION_PACKAGE_PROJECTS` | JSON array of trusted aliases that [install OS packages](docs/workspace.md#independent-verification) during verification. Defaults to `[]`. |
| `HARN_DOCKER_SOCKET` | Absolute host path of the Docker socket used by Compose. Defaults to `/var/run/docker.sock`. For rootless Docker, use the daemon user's socket, typically `/run/user/<uid>/docker.sock`. [Socket configuration](docs/drafting.md#rootless-docker) |
| `HARN_WORKSPACE_ROOT` | Persistent host directory for task workspaces. Defaults to `/opt/agent-workspaces`. Create it before startup and grant the container process read, write and directory traversal permissions. |

Configure API access independently for the hosts where you need PR or deployment operations. Only the orchestrator receives these values. Keep them outside Git URLs and the catalog. For GitHub, configure Git separately for preparation, specification recording and [task branch writes](docs/workspace.md#publish-verified-branches). [Provider checks](docs/staging.md#git-provider-access)

With a Bitbucket token, harn uses HTTPS for all Bitbucket Git operations, including SSH catalog entries. A rejected token stops the operation. With no token, Bitbucket Git uses SSH and the API is unavailable. For SSH, prepare both files before starting the service. Set the private key's permissions with `chmod 600` and use a key that works without an interactive passphrase prompt. Compose mounts both files read-only. HTTPS-only deployments can leave both SSH paths empty when the service has HTTPS credentials for all required Git operations. [Workspace configuration](docs/workspace.md)

The container runs a single `python -m harn` process. Compose stores the SQLite database at `/var/lib/harn/orchestrator.db` in the named volume `harn-data`. Alongside SQLite, harn keeps a Git copy for each meta-repository URL and branch selection. It fetches before each catalog read and keeps the last successfully parsed revision across service restarts. If fetching or parsing fails, harn logs a warning and uses that revision when available. Compose mounts the host workspace directory at `/var/lib/harn-workspaces`. The model proxy stores [usage accounting](docs/staging.md#deploy-model-accounting) in the separate `model-usage` volume. Preserve all three locations when recreating services. Run one instance per database and workspace root. The restart policy is `unless-stopped`.

To run the orchestrator outside Compose, install Python 3.12, Git and OpenSpec 2.4.1, configure the application in `.env` and run `uv run --locked --no-dev python -m harn`. Set the SQLite file path with `HARN_DATABASE_PATH`. For SSH, local Git uses your account's SSH configuration. Drafting and implementation require Docker Engine, the worker image and the model proxy. Implementation also requires outbound dependency access. [Codex runtime](docs/drafting.md)

The service polls Telegram for incoming requests. If the bot already has a webhook, disable it and retain pending updates before starting the service. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Run tests locally

Run these commands from the root of `harn`. The integration tests require Git, OpenSSL for local HTTPS tests and OpenSpec 2.4.1 on `PATH`. Install OpenSpec with npm or use the [pinned npm command in the Docker test guide](docs/drafting.md#verify-the-worker-and-model-proxy).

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
