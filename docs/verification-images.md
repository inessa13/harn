# Verification images on staging

## Register a profile

Set the alias's verification fields on the selected trusted meta-repository branch.

```toml
[projects.harn]
url = "https://github.com/inessa13/harn"
target_branch = "master"
verification_image = "build://harn"
verification_command = "uv run --locked --group dev pytest -q && openspec validate --all --strict"
```

The profile lives at `verification/harn/profile.toml`. For example, use the following manifest with a Python 3.12 base.

```toml
base = "python312"
inputs = ["pyproject.toml", "uv.lock", ".python-version"]
sync_options = "--group dev"
```

The optional base selects `verification/python312/Dockerfile` as the prefix of `verification/harn/Dockerfile`. Pin every FROM by digest. The project Dockerfile declares ARG SYNC_OPTIONS for `uv sync --locked --no-install-project`. Install into /opt/venv and configure the project's Makefile variables. Use an empty input list and omit sync_options for a fixed non-Python environment.

Preparation stores the manifest, Dockerfiles and Git revision together in `verification_profiles.snapshot`. A preparation retry refreshes the settings. Once prepared, a task keeps them during development, rebase and release. The offline helper checks out the candidate and Docker supplies the listed regular files individually, each limited to 8 MiB. The builder receives a fresh tar archive. Keep secrets out of dependency files and reviewed recipes. The build has no task mounts or configured proxy credentials. Dependencies may run build code and access the package network.

The SHA256 key covers the format, project, Docker server OS and architecture, profile and files. A consistent harn project version and virtual root version are excluded. Catalog revision and candidate SHA do not enter the key. A new SHA always gets a fresh container and volume. Only the image persists. Package installation capabilities apply exclusively to legacy tags.

## Inspect and recover

Check the Docker and journal filesystems before rollout. Compose uses a local volume for /var/lib/harn. The free-space check assumes it shares the staging Docker image filesystem. Confirm matching devices and free space, especially after moving Docker or containerd storage.

```sh
docker system df -v
df -h "$(docker info --format '{{.DockerRootDir}}')"
docker compose exec -T harn df -h /var/lib/harn
docker image ls --filter label=harn.verification.image=1 --no-trunc
```

The scheduler serializes builds. The original 30 minute deadline covers checkout, build and tests. A restart resumes a saved image ID or looks for the completed tag before rebuilding an interrupted miss. It adopts any existing owned check container. A Docker, network, timeout or disk interruption allows retry with the original inputs. Invalid files and stale locks require implementation repair. Rebase and release checks preserve their existing confirmation rules.

Use /details for the latest preparation, cache hit or miss, build duration, size, test time and result. With the [staging database helper](staging.md), inspect the journal.

```sh
db "SELECT run_id,alias,phase,image_key,cache,image_id,size,
    round(ready-started,2),round(ready-build_started,2),round(test_seconds,2),failure_kind
    FROM verification_environments ORDER BY rowid DESC LIMIT 20"
```

Normally harn retains two recently successful versions per alias. Active checks and unfinished tasks protect additional keys. Below 3 GiB free, the next miss can also evict recent unprotected versions in least recently used order. If space stays below the threshold, increase the Docker filesystem or free unrelated space through its owner's procedures before retrying. Shared layers mean that image sizes are not additive.

For manual cleanup, pause new work, wait for checks and builds to drain and stop the scheduler. Use the journal to identify a full image key. The following query must return no rows for the key before removal. Use a read-only SQLite connection to the stopped service's database.

```sql
SELECT e.task_id, e.run_id FROM verification_environments e
JOIN task_topics t ON t.id=e.task_id
LEFT JOIN verification_runs v USING(run_id)
LEFT JOIN rebase_checks c USING(run_id)
WHERE e.image_key='<full-key>'
AND ((t.state NOT IN ('DONE','DECLINED') AND NOT t.complete)
     OR coalesce(v.cleaned,c.cleaned,1)=0);
```

Inspect the exact ID. Confirm the sole tag is `harn-verify-<alias>:<full-key>`, the ownership label is 1 and the project and key labels match. Remove only that ID without force and restart harn. Never use global pruning for this cache.

```sh
docker image inspect "$id" --format '{{json .RepoTags}} {{json .Config.Labels}}'
docker image rm "$id"
docker compose start harn
```

## Acceptance

On a disposable Docker daemon with the pinned python:3.12-bookworm base available, run the integration test below. It builds a fixture from a clean checkout, checks reuse on a source-only edit within five seconds, then confirms that changing a locked dependency creates a new image. Each attempt checks container isolation.

```sh
HARN_TEST_DOCKER=1 HARN_TEST_IMAGE_CACHE=1 uv run --locked --group dev pytest -q tests/test_verification_docker.py::test_profile_across_implementations
```

Publish profiles with legacy settings first. Deploy harn after the [application checks](releases.md#roll-out-the-required-check) pass. Enable harn first. Measure cold and warm preparation, rebase without dependency changes and a release version bump. Expect one miss and subsequent hits. Change a dependency and update its lock to verify a new key. Enable reverse-proxy, personal_site, ws2 and davo-tools one at a time, checking disk and two SHAs each. Restore prior catalog entries to roll back future preparations. Keep the new orchestrator until existing profile tasks finish.
