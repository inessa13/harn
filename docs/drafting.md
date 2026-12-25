# Codex runtime

Build the worker with `docker compose build worker` before starting the services. The orchestrator uses its Docker socket to create one named worker at a time. Compose creates an internal drafting network shared by the worker and model proxy. The proxy forwards POST requests to the OpenAI Responses API using the deployment's `OPENAI_API_KEY`. Set `HARN_DRAFT_MODEL` to a model enabled for that project.

Set `HARN_WORKSPACE_ROOT` to an absolute path on the Docker daemon host. Compose mounts that directory into the orchestrator and passes the original path as `HARN_HOST_WORKSPACE_ROOT` for sibling worker bind mounts. With an orchestrator running on the daemon host, this second setting defaults to the orchestrator's workspace root. The worker runs as the orchestrator's UID and GID. When running the orchestrator separately, set `HARN_WORKER_NETWORK` and `HARN_IMPLEMENTATION_NETWORK` to match the Compose drafting and implementation networks. Both networks connect to the proxy. The implementation network also allows outbound connections so builds can download dependencies. Use trusted projects and review deployment egress rules before enabling implementation.

| Worker path | Access |
| --- | --- |
| `/task/repos/<alias>` for each registered project | Read-only before implementation, read and write during implementation |
| `/task/openspec/specs/` | Read-only canonical specifications during drafting, including corrections and clarification replies |
| `/task/openspec/config.yaml` | Read-only during drafting, review and implementation. Omitted for Explore and pre-draft Ask. |
| `/task/openspec/changes/task-<id>` | Writable during drafting and implementation, read-only saved snapshot during review Ask, not mounted in pre-draft conversations |
| `/task/.codex` | Read and write, persisted for continuation |
| `/tmp` | Drafts use tmpfs. Implementation uses a disposable Docker volume for build tools and caches. |

`HARN_IMPLEMENTATION_MEMORY_MIB` sets the implementation worker's memory limit in MiB (default 768). Choose a value that leaves enough memory for the host, orchestrator and proxy. The scheduler removes the anonymous volume together with its worker after saving the result. Tools stored there need to be installed again on retry. Check Docker memory events and free disk space before retrying a resource failure.

