import asyncio
import logging

from aiogram import Bot

from .config import Settings
from .storage import Store
from .telegram import deliver_replies, poll_updates


async def main() -> None:
    settings = Settings()
    async with Bot(settings.bot_token.get_secret_value()) as bot:
        store = await Store.open(settings.database_path)
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(poll_updates(bot, settings, store))
                group.create_task(deliver_replies(bot, store))
        finally:
            await store.engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
