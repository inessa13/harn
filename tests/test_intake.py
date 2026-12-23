import pytest

from harn.intake import InvalidRequest, TaskRequest
from tests.fixtures import CATALOG


@pytest.mark.parametrize(("header", "aliases"), [("api", ["api"]), (" api , ui ", ["api", "ui"])])
def test_selected_projects_and_original_description(header, aliases):
    description = "  First line\n\nSecond line  \n"
    request = TaskRequest.parse(f"RePoS: {header}\n{description}")
    assert request.description == description
    assert request.projects(CATALOG) == {alias: CATALOG[alias]["url"] for alias in aliases}


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Sample request", "first line"),
        ("repos: \nSample request", "alias"),
        ("repos: api,\nSample request", "alias"),
        ("repos: api\n  ", "description"),
    ],
)
def test_incomplete_requests(text, reason):
    with pytest.raises(InvalidRequest, match=reason):
        TaskRequest.parse(text)


@pytest.mark.parametrize(
    ("alias", "reason"),
    [("missing", "Unknown project alias 'missing'"), ("API", "Unknown project alias 'API'"),
     ("local", "'local' has no URL")],
)
def test_invalid_second_project(alias, reason):
    with pytest.raises(InvalidRequest, match=reason):
        TaskRequest.parse(f"repos: api, {alias}\nSample request").projects(CATALOG)
