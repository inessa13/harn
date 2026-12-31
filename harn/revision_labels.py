"""Version-aware labels without changing the underlying revision identifiers."""

import asyncio
import re
from collections import defaultdict

from .git_providers import provider_for
from .git_urls import Repository
from .interfaces import ProviderError


def short(sha):
    return sha[:7]


COMMIT_LABEL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s<>]+|(?<![\w/])([0-9a-f]{40})(?![\w/])", re.IGNORECASE)


def display_commits(text):
    return COMMIT_LABEL.sub(lambda match: short(match[1]) if match[1] is not None else match[0], text)


async def verified_tags(settings, repo, shas, *, on_unavailable=None):
    if not shas or repo is None or settings is None:
        return {}
    try:
        if isinstance(repo, str):
            repo = Repository.parse(repo)
        async with asyncio.timeout(3):
            return await provider_for(repo, settings).version_tags(shas)
    except (ProviderError, TimeoutError, OSError, ValueError) as exc:
        if on_unavailable:
            on_unavailable(exc)
        return {}


async def labels(settings, repo, shas, *, on_unavailable=None):
    shas = set(shas)
    tags = await verified_tags(settings, repo, shas, on_unavailable=on_unavailable)
    return {sha: f"{tags[sha]} ({short(sha)})" if sha in tags else short(sha) for sha in shas}


async def label(settings, repo, sha):
    return (await labels(settings, repo, (sha,)))[sha]


async def project_labels(settings, repositories, heads):
    grouped = defaultdict(set)
    for alias, sha in heads.items():
        grouped[repositories.get(alias)].add(sha)
    revisions = await asyncio.gather(*(labels(settings, repo, shas) for repo, shas in grouped.items()))
    by_repo = dict(zip(grouped, revisions))
    return {alias: by_repo[repositories.get(alias)][sha] for alias, sha in heads.items()}
