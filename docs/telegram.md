# Telegram commands

Open the command menu in the configured forum group or type a command directly.
Members listed in `HARN_ALLOWED_USER_IDS` can use these commands from their personal accounts.

| Command | Where | Reply or action |
| --- | --- | --- |
| `/help` | Any topic, including General | List the commands and their menu descriptions. |
| `/repos` | Any topic, including General | Show `selfmeta` (Meta-repository) first, then project aliases alphabetically. Each entry shows only the name, credential-free URL and branch, or `Default branch` if unset. `selfmeta` is not a task intake shortcut. Use `/repos 2` when offered. Long entries may arrive in a UTF-8 text file. |
| `/rel` | Any topic, including General | In General and unregistered topics, show each project's latest stable tag or successful staging deployment and current release work. Task topics list only registered repositories including unchanged projects. Missing or reassigned aliases are unavailable. Use `/rel harn` or `/rel harn 2` for five entries per page. |
| `/rel ws2` | Any topic with project access | Show public-site and ru1 with environment buttons. Open a specific history with `/rel ws2 public-site` or `/rel ws2 ru1 [page]`. An empty history shows “No deployments yet.” |
| `/rollback ws2` | Any topic with project access | Pick one environment or use `/rollback ws2 ru1 [SHA]`. Only successful deployments in the selected history are eligible. Review the environment and commit before confirmation. |
| `/rollback harn` | Any topic, including General | Propose the previous distinct successful staging commit. Use `/rollback harn 5df5cc4` for a specific successful commit. |
| `/status` | Task's dedicated topic or General | Show the ID and state in a task topic, or the workload, problems and orchestrator health in General. |
| `/details` | Task's dedicated topic | Show UTC creation time, original description, repositories and the recorded revision, implementation progress, agent test results, local commit SHAs, independent outcomes, publication progress, saved targets and available PR links. In `FAILED`, show the recorded stage, affected project (if known) and reason. An accepted `/retry` immediately hides the previous failure. Long replies arrive as UTF-8 text files. |
| `/retry` | Task's dedicated topic | Resume failed preparation, exploration, drafting, specification recording, implementation, verification or publication. It does not bypass the start chooser. Start drafting, recording, implementation or verification for a task that reached its current stage before the upgrade. Any allowlisted member can issue the command without arguments. |
| `/model` | Any topic, including General | Show the effective forum model. In General, selecting a model replaces the picker with a confirmation showing the selected model ID and removes the buttons. Send `/model` again to reopen the picker. The next Codex reservation uses the new choice, including Explore and Ask turns. |
| `/usage` | Registered task topic or General | Show lifetime totals and Codex sessions for a task, or lifetime, month and day totals in General. |
| `/actions` | Registered task topic | Show the same summary as `/status`, with the eligible actions and links from `/details`. |
| `/clearchat` | Any topic, including General | Confirm or cancel permanent deletion of eligible tracked messages through the command; only the requester may decide within ten minutes. The bot needs deletion rights. |
| `/notes` | Dedicated topic | Toggle notes mode; ordinary messages and prompt replies are ignored until task mode is restored. Commands and ongoing work remain available. |
| `/ask` | Dedicated task topic | Leave pre-draft Explore or Ask and show the start choices again. During draft review, toggle questions about the saved revision instead. |
| `/delete` | Task's dedicated topic | Request artifact cleanup or get a fresh **Delete topic** button after cleanup. |
| `/delete <id>` | General | Confirm cleanup of an eligible task whose original topic is missing. |
| `/decline` | Task's dedicated topic | Stop unfinished pre-release work without rolling back or deleting anything. |
| `/auto` | Registered task's original topic | Toggle automation for this task only. `/details` shows whether it is on. |

Bare `/rel` lists verified versions or `Untagged deployment`, without commit hashes. Each environment is listed separately, with its project name and numeric UTC deployment time when available.

**Previous**, **Next**, and the environment buttons on `/rel` load into the original message. A loading icon appears on or next to the selected button without changing its label. The previous page or environment picker stays visible until the load succeeds. Additional navigation taps in that view are ignored while loading, but **Cancel** still closes it. Failure, timeout or restart removes the loading icon and restores the controls.

Each new `/rel <project> [page]` opens a separate view with **Watch: Off**. Turn Watch on to check the displayed page every 10 seconds, subject to backoff. Watch uses the same history as a fresh view and retries transient edit failures in place. Watch follows paging and stops on toggle-off, **Cancel**, loss of access or restart. It never starts a release or rollback.

