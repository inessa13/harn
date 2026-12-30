import pytest

from harn.intake import InvalidRequest, TaskRequest
from tests.fixtures import CATALOG


def test_all_message_selection_is_standalone_and_reports_unusable_entries():
    projects, notice = TaskRequest.parse("rEpOs: aLL: Example").selection(CATALOG)
    assert projects == {alias: CATALOG[alias]["url"] for alias in ("api", "ui")}
    assert "local" in notice
    with pytest.raises(InvalidRequest, match="must stand alone"):
        TaskRequest.parse("api, ALL: Example")
    with pytest.raises(InvalidRequest, match="no usable projects"):
        TaskRequest.parse("all: Example").selection({})


@pytest.mark.parametrize(("header", "aliases"), [("api", ["api"]), (" api , ui ", ["api", "ui"])])
def test_selected_projects_and_original_description(header, aliases):
    description = "  First line\n\nSecond line  \n"
    request = TaskRequest.parse(f"RePoS: {header}\n{description}")
    assert request.description == description
    assert request.projects(CATALOG) == {alias: CATALOG[alias]["url"] for alias in aliases}


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Sample request", "Enter project aliases"),
        (": Missing project", "Enter a project alias"),
        ("api:", "description"),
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
    [("MISSING", "Unknown project alias 'MISSING'"), ("LOCAL", "'LOCAL' has no URL")],
)
def test_invalid_second_project(alias, reason):
    with pytest.raises(InvalidRequest, match=reason):
        TaskRequest.parse(f"repos: api, {alias}\nSample request").projects(CATALOG)


@pytest.mark.parametrize("text", ["api, ui: First line\nSecond line", "api, ui\nFirst line\nSecond line",
                                  "Repos: api, ui: First line\nSecond line"])
def test_aliases_with_inline_or_next_line_description(text):
    request = TaskRequest.parse(text)
    assert request.aliases == ("api", "ui") and request.description == "First line\nSecond line"


def test_case_folded_aliases_keep_distinct_keys_even_with_shared_urls():
    catalog = {"web": {"url": "shared-url"}, "Straße": {"url": "shared-url"}, "API": {}, "api": {}}
    request = TaskRequest.parse("STRASSE, WEB, Straße: Sample request")
    assert list(request.projects(catalog).items()) == [("Straße", "shared-url"), ("web", "shared-url")]
