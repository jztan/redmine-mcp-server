"""Unit tests for RedmineUP Agile plugin support."""

import json
import os
import sys

import pytest
from unittest.mock import Mock, call, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redminelib.exceptions import (  # noqa: E402
    AuthError,
    ForbiddenError,
    ResourceNotFoundError,
)

from redmine_mcp_server._env import _is_agile_enabled  # noqa: E402
from redmine_mcp_server.tools.issues import (  # noqa: E402
    _apply_agile_data,
    _fetch_agile_data,
    _apply_agile_story_points,
    get_redmine_issue,
    update_redmine_issue,
)


def _make_minimal_issue(issue_id: int = 1) -> Mock:
    """Create a minimal mock issue object accepted by _issue_to_dict."""
    issue = Mock()
    issue.id = issue_id
    issue.subject = "Test Issue"
    issue.description = "desc"
    issue.project = None
    issue.status = None
    issue.priority = None
    issue.author = None
    issue.assigned_to = None
    issue.created_on = None
    issue.updated_on = None
    # Prevent _journals_to_list / _attachments_to_list from crashing
    issue.journals = []
    issue.attachments = []
    return issue


class TestIsAgileEnabled:
    def test_false_by_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("REDMINE_AGILE_ENABLED", None)
            assert _is_agile_enabled() is False

    def test_true_when_env_set(self):
        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            assert _is_agile_enabled() is True

    def test_false_when_env_set_to_false(self):
        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "false"}):
            assert _is_agile_enabled() is False


class TestFetchAgileData:
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_returns_mapped_fields(self, mock_redmine):
        mock_redmine.engine.request.return_value = {
            "agile_data": {
                "story_points": 8,
                "agile_sprint_id": 3,
                "position": 2,
            }
        }

        result = _fetch_agile_data(42)

        assert result == {
            "story_points": 8,
            "agile_sprint_id": 3,
            "agile_position": 2,
        }
        mock_redmine.engine.request.assert_called_once_with(
            "get", "http://localhost:3000/issues/42/agile_data.json"
        )

    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_handles_null_fields(self, mock_redmine):
        mock_redmine.engine.request.return_value = {
            "agile_data": {
                "story_points": None,
                "agile_sprint_id": None,
                "position": None,
            }
        }

        result = _fetch_agile_data(1)

        assert result == {
            "story_points": None,
            "agile_sprint_id": None,
            "agile_position": None,
        }


GET_URL = "http://localhost:3000/issues/42/agile_data.json"
PUT_URL = "http://localhost:3000/issues/42.json"
PUT_HEADERS = {"Content-Type": "application/json"}


def _put_call(attrs, url=PUT_URL):
    return call(
        "put",
        url,
        headers=PUT_HEADERS,
        data=json.dumps({"issue": {"agile_data_attributes": attrs}}),
    )


class TestApplyAgileStoryPoints:
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_updates_story_points_in_place(self, mock_redmine):
        # Reads the current row first, then writes it back with the id and the
        # untouched fields carried forward so only story_points changes.
        mock_redmine.engine.request.side_effect = [
            {
                "agile_data": {
                    "id": 9,
                    "story_points": 3,
                    "agile_sprint_id": 2,
                    "position": 5,
                }
            },
            Mock(),
        ]

        _apply_agile_story_points(42, 8)

        assert mock_redmine.engine.request.call_args_list == [
            call("get", GET_URL),
            _put_call(
                {
                    "id": 9,
                    "story_points": 8,
                    "agile_sprint_id": 2,
                    "position": 5,
                }
            ),
        ]

    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_allows_null_to_clear_story_points(self, mock_redmine):
        mock_redmine.engine.request.side_effect = [
            {"agile_data": {"id": 9, "story_points": 3}},
            Mock(),
        ]

        _apply_agile_story_points(42, None)

        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {"id": 9, "story_points": None}
        )


class TestApplyAgileData:
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_updates_in_place_preserving_other_fields(self, mock_redmine):
        # Regression for the accepts_nested_attributes_for footgun: setting only
        # the sprint must not null story_points/position. The row id and existing
        # values are carried forward in the PUT.
        mock_redmine.engine.request.side_effect = [
            {
                "agile_data": {
                    "id": 7,
                    "story_points": 5,
                    "agile_sprint_id": 2,
                    "position": 9,
                }
            },
            Mock(),
        ]

        _apply_agile_data(42, {"agile_sprint_id": 117})

        assert mock_redmine.engine.request.call_args_list == [
            call("get", GET_URL),
            _put_call(
                {
                    "id": 7,
                    "story_points": 5,
                    "agile_sprint_id": 117,
                    "position": 9,
                }
            ),
        ]

    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_creates_when_no_existing_row(self, mock_redmine):
        # No agile_data yet: nothing to carry forward, no id, plain create.
        mock_redmine.engine.request.side_effect = [
            {"agile_data": {}},
            Mock(),
        ]

        _apply_agile_data(42, {"agile_sprint_id": 3})

        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {"agile_sprint_id": 3}
        )

    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_missing_row_falls_back_to_requested_only(self, mock_redmine):
        # A 404 means there is no agile_data row (or the endpoint is absent), so
        # there is nothing to preserve: still write the requested change.
        mock_redmine.engine.request.side_effect = [
            ResourceNotFoundError,
            Mock(),
        ]

        _apply_agile_data(42, {"agile_sprint_id": 3})

        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {"agile_sprint_id": 3}
        )

    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    def test_read_failure_other_than_missing_row_aborts_the_write(self, mock_redmine):
        # An id-less PUT replaces the row and nulls the fields it omits. If the
        # read failed for any reason other than "no row", we do not know what we
        # would be destroying, so the write must not proceed.
        mock_redmine.engine.request.side_effect = [AuthError, Mock()]

        with pytest.raises(AuthError):
            _apply_agile_data(42, {"agile_sprint_id": 3})

        assert mock_redmine.engine.request.call_count == 1


