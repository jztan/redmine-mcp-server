"""What the Redmine client does when Redmine answers with a redirect.

The servers here are real ones on the loopback interface, so a request that
should not have been sent shows up in ``received``. "Another host" is the same
machine under another name (``localhost`` instead of ``127.0.0.1``).
"""

import json
import os
import ssl
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from urllib.parse import urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from redminelib.exceptions import HTTPProtocolError
from requests.adapters import BaseAdapter
from requests.exceptions import SSLError
from requests.models import Request, Response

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

    def __init__(self, cert=None, client_ca=None):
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
                        "client_cert": bool(
                            isinstance(self.connection, ssl.SSLSocket)
                            and self.connection.getpeercert(binary_form=True)
                        ),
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
        if cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert)
            if client_ca:
                context.verify_mode = ssl.CERT_OPTIONAL
                context.load_verify_locations(client_ca)
            self._http.socket = context.wrap_socket(self._http.socket, server_side=True)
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


class TestFailedDownloads:
    """A download that fails leaves nothing in ATTACHMENTS_DIR."""

    @pytest.fixture
    def attachment(self, redmine, monkeypatch, tmp_path):
        redmine.json(
            "/attachments/7.json", {"attachment": {"id": 7, "filename": "a.txt"}}
        )
        redmine.routes["/attachments/download/7"] = (200, {}, b"content")
        monkeypatch.setattr(_client, "redmine", _client._new_client(**KEY))
        monkeypatch.setenv("ATTACHMENTS_DIR", str(tmp_path))
        return tmp_path

    async def test_when_the_server_refuses_the_file(self, redmine, attachment):
        redmine.routes["/attachments/download/7"] = (500, {}, b"")

        result = await get_redmine_attachment(7)

        assert result["code"] == "SERVER_ERROR"
        assert list(attachment.iterdir()) == []

    async def test_when_the_record_cannot_be_written(self, attachment, monkeypatch):
        def full_disk(*args, **kwargs):
            raise OSError("No space left on device")

        monkeypatch.setattr("redmine_mcp_server.tools.files.json.dump", full_disk)

        result = await get_redmine_attachment(7)

        assert "Failed to save metadata" in result["error"]
        assert list(attachment.iterdir()) == []

    @pytest.mark.parametrize(
        "expiry, failing", [("1h", None), ("inf", None), ("60", "rename")]
    )
    async def test_when_a_later_step_fails(
        self, attachment, monkeypatch, expiry, failing
    ):
        def fail(*args, **kwargs):
            raise OSError("Input/output error")

        monkeypatch.setenv("ATTACHMENT_EXPIRES_MINUTES", expiry)
        if failing:
            monkeypatch.setattr(f"redmine_mcp_server.tools.files.os.{failing}", fail)

        result = await get_redmine_attachment(7)

        assert "error" in result
        assert list(attachment.iterdir()) == []


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    """Makes self-signed certificates for 127.0.0.1 and localhost."""
    directory = tmp_path_factory.mktemp("certificates")

    def make(name):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(
                x509.SubjectAlternativeName(
                    [
                        x509.DNSName("localhost"),
                        x509.IPAddress(ip_address("127.0.0.1")),
                    ]
                ),
                critical=False,
            )
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256())
        )
        path = directory / f"{name}.pem"
        path.write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return str(path)

    return make


@pytest.fixture(scope="module")
def storage_cert(certificate):
    return certificate("storage")


@pytest.fixture
def storage(storage_cert):
    """File storage on https, on another host than Redmine."""
    server = _Server(storage_cert)
    server.routes["/stored"] = (200, {}, b"content")
    yield server
    server.close()


class TestDownloadsFromHttpToHttps:
    def test_the_file_is_returned(self, redmine, storage, storage_cert, monkeypatch):
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", storage_cert)
        redmine.redirect("/file", f"https://localhost:{storage.port}/stored")
        client = _client._new_client(**KEY)

        response = client.download(f"{client.url}/file")

        assert response.content == b"content"
        assert [r["credentials"] for r in storage.received] == [{}]


