# Project releases and staging rollbacks

## Merge into master

Protect `master` in `inessa13/harn` with an active branch ruleset. Target only `refs/heads/master`, leave the bypass list empty (including administrators), require a pull request with zero required approvals, restrict deletions and block force pushes. Require **Check release version** and **Check application images** from GitHub Actions and require branches to be up to date before merging. Enable merge commits in repository settings and select only **Merge** as the allowed merge method in the rule. [GitHub rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)

Open new task PRs from `ai/task-<id>` directly into `master`. Earlier tasks retain their saved targets. If an unpublished task still targets a retired branch, restore that branch at its last verified tip before retrying publication. Enforce required provider checks with no bypass on both hosts. Wait for checks, review the diff, then choose **Create a merge commit** on GitHub or run `gh pr merge <number> --merge`. This preserves the separate merge commit required by `git merge --no-ff`. Direct pushes to `master` are prohibited. Deploy the resulting merge commit through Actions when ready.

## Version a harn release

1. Every PR into `master`, including a manually prepared PR, needs an unused stable version: advance exactly one patch for fixes or maintenance, or exactly one minor with patch reset for features, breaking changes or mixed changes. If the recorded evidence is inconclusive, use minor. Do not advance the major version.
2. For a manually prepared PR, bump `[project].version` in `pyproject.toml`, run `uv lock`, and include the matching harn entry in `uv.lock`. Telegram **Release** instead previews or announces the planned version and tag, prepares or reuses the bump, verifies the exact candidate, updates the same PR if needed, and waits for its current required checks. There is no version-specific confirmation. If `master`, the task head, or the version plan changes, review a fresh preview.
3. The required check reads the effective test merge against live `master` and verifies the allowed transition, matching declarations and unused tag. Refresh a stale PR and rerun checks before merging. After merge, the **Release version** workflow creates `v<version>` on the exact merge with the repository workflow token. It does not deploy or move existing tags.
4. Telegram **Release** waits up to five minutes for the exact tag on the proven merge SHA, including after an external merge. A matching tag allows deployment by that SHA, not by a later `master` tip. For manual verification, compare `git ls-remote origin refs/tags/v1.2.3 'refs/tags/v1.2.3^{}'` with the PR's merge SHA (use the peeled `^{}` entry if present). Standalone Deploy and rollback still support other trusted revisions.

If tagging is pending, the bot reports that the PR merged and that deployment has not started. If the tag job fails, inspect it and rerun the failed job for the original `master` update, not for the current tip. An existing tag resolving to the same merge is accepted. The bot resumes the saved wait after restart; after timeout, use `/details` for the existing manual deployment retry. It rechecks the saved tag and merge without another version bump or merge. Do not move or delete a conflicting tag; if it cannot be reconciled safely, choose a new version in a new PR. No existing tags are backfilled.

### Roll out the required check

Require the final **Check application images** status alongside **Check release version**. Leave the individual build jobs optional because either can be skipped. Keep strict up-to-date mode enabled. A new run cancels an older image check for the same PR.

Every PR into `master` runs **Detect changes**. It compares the base SHA with the test merge, counting both sides of a rename. The job summary explains each selection.

| Changed paths | Required image checks |
| --- | --- |
| `harn/**`, `requirements.txt`, `Dockerfile`, `.dockerignore` | Build the application and run its offline smoke test |
| `worker/**` | Build the worker, including the Codex and OpenSpec version checks |
| `compose.yaml`, `.github/workflows/application-images.yml` | Run both checks |
| Only other files, including docs, tests, `pyproject.toml` and `uv.lock` | Skip both builds |

The two builds can run in parallel. Only the application image is loaded into Docker so the smoke test can check uv, OpenSpec and the Python entry point without network access. Neither job exports a GitHub Actions cache or publishes an image. Keep the path list in sync with the Docker build inputs. A missing diff, a failed check or a skipped required build blocks the merge.

To verify a rollout, inspect the job summary and the final status on the PR. A change to the workflow itself must exercise both builds. Compare timings on the next application-only PR and confirm that the worker was skipped.

1. Land the rollout PR with a valid version bump under the existing workflow. The PR check uses trusted code from its base; the stricter checker first applies to subsequent PRs.
2. Before deploying the rollout to staging, enable the required **Check release version** status and strict up-to-date mode in the active `master` ruleset. Verify it with `gh api repos/inessa13/harn/rules/branches/master --jq '.[] | select(.type == "required_status_checks") | .parameters'`: confirm `strict_required_status_checks_policy` is `true` and `required_status_checks` contains `Check release version` from the intended integration. In the repository settings, verify that the ruleset is active, targets `master`, and has no bypass entries. Verify that an unchanged-version PR and an out-of-date PR cannot merge.
3. Verify the rollout merge's exact tag and deploy that merge SHA using **Deploy**. For the next self-release, confirm the topic advertises the version and tag, the prepared head passes the required check, and deployment waits for the tag on that exact merge. Keep the existing journal; do not backfill old tags or repeat recorded deployments. Historical unversioned releases continue using the prior deployment path.

