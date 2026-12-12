"""Tests for OAuth per-tool scope enforcement (#185)."""

import json
from types import SimpleNamespace

import pytest
from fastmcp import Client, FastMCP

import redmine_mcp_server._scope_middleware as scope_mw
from redmine_mcp_server._env import _is_scope_enforcement_enabled
from redmine_mcp_server._scope_middleware import (
    ScopeEnforcementMiddleware,
    _denial_payload,
)
from redmine_mcp_server.oauth_scopes import (
    REDMINE_DEFAULT_SCOPES,
    TOOL_SCOPES,
    advertised_scopes,
    default_scope_hint,
    scopes_for_action,
    tool_visible,
)


class TestScopeEnforcementFlag:
    def test_default_is_enabled(self, monkeypatch):
        monkeypatch.delenv("REDMINE_OAUTH_SCOPE_ENFORCEMENT", raising=False)
        assert _is_scope_enforcement_enabled() is True

    @pytest.mark.parametrize("value", ["off", "false", "0", "no", "OFF"])
    def test_disabled_values(self, monkeypatch, value):
        monkeypatch.setenv("REDMINE_OAUTH_SCOPE_ENFORCEMENT", value)
        assert _is_scope_enforcement_enabled() is False

    @pytest.mark.parametrize("value", ["on", "true", "1", "yes", "ON"])
    def test_enabled_values(self, monkeypatch, value):
        monkeypatch.setenv("REDMINE_OAUTH_SCOPE_ENFORCEMENT", value)
        assert _is_scope_enforcement_enabled() is True


