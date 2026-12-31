"""Tests for top-level time_entry support on update_redmine_issue."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from redminelib.exceptions import ValidationError
from redminelib.resources import Issue

from redmine_mcp_server.oauth_scopes import TOOL_SCOPES, required_scopes_for_call
from redmine_mcp_server.tools.issues import update_redmine_issue


def _journal(jid, notes="", user_id=1, details=None):
    return SimpleNamespace(
        id=jid,
        notes=notes,
        user=SimpleNamespace(id=user_id, name=f"User {user_id}"),
        created_on="2026-12-01T10:00:00Z",
        private_notes=False,
        details=details or [],
    )


def _issue(issue_id=7, project_id=10, status_id=3, journals=None, spent_hours=None):
    payload = {
        "id": issue_id,
        "project": {"id": project_id, "name": "Demo"},
        "status": {"id": status_id, "name": "Resolved"},
        "subject": "Test issue",
        "description": "desc",
    }
    if journals is not None:
        payload["journals"] = journals
    if spent_hours is not None:
        payload["spent_hours"] = spent_hours
    return SimpleNamespace(
        id=issue_id,
        project=SimpleNamespace(id=project_id, name="Demo"),
        status=SimpleNamespace(id=status_id, name="Resolved"),
        subject="Test issue",
        description="desc",
        journals=journals or [],
        attachments=[],
        raw=lambda: payload,
    )


@pytest.fixture
def mock_redmine():
    with patch("redmine_mcp_server._client.redmine") as mock:
        mock.url = "https://redmine.example.com/"
        mock.issue.resource_class = Issue
        mock.issue.get.return_value = _issue()
        mock.user.get.return_value = SimpleNamespace(id=1)
        yield mock


@pytest.mark.unit
@pytest.mark.asyncio
async def test_without_time_entry_uses_issue_update(mock_redmine):
    res = await update_redmine_issue(7, {"status_id": 3, "notes": "done"})
    assert "error" not in res
    mock_redmine.issue.update.assert_called_once_with(7, status_id=3, notes="done")
    mock_redmine.engine.request.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_with_time_entry_sends_top_level_payload(mock_redmine):
    mock_redmine.issue.get.side_effect = [
        _issue(spent_hours=1.0),
        _issue(spent_hours=1.5),
    ]
    res = await update_redmine_issue(
        7,
        {"status_id": 3, "notes": "Fixed", "private_notes": False},
        time_entry={
            "hours": 0.5,
            "activity_id": 9,
            "comments": "Fix",
            "custom_fields": [{"id": 12, "value": "Billable"}],
        },
    )
    assert "error" not in res
    assert "unapplied_fields" not in res
    assert "unverified_fields" not in res
    mock_redmine.issue.update.assert_not_called()
    mock_redmine.engine.request.assert_called_once_with(
        "put",
        "https://redmine.example.com/issues/7.json",
        data={
            "issue": {"status_id": 3, "notes": "Fixed", "private_notes": False},
            "time_entry": {
                "hours": 0.5,
                "activity_id": 9,
                "comments": "Fix",
                "custom_fields": [{"id": 12, "value": "Billable"}],
            },
        },
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_real_bulk_decode_with_uploads_and_aliases(mock_redmine):
    mock_redmine.issue.get.side_effect = [
        _issue(spent_hours=0.0),
        _issue(spent_hours=0.5),
    ]
    upload_desc = [
        {"token": "tok-1", "filename": "a.txt", "content_type": "text/plain"}
    ]
    assert Issue.bulk_decode(
        {"version_id": 4, "assigned_to_id": 0}, mock_redmine.issue
    ) == {
        "fixed_version_id": 4,
        "assigned_to_id": "",
    }
    with patch(
        "redmine_mcp_server.tools.issues._build_upload_descriptors",
        return_value=(upload_desc, None),
    ):
        res = await update_redmine_issue(
            7,
            {"assigned_to_id": 0, "fixed_version_id": 4, "notes": "see file"},
            uploads=[{"content_base64": "YWJj", "filename": "a.txt"}],
            time_entry={"hours": 0.5, "activity_id": 9},
        )
    assert "error" not in res
    assert "time_entry" not in res.get("unapplied_fields", [])
    assert "unverified_fields" not in res
    mock_redmine.issue.update.assert_not_called()
    mock_redmine.engine.request.assert_called_once_with(
        "put",
        "https://redmine.example.com/issues/7.json",
        data={
            "issue": {
                "assigned_to_id": "",
                "fixed_version_id": 4,
                "notes": "see file",
                "uploads": upload_desc,
            },
            "time_entry": {"hours": 0.5, "activity_id": 9},
        },
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_empty_fields_with_time_entry_still_writes(mock_redmine):
    mock_redmine.issue.get.side_effect = [
        _issue(spent_hours=0.0),
        _issue(spent_hours=0.25),
    ]
    res = await update_redmine_issue(
        7,
        {},
        time_entry={"hours": 0.25, "activity_id": 9, "spent_on": "2026-12-31"},
    )
    assert "error" not in res
    assert "unapplied_fields" not in res
    assert "unverified_fields" not in res
    mock_redmine.issue.update.assert_not_called()
    mock_redmine.engine.request.assert_called_once_with(
        "put",
        "https://redmine.example.com/issues/7.json",
        data={
            "issue": {},
            "time_entry": {"hours": 0.25, "activity_id": 9, "spent_on": "2026-12-31"},
        },
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_with_last_seen_journal_id_matching_and_stale(
    mock_redmine, monkeypatch
):
    monkeypatch.delenv("REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID", raising=False)
    mock_redmine.issue.get.side_effect = [
        _issue(journals=[_journal(10, "old")], spent_hours=1.0),
        _issue(journals=[_journal(10, "old"), _journal(11, "mine")], spent_hours=1.5),
    ]
    ok_res = await update_redmine_issue(
        7,
        {"notes": "mine"},
        last_seen_journal_id=10,
        time_entry={"hours": 0.5, "activity_id": 9},
    )
    assert "error" not in ok_res
    assert "unapplied_fields" not in ok_res
    assert "unverified_fields" not in ok_res
    assert ok_res["journal_id"] == 11
    mock_redmine.engine.request.assert_called_once()

    mock_redmine.engine.request.reset_mock()
    mock_redmine.issue.get.side_effect = None
    mock_redmine.issue.get.return_value = _issue(
        journals=[_journal(10, "old"), _journal(12, "new")]
    )
    stale_res = await update_redmine_issue(
        7,
        {"notes": "mine"},
        last_seen_journal_id=10,
        time_entry={"hours": 0.5, "activity_id": 9},
    )
    assert stale_res["code"] == "STALE_JOURNAL"
    mock_redmine.engine.request.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_inside_fields_is_rejected(mock_redmine):
    res = await update_redmine_issue(7, {"time_entry": {"hours": 1}})
    assert "error" in res
    assert "dedicated 'time_entry' parameter" in res["error"]
    mock_redmine.issue.update.assert_not_called()
    mock_redmine.engine.request.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_time_entry",
    [
        "invalid",
        {},
        {"activity_id": 9},
        {"hours": 0},
        {"hours": -1.5},
        {"hours": float("nan")},
        {"hours": float("inf")},
        {"hours": True},
        {"hours": "1.0"},
        {"hours": 1.0, "activity_id": 0},
        {"hours": 1.0, "activity_id": -2},
        {"hours": 1.0, "activity_id": "9"},
        {"hours": 1.0, "activity_id": True},
        {"hours": 1.0, "comments": 123},
        {"hours": 1.0, "spent_on": "31-12-2026"},
        {"hours": 1.0, "spent_on": "2026-12-31\n"},
        {"hours": 1.0, "spent_on": "2026-02-30"},
        {"hours": 1.0, "custom_fields": "not-a-list"},
        {"hours": 1.0, "custom_fields": ["x"]},
        {"hours": 1.0, "custom_fields": [{}]},
        {"hours": 1.0, "custom_fields": [{"id": 0, "value": "x"}]},
        {"hours": 1.0, "custom_fields": [{"id": True, "value": "x"}]},
        {"hours": 1.0, "custom_fields": [{"id": 1}]},
        {"hours": 1.0, "custom_fields": [{"id": 1, "value": "x", "extra": 1}]},
        {"hours": 1.0, "unknown_key": "x"},
        {"hours": 1.0, 123: "non-string-key"},
    ],
)
async def test_invalid_time_entry_rejected_before_api_call(
    mock_redmine, bad_time_entry
):
    res = await update_redmine_issue(7, {"status_id": 3}, time_entry=bad_time_entry)
    assert "error" in res
    mock_redmine.issue.get.assert_not_called()
    mock_redmine.issue.update.assert_not_called()
    mock_redmine.engine.request.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_autofill_retry_preserves_time_entry(mock_redmine, monkeypatch):
    monkeypatch.setenv("REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS", "true")
    mock_redmine.issue.get.side_effect = [
        _issue(spent_hours=1.0),
        _issue(spent_hours=1.5),
    ]
    mock_redmine.engine.request.side_effect = [
        ValidationError("Department cannot be blank"),
        None,
    ]
    with patch(
        "redmine_mcp_server.tools.issues._augment_fields_with_required_custom_fields",
        return_value={"status_id": 3, "custom_fields": [{"id": 5, "value": "Ops"}]},
    ):
        res = await update_redmine_issue(
            7,
            {"status_id": 3},
            time_entry={"hours": 0.5, "activity_id": 9},
        )
    assert "error" not in res
    assert "unapplied_fields" not in res
    assert "unverified_fields" not in res
    assert mock_redmine.engine.request.call_count == 2
    retry_call = mock_redmine.engine.request.call_args_list[1]
    assert retry_call.kwargs["data"]["time_entry"] == {"hours": 0.5, "activity_id": 9}
    assert retry_call.kwargs["data"]["issue"]["custom_fields"] == [
        {"id": 5, "value": "Ops"}
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_discarded_reported_in_unapplied_fields(mock_redmine):
    mock_redmine.issue.get.side_effect = [
        _issue(status_id=1, spent_hours=1.0),
        _issue(status_id=3, spent_hours=1.0),
    ]
    res = await update_redmine_issue(
        7,
        {"status_id": 3},
        time_entry={"hours": 0.5, "activity_id": 9},
    )
    assert "error" not in res
    assert res["status"]["id"] == 3
    assert res["unapplied_fields"] == ["time_entry"]
    assert "unverified_fields" not in res


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_without_spent_hours_reported_in_unverified_fields(
    mock_redmine,
):
    mock_redmine.issue.get.side_effect = [_issue(), _issue()]
    res = await update_redmine_issue(
        7,
        {"status_id": 3},
        time_entry={"hours": 0.5, "activity_id": 9},
    )
    assert "error" not in res
    assert res["unverified_fields"] == ["time_entry"]
    assert "unapplied_fields" not in res


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_spent_hours_single_precision_tolerance(mock_redmine):
    mock_redmine.issue.get.side_effect = [
        _issue(spent_hours=0.0),
        _issue(spent_hours=2.2999999523),
    ]
    res = await update_redmine_issue(
        7,
        {"status_id": 3},
        time_entry={"hours": 2.3, "activity_id": 9},
    )
    assert "error" not in res
    assert "unapplied_fields" not in res
    assert "unverified_fields" not in res


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_log_time_invalid_adds_activity_hint(mock_redmine):
    mock_redmine.issue.get.return_value = _issue(spent_hours=0.0)
    mock_redmine.engine.request.side_effect = ValidationError("Log time is invalid")
    res = await update_redmine_issue(
        7,
        {"status_id": 3},
        time_entry={"hours": 0.5},
    )
    assert "error" in res
    assert "activity_id" in res["hint"]
    assert "list_time_entry_activities" in res["hint"]
    assert "missing_required_fields" not in res


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_log_time_invalid_mixed_with_custom_field_keeps_both_hints(
    mock_redmine,
):
    mock_redmine.issue.get.return_value = _issue(spent_hours=0.0)
    mock_redmine.engine.request.side_effect = ValidationError(
        "Department cannot be blank, Log time is invalid"
    )
    res = await update_redmine_issue(
        7,
        {"status_id": 3},
        time_entry={"hours": 0.5},
    )
    assert "error" in res
    assert res["missing_required_fields"] == ["Department"]
    assert "activity_id" in res["hint"]
    assert "list_time_entry_activities" in res["hint"]
    assert "Custom-looking fields" in res["hint"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_time_entry_log_time_invalid_with_autofill_enabled_skips_autofill(
    mock_redmine, monkeypatch
):
    monkeypatch.setenv("REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS", "true")
    mock_redmine.issue.get.return_value = _issue(spent_hours=0.0)
    mock_redmine.engine.request.side_effect = ValidationError("Log time is invalid")
    with patch(
        "redmine_mcp_server.tools.issues._augment_fields_with_required_custom_fields"
    ) as mock_augment:
        res = await update_redmine_issue(
            7,
            {"status_id": 3},
            time_entry={"hours": 0.5},
        )
    assert "error" in res
    assert "activity_id" in res["hint"]
    assert "list_time_entry_activities" in res["hint"]
    assert mock_redmine.engine.request.call_count == 1
    mock_augment.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_log_time_invalid_without_time_entry_does_not_add_activity_hint(
    mock_redmine,
):
    mock_redmine.issue.update.side_effect = ValidationError("Log time is invalid")
    res = await update_redmine_issue(7, {"status_id": 3})
    assert "error" in res
    assert "list_time_entry_activities" not in res.get("hint", "")


@pytest.mark.unit
def test_oauth_scopes_include_log_time_with_time_entry():
    entry = TOOL_SCOPES["update_redmine_issue"]
    assert required_scopes_for_call(
        "update_redmine_issue",
        entry,
        {"issue_id": 7, "fields": {"status_id": 3}},
    ) == frozenset({"edit_issues"})
    assert required_scopes_for_call(
        "update_redmine_issue",
        entry,
        {
            "issue_id": 7,
            "fields": {"status_id": 3},
            "time_entry": {"hours": 0.5, "activity_id": 9},
        },
    ) == frozenset({"edit_issues", "log_time"})
    assert required_scopes_for_call(
        "update_redmine_issue",
        entry,
        {
            "issue_id": 7,
            "fields": {"notes": "Resolved"},
            "time_entry": {"hours": 0.5},
        },
    ) == frozenset({"add_issue_notes", "log_time"})
    assert required_scopes_for_call(
        "update_redmine_issue",
        entry,
        {
            "issue_id": 7,
            "fields": {"notes": "Internal", "private_notes": True},
            "time_entry": {"hours": 0.5},
        },
    ) == frozenset({"add_issue_notes", "set_notes_private", "log_time"})
    assert required_scopes_for_call(
        "update_redmine_issue",
        entry,
        {
            "issue_id": 7,
            "fields": {"status_id": 3, "private_notes": True},
            "time_entry": {"hours": 0.5},
        },
    ) == frozenset({"edit_issues", "set_notes_private", "log_time"})
    assert required_scopes_for_call(
        "update_redmine_issue",
        entry,
        {
            "issue_id": 7,
            "fields": {},
            "time_entry": {"hours": 0.5},
        },
    ) == frozenset({"edit_issues", "log_time"})
    assert required_scopes_for_call(
        "update_redmine_issue",
        entry,
        {
            "issue_id": 7,
            "fields": {"notes": "x"},
            "time_entry": {},
        },
    ) == frozenset({"add_issue_notes"})
