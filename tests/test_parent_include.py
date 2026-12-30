"""``include_parent`` on ``list_redmine_issues`` and ``get_redmine_issue``.

Redmine sends an issue's parent as an id only. The flag looks the parents up
in batches and adds their subject and tracker.

python-redmine stays whole here and only the engine's ``request`` is replaced,
so a lazy fetch or an extra page would show up in the recorded calls.
"""

import os
import re
import sys
from typing import Any, Dict, List, Optional

import pytest
from fastmcp import Client
from redminelib import Redmine
from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError
from requests.exceptions import ConnectionError as RequestsConnectionError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server import _client  # noqa: E402
from redmine_mcp_server import server as _server  # noqa: E402
from redmine_mcp_server import tools  # noqa: E402,F401
from redmine_mcp_server.tools.issues import (  # noqa: E402
    get_redmine_issue,
    list_redmine_issues,
)

_FEATURE = {"id": 2, "name": "Feature"}


def _issue(issue_id: int, parent_id: Optional[int] = None) -> Dict[str, Any]:
    issue = {"id": issue_id, "subject": f"Issue {issue_id}", "tracker": _FEATURE}
    if parent_id is not None:
        issue["parent"] = {"id": parent_id}
    return issue


def _named(issue_id: int) -> Dict[str, Any]:
    """The parent as the flag returns it."""
    return {"id": issue_id, "subject": f"Issue {issue_id}", "tracker": _FEATURE}


def _unknown(issue_id: int) -> Dict[str, Any]:
    return {"id": issue_id, "subject": None, "tracker": None}


class _Redmine:
    """Serves the listed issues, and parents through the ``issue_id`` filter."""

    def __init__(self) -> None:
        self.listed: List[Dict[str, Any]] = []
        self.parents: Dict[int, Dict[str, Any]] = {}
        self.closed: set = set()
        self.failing: set = set()  # a lookup naming one of these ids fails
        self.failure: Exception = RequestsConnectionError(
            "https://redmine.example.invalid/issues.json?key=KEY refused"
        )
        self.ignores_issue_id = False
        self.lookups: List[Dict[str, Any]] = []
        self.other_calls: List[str] = []

    def add_parents(self, *ids: int) -> None:
        self.parents.update({i: _issue(i) for i in ids})

    def __call__(self, method: str, url: str, **kwargs: Any) -> Any:
        params = dict(kwargs.get("params") or {})
        path = url.split(".invalid", 1)[1]
        if path != "/issues.json":
            self.other_calls.append(path)
            issue_id = int(re.fullmatch(r"/issues/(\d+)\.json", path)[1])
            for issue in self.listed:
                if issue["id"] == issue_id:
                    return {"issue": dict(issue)}
            raise ResourceNotFoundError
        if "issue_id" not in params:
            self.other_calls.append(path)
            return self._page(self.listed, params)
        self.lookups.append(params)
        ids = [int(i) for i in params["issue_id"].split(",")]
        if self.failing & set(ids):
            raise self.failure
        if self.ignores_issue_id:
            return self._page([_issue(i) for i in range(1, 1001)], params)
        found = [self.parents[i] for i in ids if i in self.parents]
        if params.get("status_id") != "*":
            found = [i for i in found if i["id"] not in self.closed]
        return self._page(found, params)

    @staticmethod
    def _page(rows: List[Dict[str, Any]], params: Dict[str, Any]) -> Dict[str, Any]:
        start, size = params["offset"], min(params["limit"], 100)
        return {
            "issues": [dict(row) for row in rows[start : start + size]],
            "total_count": len(rows),
            "offset": start,
            "limit": size,
        }


@pytest.fixture
def redmine(monkeypatch):
    client = Redmine("https://redmine.example.invalid", key="KEY")
    stub = _Redmine()
    monkeypatch.setattr(client.engine, "request", stub)
    monkeypatch.setattr(_client, "redmine", client)
    monkeypatch.setattr(_client, "REDMINE_URL", "https://redmine.example.invalid")
    return stub


async def _get(issue_id: int, **kwargs: Any) -> Dict[str, Any]:
    return await get_redmine_issue(
        issue_id,
        include_journals=False,
        include_attachments=False,
        include_custom_fields=False,
        **kwargs,
    )


