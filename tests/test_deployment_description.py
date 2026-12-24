import subprocess

import pytest

from scripts.deployment_description import LIMIT, describe


BASE = "a" * 40
HEAD = "b" * 40
MERGE = "c" * 40


def metadata(count):
    return {
        f"commits/{MERGE}": {"sha": MERGE, "parents": [{"sha": BASE}, {"sha": HEAD}],
                            "commit": {"message": "Merge pull request #1 from author/old-branch"}},
        f"commits/{MERGE}/pulls?per_page=100": [
            {"merged_at": "2026-12-20", "merge_commit_sha": MERGE, "title": "Fix checkout",
             "head": {"sha": "f" * 40}},
            {"merged_at": None, "merge_commit_sha": MERGE, "title": "Do not use"},
        ],
        f"compare/{BASE}...{HEAD}?per_page=1": {"base_commit": {"sha": BASE}, "ahead_by": count,
                                               "total_commits": count},
        f"commits/{HEAD}": {"sha": HEAD, "parents": [{"sha": BASE}], "commit": {"message": "Original subject\nBody"}},
    }


@pytest.mark.parametrize(("count", "description"), [(1, "Original subject"), (3, "Fix checkout · 3 commits")])
def test_describe_exact_merge(count, description):
    assert describe(metadata(count).__getitem__, MERGE) == description


def test_non_merge_and_long_multi_commit_title():
    data = metadata(15)
    assert describe(data.__getitem__, HEAD) == "Original subject"
    data[f"commits/{MERGE}/pulls?per_page=100"][0]["title"] = "A" * 150
    title = describe(data.__getitem__, MERGE)
    assert len(title) == LIMIT and title.endswith(" · 15 commits")


def test_inconclusive_merge_metadata_uses_the_revision():
    data = metadata(2)
    data[f"commits/{MERGE}/pulls?per_page=100"].append(data[f"commits/{MERGE}/pulls?per_page=100"][0])
    assert describe(data.__getitem__, MERGE) == f"Revision {MERGE[:7]}"
    del data[f"commits/{MERGE}/pulls?per_page=100"]
    assert describe(data.__getitem__, MERGE) == f"Revision {MERGE[:7]}"

    def unavailable(resource):
        raise subprocess.TimeoutExpired(resource, 5)

    assert describe(unavailable, MERGE) == f"Revision {MERGE[:7]}"