class TestGetRedmineIssueAgile:

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_merges_agile_fields_when_enabled(self, mock_redmine):
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.return_value = {
            "agile_data": {
                "story_points": 5,
                "agile_sprint_id": 2,
                "position": 1,
            }
        }

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await get_redmine_issue(1)

        assert result["story_points"] == 5
        assert result["agile_sprint_id"] == 2
        assert result["agile_position"] == 1
        mock_redmine.engine.request.assert_called_once_with(
            "get", "http://localhost:3000/issues/1/agile_data.json"
        )

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.redmine")
    async def test_no_agile_fields_when_disabled(self, mock_redmine):
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "false"}):
            result = await get_redmine_issue(1)

        assert "story_points" not in result
        assert "agile_sprint_id" not in result
        assert "agile_position" not in result
        mock_redmine.engine.request.assert_not_called()

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_omits_agile_on_any_exception_and_logs_it(self, mock_redmine, caplog):
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.side_effect = ForbiddenError()

        with (
            patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}),
            caplog.at_level("WARNING"),
        ):
            result = await get_redmine_issue(1)

        assert "error" not in result
        assert result["id"] == 1
        assert "story_points" not in result
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert any(
            "agile data for issue 1" in r.getMessage()
            and "ForbiddenError" in r.getMessage()
            for r in warnings
        )

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_a_missing_agile_record_is_not_a_warning(self, mock_redmine, caplog):
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.side_effect = ResourceNotFoundError()

        with (
            patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}),
            caplog.at_level("DEBUG"),
        ):
            result = await get_redmine_issue(1)

        assert "story_points" not in result
        assert not [
            r
            for r in caplog.records
            if r.levelname == "WARNING" and "agile" in r.getMessage()
        ]


GET1 = "http://localhost:3000/issues/1/agile_data.json"
PUT1 = "http://localhost:3000/issues/1.json"


def _current(**fields):
    """Build a mocked GET agile_data.json response body."""
    return {"agile_data": fields}


