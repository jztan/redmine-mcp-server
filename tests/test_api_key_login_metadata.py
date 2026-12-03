"""api-key-login's authorization-server metadata advertises public clients.

Registration accepts ``token_endpoint_auth_method: "none"``, so the RFC 8414
document has to say so, or a client that checks the list first will not
register as the public client it is.
"""

import pytest
from fastmcp.server.auth.auth import OAuthProvider
from httpx import ASGITransport, AsyncClient
from key_value.aio.stores.memory import MemoryStore
from starlette.applications import Starlette

from redmine_mcp_server import _api_key_login as provider_mod

BASE = "https://mcp.example.com"
METADATA = "/.well-known/oauth-authorization-server"


def _provider():
    return provider_mod.ApiKeyLoginProvider(
        base_url=BASE,
        redmine_url="https://redmine.example.com",
        store=MemoryStore(),
        scopes_supported=["view_issues", "edit_issues"],
        allowed_client_redirect_uris=["http://localhost:*"],
    )


async def _get(routes, path):
    app = Starlette(routes=routes)
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as c:
        return await c.get(path)


@pytest.mark.asyncio
async def test_metadata_advertises_public_clients():
    response = await _get(_provider().get_routes("/mcp"), METADATA)

    assert response.status_code == 200
    methods = response.json()["token_endpoint_auth_methods_supported"]
    assert methods == ["client_secret_post", "client_secret_basic", "none"]


@pytest.mark.asyncio
async def test_metadata_matches_fastmcp_apart_from_the_auth_methods():
    """The document is rebuilt the way FastMCP builds it; if FastMCP changes
    how it builds its own, this fails instead of the two drifting apart."""
    provider = _provider()
    ours = (await _get(provider.get_routes("/mcp"), METADATA)).json()
    upstream = (await _get(OAuthProvider.get_routes(provider, "/mcp"), METADATA)).json()

    ours.pop("token_endpoint_auth_methods_supported")
    upstream.pop("token_endpoint_auth_methods_supported")
    assert ours == upstream


@pytest.mark.asyncio
async def test_a_public_client_registers_without_a_secret():
    """What the document now advertises is what registration really does."""
    app = Starlette(routes=_provider().get_routes("/mcp"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as c:
        response = await c.post(
            "/register",
            json={
                "redirect_uris": ["http://localhost:41999/callback"],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["token_endpoint_auth_method"] == "none"
    assert body.get("client_secret") is None
