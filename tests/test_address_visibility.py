"""create_upload_ticket is listed only when the server has an address (#480)."""

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from redmine_mcp_server import server as _server
from redmine_mcp_server import tools  # noqa: F401  -- triggers @mcp.tool
from redmine_mcp_server._address_visibility import (
    ADDRESS_TAG,
    apply_address_visibility,
    enable_address_gated_tools,
)
from redmine_mcp_server._public_url import _public_base_url
from redmine_mcp_server._tool_allow_list import (
    ToolAllowListMiddleware,
    warn_about_unknown_names,
)

TOOL = "create_upload_ticket"


@pytest.fixture(autouse=True)
def _restore_surface():
    """Detach any middleware a test attached and re-list the tool."""
    before = list(_server.mcp.middleware)
    yield
    _server.mcp.middleware[:] = before
    enable_address_gated_tools(_server.mcp)


@pytest.fixture
def no_address(monkeypatch):
    monkeypatch.delenv("REDMINE_MCP_TRANSPORT", raising=False)
    monkeypatch.setenv("PUBLIC_HOST", "")
    monkeypatch.setenv("SERVER_HOST", "")


async def _listed() -> set:
    async with Client(_server.mcp) as client:
        return {t.name for t in await client.list_tools()}


@pytest.mark.asyncio
async def test_stdio_env_hides_the_tool(monkeypatch):
    monkeypatch.setenv("REDMINE_MCP_TRANSPORT", "stdio")
    monkeypatch.setenv("PUBLIC_HOST", "example.org")
    assert apply_address_visibility(_server.mcp) is False
    listed = await _listed()
    assert TOOL not in listed
    assert "list_redmine_issues" in listed


@pytest.mark.asyncio
async def test_http_without_any_host_hides_the_tool(no_address):
    assert apply_address_visibility(_server.mcp) is False
    assert TOOL not in await _listed()


@pytest.mark.asyncio
async def test_bind_address_only_hides_the_tool(no_address, monkeypatch):
    monkeypatch.setenv("SERVER_HOST", "0.0.0.0")
    assert apply_address_visibility(_server.mcp) is False
    assert TOOL not in await _listed()


@pytest.mark.asyncio
async def test_blank_public_host_counts_as_unset(no_address, monkeypatch):
    monkeypatch.setenv("PUBLIC_HOST", "   ")
    monkeypatch.setenv("SERVER_HOST", "0.0.0.0")
    assert _public_base_url() is None
    assert apply_address_visibility(_server.mcp) is False
    assert TOOL not in await _listed()


def test_blank_public_host_falls_through_to_routable_server_host(
    no_address, monkeypatch
):
    monkeypatch.setenv("PUBLIC_HOST", "")
    monkeypatch.setenv("SERVER_HOST", "mcp.internal")
    monkeypatch.setenv("SERVER_PORT", "8000")
    monkeypatch.delenv("PUBLIC_PORT", raising=False)
    assert _public_base_url() == "http://mcp.internal:8000"


def test_padded_public_host_is_stripped(no_address, monkeypatch):
    monkeypatch.setenv("PUBLIC_HOST", " mcp.example.org ")
    monkeypatch.setenv("PUBLIC_PORT", "443")
    monkeypatch.delenv("PUBLIC_SCHEME", raising=False)
    assert _public_base_url() == "https://mcp.example.org"


@pytest.mark.asyncio
async def test_public_host_lists_the_tool(no_address, monkeypatch):
    monkeypatch.setenv("PUBLIC_HOST", "mcp.example.org")
    assert apply_address_visibility(_server.mcp) is True
    assert TOOL in await _listed()


@pytest.mark.asyncio
async def test_routable_server_host_lists_the_tool(no_address, monkeypatch):
    monkeypatch.setenv("SERVER_HOST", "mcp.internal")
    assert apply_address_visibility(_server.mcp) is True
    assert TOOL in await _listed()


@pytest.mark.asyncio
async def test_hidden_tool_is_not_callable(no_address):
    apply_address_visibility(_server.mcp)
    async with Client(_server.mcp) as client:
        with pytest.raises(ToolError):
            await client.call_tool(TOOL, {})


@pytest.mark.asyncio
async def test_reapplying_flips_both_ways(no_address, monkeypatch):
    apply_address_visibility(_server.mcp)
    assert TOOL not in await _listed()
    monkeypatch.setenv("PUBLIC_HOST", "mcp.example.org")
    apply_address_visibility(_server.mcp)
    assert TOOL in await _listed()
    monkeypatch.setenv("PUBLIC_HOST", "")
    apply_address_visibility(_server.mcp)
    assert TOOL not in await _listed()


@pytest.mark.asyncio
async def test_allow_list_cannot_re_expose_it(no_address):
    apply_address_visibility(_server.mcp)
    _server.mcp.add_middleware(
        ToolAllowListMiddleware(frozenset({TOOL, "list_redmine_issues"}))
    )
    assert await _listed() == {"list_redmine_issues"}


def test_allow_listed_hidden_tool_is_not_a_typo(no_address, caplog):
    apply_address_visibility(_server.mcp)
    with caplog.at_level("WARNING"):
        warn_about_unknown_names(_server.mcp, {TOOL})
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.asyncio
async def test_tool_carries_the_address_tag():
    # get_tool honours visibility, and an earlier import of main may have
    # hidden the tool, so list it before looking it up.
    enable_address_gated_tools(_server.mcp)
    tool = await _server.mcp.get_tool(TOOL)
    assert ADDRESS_TAG in tool.tags


# --- stdio hook: any stdio start hides the tool -------------------------


@pytest.fixture
def stub_stdio_server(monkeypatch):
    """Stop the real stdio loop; record that the parent's runner was reached."""
    from unittest.mock import AsyncMock

    import fastmcp

    runner = AsyncMock()
    monkeypatch.setattr(fastmcp.FastMCP, "run_stdio_async", runner)
    monkeypatch.delenv("FASTMCP_TRANSPORT", raising=False)
    monkeypatch.setattr(fastmcp.settings, "transport", "stdio")
    return runner


def test_mark_stdio_runtime_makes_is_stdio_true(no_address, monkeypatch):
    from redmine_mcp_server._env import _is_stdio_transport, mark_stdio_runtime

    monkeypatch.setenv("PUBLIC_HOST", "localhost")
    assert _is_stdio_transport() is False
    assert _public_base_url() == "http://localhost:8000"
    mark_stdio_runtime()
    assert _is_stdio_transport() is True
    assert _public_base_url() is None


@pytest.mark.asyncio
async def test_run_stdio_async_hides_the_tool_before_serving(
    no_address, monkeypatch, stub_stdio_server
):
    from redmine_mcp_server._env import _is_stdio_transport

    monkeypatch.setenv("PUBLIC_HOST", "localhost")
    apply_address_visibility(_server.mcp)
    assert TOOL in await _listed()
    await _server.mcp.run_stdio_async(show_banner=False)
    stub_stdio_server.assert_awaited_once()
    assert _is_stdio_transport() is True
    assert TOOL not in await _listed()


@pytest.mark.asyncio
async def test_bare_run_defaults_route_through_the_hook(
    no_address, monkeypatch, stub_stdio_server
):
    monkeypatch.setenv("PUBLIC_HOST", "localhost")
    apply_address_visibility(_server.mcp)
    await _server.mcp.run_async(show_banner=False)
    stub_stdio_server.assert_awaited_once()
    assert TOOL not in await _listed()
