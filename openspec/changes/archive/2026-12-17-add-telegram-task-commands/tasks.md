# Tasks

## 1. Persist task details and command replies

- [x] 1.1 Migrate the SQLite store and record the UTC creation time on first registration. Open a database made with the previous schema twice and verify its tasks, unknown timestamps and pending confirmations. Verify a fresh task keeps its creation time through replay, a competing request and restart.
- [x] 1.2 Read the task snapshot by chat and topic. Add storage for the latest execution failure. Test replacement by a later failure, an absent project alias and isolation from another topic.
- [x] 1.3 Queue command replies by update ID and deliver them to General or the original dedicated topic. Simulate a failed send, restart and replay for both destinations. Verify one queued reply and the correct outgoing thread parameter.

## 2. Route and discover commands

- [x] 2.1 Route slash commands after group and sender checks and before intake. Test bare commands, commands addressed to this bot or another, unauthorized senders, another chat, unknown commands and invalid arguments. Verify rejected senders trigger neither catalog reads nor replies.
- [x] 2.2 Publish the five English commands in the configured group's menu and render their help text with a two-line registration example. Test startup menu scope, retry after a temporary menu error, and help in General and an empty dedicated topic.
- [x] 2.3 Route ordinary text according to whether the topic has a task. Test the command hint in a registered topic, the intake correction in an empty topic, silence for ordinary text in General, and explicit valid and invalid `repos:` requests in a registered topic.

## 3. List repositories and inspect tasks

- [x] 3.1 Implement `/repos` with the intake catalog's URL eligibility rule and alphabetical pagination. Test reserved aliases, an empty catalog, a failed read, page navigation and invalid pages. Verify the help example and usage for `/repos 2` in `docs/telegram.md`.
- [x] 3.2 Implement `/status` and `/details` using the stored snapshot. Test the exact one-line status, legacy and new creation times, original description and aliases after a catalog edit, and the latest failure with and without a project. Verify intake and delivery errors leave the failure section hidden. Test full delivery of details exceeding the message limit.
- [x] 3.3 Cover both inspection commands in General and in an empty topic adjacent to a registered one. Check for the correct hint, zero task mutations and zero catalog reads. Document how members can discover commands and inspect tasks in `docs/telegram.md`.

## 4. Clear messages in a dedicated topic

- [x] 4.1 Track Telegram message IDs for incoming messages and sent replies, including media and attachments, scoped to each dedicated topic. Test interleaved topics, the excluded creation message, duplicate observations, expiry at 48 hours and upgrade with no historical message IDs.
- [x] 4.2 Implement `/clearchat` for any allowlisted member. Test an ordinary member, an unauthorized sender, General, a missing bot deletion right and a dedicated topic without a task. Document the bot's required right, eligible messages and pre-upgrade history limit in `docs/telegram.md` and help.
- [x] 4.3 Persist the cleanup cutoff and delete eligible tracked IDs in batches. Test more than 100 IDs, already absent messages, a permanent rejection, restart after a partial batch and a replay of the command. Verify one result, preservation of newer and neighboring messages, and the same task ID and state afterward.

## 5. Verify the upgrade end to end

- [x] 5.1 Run the full pytest suite and exercise the test forum flow in `docs/telegram.md`. Discover all five commands in the menu, inspect a pre-upgrade task, register a new task, restart harn and confirm its ID and creation time. In a disposable test topic, verify that an allowlisted ordinary member can clear tracked messages and still use `/status`. Check that an unauthorized account receives no reply.
