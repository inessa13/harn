# Project language

Write all documentation, OpenSpec artifacts, log messages, code and configuration comments, docstrings, and user-facing text in English.

# Documentation

Keep the root README limited to a project overview, links to documentation, and instructions for configuring and running the application and its automated tests. Put manual test scenarios, acceptance checklists, command references, maintenance procedures, and other detailed guides in Markdown files under `docs/`. Link them from `docs/README.md`.

# Branches

Always merge into `master` with `git merge --no-ff`. Every PR needs a stable next patch (fixes and maintenance) or next minor (features, breaking or mixed changes) in `pyproject.toml` and `uv.lock`; never bump major. Follow the [release guide](docs/releases.md#version-a-harn-release) for the required check, exact-tag wait and recovery. When reporting implementation changes, use one conventional summary per line (for example, `fix: Handle a missing value` or `feat: Add an export`) so the release backend can recognize maintenance-only work without a model call.

# OpenSpec

When you run Codex from `self/`, the shared OpenSpec skills are available in `self/.agents/skills/`.
