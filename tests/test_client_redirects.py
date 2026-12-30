"""What the Redmine client does when Redmine answers with a redirect.

The servers here are real ones on the loopback interface, so a request that
should not have been sent shows up in ``received``. "Another host" is the same
machine under another name (``localhost`` instead of ``127.0.0.1``).
"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
from redminelib.exceptions import HTTPProtocolError
from requests.adapters import BaseAdapter
from requests.models import Response

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server import _client  # noqa: E402
from redmine_mcp_server._errors import _handle_redmine_error  # noqa: E402
from redmine_mcp_server.tools.files import get_redmine_attachment  # noqa: E402

KEY = {"key": "fake-key"}
SWITCH = {"key": "fake-key", "impersonate": "bob"}
BASIC = {"username": "user", "password": "fake-password"}
BEARER = {"requests": {"headers": {"Authorization": "Bearer fake-token"}}}
CREDENTIAL_HEADERS = (
    "X-Redmine-API-Key",
    "X-Redmine-Switch-User",
    "Authorization",
    "Cookie",
)


class _Server:
    """Answers every request with ``routes[path]``, and records it."""

    def __init__(self):
        self.received = []
        self.routes = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                path = urlsplit(self.path).path
                sent = {h: self.headers[h] for h in CREDENTIAL_HEADERS}
                outer.received.append(
                    {
                        "method": self.command,
                        "path": path,
                        "body": body,
                        "credentials": {k: v for k, v in sent.items() if v},
                    }
                )
                status, headers, payload = outer.routes.get(path, (404, {}, b""))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_PUT = do_POST = do_DELETE = _answer

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._http.server_port
        threading.Thread(
            target=self._http.serve_forever, args=(0.01,), daemon=True
        ).start()

    def redirect(self, path, location, status=302):
        self.routes[path] = (status, {"Location": location}, b"")

    def json(self, path, payload):
        self.routes[path] = (200, {}, json.dumps(payload).encode())

    def close(self):
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def redmine(monkeypatch):
    server = _Server()
    monkeypatch.setattr(_client, "REDMINE_URL", f"http://127.0.0.1:{server.port}")
    yield server
    server.close()


@pytest.fixture
def other():
    server = _Server()
    yield server
    server.close()


USER = {"user": {"id": 1, "login": "someone"}}


class TestApiCalls:
    @pytest.mark.parametrize(
        "credentials", [KEY, SWITCH, BASIC, BEARER], ids=["key", "su", "basic", "oauth"]
    )
    def test_a_redirect_to_another_host_is_refused(self, redmine, other, credentials):
        path = "/users/current.json"
        redmine.redirect(path, f"http://localhost:{other.port}{path}")
        other.json(path, USER)

        with pytest.raises(_client.RedirectRefusedError):
            _client._new_client(**credentials).user.get("current")

        assert other.received == []

    def test_a_redirect_to_another_port_is_refused(self, redmine, other):
        path = "/users/current.json"
        redmine.redirect(path, f"http://127.0.0.1:{other.port}{path}")
        other.json(path, USER)

        with pytest.raises(_client.RedirectRefusedError):
            _client._new_client(**KEY).user.get("current")

        assert other.received == []

    @pytest.mark.parametrize("status", [302, 307, 308])
    def test_a_write_is_not_sent_on(self, redmine, other, status):
        path = "/issues/1.json"
        redmine.redirect(path, f"http://localhost:{other.port}{path}", status)
        other.routes[path] = (204, {}, b"")

        with pytest.raises(_client.RedirectRefusedError):
            _client._new_client(**KEY).issue.update(1, subject="private text")

        assert other.received == []

    def test_a_redirect_on_the_same_host_is_followed(self, redmine):
        redmine.redirect("/users/current.json", "/moved.json")
        redmine.json("/moved.json", USER)

        with pytest.warns(Warning, match="Redirect detected"):
            user = _client._new_client(**KEY).user.get("current")

        assert user.login == "someone"
        assert [r["credentials"] for r in redmine.received] == [
            {"X-Redmine-API-Key": "fake-key"}
        ] * 2

    def test_a_redirect_from_https_to_http_is_refused(self, monkeypatch):
        sent = []

        class Downgrade(BaseAdapter):
            def send(self, request, **kwargs):
                sent.append(request.url)
                response = Response()
                response.status_code = 302
                response.headers["Location"] = request.url.replace("https:", "http:")
                response.url, response.request = request.url, request
                response._content = b""
                return response

            def close(self):
                pass

        monkeypatch.setattr(_client, "REDMINE_URL", "https://redmine.invalid")
        client = _client._new_client(**KEY)
        client.engine.session.mount("https://", Downgrade())
        client.engine.session.mount("http://", Downgrade())

        with pytest.raises(_client.RedirectRefusedError):
            client.user.get("current")

        assert sent == ["https://redmine.invalid/users/current.json"]

    def test_an_upgrade_to_https_on_the_same_host_is_followed(self, monkeypatch):
        sent = []

        class Upgrade(BaseAdapter):
            def send(self, request, **kwargs):
                sent.append((request.url, request.headers.get("X-Redmine-API-Key")))
                response = Response()
                response.url, response.request = request.url, request
                response._content = b"{}"
                response.status_code = 200
                if request.url.startswith("http:"):
                    response.status_code = 302
                    response.headers["Location"] = request.url.replace(
                        "http:", "https:"
                    )
                return response

            def close(self):
                pass

        monkeypatch.setattr(_client, "REDMINE_URL", "http://redmine.invalid")
        client = _client._new_client(**KEY)
        client.engine.session.mount("https://", Upgrade())
        client.engine.session.mount("http://", Upgrade())

        # python-redmine reports the wrong scheme once the answer is in.
        with pytest.raises(HTTPProtocolError):
            client.user.get("current")

        assert sent == [
            ("http://redmine.invalid/users/current.json", "fake-key"),
            ("https://redmine.invalid/users/current.json", "fake-key"),
        ]


class TestErrorMessage:
    def test_it_names_the_address_and_nothing_else_from_the_redirect(self, redmine):
        redmine.redirect(
            "/users/current.json", "https://u:pw@new.example:8443/login?back=secret"
        )
        with pytest.raises(_client.RedirectRefusedError) as raised:
            _client._new_client(**KEY).user.get("current")

        result = _handle_redmine_error(raised.value, "reading the user")

        assert result["code"] == "REDIRECT_REFUSED"
        assert "https://new.example:8443" in result["error"]
        assert "REDMINE_URL" in result["error"]
        for leaked in ("pw", "secret", "/login", "fake-key"):
            assert leaked not in result["error"]

    @pytest.mark.parametrize("port", ["99999", "abc"])
    def test_an_address_with_a_bad_port_is_still_named(self, port):
        error = _client.RedirectRefusedError(f"http://new.example:{port}/x")

        assert error.address == "http://new.example"

    async def test_a_tool_returns_it(self, redmine, other, monkeypatch):
        path = "/attachments/7.json"
        redmine.redirect(path, f"http://localhost:{other.port}{path}")
        monkeypatch.setattr(_client, "redmine", _client._new_client(**KEY))

        result = await get_redmine_attachment(7)

        assert result["code"] == "REDIRECT_REFUSED"
        assert other.received == []


class TestDownloads:
    @pytest.mark.parametrize(
        "credentials", [KEY, SWITCH, BASIC, BEARER], ids=["key", "su", "basic", "oauth"]
    )
    def test_another_host_gets_no_credentials(self, redmine, other, credentials):
        redmine.redirect("/file", f"http://localhost:{other.port}/stored")
        other.routes["/stored"] = (200, {}, b"content")
        client = _client._new_client(**credentials)

        with pytest.warns(Warning, match="Redirect detected"):
            response = client.download(f"{client.url}/file")

        assert response.content == b"content"
        assert [r["credentials"] for r in other.received] == [{}]

    def test_another_port_gets_no_netrc_login_or_cookie(
        self, redmine, other, monkeypatch, tmp_path
    ):
        """Both ignore the port, on every hop after leaving Redmine."""
        netrc = tmp_path / "netrc"
        netrc.write_text("machine 127.0.0.1 login user password fake-password\n")
        monkeypatch.setenv("NETRC", str(netrc))
        redmine.routes["/file"] = (
            302,
            {
                "Location": f"http://127.0.0.1:{other.port}/stored",
                "Set-Cookie": "_redmine_session=fake-session; Path=/",
            },
            b"",
        )
        other.redirect("/stored", "/moved")
        other.routes["/moved"] = (200, {}, b"content")
        client = _client._new_client(**KEY)

        with pytest.warns(Warning, match="Redirect detected"):
            client.download(f"{client.url}/file")

        assert [r["credentials"] for r in other.received] == [{}, {}]

    def test_the_same_host_still_gets_them(self, redmine):
        redmine.redirect("/file", "/stored")
        redmine.routes["/stored"] = (200, {}, b"content")
        client = _client._new_client(**SWITCH)

        with pytest.warns(Warning, match="Redirect detected"):
            client.download(f"{client.url}/file")

        assert redmine.received[1]["credentials"] == {
            "X-Redmine-API-Key": "fake-key",
            "X-Redmine-Switch-User": "bob",
        }


class TestGetRedmineAttachment:
    @pytest.mark.parametrize("prefix", ["", "/redmine"])
    async def test_it_downloads_from_the_configured_redmine(
        self, redmine, other, monkeypatch, tmp_path, prefix
    ):
        """Whatever host ``content_url`` names."""
        path = "/attachments/download/7/a.txt"
        redmine.json(
            f"{prefix}/attachments/7.json",
            {
                "attachment": {
                    "id": 7,
                    "filename": "a.txt",
                    "content_type": "text/plain",
                    "content_url": f"http://localhost:{other.port}{path}",
                }
            },
        )
        redmine.routes[f"{prefix}/attachments/download/7"] = (200, {}, b"right")
        other.routes[path] = (200, {}, b"wrong")
        monkeypatch.setattr(_client, "REDMINE_URL", _client.REDMINE_URL + prefix)
        monkeypatch.setattr(_client, "redmine", _client._new_client(**KEY))
        monkeypatch.setenv("ATTACHMENTS_DIR", str(tmp_path))
        monkeypatch.setenv("PUBLIC_HOST", "")
        monkeypatch.setenv("SERVER_HOST", "127.0.0.1")

        result = await get_redmine_attachment(7)

        assert other.received == []
        with open(result["file_path"], "rb") as downloaded:
            assert downloaded.read() == b"right"
        assert result["filename"] == "a.txt"
