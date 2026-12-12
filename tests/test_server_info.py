"""Tests for the get_mcp_server_info tool (#124).

Used by MCP clients (especially LLM-driven evaluators) to detect
deployment lag before re-probing a recently-shipped fix. Must always
be safely callable, must never expose credentials / hostnames / paths,
and must reflect runtime feature flags accurately.
"""

import pytest
from fastmcp import Client

from redmine_mcp_server import server as _server  # noqa: F401
from redmine_mcp_server import tools  # noqa: F401
from redmine_mcp_server._env import SERVER_INFO_PLUGIN_FLAGS


@pytest.fixture(autouse=True)
def _full_surface(all_plugin_tools_visible):
    """Enumerating tests must see every plugin tool (see conftest)."""
    yield


@pytest.mark.asyncio
async def test_returns_a_version_string():
    """Always returns a server_version string, even when package
    metadata is unavailable (the fallback path)."""
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})

    info = result.data
    assert isinstance(info.get("server_version"), str)
    assert info["server_version"]  # not empty


@pytest.mark.asyncio
async def test_returns_no_arg_schema():
    """The tool must take no arguments -- a caller checking deployment
    lag should not have to pass anything."""
    async with Client(_server.mcp) as client:
        listed = {t.name: t for t in await client.list_tools()}

    assert "get_mcp_server_info" in listed
    schema = listed["get_mcp_server_info"].input_schema or {}
    assert schema.get("properties", {}) == {}
    assert not schema.get("required")


@pytest.mark.asyncio
async def test_reflects_plugin_flags(monkeypatch):
    """The plugin_flags dict tracks REDMINE_*_ENABLED env vars so a
    caller can choose its call shape without guessing whether the
    matching tool family is reachable."""
    monkeypatch.setenv("REDMINE_DMSF_ENABLED", "true")
    monkeypatch.setenv("REDMINE_AGILE_ENABLED", "false")

    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})

    flags = result.data["plugin_flags"]
    assert flags["dmsf"] is True
    assert flags["agile"] is False
    # The complete plugin-flag set is pinned: changes here are
    # intentional (new plugin family) and should fail CI loudly until
    # both the tool and this test are updated.
    assert set(flags.keys()) == {
        "agile",
        "checklists",
        "products",
        "orders",
        "invoices",
        "finance",
        "crm",
        "deals",
        "dmsf",
        "helpdesk",
        "helpdesk_tickets",
        "tags",
    }


@pytest.mark.asyncio
async def test_built_in_plugin_flags_are_the_table_extensions_are_held_to():
    """An extension's family is merged into this same dict, and
    register_extension refuses a family named after a built-in key by
    consulting SERVER_INFO_PLUGIN_FLAGS. That only protects the response
    while the response is built from the same table, in the same order.

    Asserted as a prefix rather than as the whole key set, because a
    deployment that loads an extension adds its families after these and
    the guarantee being pinned is about the built-in half."""
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})

    built_in = list(SERVER_INFO_PLUGIN_FLAGS)
    assert list(result.data["plugin_flags"])[: len(built_in)] == built_in


@pytest.mark.asyncio
async def test_reflects_read_only_mode(monkeypatch):
    monkeypatch.setenv("REDMINE_MCP_READ_ONLY", "true")
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    assert result.data["read_only_mode"] is True

    monkeypatch.setenv("REDMINE_MCP_READ_ONLY", "false")
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    assert result.data["read_only_mode"] is False


@pytest.mark.asyncio
async def test_reflects_delete_disabled(monkeypatch):
    monkeypatch.setenv("REDMINE_MCP_DISABLE_DELETE", "true")
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    assert result.data["delete_disabled"] is True

    monkeypatch.setenv("REDMINE_MCP_DISABLE_DELETE", "false")
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    assert result.data["delete_disabled"] is False


@pytest.mark.asyncio
async def test_reflects_auth_mode(monkeypatch):
    monkeypatch.setenv("REDMINE_AUTH_MODE", "oauth")
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    assert result.data["auth_mode"] == "oauth"

    monkeypatch.delenv("REDMINE_AUTH_MODE", raising=False)
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    # Default is legacy when the env var is unset.
    assert result.data["auth_mode"] == "legacy"


