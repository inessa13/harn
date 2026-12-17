# Task workspace preparation

At startup harn resumes interrupted preparation, then picks up the oldest registered task. Each task gets a directory named for its numeric ID under `HARN_WORKSPACE_ROOT`. SQLite records each base branch, SHA, verification image and verification command before Git starts cloning that project.

## Configure the catalog and Git access

Before upgrading, populate both verification fields for every selected alias, including projects in existing `NEW` tasks. Commit the settings to the branch selected by `HARN_META_REPO_BRANCH` (the remote HEAD when unset or empty). Use an image and command that can verify the corresponding project. Preparation reads one catalog snapshot per attempt and records the settings for the verification stage.

```toml
[projects.api]
url = "https://github.com/example/api"
target_branch = "develop"
verification_image = "python:3.12"
verification_command = "python -m unittest discover"

[projects.ui]
url = "git@bitbucket.org:example/ui.git"
verification_image = "node:22"
verification_command = "npm ci && npm test"
```

An omitted or blank `target_branch` selects the branch advertised as the remote's default. A registered alias must still identify the original repository. HTTPS, SSH and Git's `git@host:owner/repo.git` syntax are accepted for GitHub.com and Bitbucket Cloud. Keep credentials out of URLs. Use the mounted SSH key and verified host keys for SSH remotes, or configure a credential helper inside the service for private HTTPS remotes. If an existing catalog uses HTTPS page URLs for private repositories, Git can read them over SSH using standard `insteadOf` configuration. For example, add these settings under `services.harn.environment` in a local Compose override when the mounted key has access to both hosts.

```yaml
GIT_CONFIG_COUNT: "2"
GIT_CONFIG_KEY_0: "url.git@github.com:.insteadOf"
GIT_CONFIG_VALUE_0: "https://github.com/"
GIT_CONFIG_KEY_1: "url.git@bitbucket.org:.insteadOf"
GIT_CONFIG_VALUE_1: "https://bitbucket.org/"
```

## Recover a failed preparation

Read the topic notification or send `/details` to see the stage, affected alias and cause. Correct the missing catalog setting, restore access to the saved SHA, or inspect the reported path. Back up operator edits before moving a conflicting checkout aside. The worker checks existing origins, local branches, SHAs and working trees. It rebuilds interrupted clones in its private `.harn-staging/` directory.

Send `/retry` in the original topic from any allowlisted personal account. The task keeps its ID and recorded bases. A remote branch may advance while the task is stopped. The prepared checkout still uses the saved SHA. Once all checkouts and the shared OpenSpec change are ready, `/status` shows `SPEC_DRAFTING`. The latest failure remains visible in `/details`.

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

4. Add the missing command to the test catalog and publish the correction on the selected meta-repository branch. As an allowlisted member, send `/retry` in the original topic. Check for the acknowledgment and then `Task #42 · SPEC_DRAFTING`. Repeat the query and compare both SHAs to the checkouts. The first SHA must match the one saved before retry.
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
