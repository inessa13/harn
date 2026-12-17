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