class TestToolScopesMap:
    @pytest.mark.asyncio
    async def test_every_registered_tool_is_mapped(self, all_plugin_tools_visible):
        """Anti-drift guard: a new @mcp.tool() must get a TOOL_SCOPES entry."""
        from redmine_mcp_server.server import mcp
        import redmine_mcp_server.tools  # noqa: F401  triggers registration
        import redmine_mcp_server.apps  # noqa: F401  triggers registration

        tools = await mcp.list_tools()
        registered = {tool.name for tool in tools}
        mapped = set(TOOL_SCOPES)
        assert (
            registered <= mapped
        ), f"tools missing from TOOL_SCOPES: {registered - mapped}"
        # cleanup_attachment_files registers only when
        # REDMINE_MCP_EXPOSE_ADMIN_TOOLS is truthy; it must still be mapped.
        conditional = {"cleanup_attachment_files"}
        stale = mapped - registered - conditional
        assert not stale, f"stale TOOL_SCOPES entries: {stale}"

    # The env flags that make each plugin family visible. "crm-shared" tools
    # are visible under either CRM flag, so the stricter one is checked.
    _FAMILY_FLAGS = {
        "checklists": ("REDMINE_CHECKLISTS_ENABLED",),
        "crm": ("REDMINE_CRM_ENABLED",),
        "deals": ("REDMINE_DEALS_ENABLED",),
        "products": ("REDMINE_PRODUCTS_ENABLED",),
        "orders": ("REDMINE_ORDERS_ENABLED",),
        "invoices": ("REDMINE_INVOICES_ENABLED",),
        "finance": ("REDMINE_FINANCE_ENABLED",),
        "dmsf": ("REDMINE_DMSF_ENABLED",),
        "helpdesk": ("REDMINE_HELPDESK_ENABLED",),
        "helpdesk_tickets": ("REDMINE_HELPDESK_TICKETS_ENABLED",),
        "crm-shared": ("REDMINE_CRM_ENABLED",),
        "deal-products": ("REDMINE_DEALS_ENABLED", "REDMINE_PRODUCTS_ENABLED"),
    }

    @staticmethod
    def _required(entry) -> set:
        if isinstance(entry, dict):
            return set().union(*entry.values()) if entry else set()
        return set(entry)

    @staticmethod
    async def _plugin_families() -> dict:
        from redmine_mcp_server.server import mcp
        import redmine_mcp_server.tools  # noqa: F401  triggers registration
        import redmine_mcp_server.apps  # noqa: F401  triggers registration

        families = {}
        for tool in await mcp.list_tools():
            for tag in tool.tags or ():
                if tag.startswith("plugin:"):
                    families[tool.name] = tag[len("plugin:") :]
        return families

    @pytest.mark.asyncio
    async def test_core_tool_scopes_are_advertised_with_plugin_flags_off(
        self, all_plugin_tools_visible, monkeypatch
    ):
        """Enforcement must never demand a scope the consent screen can't grant.

        A core tool is always listed, so its scopes must be advertised with
        every plugin flag off: a scope only a plugin flag advertises would
        hide the core tool under OAuth on every deployment without that flag.
        """
        for flags in self._FAMILY_FLAGS.values():
            for flag in flags:
                monkeypatch.setenv(flag, "false")
        for flag in ("REDMINE_AGILE_ENABLED", "REDMINE_TAGS_ENABLED"):
            monkeypatch.setenv(flag, "false")
        monkeypatch.setenv("REDMINE_MCP_READ_ONLY", "false")
        plugin_tools = await self._plugin_families()
        advertised = set(advertised_scopes())
        for name, entry in TOOL_SCOPES.items():
            if name in plugin_tools:
                continue
            missing = self._required(entry) - advertised
            assert not missing, f"{name} enforces unadvertised {missing}"

    @pytest.mark.asyncio
    async def test_plugin_tool_scopes_are_advertised_under_their_own_flag(
        self, all_plugin_tools_visible, monkeypatch
    ):
        """A plugin tool is listed only under its flag, so that flag alone
        must advertise every scope the tool enforces."""
        plugin_tools = await self._plugin_families()
        assert plugin_tools, "no plugin-tagged tools found"
        all_flags = {f for flags in self._FAMILY_FLAGS.values() for f in flags}
        for name, family in plugin_tools.items():
            assert family in self._FAMILY_FLAGS, f"unmapped family {family}"
            for flag in all_flags | {"REDMINE_AGILE_ENABLED", "REDMINE_TAGS_ENABLED"}:
                monkeypatch.setenv(flag, "false")
            for flag in self._FAMILY_FLAGS[family]:
                monkeypatch.setenv(flag, "true")
            monkeypatch.setenv("REDMINE_MCP_READ_ONLY", "false")
            missing = self._required(TOOL_SCOPES[name]) - set(advertised_scopes())
            assert not missing, f"{name} ({family}) enforces unadvertised {missing}"

    def test_wiki_write_scopes_advertised(self):
        advertised = set(advertised_scopes())
        assert {"rename_wiki_pages", "delete_wiki_pages"} <= advertised


class TestScopeHelpers:
    def test_flat_entry_ignores_arguments(self):
        entry = frozenset({"edit_issues"})
        assert scopes_for_action(entry, {"anything": 1}) == entry
        assert scopes_for_action(entry, None) == entry

    def test_dict_entry_selects_action(self):
        entry = {
            "list": frozenset({"view_documents"}),
            "create": frozenset({"add_documents"}),
        }
        assert scopes_for_action(entry, {"action": "create"}) == frozenset(
            {"add_documents"}
        )

    def test_dict_entry_unknown_action_passes_through(self):
        entry = {"list": frozenset({"view_documents"})}
        assert scopes_for_action(entry, {"action": "explode"}) is None
        assert scopes_for_action(entry, {}) is None
        assert scopes_for_action(entry, None) is None

    def test_tool_visible_flat(self):
        assert tool_visible(frozenset({"view_issues"}), {"view_issues", "x"})
        assert not tool_visible(frozenset({"edit_issues"}), {"view_issues"})
        assert tool_visible(frozenset(), set())

    def test_tool_visible_dict_any_action(self):
        entry = {
            "list": frozenset({"view_documents"}),
            "create": frozenset({"add_documents"}),
        }
        assert tool_visible(entry, {"view_documents"})
        assert not tool_visible(entry, {"view_issues"})


