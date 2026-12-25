"""Stable project versions used for harn releases and Git tag labels."""

import re


def stable_version(value):
    if isinstance(value, str) and re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value):
        return tuple(map(int, value.split(".")))
    return None


def next_versions(version):
    major, minor, patch = stable_version(version)
    return f"{major}.{minor}.{patch + 1}", f"{major}.{minor + 1}.0"