class TestUpdateRedmineIssueAgile:

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_extracts_story_points_and_calls_agile_endpoint(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        # Per agile write: read current row, PUT in place, then echo-read.
        mock_redmine.engine.request.side_effect = [
            _current(id=9, story_points=3, agile_sprint_id=2, position=5),
            Mock(),
            _current(story_points=8, agile_sprint_id=2, position=5),
        ]

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await update_redmine_issue(
                1, {"subject": "New", "story_points": 8}
            )

        # story_points must NOT be passed to issue.update
        mock_redmine.issue.update.assert_called_once_with(1, subject="New")
        assert mock_redmine.engine.request.call_args_list == [
            call("get", GET1),
            _put_call(
                {
                    "id": 9,
                    "story_points": 8,
                    "agile_sprint_id": 2,
                    "position": 5,
                },
                url=PUT1,
            ),
            call("get", GET1),
        ]
        assert result["id"] == 1
        # Response is augmented with the read-back agile state.
        assert result["story_points"] == 8

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_null_story_points_clears_field(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.side_effect = [
            _current(id=9, story_points=3),
            Mock(),
            _current(story_points=None, agile_sprint_id=None, position=None),
        ]

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            await update_redmine_issue(1, {"story_points": None})

        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {"id": 9, "story_points": None}, url=PUT1
        )

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_sets_sprint_via_nested_agile_data_attributes(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.side_effect = [
            _current(id=9, story_points=5, agile_sprint_id=2, position=1),
            Mock(),
            _current(story_points=5, agile_sprint_id=117, position=1),
        ]

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await update_redmine_issue(
                1, {"agile_data_attributes": {"agile_sprint_id": 117}}
            )

        # No standard fields left, so the core update is skipped entirely.
        mock_redmine.issue.update.assert_not_called()
        # Sprint written in place — story_points/position carried forward (not nulled).
        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {
                "id": 9,
                "story_points": 5,
                "agile_sprint_id": 117,
                "position": 1,
            },
            url=PUT1,
        )
        assert result["agile_sprint_id"] == 117
        assert result["story_points"] == 5

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_sets_sprint_via_top_level_key(self, mock_redmine):
        # Maintainer feedback: a top-level agile_sprint_id must be honored too, not
        # left to fall through to custom-field resolution.
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.side_effect = [
            _current(id=9, story_points=5, agile_sprint_id=2, position=1),
            Mock(),
            _current(story_points=5, agile_sprint_id=117, position=1),
        ]

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await update_redmine_issue(1, {"agile_sprint_id": 117})

        mock_redmine.issue.update.assert_not_called()
        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {
                "id": 9,
                "story_points": 5,
                "agile_sprint_id": 117,
                "position": 1,
            },
            url=PUT1,
        )
        assert result["agile_sprint_id"] == 117

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_removes_from_sprint_with_zero(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.side_effect = [
            _current(id=9, story_points=5, agile_sprint_id=2, position=1),
            Mock(),
            _current(story_points=5, agile_sprint_id=None, position=1),
        ]

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            await update_redmine_issue(
                1, {"agile_data_attributes": {"agile_sprint_id": 0}}
            )

        # agile_sprint_id=0 must still trigger the write (explicit key presence),
        # and other fields are preserved.
        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {
                "id": 9,
                "story_points": 5,
                "agile_sprint_id": 0,
                "position": 1,
            },
            url=PUT1,
        )

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_combines_standard_fields_and_sprint(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)
        mock_redmine.engine.request.side_effect = [
            _current(id=9, story_points=5, agile_sprint_id=2, position=1),
            Mock(),
            _current(story_points=5, agile_sprint_id=117, position=1),
        ]

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            await update_redmine_issue(
                1,
                {
                    "status_id": 20,
                    "agile_data_attributes": {"agile_sprint_id": 117},
                },
            )

        # Standard fields go through issue.update; agile_data_attributes does not.
        mock_redmine.issue.update.assert_called_once_with(1, status_id=20)
        assert mock_redmine.engine.request.call_args_list[1] == _put_call(
            {
                "id": 9,
                "story_points": 5,
                "agile_sprint_id": 117,
                "position": 1,
            },
            url=PUT1,
        )

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.redmine")
    async def test_sprint_dropped_when_agile_disabled(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "false"}):
            result = await update_redmine_issue(
                1,
                {
                    "subject": "X",
                    "agile_sprint_id": 117,
                    "agile_data_attributes": {"agile_sprint_id": 5},
                },
            )

        # Neither the top-level nor the nested agile key may reach issue.update as
        # a custom field...
        mock_redmine.issue.update.assert_called_once_with(1, subject="X")
        # ...and no agile HTTP call is made.
        mock_redmine.engine.request.assert_not_called()
        assert result["id"] == 1

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.redmine")
    async def test_rejects_unrecognized_agile_data_attributes_key(self, mock_redmine):
        # Silently dropping a near-miss key reproduces the bug #193 was about:
        # a success response for a write that never happened.
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await update_redmine_issue(
                1, {"agile_data_attributes": {"sprint_id": 9}}
            )

        assert "sprint_id" in result["error"]
        mock_redmine.issue.update.assert_not_called()
        mock_redmine.engine.request.assert_not_called()

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.redmine")
    async def test_rejects_non_dict_agile_data_attributes(self, mock_redmine):
        # Some clients stringify nested objects; that must not vanish silently.
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await update_redmine_issue(
                1, {"agile_data_attributes": '{"agile_sprint_id": 9}'}
            )

        assert "agile_data_attributes" in result["error"]
        mock_redmine.issue.update.assert_not_called()
        mock_redmine.engine.request.assert_not_called()

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.redmine")
    async def test_story_points_silently_dropped_when_disabled(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "false"}):
            result = await update_redmine_issue(1, {"subject": "X", "story_points": 5})

        # story_points must NOT reach issue.update
        mock_redmine.issue.update.assert_called_once_with(1, subject="X")
        # No agile HTTP call
        mock_redmine.engine.request.assert_not_called()
        assert result["id"] == 1

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.redmine")
    async def test_no_agile_call_when_story_points_absent(self, mock_redmine):
        mock_redmine.issue.update.return_value = True
        mock_redmine.issue.get.return_value = _make_minimal_issue(1)

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await update_redmine_issue(1, {"subject": "Only subject"})

        mock_redmine.engine.request.assert_not_called()
        assert result["id"] == 1

    @pytest.mark.asyncio
    @patch("redmine_mcp_server._client.REDMINE_URL", "http://localhost:3000")
    @patch("redmine_mcp_server._client.redmine")
    async def test_returns_error_when_agile_call_fails_after_standard_update(
        self, mock_redmine
    ):
        from redminelib.exceptions import ValidationError

        mock_redmine.issue.update.return_value = True
        mock_redmine.engine.request.side_effect = ValidationError("invalid")

        with patch.dict(os.environ, {"REDMINE_AGILE_ENABLED": "true"}):
            result = await update_redmine_issue(1, {"story_points": -1})

        assert "error" in result
        # story_points is the only field — standard update is skipped entirely
        mock_redmine.issue.update.assert_not_called()
        # Never reaches issue.get — error returned before that
        mock_redmine.issue.get.assert_not_called()