### Register another release policy

The built-in `harn-v1` policy is bound to `github.com/inessa13/harn`. Other projects are unversioned by default in the task release workflow. To add a policy, register a reviewed backend under the canonical repository identity and a versioned handler identifier in `harn/release_versioning.py`. Select that identifier with `release_versioning = "your-policy-v1"` in the existing `[projects.<alias>]` catalog entry. The catalog must match the verified repository; PR files and agent text cannot select a handler or supply commands.

Implement a read-only plan from pinned `master` and recorded change evidence, recognition of the effective version on a proven external merge, and isolated apply and validate methods. Declare the exact files the handler may edit, limit tools to bounded execution without publication or deployment credentials, and validate the permitted metadata changes and final version independently of the apply step. An invalid or missing configured handler blocks that project rather than falling back. Register a new identifier for changed policy behavior so approved plans cannot silently acquire new rules.

Return the exact tag name if that repository requires one, or no tag for deployment without a tag gate. The repository must supply its own tag producer; harn only reads the exact ref and peels annotated tags. Test the policy with other configured and unconfigured services, invalid handler output, and present, missing and conflicting tag evidence where applicable. Do not apply another repository's rules by default.

### Release personal_site to staging

Enable `release_versioning = "personal-site-v1"` only on the existing `projects.personal_site` entry for `bitbucket.org/davo/personal_site` after the installation PR has merged, its exact `v1.2.0` tag has been verified and the updated harn is running. Keep the staging deployment and verification profiles in place. The Bitbucket integration needs access to repository commits, pull requests, Pipelines runs and steps, Git branches and the existing deployment controls.

Ordinary PRs can keep all three declarations unchanged. **Release** and **/auto** use this task's recorded change summary to choose patch for maintenance or fixes and minor for features, breaking, mixed or uncertain changes. Harn edits only the version values in `pyproject.toml`, `web/__init__.py` and the virtual site package in `uv.lock`. A prepared bump must match the plan.

- For an open PR, review the version and tag. Harn prepares the existing branch after any replay, independently verifies the candidate and checks the latest PR pipeline against both tips. **Check release version**, **Django tests**, **Build web and nginx** and the run itself must all pass.
- For an unversioned merge, **Release** starts preparation of a version-only PR on `ai/release-task-<id>` from current master. Review both PR links and confirm merge and deployment after CI. Cancellation leaves the verified PR available from `/details`. Active automation uses the same checks without a second prompt. A changed base or foreign release head blocks the saved plan.
- For a correctly versioned manual merge, harn verifies the original merge and tag directly. A release requires successful staging of the tagged commit. The tag producer runs on Bitbucket master updates with step-scoped credentials and never deploys.

If creation or a merge is uncertain, inspect the recorded branch and PR before intervening. Harn reconciles remote state without resending ambiguous requests. After a five-minute tag timeout, inspect the master pipeline for that merge and use **Retry deployment** in `/details` to recheck the exact tag. A failed deployment retries the same commit. Never move a conflicting tag. Cleanup checks each branch against its own verified SHA. Standalone deployment, `/rel` and `/rollback` retain their staging behavior.

### Release reverse-proxy to staging

Enable `reverse-proxy-v1` only for `reverse-proxy` at `bitbucket.org/davo/reverse-proxy` targeting master during the approved rollout. Complete the proxy first-run guide and record a successful manual Bitbucket custom `deploy` on the reviewed SHA first. SSH installation alone cannot establish deployment history.

Use the proxy repository's staging OIDC role and dedicated EC2 security group. The installed v0.5.0 handler needs an administrator upgrade to recognize the new pipeline and client. Verify removal of the temporary runner /32 after each deployment. If cleanup fails, compare the live journal with the pipeline result before retrying. The server may already have switched revisions.

Use `/rel reverse-proxy` to inspect staging, versions and commit IDs. From the task topic, inspect the Release preview in `/details` or use `/auto`. Harn plans the next patch for maintenance alone and the next minor for new functionality, mixed, breaking or uncertain work. It edits only the regular root VERSION file after replay and independently verifies the exact candidate. An externally merged unversioned PR requires a separately reviewed version PR. Approve that step manually.

