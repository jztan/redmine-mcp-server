"""REDMINE_USER_AGENT reaches every request the server sends to Redmine."""

import http.server
import json
import threading

import pytest

from redmine_mcp_server import _client
from redmine_mcp_server._env import get_redmine_user_agent


@pytest.fixture
def no_ssl_env(monkeypatch):
    for var in ("REDMINE_SSL_VERIFY", "REDMINE_SSL_CERT", "REDMINE_SSL_CLIENT_CERT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(_client, "REDMINE_SSL_VERIFY", True, raising=False)
    monkeypatch.setattr(_client, "REDMINE_SSL_CERT", None, raising=False)
    monkeypatch.setattr(_client, "REDMINE_SSL_CLIENT_CERT", None, raising=False)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_unset_or_blank_means_default(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("REDMINE_USER_AGENT", raising=False)
    else:
        monkeypatch.setenv("REDMINE_USER_AGENT", value)
    assert get_redmine_user_agent() is None


def test_value_is_stripped(monkeypatch):
    monkeypatch.setenv("REDMINE_USER_AGENT", "  my-agent/1.0 ")
    assert get_redmine_user_agent() == "my-agent/1.0"


def test_unset_leaves_requests_config_untouched(monkeypatch, no_ssl_env):
    monkeypatch.delenv("REDMINE_USER_AGENT", raising=False)
    assert "headers" not in _client._build_requests_config()
    assert "headers" not in _client.httpx_ssl_kwargs()


def test_requests_config_keeps_default_headers(monkeypatch, no_ssl_env):
    monkeypatch.setenv("REDMINE_USER_AGENT", "my-agent/1.0")
    headers = _client._build_requests_config()["headers"]
    assert headers["User-Agent"] == "my-agent/1.0"
    # session.headers is replaced, not merged: the defaults must survive
    assert "Accept-Encoding" in headers
    assert "Accept" in headers


def test_httpx_kwargs_only_for_the_redmine_host(monkeypatch, no_ssl_env):
    monkeypatch.setenv("REDMINE_USER_AGENT", "my-agent/1.0")
    monkeypatch.setattr(_client, "REDMINE_URL", "https://redmine.example.com")
    assert _client.httpx_ssl_kwargs()["headers"] == {"User-Agent": "my-agent/1.0"}
    assert _client.httpx_ssl_kwargs("https://redmine.example.com/x")["headers"] == {
        "User-Agent": "my-agent/1.0"
    }
    assert _client.httpx_ssl_kwargs("https://cdn.example.org/x") == {}


class _Recorder(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):  # noqa: N802
        type(self).seen.append(
            (
                self.headers.get("User-Agent"),
                self.headers.get("Authorization"),
                self.headers.get("X-Redmine-API-Key"),
            )
        )
        body = json.dumps(
            {"user": {"id": 1, "login": "u", "firstname": "U", "lastname": "U"}}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def recorder(monkeypatch, no_ssl_env):
    _Recorder.seen = []
    server = http.server.HTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(_client, "REDMINE_URL", url)
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    yield url
    server.shutdown()


def test_python_redmine_client_sends_agent(monkeypatch, recorder):
    monkeypatch.setenv("REDMINE_USER_AGENT", "my-agent/1.0")
    client = _client._new_client(key="k")
    client.user.get("current")
    assert _Recorder.seen == [("my-agent/1.0", None, "k")]


def test_caller_headers_keep_the_agent(monkeypatch, recorder):
    monkeypatch.setenv("REDMINE_USER_AGENT", "my-agent/1.0")
    client = _client._new_client(requests={"headers": {"Authorization": "Bearer t"}})
    client.user.get("current")
    assert _Recorder.seen == [("my-agent/1.0", "Bearer t", None)]


def test_bearer_without_agent_is_unchanged(monkeypatch, recorder):
    monkeypatch.delenv("REDMINE_USER_AGENT", raising=False)
    client = _client._new_client(requests={"headers": {"Authorization": "Bearer t"}})
    client.user.get("current")
    agent, auth, _ = _Recorder.seen[0]
    assert agent != "my-agent/1.0"
    assert auth == "Bearer t"


@pytest.mark.asyncio
async def test_httpx_client_sends_agent(monkeypatch, recorder):
    import httpx

    monkeypatch.setenv("REDMINE_USER_AGENT", "my-agent/1.0")
    async with httpx.AsyncClient(**_client.httpx_ssl_kwargs()) as http_client:
        await http_client.get(f"{recorder}/users/current.json")
    assert _Recorder.seen[0][0] == "my-agent/1.0"
