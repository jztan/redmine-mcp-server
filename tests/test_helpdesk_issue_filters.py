"""The RedmineUP Helpdesk filters on ``list_redmine_issues``.

Redmine drops these filters, with a 200 and every issue, for a caller the
plugin did not register them for. The stub below does the same, so the tests
show whether the tool notices.
"""

import os
import sys
from typing import Any, Dict, List

import pytest
from redminelib import Redmine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server import _client, oauth_scopes  # noqa: E402
from redmine_mcp_server._helpdesk_filters import (  # noqa: E402
    HELPDESK_ISSUE_QUERY_FILTER_NAMES,
    HELPDESK_NO_MATCH_VALUES,
)
from redmine_mcp_server.tools.issues import list_redmine_issues  # noqa: E402

ROWS = [{"id": 1, "subject": "First"}, {"id": 2, "subject": "Second"}]


class _Redmine:
    """Answers /issues.json, applying only the filters named in ``applied``."""

    def __init__(self) -> None:
        self.applied = set(HELPDESK_ISSUE_QUERY_FILTER_NAMES)
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> Any:
        params = dict(kwargs.get("params") or {})
        self.calls.append(params)
        no_match = any(
            params.get(name) == HELPDESK_NO_MATCH_VALUES[name] for name in self.applied
        )
        rows = [] if no_match else ROWS[: params.get("limit", 25)]
        return {"issues": rows, "total_count": 0 if no_match else len(ROWS)}


@pytest.fixture
def redmine(monkeypatch):
    monkeypatch.setenv("REDMINE_HELPDESK_TICKETS_ENABLED", "true")
    client = Redmine("https://redmine.example.invalid", key="KEY")
    stub = _Redmine()
    monkeypatch.setattr(client.engine, "request", stub)
    monkeypatch.setattr(_client, "redmine", client)
    return stub


def _error(result: Any) -> str:
    assert isinstance(result, dict) and "error" in result, result
    return result["error"]


ACCEPTED = [
    ("customer", 12),
    ("customer", "12|15"),
    ("customer", "!12"),
    ("customer", "!*"),
    ("customer_company", "Acme"),
    ("customer_company", "=Acme Ltd."),
    ("customer_company", "~acme"),
    ("customer_company", "!~acme"),
    ("customer_company", "~O'Neil"),
    ("customer_company", "Zoë & Co"),
    ("customer_company", "*"),
    ("ticket_source", 0),
    ("ticket_source", "!0"),
    ("vote", "1|2"),
    ("vote", "!*"),
    ("ticket_reaction_time", 60),
    ("ticket_first_response_time", ">=60"),
    ("ticket_first_response_time", "><30|90"),
    ("ticket_resolve_time", "*"),
]

