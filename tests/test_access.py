import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from harn.catalog import CatalogUnavailable, load_catalog
from harn.config import Settings
from harn.intake import IncomingMessage


class AccessTests(unittest.TestCase):
    def test_deployment_settings_and_access(self):
        with patch.dict(
            "os.environ",
            {
                "HARN_CHAT_ID": "-42",
                "HARN_ALLOWED_USER_IDS": "[7, 9]",
                "HARN_BOT_TOKEN": "test",
                "HARN_META_REPO_URL": "https://example.org/meta",
            },
            clear=True,
        ):
            settings = Settings(_env_file=None)
        message = IncomingMessage(1, -42, 10, 7, "repos: api\nЗадача")
        self.assertTrue(message.is_allowed(settings.chat_id, settings.allowed_user_ids))
        for fields in (
            {"chat_id": -43},
            {"thread_id": None},
            {"thread_id": 1},
            {"user_id": 8},
            {"user_id": None},
        ):
            with self.subTest(fields=fields):
                self.assertFalse(
                    replace(message, **fields).is_allowed(
                        settings.chat_id,
                        settings.allowed_user_ids,
                    )
                )

    def test_reads_committed_catalog_from_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            with self.assertRaises(CatalogUnavailable):
                load_catalog(repo.as_uri())
            catalog_file = repo / "projects.toml"
            catalog_file.write_text(
                '[projects]\napi = { url = "https://github.com/test/api" }\nui = {}\n'
            )
            subprocess.run(["git", "-C", directory, "add", "projects.toml"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    directory,
                    "-c",
                    "user.name=test",
                    "-c",
                    "user.email=test@example.org",
                    "commit",
                    "-qm",
                    "catalog",
                ],
                check=True,
            )
            catalog_file.unlink()
            self.assertEqual(
                load_catalog(repo.as_uri()),
                {
                    "api": {"url": "https://github.com/test/api"},
                    "ui": {},
                },
            )
