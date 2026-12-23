"""One local publisher holds the lock through each remote reconciliation."""

import asyncio
import fcntl
import logging
from functools import partial

from sqlalchemy.exc import OperationalError

from .git_providers import provider_for
from .publication import publish_one
from .publication_git import PublicationGit
from .publication_runs import PublicationQueue
from .status import checkpoint, retrying


log = logging.getLogger(__name__)


async def run_publications(settings, store):
    providers = partial(provider_for, settings=settings)
    queue = PublicationQueue(store.engine, providers, settings)
    git = PublicationGit(settings)
    path = settings.database_path
    with path.with_name(path.name + ".publish.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(1)
        recovering = True
        while True:
            try:
                if recovering:
                    await queue.recover()
                    recovering = False
                published = await publish_one(queue, git, providers)
                checkpoint()
                if not published:
                    await asyncio.sleep(1)
            except OperationalError:
                retrying(3)
                recovering = True
                log.warning("SQLite unavailable. Rechecking publication intents.")
                await asyncio.sleep(3)