On `/rel harn` or `/rel harn 2`, select **Rollback** when offered to reveal eligible targets on that page. Choosing a target opens a separate confirmation. **Cancel** stops Watch and closes just that view, without affecting other views or rollback prompts. Any allowed member can close it in its original topic, including General. If Telegram prevents deletion, the bot tries to replace the list with “Release list closed.” Its controls stay inactive even if editing fails. To cancel a pending `/rollback harn`, the requester must use **Cancel** on that separate confirmation. Closing history cannot interrupt a running rollback. Links and URL buttons in bot messages remain usable without Telegram link previews.

Before confirming a rollback, review the project, environment and target. Only the requester can confirm or cancel in the original topic. Cancellation silently deletes the confirmation or removes its controls if deletion is denied; it never dispatches a rollback. **View deployment** opens the CI run. The bot reports its result in that topic. See [deployment history and recovery](releases.md) before retrying an uncertain dispatch.

## Start a task

To register a task, use an empty dedicated topic in task mode. Find valid aliases with `/repos`. Name the topic `api, web: Fix checkout` (substitute your aliases), then send the opening details. After three quiet seconds, harn registers one task using the title description followed by the messages in order. Allowlisted members can contribute ordinary or forwarded text. Commands, non-text messages, and messages sent on behalf of chats do not extend the window. Turning on `/notes` discards any pending opening batch.

If the bot has not seen a title with a recognized alias header, send the aliases and description in a single message instead:

```text
api: Verify the API response
```

You can also put comma-separated aliases on the first line and start the description on the next. The case-insensitive `repos:` prefix is optional for registration and can still be used to check a registration in an existing task topic.

Registration matches aliases without regard to case, keeps the spelling from `projects.toml`, and selects repeated aliases only once. If several catalog keys match, even an exact spelling is ambiguous. Ask a catalog maintainer to rename the conflicting keys so they no longer match case-insensitively, or choose a different alias.

Use the standalone selector `all` in either form (for example, `all: Coordinate checkout fixes`). Harn saves the usable projects from the catalog at registration and names aliases it skipped. Later additions do not enlarge the task. Explore and Ask can read its prepared checkouts; approved implementation can write them under the normal review and verification rules.

The task stays in `NEW` until an allowlisted member selects one of two buttons:

- **Explore** reads the selected repositories and posts any questions together. Answer or ask a follow-up with an ordinary topic message.
- **Ask** starts a read-only conversation without a draft. If the task has no conversation yet, the registration description is the first question. Continue with ordinary messages.

After either mode's latest successful result, choose **Draft specification** to prepare the shared change using the saved conversation and the original repository commits. The action appears once accepted turns finish. Old buttons expire when you send a follow-up or change modes. To return to **Explore** and **Ask** instead, send `/ask`. While accepted turns finish the task shows `LEAVING_CONVERSATION` and does not accept new turns. Implementation still requires review and approval.

When Explore finishes without open questions and automation is off, **Auto** appears alongside **Draft specification**. **Auto** starts drafting with the same conversation and enables full `/auto` automation for that task, including eligible approval and release. Choose **Draft specification** to start drafting without turning automation on.

Automation is off for new and existing tasks. Turn on `/auto` in a registered task's original topic to queue drafting when Explore finishes without outstanding questions, approve an eligible saved revision, and release eligible published services according to their saved policy. It never selects the initial mode, starts a draft from an Ask answer, or acts on a past Explore result. Answer questions normally; eligible work resumes when the workflow clears them. Harn identifies automatic decisions in the topic. Turning automation off prevents new automatic admissions, but does not cancel work already admitted. See [staging release](releases.md#recover-a-task-release) for manual-only decisions.

When drafting, implementation, rebase or spec repair asks for clarification, send a plain answer in the topic or use Telegram Reply on the current question. If several questions are open, use `answer <id>: <text>` with the identifier on the intended prompt. The first eligible answer continues that question. Replies to retired prompts do not answer new ones.

Choosing Explore or Ask turns off notes mode. Leave the conversation before enabling `/notes` again. While notes mode is on, the bot ignores ordinary messages, including `repos:` requests. Outside notes mode, a repeated `repos:` request keeps the original task and never becomes a question.

Use `/details` to inspect pending work. For failed preparation or a task marked `FAILED` during Explore, use `/retry` with notes mode off. For a failed Ask turn, resend the question. Tasks already in `SPEC_DRAFTING` without a run at upgrade still wait for `/retry`.

## Clear recent messages

For cleanup, grant the bot the **Delete messages** administrator right (`can_delete_messages`). An ordinary allowlisted member can request cleanup in General or a dedicated topic. Only tracked messages under 48 hours old through the command are eligible. The confirmation, topic creation message, pre-upgrade history, newer messages and the registered task stay in place. The same confirmation message shows the outcome, including any partial cleanup or permission error. If Telegram won't let harn edit it, harn logs the failure without posting another status message.