@pytest.mark.asyncio
async def test_does_not_leak_credentials_or_hostnames(monkeypatch):
    """Defense-in-depth: a regression that added REDMINE_URL or an
    API key to the response would be a security leak. Pin the response
    shape so that can't happen silently."""
    monkeypatch.setenv("REDMINE_URL", "https://internal.example.com")
    monkeypatch.setenv("REDMINE_API_KEY", "secret-key-do-not-leak")
    monkeypatch.setenv("PUBLIC_HOST", "do-not-leak.example.com")
    monkeypatch.setenv("REDMINE_PUBLIC_URL", "https://leakable.example.com")

    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})

    flat = repr(result.data)
    for leaky in (
        "internal.example.com",
        "secret-key-do-not-leak",
        "do-not-leak.example.com",
        "leakable.example.com",
        "REDMINE_URL",
        "REDMINE_API_KEY",
    ):
        assert leaky not in flat, (
            f"get_mcp_server_info leaked {leaky!r} in its response. "
            "The tool must only surface non-sensitive metadata."
        )

    # current_user is None when Redmine is unreachable (no live server in tests)
    assert result.data.get("current_user") is None

    # The keys it IS allowed to surface are pinned.
    assert set(result.data.keys()) == {
        "server_version",
        "read_only_mode",
        "delete_disabled",
        "auth_mode",
        "current_user",
        "plugin_flags",
        "text_formatting",
        "text_formatting_source",
    }


@pytest.mark.asyncio
async def test_current_user_is_none_when_redmine_unreachable(monkeypatch):
    """When Redmine cannot be reached, current_user is None rather than an error."""
    monkeypatch.delenv("REDMINE_API_KEY", raising=False)
    monkeypatch.delenv("REDMINE_USERNAME", raising=False)
    monkeypatch.delenv("REDMINE_PASSWORD", raising=False)

    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})

    assert result.data.get("current_user") is None


@pytest.mark.asyncio
async def test_current_user_populated_when_client_works(monkeypatch):
    """When the Redmine client returns a valid user, current_user has id/login/name."""
    from unittest.mock import MagicMock, patch

    mock_user = MagicMock()
    mock_user.id = 42
    mock_user.login = "testuser"
    mock_user.firstname = "Test"
    mock_user.lastname = "User"

    mock_client = MagicMock()
    mock_client.user.get.return_value = mock_user

    with patch(
        "redmine_mcp_server.tools.meta._fetch_current_user_info",
        return_value={"id": 42, "login": "testuser", "name": "Test User"},
    ):
        async with Client(_server.mcp) as client:
            result = await client.call_tool("get_mcp_server_info", {})

    cu = result.data.get("current_user")
    assert cu is not None
    assert cu["id"] == 42
    assert cu["login"] == "testuser"
    assert cu["name"] == "Test User"


def test_package_version_is_importable():
    """The __version__ attribute is the source of truth for
    server_version. Imports from the package root must keep working."""
    from redmine_mcp_server import __version__

    assert isinstance(__version__, str)
    assert __version__  # not empty


@pytest.mark.asyncio
async def test_reports_text_formatting_from_env(monkeypatch):
    """#440: the caller can see which markup the server told it to use."""
    monkeypatch.setenv("REDMINE_TEXT_FORMATTING", "common_mark")
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    assert result.data["text_formatting"] == "common_mark"
    assert result.data["text_formatting_source"] == "env"


@pytest.mark.asyncio
async def test_reports_unknown_when_undetected():
    async with Client(_server.mcp) as client:
        result = await client.call_tool("get_mcp_server_info", {})
    assert result.data["text_formatting"] == "unknown"
    assert result.data["text_formatting_source"] == "unknown"


def _user(**fields):
    from types import SimpleNamespace

    return SimpleNamespace(**fields)


