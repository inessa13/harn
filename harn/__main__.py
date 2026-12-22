import asyncio
import logging
import sys

from aiogram import Bot
from pydantic import ValidationError
from pydantic_settings import SettingsError

from .artifact_deletion import run_artifact_deletions
from .cleanup import run_cleanups
from .config import Settings, settings_error_message
from .drafting import run_drafting
from .preparation import run_preparations
from .publisher import run_publications
from .rebases import run_rebases
from .release_controls import recover as recover_controls
from .recording import run_recordings
from .rollback_runs import recover_rollbacks, run_rollbacks
from .spec_recordings import RecordingQueue
from .storage import Store
from .task_releases import run_releases
from .telegram import deliver_replies, poll_updates, register_menu
from .verification import run_verification
from .verification_runs import VerificationQueue


log = logging.getLogger(__name__)


async def main() -> None:
    try:
        settings = Settings()
    except (ValidationError, SettingsError, OSError, UnicodeError) as exc:
        print(settings_error_message(exc), file=sys.stderr)
        raise SystemExit(2) from None

    async with Bot(settings.bot_token.get_secret_value()) as bot:
        store = await Store.open(settings.database_path, legacy_model=settings.draft_model)
        try:
            await recover_rollbacks(store)
            await recover_controls(store)
            async with asyncio.TaskGroup() as group:
                group.create_task(poll_updates(bot, settings, store))
                group.create_task(run_rollbacks(settings, store))
                group.create_task(run_rebases(settings, store))
                group.create_task(run_releases(settings, store))
                group.create_task(run_preparations(settings, store))
                group.create_task(run_recordings(settings, RecordingQueue(store.engine)))
                group.create_task(run_drafting(settings, store))
                group.create_task(run_verification(settings, VerificationQueue(store.engine)))
                group.create_task(run_publications(settings, store))
                group.create_task(run_cleanups(bot, store))
                group.create_task(run_artifact_deletions(settings, store))
                group.create_task(register_menu(bot, settings.chat_id))
                group.create_task(deliver_replies(bot, store))
                log.info("harn started. Starting Telegram polling.")
        finally:
            await store.engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s] %(levelname).1s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    asyncio.run(main())