def _make_server():
    mcp = FastMCP("scope-test")
    mcp.add_middleware(ScopeEnforcementMiddleware())

    @mcp.tool()
    async def update_redmine_issue(
        issue_id: int,
        fields: dict | None = None,
        uploads: list | None = None,
        description_edits: list | None = None,
        description_expected_sha256: str | None = None,
        description_upload_id: str | None = None,
    ) -> dict:
        return {"updated": issue_id}

    @mcp.tool()
    async def list_redmine_issues(project_id: str) -> dict:
        return {"issues": []}

    @mcp.tool()
    async def manage_document(action: str, project_id: str = "") -> dict:
        return {"action": action}

    @mcp.tool()
    async def manage_issue_note(
        action: str, journal_id: int = 0, private_notes: bool | None = None
    ) -> dict:
        return {"action": action, "journal_id": journal_id}

    @mcp.tool()
    async def get_current_user() -> dict:
        return {"user": "me"}

    @mcp.tool()
    async def not_in_map_tool() -> dict:
        return {"ok": True}

    return mcp


def _fake_token(scopes):
    return SimpleNamespace(token="t", scopes=list(scopes))


@pytest.fixture
def scoped_token(monkeypatch):
    """Patch get_access_token as seen by the middleware module."""

    def _set(scopes):
        monkeypatch.setattr(scope_mw, "get_access_token", lambda: _fake_token(scopes))

    return _set


