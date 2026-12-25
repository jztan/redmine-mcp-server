"""``include_helpdesk_ticket`` on ``list_redmine_issues``.

Only issues the caller can see are listed. In a project where they may not read
tickets, every issue carries an error instead of ticket data.
"""

import os
import re
import sys
from typing import Any, Dict, List

import pytest
from redminelib import Redmine
from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server import _client, oauth_scopes  # noqa: E402
from redmine_mcp_server.tools.issues import list_redmine_issues  # noqa: E402


def _ticket(issue_id: int, **overrides: Any) -> Dict[str, Any]:
    ticket = {
        "id": issue_id,
        "from_address": "person@example.com",
        "content": "body",
        "source": "Email",
        "ticket_date": "2026-01-05",
        "reaction_time": 60,
        "first_response_time": 3600,
        "resolve_time": "",
        "last_agent_response_at": "",
        "last_customer_response_at": "2026-01-06",
        "contact": {"id": 12, "name": "Sample Person"},
        "vote": None,
    }
    ticket.update(overrides)
    return ticket


class _Redmine:
    def __init__(self) -> None:
        self.issues = {1: 7, 2: 7}  # issue id -> project id
        self.tickets = {1: _ticket(1)}
        self.denied_projects: set = set()
        self.index_hides_denied = False
        self.missing: set = set()
        self.index_error: Any = None
        self.extra_rows: List[Dict[str, Any]] = []
        self.calls: List[tuple] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> Any:
        params = dict(kwargs.get("params") or {})
        path = url.split(".invalid", 1)[1]
        self.calls.append((path, params))
        if path == "/issues.json":
            start, size = params.get("offset", 0), params.get("limit", 25)
            rows = [
                {"id": i, "subject": f"S{i}", "project": {"id": p, "name": f"P{p}"}}
                for i, p in self.issues.items()
            ]
            return {"issues": rows[start : start + size], "total_count": len(rows)}
        if path == "/helpdesk_tickets.json":
            if self.index_error:
                raise self.index_error
            ids = [int(i) for i in params["issue_id"].split(",")]
            if self.index_hides_denied:
                ids = [i for i in ids if self.issues[i] not in self.denied_projects]
            found = [self.tickets[i] for i in ids if i in self.tickets]
            found += self.extra_rows
            size = params.get("limit", 25)
            return {"helpdesk_tickets": found[:size], "total_count": len(found)}
        issue_id = int(re.fullmatch(r"/helpdesk_tickets/(\d+)\.json", path)[1])
        if self.issues[issue_id] in self.denied_projects:
            raise ForbiddenError
        if issue_id not in self.tickets or issue_id in self.missing:
            raise ResourceNotFoundError
        return {"helpdesk_ticket": self.tickets[issue_id]}

    def paths(self, prefix: str) -> List[str]:
        return [path for path, _ in self.calls if path.startswith(prefix)]


@pytest.fixture
def redmine(monkeypatch):
    monkeypatch.setenv("REDMINE_HELPDESK_TICKETS_ENABLED", "true")
    client = Redmine("https://redmine.example.invalid", key="KEY")
    stub = _Redmine()
    monkeypatch.setattr(client.engine, "request", stub)
    monkeypatch.setattr(_client, "redmine", client)
    monkeypatch.setattr(_client, "REDMINE_URL", "https://redmine.example.invalid")
    return stub


@pytest.mark.asyncio
async def test_ticket_and_plain_issue(redmine):
    ticket_row, plain_row = await list_redmine_issues(include_helpdesk_ticket=True)

    ticket = ticket_row["helpdesk_ticket"]
    assert ticket["contact"]["id"] == 12
    assert "Sample Person" in ticket["contact"]["name"]
    assert "insecure-content" in ticket["contact"]["name"]
    assert ticket["first_response_time"] == 3600
    assert ticket["resolve_time"] is None
    assert ticket["last_agent_response_at"] is None
    assert ticket["last_customer_response_at"] == "2026-01-06"
    assert "content" not in ticket and "from_address" not in ticket
    assert plain_row["helpdesk_ticket"] is None


@pytest.mark.asyncio
async def test_renamed_response_date_key(redmine):
    redmine.tickets[1] = _ticket(1, last_contact_response_at="2026-02-01")
    del redmine.tickets[1]["last_customer_response_at"]

    row = (await list_redmine_issues(include_helpdesk_ticket=True))[0]

    assert row["helpdesk_ticket"]["last_customer_response_at"] == "2026-02-01"


@pytest.mark.asyncio
async def test_off_by_default(redmine):
    rows = await list_redmine_issues()

    assert all("helpdesk_ticket" not in row for row in rows)
    assert len(redmine.calls) == 1


@pytest.mark.asyncio
async def test_naming_the_field_is_the_same_as_the_flag(redmine):
    rows = await list_redmine_issues(fields=["id", "helpdesk_ticket"])

    assert set(rows[0]) == {"id", "helpdesk_ticket"}


