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
| Test projects | `davo-tools` on GitHub and `personal_site` on Bitbucket Cloud, both targeting `develop` |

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

Deploy from the clean server checkout on `develop`. Check the commit against the pushed SHA and select the checkout's Compose file explicitly, even if a previous acceptance build used another directory. Back up SQLite before recreating the services. Build the separate worker target when its Dockerfile changes.

```sh
cd /opt/harn/harn
git status --short --branch
git pull --ff-only origin develop
git rev-parse HEAD
export COMPOSE_FILE=/opt/harn/harn/compose.yaml
docker compose config --quiet
docker compose exec -T harn python - <<'PYTHON'
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

os.umask(0o077)
source = Path("/var/lib/harn/orchestrator.db")
stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
backup = source.with_name(f"pre-deploy-{stamp}.db")
with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as db, closing(sqlite3.connect(backup)) as copy:
    db.backup(copy)
    assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
print(backup)
PYTHON
docker compose up -d --build
docker image inspect harn-drafting:local --format '{{.Id}}'
docker compose ps
db "PRAGMA integrity_check;"
```

## Check worker resource usage

This server has about 2 GiB RAM and no swap. Implementation workers default to 768 MiB and use an anonymous Docker volume for `/tmp`. Use the active implementation run ID from SQLite. The worker name retains the historical `harn-draft-` prefix for both stages.

```sh
db "SELECT task_id, run_id, stage, state FROM draft_runs WHERE cleaned=0;"
docker stats --no-stream
docker events --since 1h --until "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --filter event=oom \
  --format '{{.Time}} {{.Actor.Attributes.name}} {{.Action}}'
```

If Docker reports an out-of-memory kill, compare the worker name with the failed run and check available memory before retrying. A larger worker limit also requires enough spare host memory for the bot and proxy.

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

Before deployment, give the orchestrator's Git identity direct push access to the selected meta-repository branch. For provider acceptance, repeat recording on a disposable test branch on GitHub.com and on Bitbucket Cloud. Seed each branch from the repository's normal default branch and configure the test deployment to use it before approving a disposable task. Verify the commit link while signed in to that provider. Use the existing settings and database for the task #3 upgrade check.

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
assert saved_id == task_id and state in {"IMPLEMENTING", "VERIFYING"} and notice_id is not None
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