class TestList:
    async def test_off_by_default(self, redmine):
        redmine.listed = [_issue(1, parent_id=50), _issue(2)]
        redmine.add_parents(50)

        rows = await list_redmine_issues()

        assert [row["parent"] for row in rows] == [{"id": 50}, None]
        assert redmine.lookups == []
        assert redmine.other_calls == ["/issues.json"]

    async def test_only_the_parent_key_changes(self, redmine):
        redmine.listed = [_issue(1, parent_id=50), _issue(2)]
        redmine.add_parents(50)

        off = await list_redmine_issues()
        on = await list_redmine_issues(include_parent=True)

        assert [row.pop("parent") for row in on] == [_named(50), None]
        assert [row.pop("parent") for row in off] == [{"id": 50}, None]
        assert on == off

    async def test_the_lookup_request(self, redmine):
        redmine.listed = [_issue(1, parent_id=50), _issue(2, parent_id=51)]
        redmine.add_parents(50, 51)

        await list_redmine_issues(include_parent=True)

        assert redmine.lookups == [
            {"issue_id": "50,51", "status_id": "*", "limit": 100, "offset": 0}
        ]
        assert redmine.other_calls == ["/issues.json"]

    @pytest.mark.parametrize("listed", [[], [_issue(1), _issue(2)]])
    async def test_nothing_to_look_up(self, redmine, listed):
        redmine.listed = listed

        rows = await list_redmine_issues(include_parent=True)

        assert [row["parent"] for row in rows] == [None] * len(listed)
        assert redmine.lookups == []

    async def test_a_shared_parent_is_asked_for_once(self, redmine):
        redmine.listed = [_issue(i, parent_id=50) for i in (1, 2, 3)]
        redmine.add_parents(50)

        rows = await list_redmine_issues(include_parent=True)

        assert [row["parent"] for row in rows] == [_named(50)] * 3
        assert [call["issue_id"] for call in redmine.lookups] == ["50"]

    async def test_101_parents_take_two_requests(self, redmine):
        parent_ids = list(range(1001, 1102))
        redmine.listed = [_issue(p - 1000, parent_id=p) for p in parent_ids]
        redmine.add_parents(*parent_ids)

        rows = await list_redmine_issues(include_parent=True, limit=200)

        assert [row["parent"] for row in rows] == [_named(p) for p in parent_ids]
        assert [call["issue_id"] for call in redmine.lookups] == [
            ",".join(str(p) for p in parent_ids[:100]),
            "1101",
        ]

    async def test_a_parent_on_the_page_is_not_asked_for(self, redmine):
        redmine.listed = [_issue(1, parent_id=2), _issue(2), _issue(3, parent_id=50)]
        redmine.add_parents(50)

        rows = await list_redmine_issues(include_parent=True)

        assert [row["parent"] for row in rows] == [_named(2), None, _named(50)]
        assert [call["issue_id"] for call in redmine.lookups] == ["50"]

    async def test_a_parent_redmine_does_not_return(self, redmine):
        redmine.listed = [_issue(1, parent_id=50), _issue(2, parent_id=51)]
        redmine.add_parents(51)

        rows = await list_redmine_issues(include_parent=True)

        assert [row["parent"] for row in rows] == [_unknown(50), _named(51)]

    @pytest.mark.parametrize("failing", [1001, 1101])
    async def test_a_failed_batch_marks_only_its_own_parents(self, redmine, failing):
        parent_ids = list(range(1001, 1102))
        redmine.listed = [_issue(p - 1000, parent_id=p) for p in parent_ids]
        redmine.listed.append(_issue(500))
        redmine.add_parents(*parent_ids)
        redmine.failing = {failing}

        rows = await list_redmine_issues(include_parent=True, limit=200)

        first, second = rows[:100], rows[100:101]
        failed, fine = (first, second) if failing == 1001 else (second, first)
        for row in failed:
            error = row["parent"].pop("error")
            assert isinstance(error, str) and error
            assert "example.invalid" not in error and "KEY" not in error
            assert row["parent"] == _unknown(row["id"] + 1000)
        assert [row["parent"] for row in fine] == [_named(r["id"] + 1000) for r in fine]
        assert rows[101]["parent"] is None
        assert len(redmine.lookups) == 2

    @pytest.mark.parametrize("failure", [AuthError(), ForbiddenError()])
    async def test_a_refused_lookup_does_not_fail_the_list(self, redmine, failure):
        redmine.listed = [_issue(1, parent_id=50), _issue(2, parent_id=50), _issue(3)]
        redmine.failing = {50}
        redmine.failure = failure

        rows = await list_redmine_issues(include_parent=True)

        failed = {**_unknown(50), "error": "Could not look up the parent issue."}
        assert [row["parent"] for row in rows] == [failed, failed, None]

    async def test_the_flag_adds_the_key_to_narrowed_fields(self, redmine):
        redmine.listed = [_issue(1, parent_id=50), _issue(2)]
        redmine.add_parents(50)

        rows = await list_redmine_issues(include_parent=True, fields=["id"])

        assert rows == [{"id": 1, "parent": _named(50)}, {"id": 2, "parent": None}]

    @pytest.mark.parametrize("fields", [["id", "parent"], ["*"], ["all"]])
    async def test_fields_does_not_switch_the_flag_on(self, redmine, fields):
        redmine.listed = [_issue(1, parent_id=50)]
        redmine.add_parents(50)

        (row,) = await list_redmine_issues(fields=fields)

        assert row["parent"] == {"id": 50}
        assert redmine.lookups == []

    async def test_narrowed_fields_without_parent_or_the_flag(self, redmine):
        redmine.listed = [_issue(1, parent_id=50)]

        assert await list_redmine_issues(fields=["id"]) == [{"id": 1}]
        assert redmine.lookups == []

    async def test_the_flag_with_parent_named_in_fields(self, redmine):
        redmine.listed = [_issue(1, parent_id=50)]
        redmine.add_parents(50)

        rows = await list_redmine_issues(include_parent=True, fields=["id", "parent"])

        assert rows == [{"id": 1, "parent": _named(50)}]

    async def test_with_pagination_info(self, redmine):
        redmine.listed = [_issue(1, parent_id=50), _issue(2)]
        redmine.add_parents(50)

        result = await list_redmine_issues(
            include_parent=True, include_pagination_info=True, limit=1
        )

        assert [row["parent"] for row in result["issues"]] == [_named(50)]
        assert result["pagination"]["total"] == 2
        assert result["pagination"]["has_next"] is True

    async def test_a_redmine_that_ignores_issue_id(self, redmine):
        """One page only."""
        redmine.listed = [_issue(1, parent_id=50), _issue(2, parent_id=5000)]
        redmine.ignores_issue_id = True

        rows = await list_redmine_issues(include_parent=True)

        assert [row["parent"] for row in rows] == [_named(50), _unknown(5000)]
        assert len(redmine.lookups) == 1

    async def test_an_unrequested_row_does_not_fill_a_failed_parent(self, redmine):
        """A row from one batch must not answer for a parent in another."""
        parent_ids = list(range(1, 102))
        redmine.listed = [_issue(p + 2000, parent_id=p) for p in reversed(parent_ids)]
        redmine.ignores_issue_id = True
        redmine.failing = {1}

        rows = await list_redmine_issues(include_parent=True, limit=200)

        assert set(rows[-1]["parent"]) == {"id", "subject", "tracker", "error"}
        assert rows[-1]["parent"]["subject"] is None


