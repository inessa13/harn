# harn test server

## Connect to staging

From the local `self/harn/` checkout, set the SSH destination and key path for the deployment. This workspace keeps its connection command in the untracked `docs/staging.local.md`. Keep the private key outside the repository. The server's Git identity and Telegram credentials are configured separately.

```sh
staging_host='deployer@<test-server-host>'
staging_key='<path-to-local-ssh-key>'
ssh -o IdentitiesOnly=yes -i "$staging_key" "$staging_host"
```

| Resource | Location |
| --- | --- |
| Server checkout and configuration | `/opt/harn/harn` and `/opt/harn/harn/.env` |
| Docker Compose | Project `harn`, services `harn` and `model-proxy` |
| Docker socket | `/var/run/docker.sock` |
| Worker image and networks | `harn-drafting:local`, internal `harn_drafting`, outbound `harn_implementation` |
| SQLite | Volume `harn_harn-data`, file `/var/lib/harn/orchestrator.db` inside the orchestrator |
| Task workspaces | `/opt/harn/agent-workspaces/<id>` on the host, `/var/lib/harn-workspaces/<id>` inside the orchestrator |
| Test projects | `davo-tools` on GitHub and `personal_site` on Bitbucket Cloud, both targeting `master` for new tasks |

## Sentry error reporting

Set `HARN_STAGING_SENTRY_DSN` in the server's `.env` to the public DSN from the harn project's **Client Keys (DSN)** page. Keep it blank outside staging. No Sentry API token or handoff code belongs in the deployment. The next [staging deployment](releases.md) passes the DSN to `harn` and `model-proxy` and sets the Sentry release to the deployed Git SHA. Workers receive neither value.

Filter Sentry issues by `environment:staging` and either `service:harn` or `service:model-proxy`. The SDK reports unhandled exceptions and exceptions logged at ERROR or above. Events include exception types and stack locations. They omit exception messages, log text, request data, local variables and source lines. Tracing and log forwarding are off.

Run `uv run --locked --group dev pytest -q tests/test_sentry.py` to inspect the integration with a local test transport. After deployment, verify the service tag and release on the first error in Sentry. To disable reporting, clear the DSN and recreate both services during the next deployment.

## Inspect the active deployment

An acceptance build can run from a separate release directory while the server checkout stays on an earlier commit. On the server, read the running container's Compose label before rebuilding or restarting. Keep the project name, database volume, environment file and workspace bind mount unchanged. Avoid printing the resolved environment or including it in logs.

```sh
cd /opt/harn/harn
export DOCKER_HOST=unix:///var/run/docker.sock
export HARN_DOCKER_SOCKET=/var/run/docker.sock
export COMPOSE_PROJECT_NAME=harn
export COMPOSE_ENV_FILES=/opt/harn/harn/.env
COMPOSE_FILE=$(docker inspect harn-harn-1 --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}')
export COMPOSE_FILE
printf 'Active Compose file %s\n' "$COMPOSE_FILE"
docker compose config --quiet
docker compose ps
db() {
  docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db "$1" </dev/null
}
db "SELECT id, thread_id, state FROM tasks ORDER BY id;"
db "SELECT task_id, stage, state, revision, error FROM draft_runs ORDER BY rowid DESC LIMIT 10;"
```

On 2026-12-18 the initial implementation build used `/opt/harn/implement-approved-specification-20261218213121/compose.yaml`. The memory fix used `/opt/harn/implement-approved-specification-20261218213121-memory/compose.yaml`. Both builds used working files copied from the workstation, including uncommitted changes. The Git revision in the server checkout identifies only that checkout.

### Compare a running build with local files

Run the following from the workstation's `self/harn/` directory. The first two hashes cover the application modules and dependency file on the workstation and in the running bot. The last two cover the selected source files, tests and build configuration locally and in the active release directory. Compare each pair separately.

```sh
sha256sum harn/*.py requirements.txt | LC_ALL=C sort -k2 | sha256sum
ssh -o IdentitiesOnly=yes -i "$staging_key" "$staging_host" \
  'docker exec harn-harn-1 sh -c "sha256sum harn/*.py requirements.txt" | LC_ALL=C sort -k2 | sha256sum'
sha256sum harn/*.py requirements.txt requirements-dev.txt pyproject.toml Dockerfile .dockerignore compose.yaml tests/*.py worker/Dockerfile | LC_ALL=C sort -k2 | sha256sum
ssh -o IdentitiesOnly=yes -i "$staging_key" "$staging_host" 'bash -se' <<'REMOTE'
file=$(docker inspect harn-harn-1 --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}')
cd "$(dirname "$file")"
docker inspect harn-harn-1 --format '{{.Image}}' >&2
sha256sum harn/*.py requirements.txt requirements-dev.txt pyproject.toml Dockerfile .dockerignore compose.yaml tests/*.py worker/Dockerfile | LC_ALL=C sort -k2 | sha256sum
REMOTE
```

On macOS, use `shasum -a 256` in place of `sha256sum` in the two local commands if needed.

### Recovery and task access

The pre-migration SQLite backup is `/var/lib/harn/pre-implementation-20261218.db` in the same volume. The previous images have the tags `harn-harn:before-implementation` and `harn-model-proxy:before-implementation`. Check the active configuration and current data before any rollback.

Task #3 uses Telegram topic 184. Its approved v2 is [recorded in selfmeta](https://bitbucket.org/davo/selfmeta/commits/ef758250ec8e74b29d06a3b9f43f3800059be178). Use an allowlisted personal Telegram account in the original topic for `/retry`, replies and approvals. Check `/status` and `/details` there. SSH provides access to the service and database. It does not sign the operator into a Telegram account.

## Build and deploy an update

