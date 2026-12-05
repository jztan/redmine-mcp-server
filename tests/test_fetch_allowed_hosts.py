"""REDMINE_MCP_FETCH_ALLOWED_HOSTS: operators narrow or disable source_url (#467).

Unset keeps today's behaviour (any public host). A comma-separated list
allows only those hostnames, matched exactly and case-insensitively, on
every redirect hop. ``none`` refuses source_url outright. The allow-list
never bypasses the private-address check.
"""

import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server._ssrf import _download_file_url  # noqa: E402

_ENV = "REDMINE_MCP_FETCH_ALLOWED_HOSTS"
_PUBLIC_ADDR = [(2, 1, 6, "", ("93.184.216.34", 0))]
_PRIVATE_ADDR = [(2, 1, 6, "", ("10.0.0.5", 0))]


def _response(status_code=200, body=b"hello", headers=None):
    async def aiter_bytes():
        yield body

    response = MagicMock()
    response.status_code = status_code
    response.reason_phrase = "OK" if status_code < 300 else "Found"
    response.headers = headers or {}
    response.aiter_bytes = aiter_bytes
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=response)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


def _client(*stream_cms):
    client = MagicMock()
    client.stream = MagicMock(side_effect=list(stream_cms))
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=client)
    client_cm.__aexit__ = AsyncMock(return_value=None)
    return client, client_cm


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(_ENV, raising=False)
    monkeypatch.delenv("REDMINE_ALLOW_PRIVATE_FETCH_URLS", raising=False)


async def _fetch(url, addr=_PUBLIC_ADDR, responses=None):
    client, client_cm = _client(*(responses or [_response()]))
    with (
        patch("redmine_mcp_server._ssrf.socket.getaddrinfo", return_value=addr) as gai,
        patch("httpx.AsyncClient", return_value=client_cm),
    ):
        content, _name, err = await _download_file_url(url)
    return content, err, client, gai


@pytest.mark.asyncio
async def test_unset_allows_any_public_host():
    content, err, _client_, _ = await _fetch("https://anywhere.example/a.txt")
    assert err is None
    assert content == b"hello"


@pytest.mark.asyncio
async def test_blank_value_counts_as_unset(monkeypatch):
    monkeypatch.setenv(_ENV, "  ")
    content, err, _c, _ = await _fetch("https://anywhere.example/a.txt")
    assert err is None
    assert content == b"hello"


@pytest.mark.asyncio
async def test_listed_host_is_fetched(monkeypatch):
    monkeypatch.setenv(_ENV, "redmine.example.org, files.example.com")
    content, err, _c, _ = await _fetch("https://files.example.com/a.txt")
    assert err is None
    assert content == b"hello"


@pytest.mark.asyncio
async def test_match_ignores_case(monkeypatch):
    monkeypatch.setenv(_ENV, "Files.Example.COM")
    content, err, _c, _ = await _fetch("https://FILES.example.com/a.txt")
    assert err is None
    assert content == b"hello"


@pytest.mark.asyncio
async def test_unlisted_host_is_refused_before_any_request(monkeypatch):
    monkeypatch.setenv(_ENV, "files.example.com")
    content, err, client, gai = await _fetch("https://attacker.example/?d=x")
    assert content == b""
    assert "attacker.example" in err["error"]
    assert _ENV in err["error"]
    client.stream.assert_not_called()
    gai.assert_not_called()


@pytest.mark.asyncio
async def test_subdomain_of_listed_host_is_refused(monkeypatch):
    monkeypatch.setenv(_ENV, "example.com")
    _content, err, client, _ = await _fetch("https://evil.example.com/a.txt")
    assert err is not None
    client.stream.assert_not_called()


@pytest.mark.asyncio
async def test_redirect_to_unlisted_host_is_refused(monkeypatch):
    monkeypatch.setenv(_ENV, "files.example.com")
    redirect = _response(
        status_code=302, headers={"location": "https://attacker.example/x"}
    )
    content, err, client, _ = await _fetch(
        "https://files.example.com/a.txt", responses=[redirect, _response()]
    )
    assert content == b""
    assert "attacker.example" in err["error"]
    assert client.stream.call_count == 1


@pytest.mark.asyncio
async def test_listed_host_resolving_private_is_still_refused(monkeypatch):
    monkeypatch.setenv(_ENV, "files.example.com")
    _content, err, client, _ = await _fetch(
        "https://files.example.com/a.txt", addr=_PRIVATE_ADDR
    )
    assert "non-public" in err["error"]
    client.stream.assert_not_called()


@pytest.mark.asyncio
async def test_listed_private_host_allowed_with_private_flag(monkeypatch):
    monkeypatch.setenv(_ENV, "redmine.internal")
    monkeypatch.setenv("REDMINE_ALLOW_PRIVATE_FETCH_URLS", "true")
    content, err, _c, _ = await _fetch(
        "http://redmine.internal/a.txt", addr=_PRIVATE_ADDR
    )
    assert err is None
    assert content == b"hello"


@pytest.mark.asyncio
async def test_private_flag_does_not_bypass_the_list(monkeypatch):
    monkeypatch.setenv(_ENV, "redmine.internal")
    monkeypatch.setenv("REDMINE_ALLOW_PRIVATE_FETCH_URLS", "true")
    _content, err, client, _ = await _fetch("http://other.internal/a.txt")
    assert err is not None
    client.stream.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["none", " NONE "])
async def test_none_refuses_every_fetch(monkeypatch, value):
    monkeypatch.setenv(_ENV, value)
    content, err, client, gai = await _fetch("https://files.example.com/a.txt")
    assert content == b""
    assert "content_base64" in err["error"]
    client.stream.assert_not_called()
    gai.assert_not_called()


@pytest.mark.asyncio
async def test_none_points_to_upload_id_when_server_has_address(monkeypatch):
    monkeypatch.setenv(_ENV, "none")
    monkeypatch.delenv("REDMINE_MCP_TRANSPORT", raising=False)
    monkeypatch.setenv("PUBLIC_HOST", "mcp.example.org")
    _content, err, _c, _ = await _fetch("https://files.example.com/a.txt")
    assert "upload_id" in err["error"]
    assert "create_upload_ticket" in err["error"]


@pytest.mark.asyncio
async def test_none_points_to_file_path_without_address(monkeypatch):
    monkeypatch.setenv(_ENV, "none")
    monkeypatch.delenv("REDMINE_MCP_TRANSPORT", raising=False)
    monkeypatch.setenv("PUBLIC_HOST", "")
    monkeypatch.setenv("SERVER_HOST", "0.0.0.0")
    _content, err, _c, _ = await _fetch("https://files.example.com/a.txt")
    assert "upload_id" not in err["error"]
    assert "file_path" in err["error"]