class TestCallToolGating:
    @pytest.mark.asyncio
    async def test_no_token_passes_through(self, monkeypatch):
        # Legacy / legacy-per-user / background: middleware is inert.
        monkeypatch.setattr(scope_mw, "get_access_token", lambda: None)
        async with Client(_make_server()) as client:
            result = await client.call_tool("update_redmine_issue", {"issue_id": 1})
        assert result.structured_content == {"updated": 1}

    @pytest.mark.asyncio
    async def test_token_with_scope_passes(self, scoped_token):
        scoped_token(["edit_issues"])
        async with Client(_make_server()) as client:
            result = await client.call_tool("update_redmine_issue", {"issue_id": 1})
        assert result.structured_content == {"updated": 1}

    @pytest.mark.asyncio
    async def test_token_without_scope_denied(self, scoped_token):
        # The exact #185 repro: view+notes token must not edit.
        scoped_token(["view_issues", "add_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue", {"issue_id": 1}, raise_on_error=False
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "edit_issues" in payload["error"]
        assert "edit_issues" in payload["hint"]

    @pytest.mark.asyncio
    async def test_admin_scope_bypasses(self, scoped_token):
        scoped_token(["admin"])
        async with Client(_make_server()) as client:
            result = await client.call_tool("update_redmine_issue", {"issue_id": 1})
        assert result.structured_content == {"updated": 1}

    @pytest.mark.asyncio
    async def test_empty_scope_token_denied(self, scoped_token):
        # Pre-#130 tokens introspect with scope: "" and must be denied.
        scoped_token([])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue", {"issue_id": 1}, raise_on_error=False
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"

    @pytest.mark.asyncio
    async def test_empty_requirement_allows_any_token(self, scoped_token):
        scoped_token([])
        async with Client(_make_server()) as client:
            result = await client.call_tool("get_current_user", {})
        assert result.structured_content == {"user": "me"}

    @pytest.mark.asyncio
    async def test_unmapped_tool_denied(self, scoped_token):
        scoped_token(["view_issues", "edit_issues"])
        async with Client(_make_server()) as client:
            result = await client.call_tool("not_in_map_tool", {}, raise_on_error=False)
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "not_in_map_tool" in payload["error"]

    @pytest.mark.asyncio
    async def test_action_aware_read_allowed_write_denied(self, scoped_token):
        scoped_token(["view_documents"])
        async with Client(_make_server()) as client:
            ok = await client.call_tool(
                "manage_document", {"action": "list", "project_id": "p"}
            )
            denied = await client.call_tool(
                "manage_document",
                {"action": "create", "project_id": "p"},
                raise_on_error=False,
            )
        assert ok.structured_content == {"action": "list"}
        payload = json.loads(denied.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "add_documents" in payload["error"]

    @pytest.mark.asyncio
    async def test_unknown_action_passes_to_tool(self, scoped_token):
        # Middleware must not mask the tool's own invalid-action error.
        scoped_token(["view_documents"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "manage_document", {"action": "explode", "project_id": "p"}
            )
        # Reaches the (test) tool body: no scope denial.
        assert result.structured_content == {"action": "explode"}

    @pytest.mark.asyncio
    async def test_non_string_action_does_not_deny_by_scope(self, scoped_token):
        # A non-string action can't match a map key; the middleware must
        # pass it through rather than crash or mis-deny. Whatever error
        # surfaces belongs to argument validation, not scope enforcement.
        scoped_token(["view_documents"])
        async with Client(_make_server()) as client:
            try:
                result = await client.call_tool(
                    "manage_document",
                    {"action": ["create"], "project_id": "p"},
                )
            except Exception as exc:  # noqa: BLE001
                assert "INSUFFICIENT_SCOPE" not in str(exc)
                return
        if result.content and getattr(result.content[0], "text", None):
            assert "INSUFFICIENT_SCOPE" not in result.content[0].text


class TestNotesOnlyCarveOut:
    @pytest.mark.asyncio
    async def test_notes_only_allowed_with_add_issue_notes(self, scoped_token):
        scoped_token(["add_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"notes": "hi"}},
            )
        assert result.structured_content == {"updated": 1}

    @pytest.mark.asyncio
    async def test_notes_only_denied_without_scope(self, scoped_token):
        scoped_token([])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"notes": "hi"}},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "add_issue_notes" in payload["error"]

    @pytest.mark.asyncio
    async def test_mixed_fields_require_edit_issues(self, scoped_token):
        scoped_token(["add_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"subject": "x", "notes": "hi"}},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "edit_issues" in payload["error"]

    @pytest.mark.asyncio
    async def test_notes_with_uploads_require_edit_issues(self, scoped_token):
        scoped_token(["add_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {
                    "issue_id": 1,
                    "fields": {"notes": "hi"},
                    "uploads": [{"path": "f"}],
                },
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "edit_issues" in payload["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra",
        [
            {"description_edits": [{"find": "a", "replace": "b"}]},
            {"description_edits": []},
            {"description_upload_id": "abc"},
        ],
        ids=["description_edits", "empty_description_edits", "description_upload_id"],
    )
    async def test_notes_with_description_write_require_edit_issues(
        self, scoped_token, extra
    ):
        # A note must not carry a description change past the commenter
        # carve-out: these parameters set the description in the tool body.
        scoped_token(["add_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"notes": "hi"}, **extra},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "edit_issues" in payload["error"]

    @pytest.mark.asyncio
    async def test_private_note_requires_set_notes_private(self, scoped_token):
        scoped_token(["add_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"notes": "hi", "private_notes": True}},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "set_notes_private" in payload["error"]

    @pytest.mark.asyncio
    async def test_private_note_allowed_with_set_notes_private(self, scoped_token):
        scoped_token(["add_issue_notes", "set_notes_private"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"notes": "hi", "private_notes": True}},
            )
        assert result.structured_content == {"updated": 1}

    @pytest.mark.asyncio
    async def test_public_note_flag_needs_no_extra_scope(self, scoped_token):
        scoped_token(["add_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"notes": "hi", "private_notes": False}},
            )
        assert result.structured_content == {"updated": 1}

    @pytest.mark.asyncio
    async def test_edit_with_private_notes_requires_set_notes_private(
        self, scoped_token
    ):
        scoped_token(["edit_issues"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"subject": "x", "private_notes": True}},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "set_notes_private" in payload["error"]

    @pytest.mark.asyncio
    async def test_notes_only_denied_for_edit_issues_only_token(self, scoped_token):
        # Mirrors Redmine: edit_issues alone cannot add notes.
        scoped_token(["edit_issues"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "update_redmine_issue",
                {"issue_id": 1, "fields": {"notes": "hi"}},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "add_issue_notes" in payload["error"]

    @pytest.mark.asyncio
    async def test_list_tools_visible_with_add_issue_notes_only(self, scoped_token):
        scoped_token(["add_issue_notes"])
        async with Client(_make_server()) as client:
            tools = {t.name for t in await client.list_tools()}
        assert "update_redmine_issue" in tools


class TestOwnNoteEditCarveOut:
    """manage_issue_note edit accepts edit_own_issue_notes (#460)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scopes",
        [["edit_issue_notes"], ["edit_own_issue_notes"]],
    )
    async def test_edit_allowed_with_either_scope(self, scoped_token, scopes):
        scoped_token(scopes)
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "manage_issue_note", {"action": "edit", "journal_id": 7}
            )
        assert result.structured_content == {"action": "edit", "journal_id": 7}

    @pytest.mark.asyncio
    async def test_edit_denied_without_note_scopes(self, scoped_token):
        scoped_token(["view_issues"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "manage_issue_note",
                {"action": "edit", "journal_id": 7},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "edit_issue_notes" in payload["error"]

    @pytest.mark.asyncio
    async def test_set_private_not_allowed_by_own_scope(self, scoped_token):
        # The carve-out applies to edit only.
        scoped_token(["edit_own_issue_notes"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "manage_issue_note",
                {"action": "set_private", "journal_id": 7},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "set_notes_private" in payload["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scopes", [["edit_issue_notes"], ["edit_own_issue_notes"]])
    @pytest.mark.parametrize("flag", [True, False])
    async def test_edit_changing_privacy_requires_set_notes_private(
        self, scoped_token, scopes, flag
    ):
        # Either value changes who can see the note.
        scoped_token(scopes)
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "manage_issue_note",
                {"action": "edit", "journal_id": 7, "private_notes": flag},
                raise_on_error=False,
            )
        payload = json.loads(result.content[0].text)
        assert payload["code"] == "INSUFFICIENT_SCOPE"
        assert "set_notes_private" in payload["error"]

    @pytest.mark.asyncio
    async def test_edit_changing_privacy_allowed_with_set_notes_private(
        self, scoped_token
    ):
        scoped_token(["edit_own_issue_notes", "set_notes_private"])
        async with Client(_make_server()) as client:
            result = await client.call_tool(
                "manage_issue_note",
                {"action": "edit", "journal_id": 7, "private_notes": True},
            )
        assert result.structured_content == {"action": "edit", "journal_id": 7}

    @pytest.mark.asyncio
    async def test_list_tools_visible_with_own_scope_only(self, scoped_token):
        scoped_token(["edit_own_issue_notes"])
        async with Client(_make_server()) as client:
            tools = {t.name for t in await client.list_tools()}
        assert "manage_issue_note" in tools

    def test_own_scope_is_advertised(self, monkeypatch):
        monkeypatch.delenv("REDMINE_MCP_READ_ONLY", raising=False)
        assert "edit_own_issue_notes" in advertised_scopes()


class TestListToolsFiltering:
    @pytest.mark.asyncio
    async def test_no_token_sees_all(self, monkeypatch):
        monkeypatch.setattr(scope_mw, "get_access_token", lambda: None)
        async with Client(_make_server()) as client:
            tools = {t.name for t in await client.list_tools()}
        assert "update_redmine_issue" in tools
        assert "not_in_map_tool" in tools

    @pytest.mark.asyncio
    async def test_scoped_token_sees_only_permitted(self, scoped_token):
        scoped_token(["view_documents"])
        async with Client(_make_server()) as client:
            tools = {t.name for t in await client.list_tools()}
        # Dict entry visible because ANY action (list/get) is permitted.
        assert "manage_document" in tools
        # frozenset() entry: always visible to authenticated tokens.
        assert "get_current_user" in tools
        # Missing scope: hidden.
        assert "update_redmine_issue" not in tools
        assert "list_redmine_issues" not in tools
        # Unmapped: hidden (deny-by-default).
        assert "not_in_map_tool" not in tools

    @pytest.mark.asyncio
    async def test_admin_sees_all(self, scoped_token):
        scoped_token(["admin"])
        async with Client(_make_server()) as client:
            tools = {t.name for t in await client.list_tools()}
        assert "not_in_map_tool" in tools
        assert "update_redmine_issue" in tools


class TestServerWiring:
    def _middlewares(self, mcp_instance):
        # FastMCP stores registered middleware on .middleware
        return [type(m).__name__ for m in mcp_instance.middleware]

    def test_oauth_mode_registers_scope_middleware(self, monkeypatch):
        monkeypatch.delenv("REDMINE_OAUTH_SCOPE_ENFORCEMENT", raising=False)
        from redmine_mcp_server.server import _register_middlewares

        instance = FastMCP("wiring-test")
        _register_middlewares(instance, auth_provider=object())
        names = self._middlewares(instance)
        assert "CleanValidationErrorMiddleware" in names
        assert "ScopeEnforcementMiddleware" in names

    def test_legacy_mode_skips_scope_middleware(self, monkeypatch):
        monkeypatch.delenv("REDMINE_OAUTH_SCOPE_ENFORCEMENT", raising=False)
        from redmine_mcp_server.server import _register_middlewares

        instance = FastMCP("wiring-test")
        _register_middlewares(instance, auth_provider=None)
        names = self._middlewares(instance)
        assert "ScopeEnforcementMiddleware" not in names

    def test_flag_off_skips_and_warns(self, monkeypatch, caplog):
        monkeypatch.setenv("REDMINE_OAUTH_SCOPE_ENFORCEMENT", "off")
        from redmine_mcp_server.server import _register_middlewares

        instance = FastMCP("wiring-test")
        with caplog.at_level("WARNING"):
            _register_middlewares(instance, auth_provider=object())
        names = self._middlewares(instance)
        assert "ScopeEnforcementMiddleware" not in names
        assert any("scope enforcement" in r.message.lower() for r in caplog.records)


HINT_TEXT = (
    "This token has only Redmine's default scopes. If your client did not "
    "request any scopes, configure it to request the ones this server lists "
    "in scopes_supported, then sign in again."
)


class TestDefaultScopeHint:
    """A token holding only Redmine's defaults is explained, in OAuth modes."""

    @pytest.mark.parametrize("mode", ["oauth", "oauth-proxy"])
    @pytest.mark.parametrize(
        "granted",
        [{"view_project", "search_project", "view_members"}, {"view_project"}],
    )
    def test_hint_for_default_scopes(self, mode, granted):
        assert default_scope_hint(granted, mode) == HINT_TEXT

    @pytest.mark.parametrize(
        "mode,granted",
        [
            ("oauth-proxy", {"view_project", "view_issues"}),
            ("oauth-proxy", set()),
            ("api-key-login", {"view_project"}),
            ("legacy", {"view_project"}),
        ],
    )
    def test_no_hint(self, mode, granted):
        assert default_scope_hint(granted, mode) is None

    def test_constant_is_redmines_public_permissions(self):
        assert REDMINE_DEFAULT_SCOPES == {
            "view_project",
            "search_project",
            "view_members",
        }

    def test_denial_hint_carries_sentence(self, monkeypatch):
        monkeypatch.setenv("REDMINE_AUTH_MODE", "oauth-proxy")
        payload = _denial_payload(frozenset({"view_issues"}), {"view_project"})
        assert payload["hint"].endswith(HINT_TEXT)

    def test_denial_hint_without_sentence(self, monkeypatch):
        monkeypatch.setenv("REDMINE_AUTH_MODE", "oauth-proxy")
        payload = _denial_payload(frozenset({"add_issues"}), {"view_issues"})
        assert HINT_TEXT not in payload["hint"]
