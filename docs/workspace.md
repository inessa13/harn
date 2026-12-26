# Task workspace preparation

At startup harn resumes interrupted preparation, then picks up the oldest eligible task. A new task is eligible after a member chooses a start path. Each task gets a directory named for its numeric ID under `HARN_WORKSPACE_ROOT`. SQLite records the source branch and SHA before cloning. Draft preparation also requires and records the verification image and command. Draft after Explore or Ask reuses the pinned bases.

## Delete a task workspace and recorded change

For an eligible unreleased task, use [`/delete`](telegram.md#delete-task-artifacts) from the original task topic. Harn removes only `openspec/changes/task-<id>/` from each saved meta-repository recording branch, using an ordinary commit. It does not follow changes to the configured repository or default branch, update canonical specs, force-push, or erase Git history. If the task never had a recording target, Harn skips Git cleanup. If a published PR has already merged without a confirmed staging result, discard stops; use `/details` to handle the release instead.

The service needs Git read and write access to the saved branches and permission to push under their branch protection rules. If a branch is inaccessible or the task tree has been edited outside Harn, resolve the reported access or content conflict before retrying. Harn will not overwrite manual changes. A remote failure leaves the workspace intact. Workspace removal starts only once all remote targets are clean, and it cannot follow symlinks or cross mounted directories. Preserve any unpublished work you need before confirming.

After all changed services release, task status goes from `RELEASED` to `CLEANING_UP` when release finalization starts. If it is blocked, use `/status` for the summary and `/details` to identify the incomplete step; the task remains `CLEANING_UP` while it can still be retried. A successful discard also cleans up without claiming a release. Only after the required cleanup completes is the task `DONE`.

## Configure the catalog and Git access

Before upgrading, populate both verification fields for every selected alias, including projects in existing `NEW` tasks. Commit the settings to the branch selected by `HARN_META_REPO_BRANCH` (the remote HEAD when unset or empty). Use an image and command that can verify the corresponding project. Preparation reads one catalog snapshot per attempt and records the settings for the verification stage.

```toml
[projects.api]
url = "https://github.com/example/api"
target_branch = "develop"
verification_image = "python:3.12-slim"
verification_command = "python -m unittest discover"

[projects.ui]
url = "https://bitbucket.org/example/ui"
verification_image = "node:22-bookworm-slim"
verification_command = "npm ci || exit 75; npm test"
```

harn selects the provider separately for each project and for the meta-repository. HTTPS page URLs, `ssh://git@host/owner/repo.git` and `git@host:owner/repo.git` identify the same repository. Identity comparison ignores case, a trailing slash and an optional `.git` suffix. Only the two path components are allowed. Embedded HTTPS credentials, custom ports, query strings and unsupported hosts are rejected.

| Registered address | Identity | Permanent link for a full commit SHA |
| --- | --- | --- |
| `https://github.com/example/api` | GitHub `example/api` | `https://github.com/example/api/commit/<sha>` |
| `git@ssh.bitbucket.org:example/ui.git` | Bitbucket Cloud `example/ui` | `https://bitbucket.org/example/ui/commits/<sha>` |

A retry compares identities and reuses the saved branch and SHA even if the remote default has changed. Recording uses the meta-repository's link after confirming the remote tree.

An omitted or blank `target_branch` selects the branch advertised as the remote's default. A registered alias must still identify the original repository. Keep credentials out of repository URLs. For private GitHub reads, use an SSH URL or configure an external credential helper inside the service. The [GitHub HTTPS publication token](staging.md#github-https-publication) is used for verified task branch pushes and the confirmed PR merge PUT. Catalog reads, clones, branch lookups and specification recording continue to use the service's existing Git access.

With `HARN_BITBUCKET_API_TOKEN`, harn uses HTTPS for every Bitbucket Git operation. For example, both `git@ssh.bitbucket.org:davo/ws2.git` and `https://bitbucket.org/davo/ws2` use `https://bitbucket.org/davo/ws2.git`. Existing SSH origins can stay in place. harn checks the registered repository identity and rejects rewritten or divergent push URLs before publication. No SQLite or catalog edit is needed.

With the token blank, Bitbucket Git uses SSH and REST is unavailable. Provide `HARN_SSH_KEY_PATH` and `HARN_SSH_KNOWN_HOSTS_PATH` with a verified key for `ssh.bitbucket.org` on port 22. [Bitbucket Cloud SSH host keys](https://support.atlassian.com/bitbucket-cloud/docs/configure-ssh-and-two-step-verification/)

To check the transport and default branch from the running orchestrator, use harn's credential selection.

```sh
docker compose exec -T harn python - <<'PYTHON'
from harn.config import Settings
from harn.workspace import resolve_branch
print(resolve_branch("https://bitbucket.org/davo/personal_site", "", Settings()))
PYTHON
```

For a failed preparation, the service log, topic notice and `/details` identify the affected alias and reason. Check the token and repository permissions for authentication failures. Check both the path and access for missing or inaccessible repositories. A missing branch after a successful lookup and a network failure require different fixes. Rejected tokens never trigger an SSH retry.

## Recover a failed preparation

Read the topic notification or send `/details` to see the stage, affected alias and cause. Correct the missing catalog setting, restore access to the saved SHA, or inspect the reported path. Back up operator edits before moving a conflicting checkout aside. The worker checks existing origins, local branches, SHAs and working trees. It rebuilds interrupted clones in its private `.harn-staging/` directory.

Send `/retry` in the original topic from any allowlisted personal account. At the start of the retry the worker fetches the selected meta-repository branch. It checks every registered alias and repository URL. For Draft, it also updates verification images and commands from that catalog revision, including for projects already checked out. If the refresh fails, harn logs a warning and uses the last readable revision for that branch when available. You can retry directly after publishing a correction.

The task keeps its ID and selected path. Each project with a recorded base keeps its branch and SHA even if the remote advanced or the catalog now selects a different branch. The old failure disappears from `/details` as soon as the retry is accepted. Draft hands off to `SPEC_DRAFTING` once checkouts and the shared OpenSpec change are ready. Explore and Ask hand off to their read-only conversations without a shared change.

## Verify on EC2 in the test forum

1. On the preceding commands release, identify an existing `NEW` task whose registered map contains both a GitHub and a Bitbucket Cloud repository. Inspect its ID, topic, description and project map with the query below. If the existing test task covers only one provider, keep it and register a two-provider task in another test topic on that release. Confirm a registration receipt before upgrading.

   ```sh
   docker compose exec harn python -m sqlite3 /var/lib/harn/orchestrator.db \
     "SELECT id, thread_id, state, description, projects FROM tasks WHERE state='NEW' ORDER BY id;"
   ```

2. In the test meta-repository, configure the first alias completely. Leave `verification_command` absent from the second alias. Check read access to both repositories. Set up the host workspace directory as described in the root README. Keep the original Compose project name, SQLite volume and forum settings. Deploy the preparation release with `docker compose config --quiet` and `docker compose up -d --build`.
3. Without sending another registration, wait for the failure in the original topic. Check `FAILED` in `/status` and the stage `PREPARING`, second alias and missing setting in `/details`. Save the first project's branch and SHA using the query below. Replace `42` with the original ID throughout.

   ```sh
   docker compose exec harn python -m sqlite3 /var/lib/harn/orchestrator.db \
     "SELECT alias, branch, sha FROM project_bases WHERE task_id=42 ORDER BY alias;"
   ```

4. Add the missing command and change the first project's verification image. Publish both corrections on the selected meta-repository branch, then send `/retry` in the original topic. Check for the acknowledgment and one `Task #42 · SPEC_DRAFTING` notice. Use `/details` to inspect the queued or running draft, or its saved result. Query `verification_image` and `verification_command` in `project_bases` to confirm both corrections. Compare both SHAs to the checkouts. The first SHA must match the one saved before retry.
5. Run the following on the host as the workspace owner (root with the default image), with the OpenSpec CLI on its path. Substitute the configured workspace path and task ID. Check that each alias is present, each branch is `ai/task-42`, each HEAD matches its SQLite SHA and each status output is empty. OpenSpec on the host must list exactly one active change named `task-42`.

   ```sh
   cd /opt/agent-workspaces/42
   test -d .codex
   for repo in repos/*; do
     git -C "$repo" config --get remote.origin.url
     git -C "$repo" branch --show-current
     git -C "$repo" rev-parse HEAD
     git -C "$repo" status --porcelain
   done
   openspec list --json
   ```

6. From the Compose project directory, run `docker compose up -d --force-recreate harn` with the same mounts. Repeat the database query, directory checks and `/status`. Verify the same task, both SHAs and the same shared change before marking acceptance complete.

## Independent verification

Build the worker and pre-pull ordinary Docker tags, including images saved for older tasks. For `build://` profiles see [verification images](verification-images.md). For the examples above run `docker pull python:3.12-slim` and `docker pull node:22-bookworm-slim`. Use trusted images with a POSIX `/bin/sh`, the required language tools and CA certificates. Pin digests when repeatability across image updates matters. Keep secrets out of commands, images, dependencies and test output. Commands appear in Telegram.

Each attempt starts with an offline worker copying reachable Git objects into a fresh volume and checking out the exact recorded SHA detached. The project image needs no Git. Its entrypoint is replaced with `/bin/sh -c` in writable `/checkout`. Only committed files are available. Include discoverable Python tests or a locked npm project with a test script in the commit. A build profile supplies the locked dependencies. The container has a private bridge with outbound access, a writable disposable filesystem, UID 0 with all capabilities dropped by default, no privilege escalation, one CPU, 256 processes and the `HARN_IMPLEMENTATION_MEMORY_MIB` limit (default 768 MiB). The 30-minute deadline includes checkout and survives restarts.

For older tag-based commands that install OS packages using APT, allow only trusted projects in the service environment. Remove davo-tools from `HARN_VERIFICATION_PACKAGE_PROJECTS` when those tasks drain. Build profiles always drop all capabilities. The project check then has `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID` and `SETUID` for package downloads and installation. This applies to all code in that disposable check. The offline helper and other projects still drop all capabilities. Prefer images with system dependencies preinstalled.

Exit 0 passes. Use exit 75 for temporary setup or dependency failures, including network interruptions. The npm example classifies installation failures as temporary. Reserve exits 126, 127 and signal exits for runtime failures. Ordinary nonzero test exits request a code repair. harn uses command exit status for tests. The trusted image builder separately identifies invalid dependency inputs.

Docker rotates JSON logs at 1 MiB with two files. SQLite retains the last 8,192 characters of combined stdout and stderr with a truncation marker and best-effort credential redaction. Restrict database and backup access. Codex gets the diagnostic on repair. Telegram receives only the check identity, outcome and retry instructions. Containers and volumes are removed after the result commits.

## Publish verified branches

Reserve `ai/task-<id>` exclusively for harn in each project. Use separate repositories for deployments that could reuse the same IDs. Grant the orchestrator Git read access and permission to create those branches, plus [API access](staging.md#git-provider-access) to read and open PRs. Keep deployment credentials and the Docker socket out of all worker checkouts. The orchestrator checks all projects offline, exports only the verified commit and its reachable objects and pushes from a fresh bare repository. No code branch is written for an unchanged project.

Inspect an exact branch from a trusted directory with the service Git identity. Set `REMOTE` to the registered Git transport URL and `TASK_ID` to the numeric task ID.

```sh
git ls-remote --refs -- "$REMOTE" "refs/heads/ai/task-$TASK_ID"
```

A successful empty result means the ref is absent. A failed lookup means its state is unknown. Compare the entire returned SHA with `/details`. A match skips the write. Any other tip, even an ancestor, stops publication. Ordinary Git push cannot exclude an external writer racing the last check, so enforce exclusive branch ownership. Do not force-push, delete the branch or recreate a confirmed PR to resolve a conflict. Inspect both SHAs and the PR with the repository owner. Once the remote and saved evidence agree, send `/retry` in the original topic. A missing or replaced confirmed PR requires investigation.

### Rebase storage

Each confirmed update uses its own persistent directory under the workspace root at `.rebases/<attempt-token>` (with the token from SQLite). It has a separate checkout, read-only conflict inputs and Codex session. The original task directory can be absent. On interruption harn can reconstruct replay from pinned commits and accepted resolutions. Keep the volume and database together across restarts. Cleanup removes only the finished attempt after its workers and verification resources are released. Leave waiting or uncertain attempts intact.
