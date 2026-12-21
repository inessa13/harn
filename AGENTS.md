# Project language

Write all documentation, OpenSpec artifacts, log messages, code and configuration comments, docstrings, and user-facing text in English.

# Documentation

Keep the root README limited to a project overview, links to documentation, and instructions for configuring and running the application and its automated tests. Put manual test scenarios, acceptance checklists, command references, maintenance procedures, and other detailed guides in Markdown files under `docs/`. Link them from `docs/README.md`.

# Branches

Always merge into `master` with `git merge --no-ff`. Follow the [release guide](docs/releases.md#merge-into-master).

# OpenSpec

When you run Codex from `self/`, the shared OpenSpec skills are available in `self/.agents/skills/`.
