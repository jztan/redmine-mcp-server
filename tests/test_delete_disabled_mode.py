"""No-delete mode (REDMINE_MCP_DISABLE_DELETE).

Deletes are refused; reads, creates and updates still run. Read-only mode,
when also on, wins.
"""

import importlib
import os
import pkgutil
from unittest.mock import MagicMock, patch

import pytest

import redmine_mcp_server.tools as tools_pkg
from redmine_mcp_server._decorators import ACTION_SPECS, ActionMode, action_dispatch
from redmine_mcp_server._env import _is_delete_disabled

ON = {"REDMINE_MCP_DISABLE_DELETE": "true"}
BOTH = {"REDMINE_MCP_DISABLE_DELETE": "true", "REDMINE_MCP_READ_ONLY": "true"}

# Every manage_X tool whose delete action destroys a Redmine record.
DELETING_TOOLS = {
    "manage_contact",
    "manage_crm_note",
    "manage_deal",
    "manage_deal_category",
    "manage_issue_category",
    "manage_issue_relation",
    "manage_redmine_version",
    "manage_redmine_wiki_page",
}


class TestFlag:
    @pytest.mark.parametrize("value", ["true", "1", "yes", " TRUE "])
    def test_truthy_values_enable_it(self, value):
        with patch.dict(os.environ, {"REDMINE_MCP_DISABLE_DELETE": value}):
            assert _is_delete_disabled() is True

    @pytest.mark.parametrize("value", ["false", "0", ""])
    def test_falsy_values_do_not(self, value):
        with patch.dict(os.environ, {"REDMINE_MCP_DISABLE_DELETE": value}):
            assert _is_delete_disabled() is False

    def test_unset_does_not(self):
        with patch.dict(os.environ, {}, clear=True):
            assert _is_delete_disabled() is False


def _synthetic_tool(calls):
    @action_dispatch(
        {
            "list": ActionMode.READ,
            "update": ActionMode.WRITE,
            "delete": ActionMode.DELETE,
        }
    )
    def _synthetic_delete_probe_dispatch(action, **kwargs):
        async def handler(**kw):
            calls.append(action)
            return {"ok": action}

        return {"list": handler, "update": handler, "delete": handler}

    return _synthetic_delete_probe_dispatch


class TestDispatchGuard:
    @pytest.mark.asyncio
    async def test_delete_refused_without_calling_the_handler(self):
        calls = []
        tool = _synthetic_tool(calls)
        with (
            patch.dict(os.environ, ON),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
        ):
            result = await tool(action="delete")
        assert result["code"] == "DELETE_DISABLED"
        assert "REDMINE_MCP_DISABLE_DELETE" in result["error"]
        assert calls == []

    @pytest.mark.asyncio
    async def test_other_actions_still_run(self):
        calls = []
        tool = _synthetic_tool(calls)
        with (
            patch.dict(os.environ, ON),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
        ):
            assert await tool(action="update") == {"ok": "update"}
            assert await tool(action="list") == {"ok": "list"}
        assert calls == ["update", "list"]

    @pytest.mark.asyncio
    async def test_read_only_wins(self):
        calls = []
        tool = _synthetic_tool(calls)
        with patch.dict(os.environ, BOTH):
            result = await tool(action="delete")
        assert result["code"] == "READ_ONLY"
        assert calls == []

    @pytest.mark.asyncio
    async def test_delete_is_a_write_for_read_only_mode(self):
        calls = []
        tool = _synthetic_tool(calls)
        with patch.dict(os.environ, {"REDMINE_MCP_READ_ONLY": "true"}, clear=True):
            result = await tool(action="delete")
        assert result["code"] == "READ_ONLY"

    @pytest.mark.asyncio
    async def test_flag_off_deletes_run(self):
        calls = []
        tool = _synthetic_tool(calls)
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
        ):
            assert await tool(action="delete") == {"ok": "delete"}


@pytest.fixture(scope="module")
def _every_tool_module():
    for mod in pkgutil.iter_modules(tools_pkg.__path__):
        importlib.import_module(f"{tools_pkg.__name__}.{mod.name}")


@pytest.mark.usefixtures("_every_tool_module")
class TestRealToolSpecs:
    def test_every_delete_action_is_tagged_delete(self):
        """A new delete action tagged WRITE would slip past the guard."""
        for name, spec in ACTION_SPECS.items():
            if "delete" in spec:
                assert (
                    spec["delete"] is ActionMode.DELETE
                ), f"{name}: action 'delete' is not ActionMode.DELETE"

    def test_the_deleting_tools_are_the_ones_tagged(self):
        tagged = {
            name
            for name, spec in ACTION_SPECS.items()
            if ActionMode.DELETE in spec.values()
        }
        assert DELETING_TOOLS <= tagged

    def test_unlinking_actions_are_not_deletes(self):
        assert ACTION_SPECS["manage_issue_watcher"]["remove"] is ActionMode.WRITE
        assert ACTION_SPECS["manage_project_member"]["remove"] is ActionMode.WRITE
        spec = ACTION_SPECS["manage_contact"]
        assert spec["remove_from_project"] is ActionMode.WRITE