Require **Check release version** and **Validate Caddy and run shell tests** on the latest PR pipeline for both pinned tips. The two-parent merge must acquire its exact tag within five minutes. After a timeout verify the original tag through `/details`. A confirmed deployment failure allows a new attempt on the saved SHA. Reconcile an uncertain request against provider history before any retry. A single new deployment after the recorded baseline with matching pipeline UUID, repository, selector, branch, SHA and terminal results can restore tracking after a lost response. Ambiguous evidence keeps the service reserved.

Use `/rollback reverse-proxy` for the preceding compatible success or append a unique SHA. Check current and target SHA before confirming. Harn reads the actual pipeline and client at that revision, rejects streamed SSH scripts and checks ancestry on master. Review any changes to these files together with the protocol fingerprints in harn and the installed switch. A rollback creates a new staging event. Version planning still uses master.

### Release ws2 to selected environments

PR 77 produced `v0.45.0` at `03328a1ac3aed0e038931cd4668141f28608beb1`.
After deploying and verifying harn v0.13.0, obtain catalog approval and add
these fields to the existing `projects.ws2` entry before deploying either server.

```toml
release_versioning = "ws2-v1"
release_environments = ["public-site", "ru1"]
```

Verify the running bot reads the approved catalog revision. Check that
`/rel ws2` and `/rollback ws2` offer both environments, that `/rel ws2 public-site`
and `/rel ws2 ru1` show independent histories and that `/rel ws2 ru2` is rejected.
An empty history is expected until the first deployment. Each selected target
requires a previous successful deployment with a pipeline UUID.

**Do not start Release or /auto for ws2 during bootstrap.** With separate
maintenance approval for each server, run `deploy-public-site` first, then
`deploy-ru1` after a successful isolated rehearsal. Use the exact merge SHA
above for both. Check the matching Bitbucket deployment, pipeline UUID, SHA
and Telegram version for each before starting the first task. Skip world
catalog updates on public-site.

The policy is bound to bitbucket.org/davo/ws2. The validator and harn agree
on the literal runtime assignment in ws/__init__.py, project version and
local virtual ws lock entry. From 0.45.0 a fix or maintenance release becomes
0.45.1. Features, breaking, mixed or unclear changes become 0.46.0. Ordinary
PRs may retain their version. After a verified unversioned manual merge, harn
opens a version-only PR from the current master tip. Manual users confirm that
PR after CI. Valid automation can continue on its own. The latest PR pipeline
must pass **Check release version** and **PostgreSQL and Redis integration tests**
for the verified head and current master.

**Release** starts with both environments checked. Leave at least one selected.
**Continue** shows the current deployments and ordered steps. **/auto** takes
both in catalog order. The project reservation covers both deployments and
rollback. After exact tag verification, harn starts the matching custom
pipeline at the merge SHA and checks both its result and the matching
environment deployment. A single selected environment completes the project
on success. With both selected, ru1 starts after public-site succeeds.
The inactive ru2 pipeline has no role in release readiness.

If ru1 fails, inspect its run and use **Retry ru1** from **/details** after
correcting the failure. Harn retains the public-site evidence and pinned
commit. Restart resumes known pipeline IDs. For an uncertain dispatch keep
the reservation and use the reconciliation procedure below only after
independently identifying the exact pipeline. Never dispatch a second copy
to resolve uncertainty.

A schema check runs before service replacement, including on rollback. Stop
for approved maintenance on pending or unknown migrations. For the first ru1
update follow the ws2 world catalog playbook and verify the isolated restore
and catalog delta before maintenance. No automatic database restore occurs.

### Release davo-tools by tag

After the davo-tools workflow is on master and this harn version is running, enable `release_versioning = "davo-tools-v1"` only under `[projects.davo-tools]` in the trusted catalog. The repository must be `github.com/inessa13/davo-tools`. Use the existing verification command. Allow the API token to read Actions runs and jobs. The release needs no staging history, deployment permissions or `deploy.yml`. The default completion mode for other projects and older snapshots remains staging.

**Release** and **/auto** announce the planned version and tag before preparing the reviewed PR. The same classification as harn applies. A fix from 1.7.1 becomes 1.7.2. A feature, breaking change, mixed or uncertain evidence becomes 1.8.0. After any replay harn updates the project version, literal runtime assignment and editable lock entry together or reuses an exact bump. Resolve conflicting declarations on the PR before retrying. Harn requires independent verification and the successful **Check release version** job for the current head and master even with advisory GitHub checks.

