# Telegram commands

Open the command menu in the configured forum group or type a command directly.
Members listed in `HARN_ALLOWED_USER_IDS` can use these commands from their personal accounts.

| Command | Where | Reply or action |
| --- | --- | --- |
| `/help` | Any topic, including General | List commands and show the registration format |
| `/repos` | Any topic, including General | List available aliases alphabetically. Use `/repos 2` for the next page when offered. |
| `/repos+` | Any topic, including General | Type `/repos+` or `/repos+@YourBotName` manually, without arguments. One reply shows every configured field for each available alias from one catalog revision. Empty strings appear as `""`. Long replies arrive as a UTF-8 text file. |
| `/status` | Task's dedicated topic | Show the ID and current state, for example `Task #1 · NEW` |
| `/details` | Task's dedicated topic | Show UTC creation time, original description and repositories. In `FAILED`, show the recorded stage, affected project (if known) and reason. An accepted `/retry` immediately hides the previous failure. Long replies arrive as UTF-8 text files. |
| `/retry` | Task's dedicated topic | Resume failed preparation or specification drafting, or start drafting a task prepared before upgrading. Any allowlisted member can issue the command without arguments. |
| `/clearchat` | Any dedicated topic | Clear eligible tracked messages through the command and post the result in that topic |

When preparation reaches `SPEC_DRAFTING`, harn queues a notice for the original topic. Newly prepared tasks enter the drafting queue automatically. A task already in `SPEC_DRAFTING` at upgrade waits for `/retry` in its own topic. Repeated commands schedule one initial run. Use `/details` to inspect progress.

In `WAITING_CLARIFICATION`, use Telegram’s Reply action on the bot’s latest question message. Any allowlisted member can answer all questions together. The first accepted answer resumes the task’s saved session. Use `/details` to check whether the prompt is awaiting delivery.

To register a task, send both lines in a single message in its dedicated topic, substituting an alias from `/repos`.

```text
repos: api
Verify the API response
```

For cleanup, grant the bot the **Delete messages** administrator right (`can_delete_messages`). An ordinary allowlisted member can then clear a dedicated topic. harn tracks incoming messages and its own replies from the upgrade onward. Only tracked messages under 48 hours old are eligible. The topic creation message, pre-upgrade history, newer messages and the registered task stay in place. If Telegram rejects some messages, the bot reports a partial cleanup.

## Review a specification

In `WAITING_APPROVAL`, the bot posts a numbered summary and a ZIP in the original topic. Open the ZIP to read every file using its relative path. The document caption includes the SHA-256 of the downloadable bytes. For changes, use Telegram’s Reply action on the current summary or ZIP after the ZIP arrives. The first accepted feedback withdraws that revision’s approval control and continues its Codex session. The revised files arrive with the next version number. A restart resumes pending delivery from SQLite.

Any allowlisted member can select **Approve vN** on the current archive. harn records its SHA-256, revision number, approving Telegram user ID and UTC time and enters `RECORDING_SPEC`. This approval covers all files in that ZIP across all selected projects. If feedback and approval arrive together, the first accepted action decides the outcome.

## Verify approval in a test forum

1. Use a dedicated topic with a prepared GitHub and Bitbucket task. Ask for a clarification before drafting in the task description. Record the task ID and both base SHAs. For a pre-upgrade task with no run, send `/retry` in its topic.
2. Restart `harn` during the run. Reply to the question using an allowlisted personal account. Check that the same task receives the v1 summary and ZIP.
3. Reply to v1 with one specific edit. Check that the v1 button expires. Restart during delivery of v2 and download the v2 ZIP. Verify the requested edit in the archive.
4. Select **Approve v2**, then use `/status` to check for `RECORDING_SPEC`. Compare the caption and the digest from `sha256sum task-2-v2.zip` with the SQLite approval. Substitute the actual task ID and file name.

```sh
docker compose exec -T harn python -m sqlite3 /var/lib/harn/orchestrator.db "SELECT revision, sha256, user_id, approved_at FROM draft_approvals WHERE task_id=2" > approval-check.txt
```

The task should have one approval, one Codex thread across all runs, and both original project bases. On an upgrade with an already completed summary, harn validates and publishes v1 automatically. The clarification step can be exercised in a separate test topic.

## Verify intake in a test forum group

1. In @BotFather, select `/setprivacy`, choose the test bot and select `Disable`. If the bot is already in the group, remove it and add it again to apply the setting. Give it permission to send messages in the topic. [Telegram privacy mode](https://core.telegram.org/bots/features#privacy-mode)
2. Start harn with the test group's settings. From an authorized account, create a dedicated topic and send the following two lines as a single text message. Use a catalog alias with a populated `url`.

   ```text
   repos: <alias>
   Verify task intake
   ```

3. Record the ID from the reply, for example `Task #42 registered.`. With Compose, open the database using `docker compose exec harn python -m sqlite3 /var/lib/harn/orchestrator.db`. For a local deployment, open the file specified by `HARN_DATABASE_PATH`. Run the query below. Check that the ID matches the reply, the chat and topic IDs match the test topic, and the task is present. The preparation worker can already have advanced it from `NEW`.

   ```sql
   SELECT id, chat_id, thread_id, state FROM tasks
   WHERE description = 'Verify task intake';
   ```

4. Restart the process with the same database. With Compose, run `docker compose restart harn`. Send the same message in the same topic and confirm that the reply contains the original ID. Repeat the query from step 3 and verify that the topic still has one row.

## Verify the upgrade in the test forum

1. Open the command menu in General, check the description of `/repos`, and select `/help`. Type `/repos+` to see the settings for the listed repositories.
2. In an existing task's topic, send `/details`. Check the original ID, description, repositories and `Created: unknown` for a pre-upgrade task.
3. Register a task in a disposable topic. Save the `/details` reply, restart harn with the same database and compare the ID and creation time to a fresh `/details` reply.
4. From an allowlisted ordinary account, send `/clearchat` in that disposable topic. Check the cleanup result and send `/status` to verify the original ID and state.
5. From a personal account outside the allowlist, send `/help` and confirm the bot stays silent.
