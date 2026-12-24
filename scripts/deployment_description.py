"""Resolve a staging description without depending on a live source branch."""

import json
import os
import re
import subprocess


LIMIT = 110


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value)


def subject(value):
    return " ".join(value.splitlines()[0].split()) if value and value.splitlines() else ""


def describe(read, revision):
    fallback = f"Revision {revision[:7]}"
    try:
        commit = read(f"commits/{revision}")
        parents = [item["sha"] for item in commit["parents"]]
        if commit["sha"] != revision or not all(map(valid_sha, parents)):
            return fallback
        if len(parents) < 2:
            return subject(commit["commit"]["message"])[:LIMIT] or fallback
        if len(parents) != 2:
            return fallback
        associated = read(f"commits/{revision}/pulls?per_page=100")
        if not isinstance(associated, list) or len(associated) >= 100:
            return fallback
        merged = [pr for pr in associated if pr.get("merged_at") and pr.get("merge_commit_sha") == revision]
        if len(merged) != 1:
            return fallback
        base, head = parents
        comparison = read(f"compare/{base}...{head}?per_page=1")
        count = comparison["ahead_by"]
        if (comparison["base_commit"]["sha"] != base or type(count) is not int or count < 1
                or comparison["total_commits"] != count):
            return fallback
        if count == 1:
            original = read(f"commits/{head}")
            if original["sha"] != head:
                return fallback
            return subject(original["commit"]["message"])[:LIMIT] or fallback
        title = subject(merged[0]["title"])
        suffix = f" · {count} commits"
        return title[:LIMIT - len(suffix)].rstrip() + suffix if title else fallback
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return fallback


def main():
    root = "repos/" + os.environ["GITHUB_REPOSITORY"]

    def read(resource):
        return json.loads(subprocess.check_output(["gh", "api", f"{root}/{resource}"], timeout=5))

    print(describe(read, os.environ["SHA"]))


if __name__ == "__main__":
    main()