Use a merge commit. After a proven manual or automated merge, harn waits up to five minutes for the exact tag on that SHA. Inspect the original merged PR workflow if the tag is missing. Restore access or rerun the original tagging job, then choose **Retry tag verification** in `/details`. Harn reads the saved merge and tag without another merge or bump. Never move an existing conflicting tag.

A match marks the project RELEASED and schedules branch cleanup. Shared cleanup waits for proof from every changed project. A task with davo-tools released and harn deploying stays at 1/2. The registered completion policy selects GitHub tag history for `/rel davo-tools` and disables rollback, including previously issued controls. Other projects retain staging history and rollback. To disable this policy, pause new releases, finish pending attempts and remove the catalog setting. Keep tags and journal records.

## Deploy harn

1. Check [waiting publications](staging.md#upgrade-to-automatic-publication) on the server. Startup can push branches and open pull requests for earlier verified tasks. The operator checks this before deploying, including before a Telegram rollback.
2. Open **Actions → Deploy → Run workflow**. Leave **Use workflow from** on `master`. The job skips other workflow refs. A push alone never deploys.
3. Set the single input `version` to `master` (default), another branch such as `feature/example`, a tag such as `v1.2.0`, or a unique short or full commit SHA. Only deploy trusted code. The selected application has access to the server's configuration and Docker socket.
4. Follow the Actions run and the repository's **staging** deployment. Compare its SHA with `git rev-parse HEAD` on the server. Check the [running containers](staging.md#inspect-the-active-deployment) and send `/help` to test the bot.

The workflow serializes deployments without cancelling the active run. The server must have Bash, Git, Docker Compose with `--wait`, a clean checkout with a readable `origin`, and the existing private `.env`. The workflow sends its own deployment script over SSH. It fetches branches and tags, rejects unknown or ambiguous names and registers the resolved SHA with auto-merge disabled. A fetch or resolution failure occurs before registration. The workflow records `in_progress` followed by `success` or `failure` with the Actions URL.

The script checks the tree again, checks out the detached SHA, validates Compose and backs up an existing SQLite database to `pre-deploy-<UTC timestamp>.db` in `harn_harn-data`. It uses Python's SQLite backup API in a temporary `python:3.12-slim` container and checks integrity even if the bot is down. Keep enough space for the backup and build. Review older backups manually. The script builds the worker, recreates the application and proxy as needed, waits up to 120 seconds and prints Compose status. The project stays `harn`. The database volume, host workspaces, networks and server `.env` stay in place.

The worker image keeps the tag `HARN_WORKER_IMAGE` (default `harn-drafting:local`) without starting a worker. [Docker image pruning](https://docs.docker.com/engine/manage-resources/pruning/) runs host-wide with `docker image prune -f`. It removes dangling images, including older untagged builds once no running or stopped container references them. Never add `-a`. The two persistent services use [rotating JSON logs](https://docs.docker.com/engine/logging/drivers/json-file/) with three 10 MB files each after recreation. Temporary Codex and verification containers retain their existing logging behavior.

## Configure access

Set these Actions secrets in harn’s existing `ssd-agent-1` environment. The job uses [environment secrets without automatic deployment tracking](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/deploy-to-environment). The explicit deployment is always recorded under `staging`.

| Secret | Value |
| --- | --- |
| `DEPLOY_HOST` | Server hostname or address |
| `DEPLOY_USER` | SSH user with Docker access and write access to the checkout and its `.git` directory (currently `deployer`) |
| `DEPLOY_PATH` | `/opt/harn/harn` |
| `DEPLOY_SSH_KEY` | Private client key authorized on the server |
| `DEPLOY_KNOWN_HOSTS` | Verified server host key prefixed with the exact host from `DEPLOY_HOST` |

Through an already trusted connection run `cat /etc/ssh/ssh_host_ed25519_key.pub`. Combine the host with the key type and public key, for example `your-server-host ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA...`. SSH uses `StrictHostKeyChecking=yes`. The workflow uses the built-in `GITHUB_TOKEN` with Contents read and Deployments write. Application secrets stay on the server.

### Temporary SSH access on EC2

Create a dedicated security group in the instance VPC. Leave its inbound and outbound rules empty and **keep the instance's existing groups attached**. Attach the new group only to the staging instance. Set these environment variables under **Settings → Environments → ssd-agent-1**.

| Variable | Value |
| --- | --- |
| `AWS_REGION` | Region of the instance and security group |
| `AWS_SECURITY_GROUP_ID` | ID of the dedicated group |
| `AWS_ROLE_ARN` | ARN of the IAM role for GitHub Actions |

Use [GitHub OIDC for AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws). Both workflows request `id-token: write` and exchange the token for temporary AWS credentials. In IAM, trust `token.actions.githubusercontent.com` with audience `sts.amazonaws.com` and the exact subject for this repository and environment. Limit the environment's deployment branches to `master`. Grant `ec2:AuthorizeSecurityGroupIngress` and `ec2:RevokeSecurityGroupIngress` on the dedicated security group ARN and `ec2:DescribeSecurityGroupRules` on `*`. Keep permanent rules in separate groups. The role can modify any inbound rule in the dedicated group.

The runner uses its public IPv4 address from `checkip.amazonaws.com` to request TCP 22 for a single `/32`. It records `harn-deploy:<repository ID>:<run ID>:<attempt>` in the rule description, then revokes the rule by ID after SSH finishes and checks for removal. On failure or cancellation, **Recover deployment SSH access rules** checks the same attempt independently. Each serialized deployment also clears matching leftovers before opening access. Reserve this description format for the workflow.

If AWS authentication fails, check the role trust policy and environment variables. If SSH times out, verify the public host, VPC routing and security group attachment. If cleanup fails, inspect the dedicated group's inbound rules in EC2 and remove the temporary rule matching the affected attempt. AWS does not expire these rules automatically.

### Bot credentials

For the bot, add these permissions to the existing [provider credentials](staging.md#git-provider-access) in `.env`. Recreate the orchestrator after editing the file.

- GitHub uses the [API token](staging.md#github-https-publication) with Deployments read and Actions read and write for staging repositories. Keep the Git publication token separate. Its only API use is the confirmed PUT to `/repos/{owner}/{repo}/pulls/{number}/merge` with `merge_method=merge` and the verified head SHA. No redirects or fallback are allowed.
- Bitbucket Cloud uses the same `HARN_BITBUCKET_API_TOKEN` for HTTPS Git and Bearer API requests. Configure release access with `read:pipeline:bitbucket` and `write:pipeline:bitbucket`. Keep PR read/write for the merge request with `merge_strategy=merge_commit`. Grant `read:repository:bitbucket` and `write:repository:bitbucket` for Git reads, publication, rebase and cleanup. The bot uses the repository's default branch for the pipeline context.

## Connect another project

Keep the existing `projects.toml` structure. The repository URL selects the provider. The development setting `target_branch` is independent of the default branch used for deployments. Only harn ships CI configuration in this change.

- For GitHub staging projects, configure `.github/workflows/deploy.yml` on the default branch with [workflow_dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event) and a string input named `version`. Create a [Deployment](https://docs.github.com/en/rest/deployments/deployments) for the exact application SHA in `staging`, disable auto-merge and publish progress and terminal statuses with the run link. Use the harn workflow as the contract and adapt the build and deployment commands to the project.
- For Bitbucket Cloud (`personal_site`, `reverse-proxy`), define a [custom pipeline](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-pipelines/) named `deploy` in `bitbucket-pipelines.yml` with a `deployment: staging` step. Make this definition available to the commits eligible for rollback. The bot sends the full commit hash with the default branch context and reads [Bitbucket Deployments](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-deployments/).

Run the first deployment manually. Empty staging history displays `Deployment is not configured`. Missing credentials and API access failures are reported separately. Earlier manual SSH releases are outside provider history.

## Roll back and verify

1. Deploy two different trusted commits that support release management, waiting for each run to succeed. Record their SHAs, the volume and workspace mounts, and existing task IDs. Check both deployments on the provider and in `/rel harn`. Dates are UTC. The latest success is marked **Current**, even after a failed attempt. With enough history to page, turn on **Watch** and navigate with **Next** or **Previous**. The same message follows the selected page and refreshes as it changes; separately opened views stay independent. Check that **Cancel** stops Watch and that a restart does not resume it.
2. From an allowlisted personal account in the configured forum, use `/rollback harn [SHA]`, or browse `/rel harn` and select **Rollback** to reveal targets for that five-entry page. Choose a target, review the separate confirmation and select **Confirm rollback**. The bot rechecks the project and deployment history. A stale request needs a fresh confirmation. **Cancel** on a history page only closes that page.
3. Follow **View deployment**. After the bot restarts, verify the completion message, detached SHA, SQLite integrity and task IDs, backup file, workspace mounts and contents. Confirm a third deployment for the selected SHA in both histories. Use these checks from the server checkout.

```sh
git rev-parse HEAD
docker compose ps
docker inspect harn-harn-1 --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}'
docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db 'PRAGMA integrity_check;'
docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db 'SELECT id,state FROM tasks ORDER BY id;'
docker compose exec -T harn ls /var/lib/harn
```

A rollback rebuilds the selected commit and preserves current data. Check database compatibility first. When a dispatch outcome is unknown, inspect CI before submitting another request. The bot never resends an uncertain POST. It resumes polling known run IDs from SQLite on startup. If harn fails to start or the deployed revision lacks release support, use **Actions → Deploy** from `master` to restore a compatible version. Inspect the actual running services after a failed deployment, since the checkout or containers may already have changed.

## Task release prerequisites

New harn GitHub staging deployments use the merged commit's original subject for a single-commit PR, or the existing PR title and commit count for a multi-commit PR. Telegram release history uses the registered description. If merge metadata cannot be verified, the deployment still proceeds and the description identifies the deployed revision. Non-merge deployments keep their commit subject, and existing deployment records are not rewritten.

Check branch protection, merge commits and required checks on each provider. Keep deployment explicit. The shared catalog selects `master` for new task PRs independently of the branch holding the catalog. A saved `develop` PR needs manual review and retargeting before release. Harn finds the unique open PR by branch pair, pins its number for the attempt, verifies both repository identities and proves the verified head is the second parent of a merge on `master`. For a manual merge under a tag policy it offers that exact merge; otherwise it offers current `master`, which may include later changes. When harn merges the PR itself, it uses the resulting merge SHA, subject to staging safety and any tag gate.

For staging projects, verify the default-branch deployment contract with a manual staging run. GitHub needs an active manual `deploy.yml` with a string `version` input and deployment status `log_url` pointing to the Actions run. Bitbucket needs a custom `deploy` pipeline with a staging step in the candidate revision and a pipeline UUID in deployment history. Verify the runner serializes deployments. Empty history, missing configuration, denied reads, incompatible reporting and competing runs block releases. For davo-tools, follow the [tag release procedure](#release-davo-tools-by-tag).

### Release a GitHub workflow change

When harn merges a staging project PR, it checks the active Deploy workflow on the dispatch branch and validates `.github/workflows/deploy.yml` at the verified PR head before merging. After a rebase or version update it uses the final verified head. A missing, unreadable or incompatible workflow blocks the merge.

Before dispatch, harn compares the exact workflow bytes at that head, the proven merge commit and the live dispatch branch. A matching change can deploy on the first attempt, including with `/auto`. Staging history must still match the confirmed preview. If the workflow differs, inspect all three revisions and the staging history before authorizing a retry in `/details`. A retry uses the saved commit and a fresh review of the live workflow.

To check this after rollout, release a task that adds a comment to `deploy.yml`. Confirm that the task journal shows one attempt, one merge SHA and one Actions run, and that the matching staging deployment reaches `RELEASED` without a retry.

## Recover a task release

Use `/details` in the original topic. Each authorization is for one service and one reviewed snapshot. Changes to staging, catalog identity or the PR and unexpected CI configuration changes require a fresh review. A successful staging run must have a matching successful staging deployment for the selected SHA. Delayed reports continue polling after restart. Conflicting evidence keeps the service reserved.

With task `/auto` on, harn checks each published service independently and reports automatic admissions in the original topic. A clean replay still requires independent verification, a guarded branch update and passing provider checks before merge. Conflicts, uncertain replay, changed release inputs, staging divergence, external heads, manual merges and deployment retries require manual review. Use `/details` for the affected service; never retry an uncertain write. Automation never rolls back or starts a standalone rebase.

Inspect the journal from the server checkout. Keep the database private.

```sh
docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db \
  'SELECT id,task_id,alias,state,phase,merge_sha,candidate,run_id,run_url,deployment_id FROM release_attempts ORDER BY id;'
```

- For an uncertain merge, inspect the PR and parents. The bot rereads the recorded PR and resumes only after proving both parents and inclusion on master. Never issue a second merge to test the result.
- For `UNKNOWN` dispatch, check provider audit records. Never identify the run by time or SHA alone. Without unique evidence, leave the slot reserved. When authoritative evidence identifies the original run, use `docker compose exec -T harn python -m harn.reconcile_release ATTEMPT_ID RUN_ID`. For Bitbucket supply the pipeline UUID and append `--build BUILD_NUMBER`. This checks the run and matching new terminal deployment before binding the run for polling. It cannot dispatch. A confirmed failure permits a freshly confirmed retry of the saved SHA.
- For self-deployment, preserve the SQLite volume. Confirm startup resumes tracking the recorded run, then compare the deployment status, running SHA and original topic notice. A manual run does not create a task release.
- Before downgrade stop new confirmations, reconcile active operations, back up SQLite and record run IDs. Restore a compatible revision through the manual workflow. Earlier builds cannot enforce the shared reservation or resume task releases. Inspect outstanding CI before resuming service.

### Upgrade and downgrade with task rebases

Drain writes and back up SQLite and the workspace volume together before upgrading. Startup adds empty rebase, turn and check journals. Earlier publications use the original verified commit until a tested rewrite is confirmed. Open a new preview from `/details` after upgrade. Old open-PR previews lack the approval and ancestry snapshot and cannot authorize a rewrite. Already submitted merges and deployments resume from the release journal.

Before downgrading, stop confirmations, reconcile all pending writes and retain the database and workspaces. Keep affected releases disabled on older builds because they cannot follow the verified head history or recover rebase claims. Restore a compatible coordinator before resuming. Never reset a remote branch to a database backup.

## Recover a task branch update

Use one open PR from `ai/task-<id>` to `master` in the registered repository. A new PR number or an external push is allowed after a fresh confirmation. Check the diff and review both PR links in Telegram if the PR changed. Initial publication uses ordinary push. Never override repository protections. Release also checks merge permissions and any applicable staging prerequisites.

If automatic resolution failed, finish the rebase locally. For example, after reviewing the remote task head and resolving task 12, push from the local checkout with the exact full SHA you reviewed as the lease.

```sh
git push --force-with-lease=refs/heads/ai/task-12:"${REVIEWED_SHA:?Set the reviewed full SHA}" origin HEAD:refs/heads/ai/task-12
```

Set `REVIEWED_SHA` to the full SHA you reviewed before running the command. Git rejects the update if someone moved the branch. Review the newer changes before retrying. Use [Release or Rebase](telegram.md#continue-after-a-manual-push) in the task topic. A current external head requires saved verification and no push unless release preparation changes it. If `master` advanced, harn replays from the confirmed branch tip and uses that exact tip as the lease. Older snapshots without an external input use the previous verified head. A deployment retry keeps the recorded PR and merge SHA even if the task branch is gone.

Inspect the latest attempts alongside the verification record.

```sh
docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db \
  "SELECT r.task_id, r.alias, r.phase, r.head AS previously_verified,
          json_extract(p.snapshot, '$.external_head') AS external_head,
          json_extract(p.snapshot, '$.number') AS pr,
          r.master, r.candidate, r.remote_tip, r.pr_tip, c.state, c.exit_code
   FROM rebases r JOIN release_previews p USING(token)
   LEFT JOIN rebase_checks c USING(token) ORDER BY r.rowid DESC LIMIT 20;"
```

- Before push, compare the saved master and task SHAs with the live refs. If either moved, request a new preview. Check any new task head through a fresh Telegram confirmation and the saved tests. Leave the publication and check journals intact.
- During `PUSHING` or `UNKNOWN`, inspect the exact PR by number and use `git ls-remote --refs origin refs/heads/ai/task-11 refs/heads/master` in the registered repository, substituting the actual task ID. The coordinator keeps the service reserved and repeats only reads. Both the PR and task ref must show the tested candidate. Restore read access if needed. The previous SHA alone cannot rule out an in-flight push. Leave the claim in place while evidence is inconclusive.
- After a definite refusal or failed test, fix permissions or the check environment and confirm a new attempt from `/details`. After a successful push, a newer master stops automatic merge. Never undo the confirmed rewrite. Review the updated PR and start a fresh release preview.
- Release waits up to 30 minutes for readiness on the verified head. **Resolve conflicts and release** authorizes continuing after resolution and verification without another confirmation; a standalone **Resolve conflicts** only updates the PR. Neither a resolution nor a successful check permits bypassing protected merge requirements.

### When a PR reports an older destination

For example, task #11 on PR #8 has a verified head of `cba1b3c`. Git and the branch API agree on master at `5d492aa`, but the PR still reports `dc3bd3e`. On GitHub and Bitbucket Cloud, harn verifies that this older destination is an ancestor of live master and that Git and the PR source agree on the input head. Both the [standalone rebase preview](telegram.md#update-a-published-pr) and the [release preview](telegram.md#release-a-service) show the first seven characters of each SHA. For a verified lag, the rebase preview shows `Old dest` and the release preview shows `PR reports an older destination`. harn stores full SHAs and uses them for confirmation checks and provider requests. A destination refresh to the same live tip preserves consent. A different live tip requires a new preview.

The rebase preview compares the live task head with live master. GitHub supplies `behind_by` and `ahead_by` in the [comparison](https://docs.github.com/en/rest/commits/commits#compare-two-commits). For Bitbucket Cloud, harn counts all pages of [commits](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-commits/) reachable only from master (behind) and only from the task head (ahead). If either count is unavailable, the preview shows `behind/ahead unavailable`. Counts are informational. The ancestry and revision checks must still pass.

A current head needs no replay. Merge requires the current PR destination and passing provider checks. After a clean update or a verified update from **Resolve conflicts and release**, harn waits up to 30 minutes for readiness, then continues the confirmed release if its inputs still match. Standalone conflict resolution does not authorize release. If Git and the branch API disagree, wait for them to converge and use `/details`. If the destination is unrelated or ahead, check the repository and master history with an operator.

### Read action reports

An operator can distinguish a preflight refusal from a submitted write by the stage and effects in the topic. For example, `Stage: Preview · Checking remote branches` with `No branch update, merge or deployment started from this click.` means that it is safe to check the reported Git and API revisions and request fresh controls after they agree.

An interrupted push during Release can produce the following report, with the revisions abbreviated here.

```text
Task #11 · IMPLEMENTED · harn
Release · PR #8 · Stage: Checking push outcome
Push outcome unknown. Check the task branch and PR with an operator. No automatic retry. No merge or deployment started.
Expected: cba1b3c
Candidate: 5ae23df
```

Compare both full revisions with the remote branch and PR. Leave the reservation intact during reconciliation. For an uncertain merge, inspect the PR and merge parents. For an uncertain deployment, follow [release recovery](#recover-a-task-release) and identify the existing run before taking any other action.

Before a downgrade, drain pending edits and topic responses. Keep the additive `release_messages` and `release_clicks` tables with the operation journals. Older builds cannot enforce retired buttons or dismiss new pages.

## Finalize a task release

After harn verifies a project's required tag or staging deployment, it checks the recorded PR and merge in the original product repository. It deletes only the merged task branch, and only if its tip still matches the verified head. The Git identity needs permission to delete that ref. Provider protections still apply. A changed branch is left intact; have an operator inspect and preserve any new work before resolving the blocker.

Once every published changed project is released, harn applies the approved shared OpenSpec deltas to the canonical specs on the saved meta-repository branch. It pushes the spec update and the move to `openspec/changes/archive/<UTC-release-date>-task-<id>/` together. The configured default branch cannot redirect the write. Never bypass finalization by deleting the active change.

On the first repairable OpenSpec rejection, choose **Repair specs with Codex** in the task topic or `/details`. Codex does not start automatically. The agent can read the unchanged approved change and all canonical specs from the saved head. Only copies of the affected canonical files are writable. Harn supplies the specific conflicts and stages missing `MODIFIED` targets from the exact approved blocks, creating a canonical spec when needed. For each modified requirement that omits existing scenarios, harn copies their text verbatim into a separate requirement named `Preserved scenarios for <source requirement>` in the same spec.

Harn independently reproduces those additions before publication. Changed or duplicated preserved scenarios, unrelated edits and invented requirements block publication. If preservation is ambiguous, resolve the named conflict or obtain a new approval for a changed delta. Never edit the approved snapshot.

If Codex asks for a decision, answer the current question in the topic. Telegram Reply is optional. The member who started repair can cancel before publication. harn reruns OpenSpec against the repaired copies, publishes the canonical specs and unchanged archive together on the expected meta-repository head, and resumes unfinished cleanup without another `/delete`.

If validation fails or the meta-repository branch moves, harn leaves cleanup blocked. Use `/delete` to retry against current state after reconciling the branch. Other blockers, such as an occupied archive path or missing Git permissions, still require manual recovery. For a task already blocked before the upgrade, `/delete` can rerun finalization to classify the blocker and show a repair button if eligible.

To replay task #17 locally, set `HARN_TEST_SELFMETA` to a local clone containing `fab3eda` (default `../selfmeta`). With OpenSpec 2.4.1 installed, run `uv run --locked pytest -q tests/test_task17_repair.py`. The test uses an isolated Git remote and SQLite database, drives the repair button with a simulated Codex result, checks all six deltas, 16 missing targets, two preserved scenarios and the unchanged approved archive, then verifies workspace cleanup.

After all remote steps are verified, harn removes the idle task workspace. Draft, verification, rebase and spec repair workers finish their task-owned runtime cleanup first. The final cleanup report offers [Delete topic](telegram.md#delete-a-finished-topic). The topic stays until a member deletes it. Review records, release history and rollback remain available. Check `/details` for per-step outcomes and the archive commit link. A cleanup blocker does not undo the release or repeat a completed branch cleanup.