class TestSslSettingsOfDownloads:
    """REDMINE_SSL_* is about Redmine, not about where a download ends up."""

    @pytest.fixture(scope="class")
    def redmine_cert(self, certificate):
        return certificate("redmine")

    @pytest.fixture
    def download(self, redmine_cert, storage, monkeypatch):
        """Downloads from an https Redmine that redirects to the storage."""
        server = _Server(redmine_cert)
        server.redirect("/file", f"https://localhost:{storage.port}/stored")
        for name in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(_client, "REDMINE_URL", f"https://127.0.0.1:{server.port}")

        def run(verify=True, ca=None, client_cert=None):
            monkeypatch.setattr(_client, "REDMINE_SSL_VERIFY", verify)
            monkeypatch.setattr(_client, "REDMINE_SSL_CERT", ca)
            monkeypatch.setattr(_client, "REDMINE_SSL_CLIENT_CERT", client_cert)
            client = _client._new_client(**KEY)
            return client.download(f"{client.url}/file").content

        yield run
        server.close()

    def test_storage_is_checked_when_checks_are_off_for_redmine(
        self, download, storage
    ):
        with pytest.raises(SSLError):
            download(verify=False)

        assert storage.received == []

    @pytest.mark.parametrize("variable", ["REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"])
    def test_storage_may_use_a_certificate_the_system_trusts(
        self, download, redmine_cert, storage_cert, monkeypatch, variable
    ):
        monkeypatch.setenv(variable, storage_cert)

        assert download(ca=redmine_cert) == b"content"

    def test_storage_may_use_the_ca_configured_for_redmine(
        self, download, redmine_cert, storage_cert, tmp_path
    ):
        bundle = tmp_path / "bundle.pem"
        with open(redmine_cert) as one, open(storage_cert) as two:
            bundle.write_text(one.read() + two.read())

        assert download(ca=str(bundle)) == b"content"

    def test_storage_gets_no_client_certificate(
        self, redmine_cert, storage_cert, monkeypatch
    ):
        # Separate servers: this storage asks for a client certificate.
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", storage_cert)
        other = _Server(storage_cert, client_ca=redmine_cert)
        other.routes["/stored"] = (200, {}, b"content")
        server = _Server(redmine_cert, client_ca=redmine_cert)
        server.redirect("/file", f"https://localhost:{other.port}/stored")
        monkeypatch.setattr(_client, "REDMINE_URL", f"https://127.0.0.1:{server.port}")
        monkeypatch.setattr(_client, "REDMINE_SSL_CERT", redmine_cert)
        monkeypatch.setattr(_client, "REDMINE_SSL_CLIENT_CERT", redmine_cert)
        try:
            client = _client._new_client(**KEY)
            client.download(f"{client.url}/file")
        finally:
            server.close()
            other.close()

        assert [r["client_cert"] for r in server.received] == [True]
        assert [r["client_cert"] for r in other.received] == [False]

    def test_the_error_names_the_storage(self, download, storage):
        with pytest.raises(SSLError) as raised:
            download(verify=False)

        result = _handle_redmine_error(raised.value, "downloading")

        assert result["code"] == "SSL_ERROR"
        assert f"https://localhost:{storage.port}" in result["error"]
        assert "/stored" not in result["error"]
        assert _client.REDMINE_URL not in result["error"]

    def test_the_error_still_names_redmine_when_redmine_moved_to_https(
        self, monkeypatch
    ):
        monkeypatch.setattr(_client, "REDMINE_URL", "http://redmine.invalid")
        request = Request("GET", "https://redmine.invalid/issues.json").prepare()

        result = _handle_redmine_error(SSLError(request=request), "reading")

        assert "connecting to http://redmine.invalid." in result["error"]

    def test_a_signed_storage_url_is_not_logged(self, caplog):
        request = Request("GET", "https://files.invalid/a?sig=secret").prepare()
        error = SSLError("failed with url: /a?sig=secret", request=request)

        _handle_redmine_error(error, "downloading")

        assert "https://files.invalid" in caplog.text
        assert "secret" not in caplog.text

    @pytest.mark.parametrize(
        "configured, requested",
        [
            ("https://b\u00fccher.example", "https://xn--bcher-kva.example/x"),
            ("https://Redmine.example:443/sub/", "https://redmine.example/x"),
            ("http://redmine.example", "https://redmine.example/x"),
        ],
    )
    def test_redmine_is_recognised_however_its_url_is_written(
        self, monkeypatch, configured, requested
    ):
        monkeypatch.setattr(_client, "REDMINE_URL", configured)

        assert not _client.is_other_host(requested)

    @pytest.mark.parametrize("configured", [None, "", "not a url"])
    def test_without_a_usable_redmine_url_every_host_is_another(
        self, monkeypatch, configured
    ):
        monkeypatch.setattr(_client, "REDMINE_URL", configured)

        assert _client.is_other_host("https://files.example/x")