class TestGet:
    async def test_off_by_default(self, redmine):
        redmine.listed = [_issue(1, parent_id=50)]
        redmine.add_parents(50)

        assert (await _get(1))["parent"] == {"id": 50}
        assert (await _get(1, fields=["parent"]))["parent"] == {"id": 50}
        assert set(await _get(1, fields=["id"])) == {"id", "description_sha256"}
        assert redmine.lookups == []
        assert redmine.other_calls == ["/issues/1.json"] * 3

    async def test_visible_parent(self, redmine):
        redmine.listed = [_issue(1, parent_id=50)]
        redmine.add_parents(50)
        redmine.closed = {50}

        result = await _get(1, include_parent=True)

        assert result["parent"] == _named(50)
        assert redmine.lookups == [
            {"issue_id": "50", "status_id": "*", "limit": 100, "offset": 0}
        ]
        assert redmine.other_calls == ["/issues/1.json"]

    async def test_invisible_parent(self, redmine):
        redmine.listed = [_issue(1, parent_id=50)]

        result = await _get(1, include_parent=True)

        assert result["parent"] == _unknown(50)
        assert redmine.other_calls == ["/issues/1.json"]

    async def test_failed_lookup(self, redmine):
        redmine.listed = [_issue(1, parent_id=50)]
        redmine.failing = {50}

        result = await _get(1, include_parent=True)

        assert result["subject"] == "Issue 1"
        assert result["parent"].pop("error")
        assert result["parent"] == _unknown(50)

    async def test_no_parent(self, redmine):
        redmine.listed = [_issue(1)]

        result = await _get(1, include_parent=True)

        assert result["parent"] is None
        assert redmine.lookups == []

    async def test_the_flag_adds_the_key_to_narrowed_fields(self, redmine):
        redmine.listed = [_issue(1, parent_id=50)]
        redmine.add_parents(50)

        result = await _get(1, include_parent=True, fields=["id"])

        assert set(result) == {"id", "parent", "description_sha256"}
        assert result["parent"] == _named(50)


class TestToolSchema:
    async def test_only_the_two_tools_take_the_flag(self):
        async with Client(_server.mcp) as client:
            listed = {tool.name: tool for tool in await client.list_tools()}

        for name in ("list_redmine_issues", "get_redmine_issue"):
            schema = listed[name].input_schema["properties"]["include_parent"]
            assert (schema["type"], schema["default"]) == ("boolean", False)
        search = listed["search_redmine_issues"].input_schema["properties"]
        assert "include_parent" not in search

    @pytest.mark.parametrize(
        "name, arguments",
        [("list_redmine_issues", {}), ("get_redmine_issue", {"issue_id": 1})],
    )
    async def test_called_through_mcp(self, redmine, name, arguments):
        redmine.listed = [_issue(1, parent_id=50)]
        redmine.add_parents(50)

        async with Client(_server.mcp) as client:
            result = await client.call_tool(name, {**arguments, "include_parent": True})

        payload = result.structured_content
        issue = payload["result"][0] if name == "list_redmine_issues" else payload
        assert issue["parent"] == _named(50)