New tasks wait for a [start choice](telegram.md#start-a-task). Draft prepares the shared change before the first drafting reservation. Explore and pre-draft Ask need only the selected repositories at their recorded base commits. They leave the OpenSpec change for Draft. The same session carries into Draft if a member chooses it later. All these modes use the same worker slot and model reservation. Existing tasks already in `SPEC_DRAFTING` without a run wait for an allowlisted member to send `/retry` in their topic.

Recording a specification commit queues implementation in the same SQLite transaction. An existing task in `IMPLEMENTING` without an attempt waits for `/retry` in its topic. Drafting and implementation share the same worker slot, deadline policy and forum model selection, but each newly recorded approval starts implementation in a fresh Codex session. The worker receives the verified, restored approval and project inputs, not the drafting conversation. Retries under the same approval can resume that approval's implementation session and retain the working change, task checkboxes and partial repository work.

Codex runs the saved check commands and makes local commits as `harn` on `ai/task-<id>`. After the worker exits, a separate offline container mounts only the selected repositories read-only. It checks the origins, branches, ancestry and working trees. The resulting `implementation_heads` rows include unchanged projects at their bases. The agent report and test results are in `draft_runs.result`. The same transaction schedules [independent verification](workspace.md#independent-verification). Publication is a future stage.

The scheduler reconciles the named container on startup. Each reservation has a 30-minute deadline. A terminal run stores its JSON result or failure in SQLite before container cleanup. Questions go to the task topic. A drafting or implementation failure appears in the topic and in `/details`. Fix its cause and send `/retry` to repeat the saved input in the same workspace and session. To inspect progress, run this query against the orchestrator database.

```sql
SELECT task_id, run_id, stage, revision, sha256, spec_commit, state, thread_id, model, datetime(deadline, 'unixepoch') AS deadline_utc, result, error
FROM draft_runs ORDER BY rowid;
```

## Select the Codex model

Set `HARN_DRAFT_MODELS` to a JSON array of distinct model IDs that includes `HARN_DRAFT_MODEL`. Leave the list blank to offer only the default. An allowlisted member can select an available model with `/model` in General. The selection survives restarts. If a later configuration removes that model, the forum falls back to the default.

The scheduler stores the effective model with each reservation and uses it for both initial and resumed Codex commands. Changing the forum selection affects future reservations, including continuations and retries. Keep the previous `HARN_DRAFT_MODEL` through the first startup of this upgrade. The startup migration saves that model for legacy active reservations. Any existing worker container continues with the command set when it was created.

## Validate and deliver a revision

Before every new `SPEC_DRAFTING` turn, harn fetches `HARN_META_REPO_BRANCH` from `HARN_META_REPO_URL`. A blank branch selects the remote HEAD. Only regular canonical `openspec/specs/**/spec.md` files reach the worker. Other changes, archives, Git metadata and service credentials stay outside this mount. A missing specs directory on a readable branch is an empty baseline. If Git access fails, the topic explains the failure and offers `/retry`.

Use the mounted canonical requirements as the baseline. Project specs provide behavioral context. Write the complete final requirement under `ADDED` when it exists only in a project. For `MODIFIED`, use the current canonical heading and full requirement, including all existing scenarios.

After Codex returns a summary, harn checks UTF-8 files and requires a nonempty proposal, design, tasks and delta specs. It runs `openspec validate task-<id> --strict --json` with the canonical specs. It then runs `openspec archive task-<id> --yes --json` on another temporary copy using the release sync code. OpenSpec 2.4.1 can report a missing target at INFO level during strict validation and reject it at archive time. Before publishing, harn refreshes the saved branch and repeats validation if an affected spec changed. Continued changes stop the attempt.

A conflict triggers a topic notice and one correction in the same Codex thread. A second conflict leaves the task in `FAILED` without an approval card. Git failures, timeouts and infrastructure errors bypass automatic correction. A member can send `/retry` to start a fresh attempt with a new baseline and one correction available.

SQLite retains the URL, resolved branch and initial SHA in `draft_runs.meta_url`, `meta_branch` and `meta_sha`. It retains the input files until worker cleanup for restart recovery. `auto_corrected` tracks the correction budget through clarification. `checked_sha` identifies the branch tip checked for the review. The approved ZIP contains only the change files. Telegram shows the revision number without exposing the archive digest; the reader and approval still verify the saved SHA-256. Recording uses the reviewed repository and branch even if configuration changes. Older reviews without a recorded baseline retain the prior configuration fallback.

On upgrade, the scheduler processes the latest completed run for each task still in `SPEC_DRAFTING`. A saved summary uses the files currently in its workspace. A saved question goes to its topic. Both reuse the existing run and Codex thread. A task with no run still waits for its topic's `/retry`.

## Ask the agent about a draft

Once the review card is posted, an allowlisted member can send `/ask` in the task topic and type questions as ordinary messages. The toggle applies to the topic, persists across restarts, and is separate from `/notes`: turn one mode off before enabling the other. Commands and explicit `repos:` requests keep their usual meaning. While `/ask` is on, even a reply to the review is treated as a question. Turn `/ask` off, then send ordinary feedback to request edits. Leaving review turns `/ask` off automatically.

Questions use the same Codex conversation and worker queue as drafting. Each turn receives a read-only copy of the saved revision and read-only project sources. Answers appear in the task topic, linked to the question when possible. Successful exchanges remain available to the agent in later turns, even after `/clearchat` removes the Telegram messages. They do not change the draft or trigger a revision. The review remains readable, but approval and revision requests must be retried once pending questions finish. Turning `/ask` off does not cancel accepted questions. If a turn fails, resend the question with `/ask` on; the task stays in review.

## Recover Docker socket access

Save service logs with `docker compose logs --no-color harn > drafting.log`. To save the latest attempt for a task, substitute its ID below.

```sh
docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db "SELECT state, error, result FROM draft_runs WHERE task_id=2 ORDER BY rowid DESC LIMIT 1" > drafting-run.txt
```

### Rootless Docker

From the same shell and Docker context used for `docker compose`, run:

```sh
docker context inspect --format '{{.Endpoints.docker.Host}}'
```

For `unix:///run/user/1000/docker.sock`, set `HARN_DOCKER_SOCKET=/run/user/1000/docker.sock` in `.env`. For another local Unix endpoint, use its absolute path. Compose mounts this socket at `/var/run/docker.sock` in `harn`. Rootless Docker typically puts its socket under `$XDG_RUNTIME_DIR`. [Rootless Docker socket location](https://docs.docker.com/engine/security/rootless/tips/#daemon)

With the updated `compose.yaml` in place, run the following commands as the deployment account. The reconnect script checks the daemon ID, worker image and both networks in a temporary orchestrator container. After those checks pass, it applies the configuration to the `harn` service.

```sh
sh scripts/reconnect-drafting.sh
```

### Socket group permissions

For a rootful daemon that grants access through the socket group, add the following to `compose.override.yaml` and set `HARN_DOCKER_SOCKET_GID` to the socket's numeric group ID.

```yaml
services:
  harn:
    group_add:
      - "${HARN_DOCKER_SOCKET_GID:?Set the Docker socket group ID}"
```

A reserved run with time left starts automatically once Docker is reachable. If its deadline has passed and its container was never created, the scheduler records a pre-launch timeout.

## Recover a failed worker launch

An ordinary `docker compose up --build` builds the active services. The worker belongs to the `build-worker` profile and has its own build target.

After updating the deployment checkout, run these commands in the same Compose project and Docker context as the bot:

```sh
docker compose build worker harn
docker compose up -d model-proxy
sh scripts/reconnect-drafting.sh
```

Once the script confirms the worker image and both networks and applies the orchestrator update, send `/retry` in the original Telegram topic. A failed pre-launch attempt, including the older “configured drafting image or network is missing” error, gets one new run ID and deadline. The task keeps its workspace, input and existing session. The failed attempt stays in its history. Use /details to inspect the new attempt.

## Verify the worker and model proxy

To run the Docker contract test with a local test upstream, build both images from the project root and run pytest with Docker access. The test exercises the pinned CLI, mount permissions, proxy authentication, session continuation, review, approval, implementation and recovery after restart. The implementation worker downloads is-number@7.0.0 from npm, runs a Node assertion and commits in one of two repositories. Independent checks then fail on the unchanged UI base. The resumed Codex session must receive its diagnostic, commit a repair and pass both checks. The test needs outbound HTTPS to the npm registry.

For rootless Docker, run pytest as the same host user that runs the daemon. The test runs the probe and the drafting worker with the container UID and GID that map to that user's bind-mounted fixtures. If you selected a rootless Docker CLI context, point the Python Docker SDK at the same socket before running pytest.

```sh
export DOCKER_HOST="$(docker context inspect --format '{{.Endpoints.docker.Host}}')"
```

```sh
docker build -t harn-drafting:local worker
docker build -t harn-orchestrator:test .
docker pull python:3.12-slim
npm exec --yes --package=@fission-ai/openspec@2.4.1 -- env HARN_TEST_DOCKER=1 uv run --locked pytest
```

Run the test with Node.js 22 and npm available on the host. The npm command provides `openspec` to pytest and its subprocesses. If OpenSpec 2.4.1 is already on the host's `PATH`, run `HARN_TEST_DOCKER=1 uv run --locked pytest` directly.

For a separate live check, start the configured proxy and send one small request from the worker network. Replace the network name if Compose uses a different project name and select the deployment model.

```sh
docker compose up -d model-proxy
docker run --rm --network harn_drafting --entrypoint curl harn-drafting:local \
  --fail-with-body --silent --show-error http://model-proxy:8080/v1/responses \
  --json '{"model":"gpt-5.5","input":"Reply with OK.","max_output_tokens":64}'
```

A successful Responses API result confirms access with the key held by the proxy.