@pytest.mark.asyncio
@pytest.mark.parametrize("index_hides_denied", [False, True])
async def test_project_without_the_permission(redmine, index_hides_denied):
    """Every issue there says so, whether or not Redmine lists its tickets."""
    redmine.issues.update({3: 8, 4: 8})
    redmine.tickets[3] = _ticket(3)
    redmine.denied_projects = {8}
    redmine.index_hides_denied = index_hides_denied

    rows = {r["id"]: r for r in await list_redmine_issues(include_helpdesk_ticket=True)}

    assert rows[1]["helpdesk_ticket"]["first_response_time"] == 3600
    assert rows[2]["helpdesk_ticket"] is None
    assert set(rows[3]["helpdesk_ticket"]) == {"error"}
    assert set(rows[4]["helpdesk_ticket"]) == {"error"}
    assert len(redmine.paths("/helpdesk_tickets/")) == 2


@pytest.mark.asyncio
async def test_a_listed_ticket_that_cannot_be_read_is_not_returned(redmine):
    redmine.missing = {1}

    rows = await list_redmine_issues(include_helpdesk_ticket=True)

    assert all(set(row["helpdesk_ticket"]) == {"error"} for row in rows)


@pytest.mark.asyncio
async def test_only_visible_issues_are_asked_for(redmine):
    redmine.tickets[99] = _ticket(99)

    await list_redmine_issues(include_helpdesk_ticket=True)

    (params,) = [p for path, p in redmine.calls if path == "/helpdesk_tickets.json"]
    assert params == {"issue_id": "1,2", "limit": 100}


@pytest.mark.asyncio
async def test_large_page_is_batched_and_complete(redmine):
    redmine.issues = {i: 7 for i in range(1, 251)}
    redmine.tickets = {i: _ticket(i, reaction_time=i) for i in redmine.issues}

    result = await list_redmine_issues(
        include_helpdesk_ticket=True, include_pagination_info=True, limit=250
    )

    rows = result["issues"]
    assert len(rows) == 250
    assert all(r["helpdesk_ticket"]["reaction_time"] == r["id"] for r in rows)
    assert len(redmine.paths("/helpdesk_tickets.json")) == 3
    assert len(redmine.paths("/helpdesk_tickets/")) == 1


@pytest.mark.asyncio
async def test_an_incomplete_ticket_page_is_an_error(redmine, monkeypatch):
    from redmine_mcp_server.tools import helpdesk

    monkeypatch.setattr(
        helpdesk,
        "_api_get",
        lambda path, params=None, client=None: {
            "helpdesk_tickets": [],
            "total_count": 1,
        },
    )

    result = await list_redmine_issues(include_helpdesk_ticket=True)

    assert "incomplete" in result["error"]


@pytest.mark.asyncio
async def test_a_full_ticket_page_without_a_total_is_an_error(redmine, monkeypatch):
    from redmine_mcp_server.tools import helpdesk

    redmine.issues = {i: 7 for i in range(1, 101)}
    page = {"helpdesk_tickets": [_ticket(i) for i in [1, *range(1, 100)]]}
    monkeypatch.setattr(
        helpdesk, "_api_get", lambda path, params=None, client=None: page
    )

    result = await list_redmine_issues(include_helpdesk_ticket=True, limit=100)

    assert "incomplete" in result["error"]


@pytest.mark.asyncio
async def test_an_issue_with_two_ticket_rows(redmine):
    redmine.extra_rows = [_ticket(1, first_response_time=99)]

    ticket_row, plain_row = await list_redmine_issues(include_helpdesk_ticket=True)

    assert ticket_row["helpdesk_ticket"]["first_response_time"] == 3600
    assert plain_row["helpdesk_ticket"] is None


@pytest.mark.asyncio
async def test_a_ticket_that_matches_no_issue_is_an_error(redmine):
    """A plugin version that sent another id would otherwise read as no tickets."""
    redmine.tickets[1]["id"] = 5001

    result = await list_redmine_issues(include_helpdesk_ticket=True)

    assert "matched" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, expected",
    [(ForbiddenError(), "view_helpdesk_tickets"), (ResourceNotFoundError(), "plugin")],
)
async def test_index_refused_or_missing(redmine, error, expected):
    redmine.index_error = error

    result = await list_redmine_issues(include_helpdesk_ticket=True)

    assert expected in result["error"]


@pytest.mark.asyncio
async def test_empty_list_makes_no_ticket_request(redmine):
    redmine.issues = {}

    assert await list_redmine_issues(include_helpdesk_ticket=True) == []
    assert redmine.paths("/helpdesk") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments", [{"include_helpdesk_ticket": True}, {"fields": ["helpdesk_ticket"]}]
)
async def test_flag_off(redmine, monkeypatch, arguments):
    monkeypatch.delenv("REDMINE_HELPDESK_TICKETS_ENABLED")

    result = await list_redmine_issues(**arguments)

    assert "REDMINE_HELPDESK_TICKETS_ENABLED" in result["error"]
    assert redmine.calls == []


@pytest.mark.parametrize(
    "arguments", [{"include_helpdesk_ticket": True}, {"fields": ["helpdesk_ticket"]}]
)
def test_ticket_data_requires_the_scope(monkeypatch, arguments):
    monkeypatch.setenv("REDMINE_HELPDESK_TICKETS_ENABLED", "true")
    required = oauth_scopes.required_scopes_for_call(
        "list_redmine_issues",
        oauth_scopes.TOOL_SCOPES["list_redmine_issues"],
        arguments,
        {"view_issues"},
    )
    assert required == {"view_issues", "view_helpdesk_tickets"}