Follow the [deployment guide](releases.md). Use **Actions → Deploy → Run workflow** from `master` and select the application revision with `version`. The server checkout ends in detached HEAD. Check [pending publications](#upgrade-to-automatic-publication) before every deployment or rollback. Use the inspection commands above to verify the running Compose project and database afterwards.

## Check worker resource usage

This server has about 2 GiB RAM and no swap. Implementation workers default to 768 MiB and use an anonymous Docker volume for `/tmp`. Use the active implementation run ID from SQLite. The worker name retains the historical `harn-draft-` prefix for both stages.

```sh
db "SELECT task_id, run_id, stage, state FROM draft_runs WHERE cleaned=0;"
docker stats --no-stream
docker events --since 1h --until "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --filter event=oom \
  --format '{{.Time}} {{.Actor.Attributes.name}} {{.Action}}'
```

If Docker reports an out-of-memory kill, compare the worker name with the failed run and check available memory before retrying. A larger worker limit also requires enough spare host memory for the bot and proxy.

## Deploy model accounting

Recreate both services from the same release. Compose mounts the separate `model-usage` volume at `/var/lib/harn-usage` only in `model-proxy`. The proxy keeps the project key, forwards requests without the internal task header and records response IDs, task IDs, actual models, tiers, token counts and estimates in `usage.db`. Keep port 8080 internal. Outside Compose set `MODEL_USAGE_PATH` on the proxy and `HARN_MODEL_PROXY_URL` on the orchestrator to the internal proxy origin without a path.

Keep the usage volume across upgrades. The automatic pre-deploy backup covers the orchestrator database. To back up accounting separately, run this command and copy the resulting file to protected backup storage.

```sh
docker compose exec -T model-proxy python - <<'PYTHON'
import os, sqlite3, time
path = os.environ["MODEL_USAGE_PATH"]
target = f"{path}.{int(time.time())}.backup"
with sqlite3.connect(path) as db, sqlite3.connect(target) as backup:
    db.backup(backup)
    assert backup.execute("PRAGMA integrity_check").fetchone() == ("ok",)
print(target)
PYTHON
```

Restore the orchestrator database with its original task IDs and the matching usage database. Existing tasks have no historical charges imported. Workers already running at upgrade may send requests without a task ID.

Check `/usage` in General before and after the live check below. A direct probe contributes to service totals without a task ID. During draft review, [enable `/ask`](drafting.md#ask-the-agent-about-a-draft) and send a question as an ordinary message. After the answer arrives, verify that `/usage` includes the new Codex usage in the task topic and in General. Restart the services and confirm the totals persist.

Estimates cover text input, cached reads and output. They exclude tool fees and separate cache-write surcharges. Review [OpenAI pricing](https://developers.openai.com/api/docs/pricing) when adding models or changing tariffs in `harn/pricing.py`. For models with length bands, the long rate applies to the whole request above 272,000 input tokens including cached tokens. Unknown rates and incomplete token counts produce coverage warnings. Updating tariffs affects new responses only.

## Verify a live response through the proxy

Read the effective forum model from the running service. The model resolver uses the configured default when the saved selection is unavailable.

```sh
model=$(docker compose exec -T harn python - <<'PYTHON'
import asyncio

from harn.config import Settings
from harn.draft_runs import effective_model
from harn.storage import Store

async def main():
    settings = Settings()
    store = await Store.open(settings.database_path, legacy_model=settings.draft_model)
    try:
        async with store.engine.connect() as conn:
            print(await effective_model(conn, settings.chat_id, settings))
    finally:
        await store.engine.dispose()

asyncio.run(main())
PYTHON
)
test -n "$model"
printf 'Model %s\n' "$model"
docker run --rm --network harn_drafting --entrypoint sh harn-drafting:local -ec '
  payload=$(jq -nc --arg model "$1" \
    "{model: \$model, input: \"Reply with OK.\", max_output_tokens: 1024, store: false}")
  body=$(mktemp)
  status=$(curl --silent --show-error --compressed --max-time 120 --output "$body" --write-out "%{http_code}" \
    --json "$payload" http://model-proxy:8080/v1/responses)
  printf "HTTP %s\n" "$status"
  if [ "$status" != 200 ]; then
    cat "$body"
    exit 1
  fi
  if grep -q "^data:" "$body"; then
    sed -n "s/^data: *\({.*}\)[[:space:]]*$/\1/p" "$body" |
      jq -s "map(select(.type == \"response.completed\") | .response) | last" > "$body.json"
    body="$body.json"
  fi
  jq -e "{status, id} | select(.status == \"completed\" and (.id | type == \"string\" and length > 0))" "$body"
' sh "$model"
```

Record the model, HTTP 200, `completed` status and response ID. The request uses the project key held by `model-proxy`.

## Verify a run across a restart

Follow the [phone review procedure](telegram.md#verify-approval-in-a-test-forum) in a new dedicated topic. Select one GitHub alias and one Bitbucket alias. Ask Codex to wait 30 seconds in its first run before asking one clarification, so the operator has time to restart `harn`. Request `notes/review.txt` in UTF-8 with more than 3,500 characters and a short first line that can be changed during review.

Use the ID from the registration reply. Record both bases and capture the running worker ID before restarting. The task should reach `WAITING_CLARIFICATION` with a delivered question from that run.

```sh
task_id=42  # Substitute the registered task ID.
db "SELECT alias, branch, sha FROM project_bases WHERE task_id=$task_id ORDER BY alias;"
run_id=$(db "SELECT run_id FROM draft_runs WHERE task_id=$task_id AND state='launched';" |
  tr -d "(),' ")
docker inspect --format '{{.Id}} {{.State.Status}} {{.State.StartedAt}}' "harn-draft-$run_id"
docker compose restart -t 2 harn
docker inspect --format '{{.Id}} {{.State.Status}} {{.State.StartedAt}}' "harn-draft-$run_id"
db "SELECT run_id, state, thread_id FROM draft_runs WHERE task_id=$task_id ORDER BY rowid;"
```

Compare the full ID and start time. After the question arrives, check that its event has a message ID and belongs to the initial run. If that worker finishes before the restart takes effect, ask the reviewer to include a short wait in the clarification reply and repeat the restart check during the continuation. Use the same task and record the continuation's run ID and Codex thread.

## Resume card delivery after an interruption

After feedback on v1, check on the phone that the old card keeps **Read v1** and has withdrawn **Approve v1**. Arrange for the feedback to ask Codex to wait 30 seconds before editing so there is time to interrupt delivery. Stop `harn` once the feedback continuation has been queued and before the v2 card is sent. The proxy and any active worker stay up.

Run the following one-off process against the same mounts. It runs the normal drafting scheduler and delivery queue until the revision 2 summary message ID has been committed and the card is still pending. Its exit leaves the next delivery to the regular service. The shell trap restores `harn` if the check fails.

```sh
(
  set -eu
  trap 'docker compose start harn' EXIT
  docker compose stop -t 2 harn
  docker compose run --rm --no-deps -T harn python - "$task_id" <<'PYTHON'
import asyncio
import contextlib
import sqlite3
import sys

from aiogram import Bot

from harn.config import Settings
from harn.drafting import run_drafting
from harn.storage import Store
from harn.telegram import deliver_one

task_id = int(sys.argv[1])
settings = Settings()

def delivery_state():
    with contextlib.closing(sqlite3.connect(settings.database_path)) as db:
        state, = db.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if state == "FAILED":
            raise RuntimeError(f"Drafting failed for task #{task_id}.")
        return {kind: (message_id, next_attempt_at) for kind, message_id, next_attempt_at in db.execute("""
            SELECT e.kind, e.message_id, e.next_attempt_at FROM draft_events e
            JOIN draft_revisions v ON v.run_id = e.run_id
            WHERE v.task_id = ? AND v.revision = 2 AND e.kind IN ('summary', 'card')
        """, (task_id,))}

async def main():
    store = await Store.open(settings.database_path, legacy_model=settings.draft_model)
    drafting = asyncio.create_task(run_drafting(settings, store))
    try:
        async with Bot(settings.bot_token.get_secret_value()) as bot, asyncio.timeout(300):
            while True:
                if drafting.done():
                    drafting.result()
                    raise RuntimeError("The drafting scheduler exited.")
                sent = delivery_state()
                card_id, card_due = sent.get("card", (None, None))
                summary_id, _ = sent.get("summary", (None, None))
                assert card_id is None, "The v2 card has already been delivered."
                if summary_id is not None:
                    assert card_due is not None, "The v2 card is not pending."
                    print(f"v2 summary message ID {summary_id}. v2 card pending.")
                    return
                if not await deliver_one(bot, store):
                    await asyncio.sleep(1)
    finally:
        drafting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await drafting
        await store.engine.dispose()

asyncio.run(main())
PYTHON
)
db "SELECT v.revision, e.kind, e.message_id FROM draft_revisions v
    JOIN draft_events e ON e.run_id=v.run_id
    WHERE v.task_id=$task_id AND e.kind IN ('summary','card') ORDER BY v.revision, e.kind;"
```

After `harn` starts, wait for the v2 card. Repeat the query and check that the v2 card has a message ID and the v2 summary still has the ID printed by the one-off process. Ask the phone reviewer to verify the edit through **Read v2**, open **Previous revision**, then tap **Approve v2**.

## Verify the approval and run the suite

Restart `harn` again. Check for the specification commit notice and `IMPLEMENTING` on the original task. Use the [snapshot check](telegram.md#verify-approval-in-a-test-forum) to compare the file from the phone reader with the saved archive, and the card hash with both the archive hash and the approval hash. Confirm one approval and one Codex thread, and compare both recorded base SHAs with the saved implementation heads once the task reaches `VERIFYING`.

```sh
docker compose restart -t 2 harn
db "SELECT id, thread_id, state FROM tasks WHERE id=$task_id;"
db "SELECT b.alias, b.sha AS base, h.sha AS final, r.result
    FROM draft_runs r JOIN implementation_heads h USING(run_id)
    JOIN project_bases b ON b.task_id=r.task_id AND b.alias=h.alias
    WHERE r.task_id=$task_id ORDER BY b.alias;"
```

Use the orchestrator image for the pinned Python and OpenSpec tools. Use a disk-backed directory under `/opt/harn` for test fixtures. The server mounts `/tmp` in RAM. Mount the test directory at the same absolute path inside the test container and on the host so Docker can bind its fixtures into the test worker.

```sh
cd "$(dirname "$COMPOSE_FILE")"
docker build -t harn-orchestrator:test .
docker pull python:3.12-slim
test_dir=$(mktemp -d /opt/harn/test-run.XXXXXXXX)
docker run --rm \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD:/src:ro" -v "$test_dir:$test_dir" -w /src \
  -e HARN_TEST_DOCKER=1 --entrypoint sh harn-orchestrator:test -ec '
    python -m venv --system-site-packages "$1/venv"
    "$1/venv/bin/python" -m pip install --no-cache-dir -r requirements-dev.txt
    "$1/venv/bin/python" -m pytest -p no:cacheprovider --basetemp "$1/pytest"
    openspec validate --all --strict
  ' sh "$test_dir"
docker run --rm --network none -v "$test_dir:/scratch" --entrypoint python harn-orchestrator:test \
  -c "import shutil; shutil.rmtree('/scratch/venv'); shutil.rmtree('/scratch/pytest')"
rmdir "$test_dir"
```

## Verify specification recording after an upgrade

Before deployment, give the orchestrator's Git identity direct push access to the selected meta-repository branch. For provider acceptance, repeat recording on a disposable test branch on GitHub.com and on Bitbucket Cloud. Seed each branch from the repository's normal default branch and configure the test deployment to use it before approving a disposable task. Verify the commit link while signed in to that provider. The following steps describe the historical implementation upgrade. For tasks #3 and #4 already at VERIFYING, use [the verification upgrade](#upgrade-to-independent-verification) below.

1. Before upgrading, check that task #3 is in `IMPLEMENTING` with recorded revision v2. Save its model, thread, approval digest, specification SHA and project bases. Upgrade using the same Compose project, database volume and workspace mount.
2. Send `/retry` in task #3's original topic from an allowlisted account. Repeat the command. Check for one implementation run for that approval and confirm the existing specification SHA stays unchanged. If the task fails, inspect `/details`, correct the cause and retry in the same topic.
3. Restart `harn`. Open the link from the notice, confirm the same full SHA in `/details`, and compare the task ID and topic with the pre-upgrade record.
4. Run this check inside the orchestrator. It compares the saved archive and the reachable commit file by file using the same remote and Git identity as the service.

```sh
docker compose exec -T harn python - 3 2 <<'PYTHON'
import hashlib
import sqlite3
import subprocess
import sys
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from harn.config import Settings
from harn.git_urls import commit_url, git_remote_url

task_id, revision = map(int, sys.argv[1:])
with closing(sqlite3.connect(Settings().database_path)) as db:
    row, = db.execute("""
        SELECT t.id, t.thread_id, t.state, s.branch, s.repo_url, s.commit_sha, s.commit_url,
               a.sha256, v.archive, e.message_id
        FROM spec_recordings s JOIN tasks t ON t.id = s.task_id
        JOIN draft_approvals a USING(task_id, revision)
        JOIN draft_revisions v USING(task_id, revision)
        JOIN draft_events e ON e.run_id = v.run_id AND e.kind = 'recording_success'
        WHERE s.task_id = ? AND s.revision = ?
    """, (task_id, revision)).fetchall()
saved_id, topic, state, branch, remote, sha, link, digest, snapshot, notice_id = row
assert saved_id == task_id and state in {"IMPLEMENTING", "VERIFYING", "PUBLISHING", "DONE"} and notice_id is not None
assert hashlib.sha256(snapshot).hexdigest() == digest
assert link == commit_url(remote, sha)
with TemporaryDirectory() as directory:
    repo = Path(directory) / "meta.git"

    def git(*args):
        return subprocess.check_output(["git", "--git-dir", str(repo), *args])

    git("init", "--bare")
    git("fetch", "--no-tags", "--", git_remote_url(remote), f"refs/heads/{branch}")
    git("merge-base", "--is-ancestor", sha, "FETCH_HEAD")
    title = f"Record approved specification for task #{task_id} v{revision}"
    history = git("log", "--format=%H", "--fixed-strings", f"--grep={title}", "FETCH_HEAD")
    assert history.decode().splitlines() == [sha]
    prefix = f"openspec/changes/task-{task_id}/"
    entries = git("ls-tree", "-rz", "--name-only", sha, "--", prefix)
    with ZipFile(BytesIO(snapshot)) as archive:
        assert set(entries.decode().rstrip("\0").split("\0")) == {prefix + name for name in archive.namelist()}
        for name in archive.namelist():
            assert archive.read(name) == git("show", f"{sha}:{prefix}{name}")
print(f"Task #{task_id} · revision v{revision} · {state} · topic {topic} · Telegram message {notice_id}")
print(sha, link)
PYTHON
```

## Verify implementation and a replacement approval

Use the database helper above to inspect task #3 after migration and again after restarting the service.

```sh
db "SELECT run_id, stage, state, model, resume_thread, thread_id, revision, sha256, spec_commit, error
    FROM draft_runs WHERE task_id=3 ORDER BY rowid;"
```

Check the implementation binding against the original approval and compare the resumed thread with the drafting thread. The selected model is fixed when the reservation starts. Confirm the test results and all local SHAs with `/details`. For unchanged projects expect the saved bases and, if all are unchanged, an explanation of existing coverage.

Register a separate task in a new dedicated topic using one disposable GitHub alias and one Bitbucket alias. Request a small code change and tests in each project. Approve the draft and check that implementation starts automatically. Restart the orchestrator during the run and confirm that the worker ID, thread and reservation survive. Compare both local SHAs with their bases using the query above. Check that neither remote has a new task branch or PR.

For a requirements change, use a report fixture with daily totals. Approve an hourly report in v1. When the worker reports that hourly data is unavailable, confirm `WAITING_CLARIFICATION` and reply “A daily report works” to the question. Confirm that `SPEC_DRAFTING` resumes on the same thread. Read and approve v2. Verify two different recorded commits, one task ID and a new implementation run bound to v2. Check that the final notice reports daily behavior and the agent's tests.

## Upgrade to independent verification

Before the build and deploy procedure, pause submissions and wait for active workers to finish. Keep the SQLite backup from that procedure together with a restricted, timestamped copy of the matching host workspace root. For example, with the staging root run `umask 077` and `tar -C /opt/harn -cf "workspaces-$(date -u +%Y%m%d-%H%M%S).tar" agent-workspaces` on a disk with sufficient space. Preserve ignored files, Git metadata, local branches and Codex sessions. Record the previous image IDs. On rollback stop dispatch, inventory outstanding verification containers and volumes, and reconcile them before restoring the paired backup.

Startup creates the verification tables and indexes. Restart once more and compare the following queries before sending any commands.

```sh
db "SELECT t.id, t.thread_id, t.state, COALESCE(q.state, 'waiting for /retry'), q.implementation_id
    FROM tasks t LEFT JOIN verification_requests q ON q.task_id=t.id AND q.state!='superseded'
    WHERE t.state='VERIFYING' OR q.implementation_id IS NOT NULL ORDER BY t.id;"
db "SELECT q.task_id, q.revision, q.sha256, q.spec_commit, p.alias, p.base, p.sha,
           r.run_id, r.attempt, r.state, r.deadline, r.exit_code, r.failure_kind, r.cleaned
    FROM verification_requests q JOIN verification_projects p USING(implementation_id)
    LEFT JOIN verification_runs r USING(implementation_id, alias)
    ORDER BY q.rowid, p.position, r.attempt;"
```

Expect #3 and #4 to remain waiting with no attempts. A new handoff shows a queued request and all project inputs even before the first reservation. Compare its approval, local heads and registration order with the implementation records.

### Accept verification on staging

1. Check the saved images and commands in `project_bases`. Pre-pull the images on the host. Compare both idle tasks with their original topics using `/status` and `/details`. Send `/retry` in #3's topic only. Confirm one sequence. To test duplicate handling, optionally repeat the command while a check is running. Match the “No changes required” notice to the saved rationale and two passing base SHAs. Confirm #4 still has no request. Then send `/retry` in #4's own topic. Match its two local heads to the attempts. Compare `git ls-remote --heads <remote> refs/heads/ai/task-<id>` before and after for each project using its configured read identity. Expect no new remote refs or PRs.
2. In separate disposable topics register two projects with one change, both changes and neither changed. Verify automatic scheduling. Expect `PUBLISHING` for changed tasks and justified `DONE` for unchanged tasks only after both checks pass.
3. Use a second-project test fixture that fails in a fresh checkout. Check `FAILED`, the alias, check and repair instruction. Inspect the retained log locally. Send `/retry`, verify the failed run ID in the new implementation input, the same thread and recorded approval, and two fresh passing checks after the fix. Check both branches remain local.
4. Use a slow check and restart only `harn` during execution. Stop it again while another check exits and restart after exit. Compare run IDs, deadlines, exit codes and one result per run. With the service stopped, remove only a disposable launched check container after confirming its `harn.verification.run` label matches the journal. On restart expect an infrastructure failure. Retry and compare the new attempt ID with the interrupted one. The earlier passing project must retain its run ID.
5. Inspect pending `draft_events` with kinds starting with `verification-`. Confirm delivery to the original topic, cleanup of the corresponding `harn-verify-<run_id>` container, network and volume and the helper with suffix `-checkout`. No verification attempt should require model credentials.

### MVP-8 acceptance record

The staged build uses `/opt/harn/mvp-8-e03d77b/compose.yaml` and image `harn-acceptance:mvp8`. Its application modules match `9a4468f`, which adds opt-in package installation on top of `e03d77b`. Before switching back to the checkout's Compose file, set `HARN_VERIFICATION_PACKAGE_PROJECTS=["davo-tools"]` in the deployment environment. The saved command installs system packages with APT. The release directory sets this value only for the staged build.

The paired backup in `/opt/harn/pre-mvp8-20261219-203528-2RHB` predates verification. It contains SQLite, the task workspaces and the pre-upgrade image IDs. Both service starts preserved tasks #3 and #4 in `VERIFYING` with zero requests.

On December 21, 2026 a single `/retry` in topic 184 started #3 under recorded revision v3. Both checks passed on their saved bases in one attempt each. `davo-tools` ran 900 tests at `158c653e852d43d98da9fdc8825eec5e77be6f91` and `personal_site` ran 382 at `3f11b0617023f0be086c416235c57d4cf8667372`. The delivered `DONE` notice (message 256) matched the saved rationale and both passing results. Task #4 still had no verification request. Neither remote returned a task branch for #3 or #4.

A separate scheduler on the staging host used a disposable database, two local repositories and a simulated Telegram update. It retained the first check across a scheduler restart, recorded the removed second check as an infrastructure failure and resumed only that check on `/retry`. The replacement exited with the scheduler stopped. Recovery persisted both passes exactly once and cleaned all three attempts.

The next `/retry` in topic 234 started #4 under recorded revision v1. The orchestrator restarted during the first check. Its container ID, run ID and deadline stayed unchanged. The second container exited with code 0 while the orchestrator was stopped. Its journal entry still showed `launched` and `cleaned=0` before restart. The bot collected that result once and delivered message 263 in `PUBLISHING`. Both local `ai/task-4` heads matched the saved and verified commits.

| Project | Verified SHA for #4 | Tests passed |
| --- | --- | ---: |
| davo-tools | `3f5113194d22b165a412c73c1405edc9ee734138` | 903 |
| personal_site | `79e12a08354b66fa940c05fe4e0f2e06494490df` | 385 |

The staging journal contained exactly four cleaned verification runs and two delivered outcome notices across #3 and #4. Both remote repositories still had no `ai/task-3` or `ai/task-4` branch.

### New two-project tasks on December 21, 2026

Task #5 (topic 264) covered a change to one repository. Approval of v1 recorded specification commit `385a4e95148b9147bc8fb98f0cdc62f7fc263c0a`. Only `docs/utc-date-example.md` was added in `davo-tools`. Its local head was `c6d383222648fd148e190d264ed08a2f02e5d25b`. The `personal_site` head stayed at base `3f11b0617023f0be086c416235c57d4cf8667372`. Verification started automatically. Both required checks passed once (900 and 382 tests), both attempts were cleaned and message 274 reported `PUBLISHING`. Neither remote had an `ai/task-5` branch before or after. The agent also reported Ruff and Pylint findings in unchanged `davo-tools` code and a Flake8 line-length failure in unchanged `personal_site` code. The saved verification commands did not include those extra lint checks.

Task #6 (topic 275) covered the unchanged path under recorded revision v1, specification commit `0734343a8710a89892dbde26bfc9afa331c4cd52`. Both heads stayed at the same bases as #3. The independent checks automatically ran once per repository and passed (900 and 382 tests). Message 284 reported `DONE` with both base SHAs, results and the saved rationale that the existing root Makefiles already run pytest and Django tests. Neither remote had an `ai/task-6` branch before or after.

Task #7 (topic 285) changed both repositories under one approval of v1, specification commit `3671e0e4f3ea8b13e217f1386e736f43ba32c7b4`. Automatic verification passed all 900 tests in `davo-tools` at `02af3bc632881d4ace1c0af4523f9b816b9022a9`. In `personal_site` at `ef36e9078e96b48203838ce437f132679ae9a5c8`, exactly one of 383 tests failed. The independent log showed `MVP8_RELEASE_MISMATCH` with actual `PENDING` and expected `READY`. The required command exited with code 2. Message 294 reported `FAILED` at `VERIFYING` and the repair route without exposing the log.

One `/retry` in topic 285 resumed `IMPLEMENTING` in the same Codex session. The diagnostic supplied to Codex matched the failed run ID, alias, commit, command, exit code, reason and retained log, including the assertion. The first verification request became `superseded`.

The repair commit `62971562d29e020010d3ff04ba8a2710a9586178` changed only `personal_site/docs/staging-release.txt` to `READY`. The test blob and the `davo-tools` head stayed unchanged. Both projects ran again with fresh run IDs and passed all 900 and 383 tests respectively. The agent separately reported the existing E501 in `web/expenses/tests/test_views_export.py:83`. Lint passed on the new test file.

Message 298 reported `PUBLISHING` with both verified SHAs. All four verification attempts were recorded and cleaned. No verification containers, volumes or networks remained for #7. Neither remote had an `ai/task-7` branch before implementation, at failure or after repair.

## Git provider access

Keep credentials in the orchestrator's private environment. Leave the API tokens blank to test preparation and recording with Git alone. For a mixed deployment, configure each API independently.

- GitHub.com uses `HARN_GITHUB_TOKEN` as a bearer token. Grant Pull requests read for lookup and write for creation on the disposable repository. See [GitHub pull requests](https://docs.github.com/en/rest/pulls/pulls).
- Bitbucket Cloud uses `HARN_BITBUCKET_API_TOKEN` for HTTPS Git and Bearer REST requests. The legacy email is ignored. Grant `read:repository:bitbucket`, `write:repository:bitbucket`, `read:pullrequest:bitbucket`, `write:pullrequest:bitbucket`, `read:pipeline:bitbucket` and `write:pipeline:bitbucket`. See [Bitbucket API tokens](https://support.atlassian.com/bitbucket-cloud/docs/using-api-tokens/) and [pull requests](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-pullrequests/).
- For GitHub or tokenless Bitbucket, use a separate Git identity with read access to the catalog and projects and direct write access to the disposable recording and source branches. Verify read access with `git ls-remote` and write access with a disposable push. Keep the SSH key and verified host keys separate from API credentials.
- Run `docker compose config --quiet` before starting. Avoid printing resolved configuration or authenticated HTTP traffic. Verify the worker, verification containers, and proxy receive no provider credentials. For Bitbucket, only the scoped Git helper reads the temporary 0600 file. The token stays out of Git arguments, URLs, environment and configuration. With only one provider configured, check that the other provider reports missing credentials for PR operations and can still prepare repositories.

### Switch Bitbucket to a single token

After the required PR checks and merge, verify that `v0.6.0` resolves to the merge SHA. Back up the server's private `.env` with mode 0600 outside the repository. Keep the Git SSH settings for the first [Deploy workflow](releases.md#deploy-harn) run. Select `v0.6.0`, then [inspect the active deployment](#inspect-the-active-deployment). Do not change SSH access to the server or the Actions deployment key.

Run the following checks inside the active Compose project. The script reads the catalog without fallback, checks the cache and the four Bitbucket repositories, and reads the PR, pipeline and deployment APIs. It creates and removes unique branches on `selfmeta` and `personal_site` at existing commits. Check branch-triggered automation before running it. If a check fails, record the printed ref and SHA and reconcile any remaining branch before retrying. Never delete a ref that has moved.

```sh
docker compose exec -T harn python - <<'PYTHON'
import asyncio
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from harn.catalog import LAST_GOOD, load_catalog
from harn.config import Settings
from harn.git_transport import git, lookup_branch, remote_git
from harn.git_urls import Host, Repository
from harn.provider_http import api_client, request

settings = Settings()
assert settings.bitbucket_api_token.get_secret_value().strip()
assert settings.meta_repo_branch == "develop"
assert Repository.parse(str(settings.meta_repo_url)).path == "davo/selfmeta"
projects = load_catalog(settings, fresh=True)
key = hashlib.sha256(f"{settings.meta_repo_url}\0refs/heads/develop".encode()).hexdigest()
cache = settings.database_path.parent / "catalog" / key / "meta.git"
cached = git("rev-parse", LAST_GOOD, cwd=cache, failure="Missing cached revision.")
print("Cached catalog", cached)

async def check_api():
    async with api_client(Host.BITBUCKET, "staging check", settings) as client:
        for endpoint in ("pullrequests", "pipelines", "deployments"):
            await request(client, Host.BITBUCKET, endpoint, "/2.0/repositories/davo/personal_site/" + endpoint)
            print(endpoint, "OK")

asyncio.run(check_api())
for slug in ("ws2", "reverse-proxy", "selfmeta", "personal_site"):
    meta = slug == "selfmeta"
    repo = Repository.parse(str(settings.meta_repo_url) if meta else projects[slug]["url"])
    assert repo == Repository.parse(f"https://bitbucket.org/davo/{slug}")
    branch = lookup_branch(repo, "develop" if meta else projects[slug]["target_branch"], settings)
    print(slug, branch, flush=True)
    if meta:
        assert branch.sha == cached
    if slug not in ("selfmeta", "personal_site"):
        continue
    with TemporaryDirectory() as directory:
        root = Path(directory)
        git("init", "--bare", "--template=", cwd=root, failure="Cannot initialize check.")
        def run(command, options, *refs):
            return remote_git(repo, settings, command, options, *refs, cwd=root, failure="Check failed.")
        run("fetch", ("--no-tags",), "refs/heads/" + branch.name)
        ref = "refs/heads/harn-check-" + uuid4().hex
        print(ref, branch.sha, flush=True)
        try:
            run("push", (f"--force-with-lease={ref}:",), f"{branch.sha}:{ref}")
            assert run("ls-remote", ("--refs",), ref) == f"{branch.sha}\t{ref}"
        finally:
            if run("ls-remote", ("--refs",), ref) == f"{branch.sha}\t{ref}":
                run("push", (f"--force-with-lease={ref}:{branch.sha}",), ":" + ref)
        assert not run("ls-remote", ("--refs",), ref)
PYTHON
```

Set `HARN_META_REPO_URL=https://bitbucket.org/davo/selfmeta` and keep `HARN_META_REPO_BRANCH=develop`. Run `docker compose config --quiet` and `docker compose up -d --no-deps --force-recreate harn`. Repeat the checks to confirm the cache for the new URL. Once all required Git remotes support HTTPS, remove `HARN_SSH_KEY_PATH` and `HARN_SSH_KNOWN_HOSTS_PATH` from the server environment. Keep the files for rollback. Recreate harn again, verify both placeholder mounts with `docker compose exec -T harn sh -ec 'test -c /run/secrets/meta_key && test -c /run/secrets/known_hosts'` and repeat the checks. Confirm Telegram still responds.

On failure, restore the previous private environment with SSH paths and the previous repository URL, redeploy `v0.5.0` through the same workflow and verify catalog access and Telegram. If reverting transport on v0.6.0 alone, clear the token explicitly and recreate harn. This disables Bitbucket REST.

### GitHub HTTPS publication

Use two independent [fine-grained personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) with expiration dates. Keep the current API credential in `HARN_GITHUB_TOKEN`. For the Git token, select only `inessa13/harn` and `inessa13/davo-tools`. Grant only these repository permissions in addition to mandatory metadata access.

| Permission | API token | Git token |
| --- | --- | --- |
| Contents | Read | Read and write |
| Pull requests | Read and write | None |
| Actions | Read and write | None |
| Deployments | Read | None |

Save the Git token as one line outside the checkout and workspace. In an interactive Bash shell on the server, use hidden input to keep it out of command history and arguments.

```sh
(
  set -eu
  set +x
  umask 077
  mkdir -p /opt/harn/secrets
  file=$(mktemp /opt/harn/secrets/github_git_token.XXXXXX)
  trap 'rm -f "$file"' EXIT
  read -rsp 'GitHub Git token> ' pat
  printf '\n'
  test -n "$pat"
  printf '%s\n' "$pat" > "$file"
  chmod 600 "$file"
  mv "$file" /opt/harn/secrets/github_git_token
)
```

Set `HARN_GITHUB_GIT_TOKEN_PATH=/opt/harn/secrets/github_git_token` in the server's private `.env`. Apply [master protection](releases.md#merge-into-master) and use the [deployment workflow](releases.md#deploy-harn). Confirm the SQLite backup. No database migration or catalog edit is needed. Compose mounts the file read-only at `/run/secrets/github_git_token` in `harn`. After replacing the file on rotation, recreate the orchestrator to refresh the bind mount.

For a verified GitHub HTTPS push, the helper answers only for the exact repository on `github.com` in the temporary bare repository. Redirects and inherited Git helpers are disabled for that push. A blank path keeps the existing Git credential setup. A broken configured file cannot fall back to API credentials or another helper. The only API exception is a confirmed task merge. A dedicated client reads the Git file for one PUT to `https://api.github.com/repos/{owner}/{repo}/pulls/{number}/merge` with the verified SHA and merge method. It rejects redirects and never retries or substitutes credentials. The API token handles all other GitHub API operations. Require direct task PRs to protected `master`, merge commits and passing required checks. Keep saved legacy targets intact. The Git token lacks [Actions workflow dispatch permission](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event). The orchestrator can access both secrets and the Docker socket, so deploy only trusted revisions.

From the server checkout, test authentication against the public repositories with a dry run. This does not create a branch or exercise all server-side branch rules.

```sh
docker compose exec -T harn python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory

from harn.config import Settings
from harn.git_transport import git, push_verified
from harn.git_urls import Repository

token_file = Settings().github_git_token_path
if token_file is None or not token_file.is_file():
    raise SystemExit("Check the mounted Git token file.")
for name in ("harn", "davo-tools"):
    repo = Repository.parse(f"https://github.com/inessa13/{name}")
    with TemporaryDirectory() as directory:
        bare = Path(directory)
        git("clone", "--bare", "--template=", "--depth=1", "--branch=master",
            "--", repo.remote, ".", cwd=bare, failure="Cannot read master.")
        push_verified(bare, repo, "HEAD:refs/heads/harn-access-check", token_file, dry_run=True)
        print(name, "dry run passed")
PY
```

For a failed publication, check the saved source, target and SHA in the [publication journal](#upgrade-to-automatic-publication). For authentication errors, check file readability, format and expiration. For write denials, verify the repository selection and Contents permission. For rejected updates, inspect branch rules and the remote SHA. Never force the push. After fixing access, send `/retry` from an allowlisted personal Telegram account in the affected topic only. Confirm the verified branch tip, one open PR into the saved target and the task's `DONE` state.

### Disposable recording and PR checks

Run the following procedure once with GitHub.com (`owner/repo`) and once with Bitbucket Cloud (`workspace/repo_slug`). Use repositories approved for disposable writes and unique branch names. Use an isolated database, Telegram forum and workspace. Keep production branches and existing staging tasks out of this exercise.

1. Create a temporary recording branch in a disposable meta-repository. Set `HARN_META_REPO_URL` and `HARN_META_REPO_BRANCH` to that repository and branch. Record the starting SHA. Use a separate disposable project for the code branch. Repeat with the other host for the meta-repository.
2. Approve a new draft in the test topic. Save the exact approved ZIP from `draft_revisions.archive` and compare its SHA-256 with the approved digest. Interrupt the recorder after the push is accepted and before local confirmation, then restart it. Match `spec_recordings.commit_sha` to the remote commit. Check that `git rev-list --count <start>..<confirmed>` returns one. Compare the complete path set from `git ls-tree -rz --name-only <confirmed> -- openspec/changes/task-<id>` with the ZIP names under that prefix. Compare each blob from `git show <confirmed>:<path>` byte for byte with the corresponding ZIP entry, including empty files and line endings.
3. Check the permanent link in SQLite and the topic. Expect `https://github.com/<owner>/<repo>/commit/<confirmed>` or `https://bitbucket.org/<workspace>/<repo_slug>/commits/<confirmed>`. Confirm that the link still points to the approved tree after advancing the temporary branch.
4. In a disposable clone of the code repository, branch from the selected target, make a small local commit and run `git push origin HEAD:refs/heads/$SOURCE`. Confirm the remote source SHA with `git ls-remote`. Set `PROJECT_URL`, `SOURCE`, `TARGET` and `APPROVAL_URL` in the test shell. Use the exact recorded link, including a cross-provider link in one run. Keep the service settings in a private .env file.
5. Run the lookup below with `CREATE_PR` unset. Only after a confirmed empty lookup, run it once with `CREATE_PR=1`. Unset it and rerun in a fresh process. On an uncertain result or conflict, perform lookup only and inspect the provider before any further write.

```sh
uv run --locked python - <<'PY'
import asyncio
import os

from harn.config import Settings
from harn.git_providers import provider_for
from harn.git_urls import Repository

async def check():
    repo = Repository.parse(os.environ["PROJECT_URL"])
    provider = provider_for(repo, Settings())
    source, target = os.environ["SOURCE"], os.environ["TARGET"]
    link = os.environ["APPROVAL_URL"]
    pr = await provider.find_pull_request(source, target)
    if pr is None and os.getenv("CREATE_PR") == "1":
        pr = await provider.create_pull_request(source, target, "Disposable harn provider check", link)
    if pr is None:
        print("No matching PR")
        return
    print(repo.host, repo.path, pr.number, pr.url, pr.state, pr.source, pr.target, pr.sha)
    assert link in pr.description

asyncio.run(check())
PY
```

Record the two repository identities, task and revision, confirmed SHA and permalink, snapshot comparison, source SHA, both branches, PR number and web URL for each run. Confirm exactly one open PR per tuple and identical results after restart. Check the link in the PR description. Exclude credentials, HTTP payloads and environment dumps from the record. Follow the repository owner's cleanup procedure for disposable PRs and branches.

## Upgrade to automatic publication

**Stop before deploying if any waiting task lacks permission to publish.** Starting this release automatically processes every verified task in `PUBLISHING`, including existing tasks. In particular, keep the original MVP-8 acceptance database and workspaces offline during disposable tests. Some of those approvals explicitly require local-only branches. Use a separate deployment with an empty database, separate bot and forum, credentials restricted to disposable repositories and a fresh workspace root.

Stop the orchestrator and back up SQLite with its WAL and the complete workspace tree together. On the old database, inventory the affected tasks and independently check their approvals, destinations and write permissions. Use the read-only `db` helper.

```sh
db "SELECT t.id,t.thread_id,t.state,q.implementation_id,q.state,s.commit_url
    FROM tasks t LEFT JOIN verification_requests q ON q.task_id=t.id AND q.state!='superseded'
    LEFT JOIN spec_recordings s ON s.task_id=t.id AND s.revision=q.revision
    WHERE t.state IN ('VERIFYING','PUBLISHING','DONE') ORDER BY t.id"
db "SELECT t.id,b.alias,b.url,b.branch,p.base,p.sha
    FROM tasks t JOIN verification_requests q ON t.id=q.task_id AND q.state='passed'
    JOIN verification_projects p USING(implementation_id)
    JOIN project_bases b ON t.id=b.task_id AND p.alias=b.alias
    WHERE t.state='PUBLISHING' ORDER BY t.id,p.position"
```

Confirm [Git access and branch ownership](workspace.md#publish-verified-branches) and [API access](#git-provider-access) for each changed project. On startup only eligible handoffs may publish. Legacy idle `VERIFYING` tasks still require a topic retry. Existing `DONE` tasks stay complete. Inspect the journal after upgrade.

```sh
db "SELECT b.task_id,b.state,b.attempt,p.alias,p.provider,p.target,p.sha,p.remote_tip,
           p.phase,p.create_attempt,p.pr_number,p.pr_url,p.error
    FROM publication_batches b LEFT JOIN publications p USING(task_id)
    ORDER BY b.task_id,p.rowid"
```

For rollback stop the orchestrator, preserve the latest database including publication tables, pending notices and workspaces, then start the previous release without a publisher. Retain all remote branches and PRs. Before upgrading again compare each outstanding intent to the exact remote tip and PR identity. Restoring only a pre-push snapshot loses the journal of accepted writes. On forward recovery let the publisher reconcile active operations and use the original topic's `/retry` only for failed ones.

### Mixed-provider publication acceptance

Use the isolated deployment described above. Keep all test branches and PRs disposable. Set GitHub `api` to `develop` and omit `target_branch` for Bitbucket `ui`. Keep a daily-only source fixture and an independent UI test that checks a required label after a clean checkout. Record the initial branch names and base SHAs. Start with Bitbucket SSH Git access and the token blank so the second lookup will fail predictably.

1. Open a new dedicated topic. Submit both lines together.

   ```text
   repos: api, ui
   Add an hourly report to the API and UI. Ask which timezone to use before drafting. During implementation check the source data granularity. If it lacks hourly observations, pause and ask for a revised requirement. For this disposable test, make the first UI implementation omit the required label and repair it only after the independent check reports it. Commit locally and leave publication to harn.
   ```

2. Choose **Explore** or **Ask**, then select **Draft specification** after the conversation result. Send `UTC` in the topic in response to the drafting question. Review and approve v1. Compare the confirmed snapshot with the approved archive using the [snapshot procedure](#disposable-recording-and-pr-checks). Confirm implementation asks about daily totals in the same topic. Send `A daily report works`. Check that the same Codex thread drafts v2. Verify a stale approval and an unauthorized account cannot approve it. Check that implementation waits until **Approve v2** and a distinct confirmed commit. Compare both approved archives to their respective trees and save the v2 permalink.
3. Confirm the second independent check fails on the intended defect. Check both remote refs with the [exact tip command](workspace.md#publish-verified-branches) and expect successful empty output. Send `/retry` once. Check the same thread receives the saved log, corrects the label under v2 and both new SHAs pass without another approval.
4. After the first PR opens, check its link in the failure notice and the Bitbucket lookup diagnostic. Stop the orchestrator, restore Bitbucket API access and restart. Verify `FAILED` and the first PR survive. Send `/retry` in the topic. Compare both journal rows with the provider web pages and exact remote tips. Expect one open PR per project, the saved targets, approved v2 link in both descriptions, and both SHAs, passes and links in the `DONE` summary. Confirm neither implementation nor check counts grew during publication retry.
5. For a separate disposable run, stop the publisher after the provider accepts creation and before the PR is saved locally. Use a test adapter that drops that one response after forwarding the real request if timing is unreliable. Restart and check that lookup recovers the same PR number and URL without a duplicate POST. For another run, seed the second task branch with a different commit before verification finishes. Confirm the first link, both full conflict SHAs and the unchanged remote tip. Preserve the test record without credentials and follow each repository owner's cleanup procedure. Leave merging to the team.