## Check model usage

Send `/usage` in a task topic for that task, or in General for all requests observed by the proxy since accounting began. Explore, pre-draft Ask and review questions all count toward the task. Cached input is included in the input total. The estimated USD amount uses the model and service tier returned for each response. Changes to `/model` leave earlier estimates intact.

Task topics show one all-time total and the number of distinct Codex sessions, with the latest context occupancy for each. `In progress` means at least one run is active. `Completed` means no run is active, not that the work succeeded. The last trustworthy reading remains visible. Resuming changes the label without counting twice. Rebase and spec repair count. An unavailable reading is not zero; some history from before session tracking may be missing. A long session list continues in later messages.

In General the all-time heading counts calendar days since service accounting began, including idle days. The month and day use UTC boundaries. Both report scopes show requests, input with cached tokens, output and estimated cost. Token totals use rounded `k` or `M` labels when applicable; USD estimates are rounded to cents after summing.

The report counts requests without a task separately. Only General includes their tokens and costs. A trailing `+`, as in `Estimated cost: 0.13$+`, means at least one request in that total has no cost estimate. Available token counts still contribute. Requests in progress can leave the estimate incomplete until the proxy receives their final metrics.

## Read task titles and forum status

After registration, harn prefixes the dedicated topic title with a short state label and task number, for example `[Appr] #14 · Fix checkout`. Draft preparation, drafting and recording share `Spec`; clarification uses `Clar` and failures use `Fail`. Release preflight, repair, verification and cleanup can change the title without changing the workflow state. Different active release stages share `Rlses`, while blockers use `Act`; `/status` and `/actions` show the stage for each project. The bot keeps the latest member-authored suffix, or uses `Task` if unknown. With permission to manage topics, it sets the icon at registration and replaces it on workflow state changes. Existing topics adopt new labels at the next user-facing stage change. An unavailable icon or a failed edit does not stop the task. General and unregistered topics are never renamed or given managed icons.

In General, `/status` counts in-progress tasks, including tasks awaiting a start choice, clarification, approval or release. The breakdown includes `EXPLORE`, `PRE_DRAFT_ASK` and `LEAVING_CONVERSATION`. Published tasks count once at their saved release stage, regardless of how many projects or release attempts they have. Failed tasks are reported separately until their artifacts are fully cleaned up. A task with a missing topic and outstanding cleanup appears once under **Tasks without topics requiring cleanup**, with its ID and execution state. Other unresolved title errors appear under **Topic title synchronization failures**.

Each General `/status` rechecks the titles of all registered topics with unfinished cleanup, even if their last title update succeeded. It skips confirmed missing topics. Concurrent requests share a scan. If a scan times out, the bot reports partial results. Send `/status` again to refresh them. A permissions error, a closed topic or a network failure cannot establish that a topic is missing.

`Healthy` means the required loops recently made progress. `Degraded` identifies a stalled or failing loop. `Unknown` means health has yet to be established or status data is unavailable. A stopped service cannot reply.

## Delete task artifacts

Use `/decline` in the original task topic to stop unfinished work before release. `DECLINED` is terminal: old controls, replies and `/retry` cannot resume the task. Declining does not undo completed work or remove the workspace. Once workers stop and outstanding operations settle, use `/delete` to confirm cleanup separately. Tasks already eligible for direct deletion do not need to be declined. You cannot decline an active or unresolved release, a task with a released project, or a task already in cleanup.