REFUSED = [
    ("customer", "Acme"),
    ("customer", "12,15"),
    ("customer", "12|"),
    ("customer", "12\n"),
    ("customer", "٣"),
    ("customer", "1234567890"),
    ("customer_company", ""),
    ("customer_company", "~"),
    ("customer_company", "= "),
    ("customer_company", "O'Neil"),
    ("customer_company", "Acme|Other"),
    ("customer_company", "~Acme|Other"),
    ("customer_company", "Acme\\"),
    ("customer_company", "Acme\nLtd"),
    ("customer_company", "!Acme"),
    ("customer_company", "^Acme"),
    ("customer_company", "$Acme"),
    ("customer_company", "*~Acme"),
    ("ticket_source", "*"),
    ("ticket_source", "email"),
    ("vote", "3"),
    ("ticket_reaction_time", "1.5"),
    ("ticket_reaction_time", "-5"),
    ("ticket_first_response_time", "!60"),
    ("ticket_resolve_time", "99999999"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name, value", ACCEPTED)
async def test_accepted_value_reaches_redmine_unchanged(redmine, name, value):
    result = await list_redmine_issues(project_id=7, filters={name: value})

    assert [row["id"] for row in result] == [1, 2]
    check, request = redmine.calls
    assert check[name] == HELPDESK_NO_MATCH_VALUES[name]
    assert request[name] == value
    assert request["project_id"] == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("name, value", REFUSED)
async def test_unsupported_value_is_refused_before_any_request(redmine, name, value):
    assert name in _error(await list_redmine_issues(filters={name: value}))
    assert redmine.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(HELPDESK_ISSUE_QUERY_FILTER_NAMES))
async def test_a_filter_redmine_ignores_is_an_error(redmine, name):
    redmine.applied.discard(name)

    message = _error(await list_redmine_issues(project_id=7, filters={name: "1"}))

    assert f"'{name}'" in message
    assert "view_helpdesk_tickets" in message
    assert len(redmine.calls) == 1


@pytest.mark.asyncio
async def test_each_helpdesk_filter_is_checked_on_its_own(redmine):
    redmine.applied.discard("vote")
    filters = {"customer_company": "Acme", "vote": "2"}

    assert "'vote'" in _error(await list_redmine_issues(filters=filters))


@pytest.mark.asyncio
async def test_the_check_keeps_the_rest_of_the_request(redmine):
    await list_redmine_issues(
        project_id="support",
        status_id="*",
        limit=50,
        offset=100,
        sort="id:desc",
        include_relations=True,
        filters={"customer_company": "Acme", "created_on": ">=2026-01-01"},
    )

    check = redmine.calls[0]
    assert check["project_id"] == "support"
    assert check["status_id"] == "*"
    assert check["created_on"] == ">=2026-01-01"
    assert (check["limit"], check["offset"]) == (1, 0)
    assert "include" not in check and "sort" not in check


@pytest.mark.asyncio
async def test_a_project_in_filters_scopes_the_check(redmine):
    """``filters`` overrides the named parameter, for the check as well."""
    await list_redmine_issues(project_id=7, filters={"project_id": 8, "vote": "2"})

    assert [call["project_id"] for call in redmine.calls] == [8, 8]


@pytest.mark.asyncio
async def test_no_extra_request_without_a_helpdesk_filter(redmine):
    await list_redmine_issues(filters={"subject": "~printer"})

    assert len(redmine.calls) == 1


@pytest.mark.asyncio
async def test_saved_query_cannot_be_combined(redmine):
    result = await list_redmine_issues(filters={"query_id": 3, "customer": "12"})

    assert "query_id" in _error(result)
    assert redmine.calls == []


@pytest.mark.asyncio
async def test_refused_while_the_flag_is_off(redmine, monkeypatch):
    monkeypatch.delenv("REDMINE_HELPDESK_TICKETS_ENABLED")

    result = await list_redmine_issues(filters={"customer_company": "Acme"})

    assert "customer_company" in _error(result)
    assert redmine.calls == []


def _required(arguments):
    entry = oauth_scopes.TOOL_SCOPES["list_redmine_issues"]
    return oauth_scopes.required_scopes_for_call(
        "list_redmine_issues", entry, arguments, {"view_issues"}
    )


def test_scope_is_required_only_for_a_helpdesk_filter(monkeypatch):
    monkeypatch.setenv("REDMINE_HELPDESK_TICKETS_ENABLED", "true")
    assert _required({"filters": {"customer": "1"}}) == {
        "view_issues",
        "view_helpdesk_tickets",
    }
    assert _required({"filters": {"subject": "x"}}) == {"view_issues"}
    assert _required({}) == {"view_issues"}
    monkeypatch.delenv("REDMINE_HELPDESK_TICKETS_ENABLED")
    assert _required({"filters": {"customer": "1"}}) == {"view_issues"}


def test_an_extension_filter_of_the_same_name_is_not_a_helpdesk_filter(monkeypatch):
    monkeypatch.setenv("REDMINE_HELPDESK_TICKETS_ENABLED", "true")
    monkeypatch.setattr(
        "redmine_mcp_server._helpdesk_filters.extension_issue_query_filters",
        lambda: {"customer": {}},
    )

    assert _required({"filters": {"customer": "1"}}) == {"view_issues"}
