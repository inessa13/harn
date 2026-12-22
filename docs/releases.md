# Staging deployments and rollbacks

## Merge into master

Protect `master` in `inessa13/harn` with an active branch ruleset. Target only `refs/heads/master`, leave the bypass list empty (including administrators), require a pull request with zero required approvals, restrict deletions and block force pushes. Enable merge commits in repository settings and select only **Merge** as the allowed merge method in the rule. Leave `develop` unprotected. [GitHub rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)

Open a PR from the published release branch (normally `develop`) into `master`. Check the diff and tests, then choose **Create a merge commit** on GitHub or run `gh pr merge <number> --merge`. This preserves the separate merge commit required by `git merge --no-ff`. Direct pushes to `master` are prohibited. Deploy the resulting merge commit through Actions when ready.

## Deploy harn

1. Check [waiting publications](staging.md#upgrade-to-automatic-publication) on the server. Startup can push branches and open pull requests for earlier verified tasks. The operator checks this before deploying, including before a Telegram rollback.
2. Open **Actions → Deploy → Run workflow**. Leave **Use workflow from** on `master`. The job skips other workflow refs. A push alone never deploys.
3. Set the single input `version` to `master` (default), `develop`, another branch such as `feature/example`, a tag such as `v1.2.0`, or a unique short or full commit SHA. Only deploy trusted code. The selected application has access to the server's configuration and Docker socket.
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

- GitHub uses the [API token](staging.md#github-https-publication) with Deployments read and Actions read and write on each managed repository. Keep the Git publication token separate.
- Bitbucket Cloud uses `HARN_BITBUCKET_EMAIL` and `HARN_BITBUCKET_API_TOKEN` with `read:pipeline:bitbucket` and `write:pipeline:bitbucket`. The bot uses the repository's default branch for the pipeline context.

## Connect another project

Keep the existing `projects.toml` structure. The repository URL selects the provider. The development setting `target_branch` is independent of the default branch used for deployments. Only harn ships CI configuration in this change.

- For GitHub (including `davo-tools`), configure `.github/workflows/deploy.yml` on the default branch with [workflow_dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event) and a string input named `version`. Create a [Deployment](https://docs.github.com/en/rest/deployments/deployments) for the exact application SHA in `staging`, disable auto-merge and publish progress and terminal statuses with the run link. Use the harn workflow as the contract and adapt the build and deployment commands to the project.
- For Bitbucket Cloud (`personal_site`, `reverse-proxy`, `ws2`), define a [custom pipeline](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-pipelines/) named `deploy` in `bitbucket-pipelines.yml` with a `deployment: staging` step. Make this definition available to the commits eligible for rollback. The bot sends the full commit hash with the default branch context and reads [Bitbucket Deployments](https://developer.atlassian.com/cloud/bitbucket/rest/api-group-deployments/).

Run the first deployment manually. Empty staging history displays `Deployment is not configured`. Missing credentials and API access failures are reported separately. Earlier manual SSH releases are outside provider history.

## Roll back and verify

1. Deploy two different trusted commits that support release management, waiting for each run to succeed. Record their SHAs, the volume and workspace mounts, and existing task IDs. Check both deployments on the provider and in `/releases harn`. Dates are UTC. The latest success is marked **Current**, even after a failed attempt.
2. From an allowlisted personal account in the configured forum, use `/rollback harn`, choose a history button or supply a successful SHA. Check the confirmation and select **Confirm rollback**. The bot rechecks the project and deployment history. A stale request needs a fresh confirmation.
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