Released tasks normally clean up automatically. Harn updates the full-release announcement in place and posts a current replacement if that message is deleted. Use `/delete` to inspect or retry [release cleanup](releases.md#finalize-a-task-release), including for a task fully released before the upgrade. A partially released task retains its shared change and workspace until every published change is released. Active or unresolved releases cannot be discarded.

If OpenSpec rejects a sync or archive in a way that canonical spec edits can resolve, the first failure report and `/details` offer **Repair specs with Codex**. An allowlisted member can start it in the original task topic. If Codex asks a question, use Telegram **Reply** on the current prompt; the first eligible answer resumes that repair. Ordinary messages do not advance it. The requester can cancel before publication. A validated repair resumes cleanup automatically; otherwise `/details` reports the blocker and next action.

For an eligible unreleased `IMPLEMENTED` or idle `FAILED` task, `/delete` instead offers to discard the active change and local workspace without updating the canonical specs. A no-change `DONE` task can also discard remaining local artifacts. Review the task and branches before confirming. Only the requester can confirm, in the original topic within 10 minutes. Acceptance disables task `/retry` and prevents a competing release. Confirm only if any unpublished local work can be lost. See [workspace cleanup](workspace.md#delete-a-task-workspace-and-recorded-change).

`/status` and `/details` report cleanup separately from execution and release progress. `/delete` does not delete Telegram history or require message-deletion permission. Task registration, review and release history, and PRs are retained.

### Delete a finished topic

**Delete topic permanently deletes the entire Telegram topic and all its messages, including older messages. There is no second confirmation.** Any allowlisted member can press it in the original topic. The bot needs the **Delete messages** administrator right. The button appears after successful artifact cleanup or after every release cleanup step finishes, including workspace removal. Send `/delete` again to retrieve the button for an older cleaned task. If the deletion result is uncertain, check Telegram before retrying.

### Recover a missing topic's artifacts

Deleting a topic in Telegram leaves task data and artifacts intact. In General, check `/status` and send `/delete 42` for a missing task topic with ID 42. The command checks the topic again if its absence is unknown. Only the requester can confirm on the original General message within ten minutes. Review the task number and affected resources before tapping **Delete task artifacts** or **Finish release cleanup**. The bot reports the outcome in General. A running task, a partial release or an unresolved release cannot be discarded this way. History and project rollback remain available independently of the deleted topic.

## Review a specification

In `WAITING_APPROVAL`, the bot posts a numbered summary and review card with the snapshot's SHA-256. Tap **Read vN** to open **Proposal**, **Design** and **Tasks** shortcuts in a separate message. **More** opens the full file list. **Files** returns to the menu or list page you opened the file from, even after you change file pages. **Previous revision** in the full list opens the preceding saved revision, including ZIP-era revisions. **Cancel** removes the reader message and its buttons.

To request changes, send feedback in the topic while review Ask is off. The first accepted message withdraws approval for the current card and resumes the task's Codex session. Its files remain available under **Read vN**. If a legacy file is unreadable as UTF-8, the card identifies the path and offers reading and feedback. A validated replacement gets the next revision number.

Any allowlisted member can tap **Approve vN** on the current eligible card. harn records the snapshot's SHA-256, revision number, approving Telegram user ID and UTC time and enters `RECORDING_SPEC`. Approval removes **Read** and **Approve** from the card and deletes the open readers. The approval covers the full snapshot across all selected projects. If feedback and approval arrive together, the first accepted action decides the outcome. harn records the exact snapshot on the meta-repository branch checked during [draft validation](drafting.md#validate-and-deliver-a-revision) and posts the revision, short commit label and permanent link in the original topic. `/status` then shows `IMPLEMENTING`. Use `/details` to inspect a pending recording, saved commit or failure. If a task was already approved before upgrading or failed during recording, send `/retry` in its original topic to record that approval. A restart resumes pending recording and delivery from SQLite. If `/clearchat` deletes the current review, harn reissues the deleted card or summary with the same revision.

With task automation on, a current validated snapshot, including v1, can be approved before its card arrives if no questions are outstanding. The topic identifies the approval as automatic, and the audit record links it to the automation grant.

### Ask about the draft without requesting edits

Send `/ask` after the review card is posted, then type questions directly in the topic. The agent can use earlier answers when you ask a follow-up or later request a revision. Answers do not change the draft. Each agent outcome ends with the percentage of the model's context window occupied for that turn, or an unavailable notice. On a saved draft, this appears on the summary rather than the review card. This is not cumulative token usage. Send `/ask` again before sending ordinary feedback. If questions are still pending, wait for them to finish before retrying an edit or approval. `/notes` and `/ask` cannot be on together.

## Follow implementation

Recording starts implementation automatically in a new Codex session without the drafting discussion. For a task already in `IMPLEMENTING` at upgrade without an attempt, send `/retry` in its original topic. After a failure, check `/details`, correct the cause and send `/retry`. The retry keeps local work and resumes the implementation session for that approval if one started.

If an approved requirement must change, the topic receives the requirement, reason and options. Reply directly to that question. The first accepted answer starts a new draft. Review and approve the replacement revision before implementation can continue. Code and test fixes within the existing requirements need no new approval.

At `VERIFYING`, check the implementation notice or `/details` for the agent's test report and each project's local SHA. Unchanged projects retain their base SHA. If no changes were necessary, the report explains where existing code meets the requirements. New handoffs queue independent checks automatically. A task already waiting in `VERIFYING` at upgrade waits for an allowlisted member to send `/retry` in that task's topic.

## Follow independent checks

Use `/status` for the current state. In `/details`, **Agent tests** comes from Codex. **Independent verification** shows each saved SHA in registration order with its progress and available exit code. The implementation notice records the earlier handoff. Topic notices and details omit raw logs.

- **FAILED during VERIFYING** identifies the project, check, reason and next action. For a test defect, `/retry` resumes `IMPLEMENTING` in the saved session with the diagnostic log. A repair keeps the approval and starts fresh checks for every project. For a timeout, dependency interruption or missing container, `/retry` resumes `VERIFYING` at that project and retains earlier passes. Repeated commands cannot queue a second active check.
- **PUBLISHING** means every SHA passed and at least one project changed. harn validates all checkouts before pushing any branch, then publishes changed repositories in registration order.
- **DONE** with “No changes required” includes the saved rationale, every base SHA and its passing result. Delivery resumes after a restart without repeating checks.

## Follow publication

`/status` reports the saved state, current progress and any waiting or blocked work even if the provider is unavailable. `/details` lists each verified commit and check result, the recorded revision link and each project's target, phase and PR link when confirmed. The bot displays seven-character Git commit labels; permanent links and review checksums remain intact.

If one publication fails, the topic receives the available PR links, affected alias, operation and reason. For a branch conflict, compare both full SHAs before taking action. For an uncertain PR creation, check the provider for an existing PR. After correcting the issue, send `/retry` once in the original topic. The bot acknowledges with a message such as `Task #3 · PUBLISHING · Resuming publication.` It checks the existing results and continues unfinished work. No Codex run, check or fresh approval is scheduled. Repeated commands during publication or after completion report the current state.

A successful publication ends with `Task #3 · IMPLEMENTED`, followed by independent verification results and one PR link per changed project. An eligible open PR gets **🚀 Release** and only gets **🔄 Rebase** when its branch is proven behind master. After all published services release, the task becomes `RELEASED`, then `CLEANING_UP` when finalization starts. It becomes `DONE` only after cleanup is complete. Verified no-change tasks can skip release.

### Update a published PR

Selecting **🔄 Rebase api** or **🚀 Release api** immediately removes the api actions from that message for everyone. The text, other projects and **View deployment** stay visible. Cancelling restores the currently eligible actions with fresh controls. Repeated taps on an old keyboard have no effect. If a preview fails, use `/details` for fresh eligible actions.

For example, select **🔄 Rebase harn** on task #11 to review the task branch and current master for PR #8.

```text
Confirm rebase

Task: #11
Service: harn
Pull request: #8 https://github.com/inessa13/harn/pull/8
Branch: ai/task-11 → master
Verified commit: cba1b3c
Current master: 5d492aa
Old dest: dc3bd3e
10 behind / 1 ahead

Rebase required. No conflicts detected for these revisions.

Next steps
1. Rebase onto master
2. Run saved tests
3. Push the verified commit to the task branch

Use Release when ready to merge and deploy.
```

The preview shows the first seven characters of each SHA. `Old dest` appears only when the PR reports an [older destination](releases.md#when-a-pr-reports-an-older-destination). Here, the task branch lacks ten commits from live master and has one commit of its own. Identical tips show `0 behind / 0 ahead`. If exact counts are unavailable, you can still confirm after all required checks pass. The preview then says `behind/ahead unavailable`.

Only the requester can select **Confirm rebase**, **Resolve conflicts** or **Cancel** in the original topic. Confirmation checks the full SHAs. An already current branch needs no rebase. A clean replay runs the saved check and updates PR #8 only on success. A conflicting replay needs **Resolve conflicts** before Codex starts. Rebase alone never merges or deploys.

Codex uses the approved specification and both sides of a conflict. If a decision is needed, the bot explains the conflict, lists the alternatives and gives a recommendation. Use Telegram Reply directly on that project's latest question. Any allowlisted personal account in the topic can answer. The first answer wins. Further questions can follow after restart. The requester can use **Cancel rebase** while waiting. Turn off notes mode to send an answer.

Use `/status` for the current stage and `/details` for the candidate, last verified commit and check result. A failed test leaves the PR unchanged. After correcting the cause, select the desired action and confirm a new attempt. For an unknown push outcome, [check the remote evidence](releases.md#recover-a-task-branch-update). The task stays `IMPLEMENTED` until all projects are released.

For example, if live readings disagree, the original topic receives a report like this one. Revisions are abbreviated here.

```text
❌ Task #11 · Rebase failed

Project: harn
Pull request: #8
Stage: Preview · Checking remote branches

The master branch revisions disagree.
Git: 97ef66c
GitHub API: dc3bd3e
Wait for the revisions to match.

No branch update, merge or deployment started from this click.
Use /details for fresh actions.
```

If the report says **Push outcome unknown** or **Deployment outcome uncertain**, leave the operation with the operator for [reconciliation](releases.md#read-action-reports). Do not repeat the write.

### Continue after a manual push

If you resolve conflicts locally, push the result to the registered `ai/task-<id>` branch. For a history rewrite, use an [explicit lease](releases.md#recover-a-task-branch-update). Keep one open PR from that branch to `master` in the registered repository. A replacement PR works too. When there is no open PR for an unmerged task, open one yourself and return to `/details`.

Select **🚀 Release** directly to verify and release in one operation. Select **🔄 Rebase** to stop after verification and any necessary branch update. Both actions show **Branch updated outside harn** for a new SHA, whether the push was forced or ordinary. Compare the previous and current commits and review the diff before confirming. If the PR changed, check both links.

| Task branch | Rebase | Release |
| --- | --- | --- |
| Verified and current | Not offered | Merge and deploy |
| Verified and behind | Replay, test and push | Replay, test, push, merge and deploy |
| External and current | Not offered | Test, accept, merge and deploy |
| External and behind | Replay the external changes, test and push | Replay, test, push, merge and deploy |

For a project with a release policy, Release also prepares or reuses the version before testing and updates the task branch if the tested candidate differs. Standalone Rebase does neither.

For [ws2](releases.md#release-ws2-to-selected-environments), wait for the first successful manual deployment to both servers before using Release or /auto. Toggle public-site or ru1 on the same picker, then press **Continue**. Review the selected environments and steps before confirming. **/auto** updates public-site followed by ru1. **/details** shows individual outcomes and offers a retry of the failed target on the same commit. An uncertain dispatch needs operator reconciliation.

For [davo-tools](releases.md#release-davo-tools-by-tag), the exact tag completes Release. Check the old and new version and expected tag before confirming. The success message includes **Pull request** and **View tag**. Both `/status` and `/details` show the version, tag and short merge SHA. If the wait expires, choose **Retry tag verification** in `/details` to recheck the saved SHA. Use `/rel davo-tools` to browse all stable GitHub tags including manual tags. Pages show up to five releases, sorted by numeric version, with the latest first. Dates refer to the commit in UTC. Use **Previous**, **Next** and **Cancel** to navigate or close the page. Git tag projects have no staging rollback.

A current manual rebase stays on the server throughout verification. harn only records the new verified SHA after the saved tests pass and the Git and PR heads still agree. A replacement PR on the same verified current SHA reuses that check. If any confirmed input changes, review a fresh preview. A failed check preserves the previous verified SHA. If replay conflicts, only **Resolve conflicts and release** confirms continuing to release once the verified update and provider checks pass.

### Release a service

If Actions fails on harn or davo-tools, open **/details** for [Fix with Codex and Retry CI](ci-recovery.md). Both actions require a member. After green checks, confirm Release again even with **/auto** enabled.

After confirmation or automatic admission, one message in the task topic tracks all changed projects. It updates at stage changes and every 15 seconds while work is active. It shows the planned version, elapsed time and stage durations. A cached image skips the build. For multiple projects the count advances only after the required tag or deployment is confirmed. Answer any separate questions in the topic.

Use `/status` for the current stage, automation setting and next action. Use `/details` for completed timings, cache and test results, commits, links and retry controls. In task topics `/rel` shows only this task's operations. General includes operations across the forum.

A separate release result tracks branch cleanup, specification archival and workspace removal. Once cleanup succeeds the result reads **DONE** and offers **Delete topic**. The release duration ends at the last confirmed project.

Use `/status` for the count or `/details` for each service's state, PR, commit, run and actions. Earlier published tasks work even without an original keyboard. Only an allowlisted personal account in the original topic can select a service. Only the requester can use **Confirm release** or **Cancel**, once.

Select **🚀 Release harn** to review the release.

The preview says whether a rebase is needed and whether the isolated replay found conflicts. **Resolve conflicts and release** starts Codex and confirms continuing through merge and the project’s release checks if the tested update and release checks pass. Answer any clarification in the topic; successful resolution does not require another release confirmation. Standalone **Resolve conflicts** still only updates the PR. If the replay cannot be classified safely or confirmed inputs change, resolve the reported blocker and request a fresh preview.

```text
Confirm release

Task: #11
Service: harn
Environment: staging
Release version: 0.4.1 · Expected tag: v0.4.1
Pull request: #8 https://github.com/inessa13/harn/pull/8
Branch: ai/task-11 → master
Verified commit: dcdd0ea
Current master: c7570f0
Current staging: c7570f0

No rebase needed.

Next steps
1. Prepare or reuse the release version
2. Run saved tests on the exact candidate
3. Update the existing PR branch if the candidate changed
4. Merge into master after required checks pass
5. Wait for the expected tag on the merge commit
6. Deploy the merge commit to staging
```

Every release preview shows the first seven characters of each SHA, including an older PR destination or a deployment candidate. Confirmation checks the full SHAs.

- Review any warning about removing staging changes. A confirmed clean replay or explicitly confirmed **Resolve conflicts and release** continues automatically after independent verification, the guarded update and the required provider checks. Only the proven merge commit is deployed.
- After a manual merge, the preview says **Already merged**. A release that expects a tag uses the proven merge; an unversioned release uses current `master` and can include later changes. No merge will occur.
- After a tag wait times out or a deployment definitively fails, **🚀 Retry deployment harn** proposes the saved SHA. Confirm the existing deployment retry, not a new merge. For a missing or conflicting tag, follow the [release guide](releases.md#version-a-harn-release). `/retry` applies to development and publication only.

Follow **View deployment**. A success reports the deployed SHA and updated progress such as `Release progress: 1/2`. The last success queues a single full-release notice. For `UNKNOWN`, follow the [recovery guide](releases.md#recover-a-task-release). Manual deployments appear only in history.

History pages show ten entries in UTC including manual deployments. **Current** marks the latest success. Page and rollback buttons from history respect the current topic scope. Standalone `/rollback project [SHA]` still works for any available project. Both operations share an exclusive staging reservation across tasks and aliases.

Application revisions display a verified version tag alongside the seven-character commit ID, for example `v1.2.3 (abc1234)`. Untagged revisions and revisions whose tag cannot be verified display only `abc1234`. Publication conflicts show short labels for the expected and observed commits; compare the full SHAs in Git when diagnosing a conflict. A rollback button selects the exact deployed commit. The standalone command accepts a commit SHA or a sufficiently long, unambiguous prefix.

## Verify approval in a test forum

For the Compose commands, live proxy probe and controlled delivery restart on the test server, see the [test server guide](staging.md).

1. Use a dedicated topic with a prepared GitHub and Bitbucket task. In the task description, ask for one clarification before drafting and request a UTF-8 file longer than 3,500 characters. For a new task, choose **Explore** or **Ask**, then **Draft specification** on a successful result. Record the task ID and both base SHAs. For a pre-upgrade task with no run, send `/retry` in its topic.
2. Restart `harn` during the run. Answer the question in an ordinary message from an allowlisted personal account. Check that the same task receives the v1 summary and card.
3. On a phone, tap **Read v1**, open the long file from **More**, and use **Next**, **Previous** and **Files**. Switch to another file, then tap **Cancel**. Check that navigation updates the same reader and cancellation leaves the card intact.
4. Send one specific edit as an ordinary message for v1. Check that **Approve v1** disappears and that **Read v1** still works. Restart during v2 delivery, between the summary and card if possible. Open **Read v2**, verify the edit and use **Previous revision** to check that the earlier text is still available.
5. Tap **Approve v2** on the phone. Verify **Read** and the open readers disappear. Restart `harn` again, then use `/status` to check for `IMPLEMENTING`, `VERIFYING`, `PUBLISHING`, `IMPLEMENTED` or `DONE` after the commit notice arrives. Open the link and compare its commit prefix with `/details`. Compare the card hash, the SHA-256 computed from SQLite's archive bytes and the SHA-256 stored with the approval. Compare the reviewed text in Telegram with the matching file in the saved snapshot.

Substitute the actual task ID and the path read in Telegram in this check.

```sh
docker compose exec -T harn python - 2 design.md <<'PYTHON'
import hashlib
import sqlite3
import sys
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from harn.review import reader
from harn.revisions import snapshot_files

task_id = int(sys.argv[1])
path = sys.argv[2]
with sqlite3.connect("/var/lib/harn/orchestrator.db") as db:
    state, = db.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert state in {"IMPLEMENTING", "VERIFYING", "PUBLISHING", "IMPLEMENTED", "DONE"}
    approval, = db.execute(
        "SELECT revision, sha256, user_id, approved_at FROM draft_approvals WHERE task_id = ?", (task_id,)
    ).fetchall()
    snapshot, digest, key = db.execute(
        "SELECT archive, sha256, approval_key FROM draft_revisions WHERE task_id = ? AND revision = ?",
        (task_id, approval[0]),
    ).fetchone()
    assert approval[0] == 2 and hashlib.sha256(snapshot).hexdigest() == digest == approval[1]
    threads = db.execute("SELECT DISTINCT coalesce(thread_id, resume_thread) FROM draft_runs WHERE task_id = ?", (task_id,)).fetchall()
    assert len(threads) == 1 and threads[0][0]
    print("Approval", approval)
    print("Codex thread", threads[0][0])
    print("Project bases", db.execute("SELECT alias, sha FROM project_bases WHERE task_id = ?", (task_id,)).fetchall())
review = SimpleNamespace(task_id=task_id, revision=2, archive=snapshot, sha256=digest, approval_key=key)
file_index = list(snapshot_files(snapshot, digest)).index(path)
pages = []
while True:
    message, keyboard = reader(review, file_index, len(pages))
    pages.append(message.split("\n\n", 2)[2])
    if not any(button.text == "Next" for row in keyboard.inline_keyboard for button in row):
        break
with ZipFile(BytesIO(snapshot)) as archive:
    contents = archive.read(path)
assert "".join(pages).encode("utf-8") == contents
print(contents.decode("utf-8"))
PYTHON
```

Check that both registrations and base SHAs match step 1. Once the task reaches `VERIFYING`, compare the reported local SHAs with the saved implementation heads. For a task upgraded during ZIP review, check that the card has the original revision number and SHA-256 and that the old ZIP button cannot approve it. The migration should add no drafting run.

## Verify intake in a test forum group

1. In @BotFather, select `/setprivacy`, choose the test bot and select `Disable`. If the bot is already in the group, remove it and add it again to apply the setting. Give it permission to send messages in the topic. [Telegram privacy mode](https://core.telegram.org/bots/features#privacy-mode)
2. Start harn with the test group's settings. From an authorized account, create a dedicated topic and send the following two lines as a single text message. Use a catalog alias with a populated `url`.

   ```text
   repos: <alias>
   Verify task intake
   ```

3. Record the ID from the reply, for example `Task #42 registered.`. With Compose, open the database using `docker compose exec harn python -m sqlite3 /var/lib/harn/orchestrator.db`. For a local deployment, open the file specified by `HARN_DATABASE_PATH`. Run the query below. Check that the ID matches the reply, the chat and topic IDs match the test topic, and the task is present. Verify that it remains in `NEW` until you choose a start mode.

   ```sql
   SELECT id, chat_id, thread_id, state FROM tasks
   WHERE description = 'Verify task intake';
   ```

4. Restart the process with the same database. With Compose, run `docker compose restart harn`. Send the same message in the same topic and confirm that the reply contains the original ID. Repeat the query from step 3 and verify that the task still has one row.
5. In a new task-mode topic titled `all: Verify catalog-wide intake`, send two opening texts less than three seconds apart, one forwarded from a different allowlisted member. Check that registration follows three seconds of silence, that `/details` shows one task with the text in order, and that any skipped aliases appear in its confirmation. Turn `/notes` on during collection in another test topic and verify that nothing registers.

## Verify release history navigation

1. Open two history views for a project with more than five releases. On the first, tap **Next** and check that its label stays unchanged beside a loading icon. Tap it again or tap **Previous** during a slow load; only one page change should occur, and the other view should not change.
2. Repeat with `/rel ws2` and an environment button. Simulate a provider failure or restart while loading and verify that the environment picker or last page retains its controls without the icon. Retry from the same message.
3. Enable **Watch** on one history, start a slow navigation, and tap **Cancel** before it returns. Verify that neither a late provider result nor Watch restores the dismissed message and that the other view still works.

## Verify the upgrade in the test forum

1. Open the command menu in General and select `/help`. Check that the reply contains only the same commands and descriptions in order. Repeat in a dedicated topic. Type `/repos` to see repository names, URLs and branches and `/rel` to see releases by project and current work.
2. In an existing task's topic, send `/details`. Check the original ID, description, repositories and `Created: unknown` for a pre-upgrade task.
3. Register a task in a disposable topic. Save the `/details` reply, restart harn with the same database and compare the ID and creation time to a fresh `/details` reply.
4. From an allowlisted ordinary account, send `/clearchat` in that disposable topic and confirm the prompt. Check that the result replaces the confirmation text, then send `/status` to verify the original ID and state.
5. From a personal account outside the allowlist, send `/help` and confirm the bot stays silent.
6. Send `/model` in General and select a model. Check that the same message confirms the selected model ID and no longer has buttons. Send `/model` again in General to reopen the picker, and in a dedicated topic to check that it shows the choice without buttons.
7. Check that an existing task's title and icon do not change at upgrade. Rename its suffix and advance it to a new state; verify the short label, member suffix and replacement icon. Confirm that General and unregistered topics remain unchanged.

After each Explore, Ask, drafting or implementation turn, the task topic receives the occupied context-window percentage when reliable measurements are available, or an explicit unavailable notice.