class TestRealManageTools:
    @pytest.mark.asyncio
    async def test_wiki_delete_refused_update_allowed(self):
        from redmine_mcp_server.tools.wiki import manage_redmine_wiki_page

        client = MagicMock()
        with (
            patch.dict(os.environ, ON),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
            patch(
                "redmine_mcp_server.tools.wiki._get_redmine_client",
                return_value=client,
            ),
        ):
            refused = await manage_redmine_wiki_page(
                action="delete", project_id="p", wiki_page_title="Page"
            )
            await manage_redmine_wiki_page(
                action="update", project_id="p", wiki_page_title="Page", text="x"
            )
        assert refused["code"] == "DELETE_DISABLED"
        client.wiki_page.delete.assert_not_called()
        client.wiki_page.update.assert_called_once()

    @pytest.mark.asyncio
    async def test_version_delete_refused(self):
        from redmine_mcp_server.tools.projects import manage_redmine_version

        client = MagicMock()
        with (
            patch.dict(os.environ, ON),
            patch(
                "redmine_mcp_server.tools.projects._get_redmine_client",
                return_value=client,
            ),
        ):
            refused = await manage_redmine_version(action="delete", version_id=3)
        assert refused["code"] == "DELETE_DISABLED"
        client.version.delete.assert_not_called()


class TestStandaloneDeleteTools:
    @pytest.mark.asyncio
    async def test_delete_issue_refused(self):
        from redmine_mcp_server.tools.issues import delete_redmine_issue

        client = MagicMock()
        with (
            patch.dict(os.environ, ON),
            patch(
                "redmine_mcp_server.tools.issues._get_redmine_client",
                return_value=client,
            ),
        ):
            result = await delete_redmine_issue(issue_id=5, confirm_delete=True)
        assert result["code"] == "DELETE_DISABLED"
        assert not client.mock_calls

    @pytest.mark.asyncio
    async def test_delete_news_refused(self):
        from redmine_mcp_server.tools.news import delete_redmine_news

        client = MagicMock()
        with (
            patch.dict(os.environ, ON),
            patch(
                "redmine_mcp_server.tools.news._get_redmine_client",
                return_value=client,
            ),
        ):
            result = await delete_redmine_news(news_id=5)
        assert result["code"] == "DELETE_DISABLED"
        assert not client.mock_calls

    @pytest.mark.asyncio
    async def test_delete_file_refused(self):
        from redmine_mcp_server.tools.files import delete_file

        client = MagicMock()
        with (
            patch.dict(os.environ, ON),
            patch(
                "redmine_mcp_server.tools.files._get_redmine_client",
                return_value=client,
            ),
        ):
            result = await delete_file(file_id=5)
        assert result["code"] == "DELETE_DISABLED"
        assert not client.mock_calls

    @pytest.mark.asyncio
    async def test_read_only_wins_on_standalone_tools(self):
        from redmine_mcp_server.tools.issues import delete_redmine_issue

        with patch.dict(os.environ, BOTH):
            result = await delete_redmine_issue(issue_id=5, confirm_delete=True)
        assert result["code"] == "READ_ONLY"


