import unittest

from harn.intake import InvalidRequest, TaskRequest
from tests.fixtures import CATALOG


class IntakeTests(unittest.TestCase):
    def test_selected_projects_and_original_description(self):
        description = "  Первая строка\n\nВторая строка  \n"
        for header, aliases in (("api", ["api"]), (" api , ui ", ["api", "ui"])):
            with self.subTest(header=header):
                request = TaskRequest.parse(f"repos: {header}\n{description}")
                self.assertEqual(request.description, description)
                self.assertEqual(
                    request.projects(CATALOG), {alias: CATALOG[alias]["url"] for alias in aliases}
                )

    def test_incomplete_requests(self):
        for text, reason in (
            ("Описание", "первой строке"),
            ("repos: \nОписание", "алиас"),
            ("repos: api,\nОписание", "алиас"),
            ("repos: api\n  ", "описание"),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(InvalidRequest, reason):
                TaskRequest.parse(text)

    def test_invalid_second_project(self):
        for alias, reason in (
            ("missing", "Неизвестный алиас «missing»"),
            ("local", "«local» не задан URL"),
        ):
            with self.subTest(alias=alias), self.assertRaisesRegex(InvalidRequest, reason):
                TaskRequest.parse(f"repos: api, {alias}\nОписание").projects(CATALOG)
