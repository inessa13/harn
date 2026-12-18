# Drafting acceptance on the test server

Use the configured test forum and the Compose deployment in `/opt/harn/harn`. Keep the existing Compose project, database volume and workspace bind mount through every restart.

## Connect and prepare the images

From your workstation, set the two parameters to the SSH host and the path to your local deployment key.

```sh
staging_host='<test-server-host>'
staging_key='<path-to-local-ssh-key>'
ssh -o IdentitiesOnly=yes -i "$staging_key" "deployer@$staging_host"
```

On the server, use the system Docker daemon.

```sh
cd /opt/harn/harn
export DOCKER_HOST=unix:///var/run/docker.sock
export HARN_DOCKER_SOCKET=/var/run/docker.sock
docker compose config --quiet
docker compose build worker harn model-proxy
docker compose up -d harn model-proxy
docker image inspect harn-drafting:local --format '{{.Id}}'
```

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
db() {
  docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db "$1"
}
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

Restart `harn` again. Check for `RECORDING_SPEC` on the original task. Use the [snapshot check](telegram.md#verify-approval-in-a-test-forum) to compare the file from the phone reader with the saved archive, and the card hash with both the archive hash and the approval hash. Confirm one approval and one Codex thread, and compare both recorded base SHAs to clean checkout HEADs.

```sh
docker compose restart -t 2 harn
db "SELECT id, thread_id, state FROM tasks WHERE id=$task_id;"
docker compose exec -T harn sh -ec '
  for checkout in "$HARN_WORKSPACE_ROOT/$1"/repos/*; do
    printf "%s " "${checkout##*/}"
    git -C "$checkout" rev-parse HEAD
    test -z "$(git -C "$checkout" status --porcelain)"
  done
' sh "$task_id"
```

On the test server, use the orchestrator image for the pinned Python and OpenSpec tools. Mount a temporary test directory at the same absolute path inside the test container and on the host, so the Docker daemon can bind its fixtures into the test worker.

```sh
docker build -t harn-orchestrator:test .
test_dir=$(mktemp -d)
docker run --rm \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD:/src:ro" -v "$test_dir:$test_dir" -w /src \
  -e HARN_TEST_DOCKER=1 --entrypoint sh harn-orchestrator:test -ec '
    python -m venv --system-site-packages "$1/venv"
    "$1/venv/bin/python" -m pip install --no-cache-dir -r requirements-dev.txt
    "$1/venv/bin/python" -m pytest -p no:cacheprovider --basetemp "$1/pytest"
    openspec validate --all --strict
  ' sh "$test_dir"
```