class TestBlankNoteEdit:
    """Redmine destroys a note-only journal whose text is cleared."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("notes", ["", "   \n\t"])
    async def test_blanking_a_note_is_refused(self, notes):
        from redmine_mcp_server.tools.issues import manage_issue_note

        client = MagicMock()
        with (
            patch.dict(os.environ, ON),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
            patch(
                "redmine_mcp_server.tools.issues._get_redmine_client",
                return_value=client,
            ),
        ):
            result = await manage_issue_note(action="edit", journal_id=9, notes=notes)
        assert result["code"] == "DELETE_DISABLED"
        assert not client.mock_calls

    @pytest.mark.asyncio
    async def test_a_patch_that_empties_the_note_is_refused(self):
        from redmine_mcp_server.tools.issues import manage_issue_note

        journal = MagicMock(id=9, notes="old text")
        issue = MagicMock()
        issue.journals = [journal]
        client = MagicMock()
        client.issue.get.return_value = issue
        with (
            patch.dict(os.environ, ON),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
            patch(
                "redmine_mcp_server.tools.issues._get_redmine_client",
                return_value=client,
            ),
            patch(
                "redmine_mcp_server.tools.issues._included_resources",
                return_value=[journal],
            ),
        ):
            result = await manage_issue_note(
                action="edit",
                journal_id=9,
                issue_id=1,
                notes_edits=[{"find": "old text", "replace": ""}],
            )
        assert result.get("code") == "DELETE_DISABLED", result
        client.engine.request.assert_not_called()
        client.journal.update.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_real_edit_still_saves(self):
        from redmine_mcp_server.tools.issues import manage_issue_note

        client = MagicMock()
        with (
            patch.dict(os.environ, ON),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
            patch(
                "redmine_mcp_server.tools.issues._get_redmine_client",
                return_value=client,
            ),
        ):
            result = await manage_issue_note(
                action="edit", journal_id=9, notes="new text"
            )
        assert "code" not in result, result
        assert client.mock_calls

    @pytest.mark.asyncio
    async def test_blanking_allowed_when_flag_off(self):
        from redmine_mcp_server.tools.issues import manage_issue_note

        client = MagicMock()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("redmine_mcp_server._decorators._ensure_cleanup_started"),
            patch(
                "redmine_mcp_server.tools.issues._get_redmine_client",
                return_value=client,
            ),
        ):
            result = await manage_issue_note(action="edit", journal_id=9, notes="")
        assert result.get("code") != "DELETE_DISABLED"


# --- payloads that delete through an update ---------------------------------

from fastmcp import Client, FastMCP  # noqa: E402

from redmine_mcp_server._delete_guard_middleware import (  # noqa: E402
    DeleteGuardMiddleware,
    destructive_keys,
)


class TestDestructiveKeys:
    def test_deleted_attachment_ids(self):
        assert destructive_keys({"fields": {"deleted_attachment_ids": [4]}}) == [
            "fields.deleted_attachment_ids"
        ]

    def test_empty_deleted_attachment_ids_is_harmless(self):
        assert destructive_keys({"fields": {"deleted_attachment_ids": []}}) == []

    @pytest.mark.parametrize("flag", [True, 1, "1", "true", "yes"])
    def test_nested_destroy(self, flag):
        args = {"fields": {"checklists_attributes": [{"id": 3, "_destroy": flag}]}}
        assert destructive_keys(args) == ["fields.checklists_attributes[0]._destroy"]

    @pytest.mark.parametrize("flag", [False, 0, "0", "false", "", None])
    def test_destroy_off_is_harmless(self, flag):
        assert destructive_keys({"fields": {"a": {"_destroy": flag}}}) == []

    def test_json_string_payload_is_parsed(self):
        args = {"fields": '{"address_attributes": {"_destroy": "1"}}'}
        assert destructive_keys(args) == ["fields.address_attributes._destroy"]

    def test_text_is_never_parsed(self):
        """A description that quotes such JSON is content, not a request."""
        args = {"description": '{"deleted_attachment_ids": [1]}', "notes": "_destroy"}
        assert destructive_keys(args) == []

    def test_ordinary_update(self):
        assert destructive_keys({"fields": {"subject": "x", "status_id": 2}}) == []


def _guarded_app(calls):
    app = FastMCP("t")

    @app.tool()
    def update_thing(fields: dict) -> dict:
        calls.append(fields)
        return {"ok": True}

    app.add_middleware(DeleteGuardMiddleware())
    return app


class TestDeleteGuardMiddleware:
    @pytest.mark.asyncio
    async def test_refused_when_on(self):
        calls = []
        with patch.dict(os.environ, ON):
            async with Client(_guarded_app(calls)) as c:
                r = await c.call_tool(
                    "update_thing",
                    {"fields": {"deleted_attachment_ids": [4]}},
                    raise_on_error=False,
                )
        payload = r.structured_content
        assert payload["code"] == "DELETE_DISABLED"
        assert "fields.deleted_attachment_ids" in payload["hint"]
        assert calls == []

    @pytest.mark.asyncio
    async def test_passes_when_off(self):
        calls = []
        with patch.dict(os.environ, {}, clear=True):
            async with Client(_guarded_app(calls)) as c:
                await c.call_tool(
                    "update_thing", {"fields": {"deleted_attachment_ids": [4]}}
                )
        assert calls == [{"deleted_attachment_ids": [4]}]

    @pytest.mark.asyncio
    async def test_ordinary_call_passes_when_on(self):
        calls = []
        with patch.dict(os.environ, ON):
            async with Client(_guarded_app(calls)) as c:
                await c.call_tool("update_thing", {"fields": {"subject": "x"}})
        assert calls == [{"subject": "x"}]

    @pytest.mark.asyncio
    async def test_read_only_wins(self):
        """With both on, the tool's own READ_ONLY refusal is what the caller sees."""
        calls = []
        with patch.dict(os.environ, BOTH):
            async with Client(_guarded_app(calls)) as c:
                await c.call_tool(
                    "update_thing", {"fields": {"deleted_attachment_ids": [4]}}
                )
        assert calls == [{"deleted_attachment_ids": [4]}]

    def test_registered_on_the_real_server(self):
        from redmine_mcp_server import main

        assert any(isinstance(m, DeleteGuardMiddleware) for m in main.mcp.middleware)
