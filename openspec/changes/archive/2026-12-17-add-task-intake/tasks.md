# Tasks

## 1. Input and access control

- [x] 1.1 Configure the group and numeric user IDs. Read aliases from the `[projects]` table in the `projects.toml` file of the meta-repository specified by `HARN_META_REPO_URL`. Test that the handler rejects requests from another group, outside a dedicated topic or from an unauthorized user.
- [x] 1.2 Parse the `repos:` header and description. Test registration with one project and with a GitHub and Bitbucket pair. Cover an empty list, an empty description, and multi-project requests that contain an unknown alias or a known alias without a `url`.

## 2. SQLite registration

- [x] 2.1 Save the task in the `NEW` state, mark the update as processed and queue the confirmation in one transaction. Reopen the database and verify the original text and both projects.
- [x] 2.2 Handle redelivery and conflicts on topic IDs. Verify that replaying an update after a restart or sending two concurrent requests in one topic leaves one task record with the same ID.

## 3. Telegram integration

- [x] 3.1 Connect the handler to polling and deliver confirmations to the original topic. For an unknown alias and an entry without a `url`, check that the reply identifies the alias and reason, that no task record is created, and that a corrected request succeeds in the same topic. Test confirmation delivery after a failed send.
- [x] 3.2 Document how to disable the bot's privacy mode and verify that it receives an ordinary task request in a dedicated topic of a test forum group with that setting. Match the ID in the confirmation to the SQLite task record and verify that it survives a restart.
