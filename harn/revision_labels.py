"""Version-aware labels without changing the underlying revision identifiers."""

import asyncio
from collections import defaultdict

from .git_providers import provider_for
from .git_urls import Repository
from .interfaces import ProviderError


def short(sha):
    return sha[:7]


async def labels(settings, repo, shas):
    shas = set(shas)
    if not shas or repo is None or settings is None:
        return {sha: short(sha) for sha in shas}
    try:
        if isinstance(repo, str):
            repo = Repository.parse(repo)
        async with asyncio.timeout(3):
            tags = await provider_for(repo, settings).version_tags(shas)
    except (ValueError, ProviderError, TimeoutError):
        tags = {}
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
