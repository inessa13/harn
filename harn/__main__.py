import asyncio
import logging
import sys

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from pydantic import ValidationError
from pydantic_settings import SettingsError

from .artifact_deletion import run_artifact_deletions
from .cleanup import run_cleanups
from .config import Settings, settings_error_message
from .drafting import run_drafting
from .opening_intake import run as run_opening_intake
from .preparation import run_preparations
from .publisher import run_publications
from .rebases import run_rebases
from .release_controls import recover as recover_controls
from .releases import stop_watches
from .recording import run_recordings
from .rollback_runs import recover_rollbacks, run_rollbacks
from .sentry import init_sentry
from .spec_recordings import RecordingQueue
from .storage import Store
from .task_releases import run_releases
from .telegram import deliver_replies, poll_updates, register_menu, run_title_sync
from .verification import run_verification
from .verification_runs import VerificationQueue


log = logging.getLogger(__name__)


async def main() -> None:
    try:
        settings = Settings()
    except (ValidationError, SettingsError, OSError, UnicodeError) as exc:
        print(settings_error_message(exc), file=sys.stderr)
        raise SystemExit(2) from None

    async with Bot(settings.bot_token.get_secret_value(), default=DefaultBotProperties(link_preview_is_disabled=True)) as bot:
        store = await Store.open(settings.database_path, legacy_model=settings.draft_model)
        try:
            await recover_rollbacks(store, settings)
            await recover_controls(store)
            async with asyncio.TaskGroup() as group:
                track = store.health.track
                track(group, "Telegram polling", poll_updates, bot, settings, store)
                track(group, "Opening task intake", run_opening_intake, store, settings)
                track(group, "Rollback tracking", run_rollbacks, settings, store)
                track(group, "Rebase tracking", run_rebases, settings, store)
                track(group, "Release tracking", run_releases, settings, store)
                track(group, "Workspace preparation", run_preparations, settings, store)
                track(group, "Specification recording", run_recordings, settings, RecordingQueue(store.engine))
                track(group, "Codex scheduler", run_drafting, settings, store)
                track(group, "Verification", run_verification, settings, VerificationQueue(store.engine, settings))
                track(group, "Publication", run_publications, settings, store)
                track(group, "Topic cleanup", run_cleanups, bot, store)
                track(group, "Artifact deletion", run_artifact_deletions, settings, store)
                track(group, "Topic title synchronization", run_title_sync, bot, store, settings)
                track(group, "Telegram delivery", deliver_replies, bot, store, settings)
                group.create_task(register_menu(bot, settings.chat_id))
                log.info("harn started. Starting Telegram polling.")
        finally:
            await stop_watches(store)
            await store.engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname).1s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    init_sentry("harn")
    asyncio.run(main())
