# Tasks

## 1. Schedule and persist preparation

- [ ] 1.1 Extend SQLite storage for preparation attempts and per-project bases and verification settings. Test opening a pre-upgrade database twice, preserving the original task ID, description, project URLs and pending registration reply.
- [ ] 1.2 Run one preparation loop alongside polling and delivery. Test automatic pickup of both existing and newly registered tasks, the committed transition to `PREPARING`, continued Telegram intake and priority for interrupted work on restart.

## 2. Resolve repositories and validate configuration

- [ ] 2.1 Read the two verification fields per project and document a working `projects.toml` example, including when operators must populate existing entries. Test missing, blank and non-string fields, a missing alias and a catalog URL that now identifies a different repository.
- [ ] 2.2 Resolve the explicit or remote default branch for GitHub.com and Bitbucket Cloud and persist its name and SHA before cloning. Test a mixed-provider task, blank and omitted targets, a nonexistent branch and a remote branch advancing immediately after resolution.

## 3. Build and recover the task directory

- [ ] 3.1 Connect `HARN_WORKSPACE_ROOT` to settings and persistent Compose storage. Document mount permissions and repository read access. Verify Compose passes the mounted directory to the process and an alias cannot escape its task's `repos/` directory.
- [ ] 3.2 Prepare each local branch at its recorded SHA. With local Git remotes, interrupt a clone, advance a remote branch, restart and inspect both branch heads and clean working trees. Cover an unavailable saved SHA and a conflicting existing checkout.
- [ ] 3.3 Create the per-task `.codex/` and shared OpenSpec scaffold. Run `openspec list --json` in a prepared task root before and after recovery. Confirm exactly one task change, a single transition to `SPEC_DRAFTING` after every checkout is ready, and zero Codex runs, verification runs or pushes.

## 4. Report failures and retry from Telegram

- [ ] 4.1 Save a preparation failure and its topic notification atomically. Test a workspace-wide error and an error on the second repository. Check `/status`, the stage, optional alias and reason in `/details`, and notification delivery to the same topic after a failed send and restart.
- [ ] 4.2 Add `/retry` to the chat-scoped menu, help and README, with authorization and task eligibility checks. Test an allowlisted non-owner, a command for another bot, unauthorized users, other groups, General, empty topics, invalid arguments and ineligible states. Confirm all six menu entries appear in help.
- [ ] 4.3 Deduplicate the retry update and commit the transition with its reply. Test competing retries, replay after restart and recovery after fixing a missing verification command. Verify one further attempt for the failure, the original task ID and every previously recorded base.

## 5. Verify the deployment flow

- [ ] 5.1 Run the full pytest suite and the documented Compose flow in a test forum with one GitHub and one Bitbucket repository. Use a pre-upgrade `NEW` task, observe a missing-setting failure, fix it, issue `/retry` and recreate the service. Verify the final state, persisted checkouts, branches, SHAs and shared OpenSpec change.