@pytest.mark.asyncio
async def test_current_user_comes_from_the_per_request_client():
    """The lookup goes through the client the tool calls use, so it names
    whoever those calls run as, not the account behind REDMINE_API_KEY."""
    from unittest.mock import MagicMock, patch

    from redmine_mcp_server import _client
    from redmine_mcp_server.tools import meta

    client = MagicMock()
    client.user.get.return_value = _user(
        id=108, login="alice", firstname="Alice", lastname="Example"
    )
    with (
        patch.object(_client, "REDMINE_API_KEY", "server-key"),
        patch.object(_client, "_get_redmine_client", return_value=client),
    ):
        info = await meta._fetch_current_user_info()

    client.user.get.assert_called_once_with("current")
    assert info == {"id": 108, "login": "alice", "name": "Alice Example"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, token, expected",
    [
        (
            "api-key-login",
            {"token": "t", "claims": {"redmine_api_key": "c" * 40}},
            {"key": "c" * 40},
        ),
        (
            "oauth",
            {"token": "bearer-xyz", "claims": {}},
            {"requests": {"headers": {"Authorization": "Bearer bearer-xyz"}}},
        ),
    ],
)
async def test_a_per_user_caller_is_named_by_their_own_credential(
    mode, token, expected
):
    """These modes carry no server-wide credential, which is why the old
    lookup, built from REDMINE_API_KEY alone, answered None there. A stray
    server key must not win over the caller's either."""
    from unittest.mock import MagicMock, patch

    from redmine_mcp_server import _client
    from redmine_mcp_server.tools import meta

    built = MagicMock()
    built.user.get.return_value = _user(
        id=108, login="alice", firstname="Alice", lastname="Example"
    )
    with (
        patch.object(_client, "redmine", None),
        patch.object(_client, "REDMINE_AUTH_MODE", mode),
        patch.object(_client, "REDMINE_API_KEY", "server-key"),
        patch.object(_client, "get_access_token", return_value=MagicMock(**token)),
        patch.object(_client, "_new_client", return_value=built) as new_client,
    ):
        info = await meta._fetch_current_user_info()

    new_client.assert_called_once_with(**expected)
    assert info == {"id": 108, "login": "alice", "name": "Alice Example"}


@pytest.mark.asyncio
async def test_current_user_is_none_when_the_lookup_fails():
    from unittest.mock import patch

    from redmine_mcp_server import _client
    from redmine_mcp_server.tools import meta

    with patch.object(
        _client, "_get_redmine_client", side_effect=RuntimeError("no credential")
    ):
        assert await meta._fetch_current_user_info() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,scopes,expected",
    [
        ("oauth-proxy", ["view_project", "search_project", "view_members"], True),
        ("oauth", ["view_project"], True),
        ("oauth-proxy", ["view_project", "view_issues"], False),
        ("api-key-login", ["view_project"], False),
    ],
)
async def test_scope_hint_for_default_scopes_only(monkeypatch, mode, scopes, expected):
    """oauth-proxy token with only Redmine's defaults gets a scope_hint: a client
    holding them sees few tools, so the error path alone would rarely fire."""
    from types import SimpleNamespace

    from redmine_mcp_server.tools import meta

    monkeypatch.setenv("REDMINE_AUTH_MODE", mode)
    monkeypatch.setattr(
        meta, "get_access_token", lambda: SimpleNamespace(scopes=scopes)
    )
    result = await meta.get_mcp_server_info()

    assert ("scope_hint" in result) is expected
    if expected:
        assert result["scope_hint"].startswith(
            "This token has only Redmine's default scopes."
        )


def test_invoices_and_finance_flags_follow_their_env_vars(monkeypatch):
    from redmine_mcp_server._env import (
        SERVER_INFO_PLUGIN_FLAGS,
        _is_finance_enabled,
        _is_invoices_enabled,
    )

    monkeypatch.delenv("REDMINE_INVOICES_ENABLED", raising=False)
    monkeypatch.delenv("REDMINE_FINANCE_ENABLED", raising=False)
    assert _is_invoices_enabled() is False
    assert _is_finance_enabled() is False
    monkeypatch.setenv("REDMINE_INVOICES_ENABLED", "true")
    monkeypatch.setenv("REDMINE_FINANCE_ENABLED", "true")
    assert _is_invoices_enabled() is True
    assert _is_finance_enabled() is True
    keys = list(SERVER_INFO_PLUGIN_FLAGS)
    assert keys.index("orders") + 1 == keys.index("invoices")
    assert keys.index("invoices") + 1 == keys.index("finance")
