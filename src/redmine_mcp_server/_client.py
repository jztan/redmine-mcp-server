"""Redmine client factory and connection-level config.

Owns:
  - Module-level REDMINE_URL / REDMINE_API_KEY / REDMINE_USERNAME /
    REDMINE_PASSWORD / REDMINE_AUTH_MODE / SSL config (read once from env).
  - The cached `_legacy_client` singleton and the `redmine` module-level var.
  - `_get_redmine_client()` -- the single entry point used by every MCP tool.

In OAuth mode, the per-request Bearer token is retrieved via FastMCP's
`get_access_token()` dependency (from `fastmcp.server.dependencies`),
which reads the AccessToken injected by RemoteAuthProvider after
RFC 7662 introspection succeeds.

Tests patch this module's attributes directly, e.g.
``patch("redmine_mcp_server._client.REDMINE_API_KEY", "...")`` or
``patch("redmine_mcp_server._client.Redmine")``.
"""

import asyncio
import contextlib
import hashlib
import logging
import os
import threading
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional, Union
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from fastmcp.server.dependencies import (  # noqa: F401 (read via globals())
    get_access_token,
    get_http_request,
)
from redminelib import Redmine
from redminelib.engines import SyncEngine

from ._env import get_redmine_timeout, get_redmine_user_agent

logger = logging.getLogger("redmine_mcp_server")

# Load environment variables from .env file before reading Redmine config.
# Search order: current working directory first, then package directory.
_env_paths = [
    Path.cwd() / ".env",  # User's current working directory (highest priority)
    Path(__file__).parent.parent.parent / ".env",  # Package directory (fallback)
]

_env_loaded = False
for _env_path in _env_paths:
    if _env_path.exists():
        load_dotenv(dotenv_path=str(_env_path))
        logger.info(f"Loaded .env from: {_env_path}")
        _env_loaded = True
        break

if not _env_loaded:
    # Try default load_dotenv() behavior as final fallback
    load_dotenv()

# Load Redmine configuration
REDMINE_URL = os.getenv("REDMINE_URL")
REDMINE_USERNAME = os.getenv("REDMINE_USERNAME")
REDMINE_PASSWORD = os.getenv("REDMINE_PASSWORD")
REDMINE_API_KEY = os.getenv("REDMINE_API_KEY")

# Auth mode:
# - "oauth" and "oauth-proxy" use per-request Bearer tokens via FastMCP auth.
# - "legacy" uses REDMINE_API_KEY or REDMINE_USERNAME/REDMINE_PASSWORD (default).
REDMINE_AUTH_MODE = os.getenv("REDMINE_AUTH_MODE", "legacy").lower()

# SSL Configuration (optional)
REDMINE_SSL_VERIFY = os.getenv("REDMINE_SSL_VERIFY", "true").lower() == "true"
REDMINE_SSL_CERT = os.getenv("REDMINE_SSL_CERT")
REDMINE_SSL_CLIENT_CERT = os.getenv("REDMINE_SSL_CLIENT_CERT")


def _resolve_ssl_verify() -> Union[bool, str]:
    """Resolve the verify setting: False, a validated CA path, or True."""
    if not REDMINE_SSL_VERIFY:
        return False
    if REDMINE_SSL_CERT:
        cert_path = Path(REDMINE_SSL_CERT).resolve()
        if not cert_path.exists():
            raise FileNotFoundError(
                f"SSL certificate not found: {REDMINE_SSL_CERT} "
                f"(resolved to: {cert_path})"
            )
        if not cert_path.is_file():
            raise ValueError(
                f"SSL certificate path must be a file, not directory: {cert_path}"
            )
        return str(cert_path)
    return True


def _resolve_client_cert() -> Optional[Union[str, tuple]]:
    """Resolve the client certificate for mutual TLS, if configured."""
    if not REDMINE_SSL_CLIENT_CERT:
        return None
    if "," in REDMINE_SSL_CLIENT_CERT:
        cert, key = REDMINE_SSL_CLIENT_CERT.split(",", 1)
        return (cert.strip(), key.strip())
    return REDMINE_SSL_CLIENT_CERT


def _proxies_from_env() -> dict:
    """Read proxy settings from the environment for the Redmine URL.

    Needed because pinning ``trust_env=False`` on the session (see
    ``_build_requests_config``) also switches off requests' own proxy
    env handling, including NO_PROXY.
    """
    from requests.utils import getproxies, should_bypass_proxies

    url = globals()["REDMINE_URL"]
    try:
        if url and should_bypass_proxies(url, no_proxy=None):
            return {}
    except Exception:  # malformed URL: fall through to the env proxies
        pass
    return getproxies()


def _warn_on_conflicting_ssl_env() -> None:
    """Name environment variables that fight an explicit SSL setting.

    Both cases below produced the same "certificate verify failed" symptom in
    issue #197, so say out loud what is present instead of leaving the next
    reporter to guess.
    """
    ca_vars = [v for v in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE") if os.getenv(v)]
    if ca_vars:
        logger.warning(
            "Ignoring CA bundle from the environment (%s) for Redmine "
            "connections: REDMINE_SSL_VERIFY / REDMINE_SSL_CERT takes "
            "precedence.",
            ", ".join(ca_vars),
        )

    proxy_vars = [
        v
        for v in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")
        if (os.getenv(v) or "").lower().startswith("https://")
    ]
    if proxy_vars:
        logger.warning(
            "An HTTPS proxy is configured (%s). Its own certificate is "
            "verified regardless of REDMINE_SSL_VERIFY, and a failure there "
            "is reported against the Redmine host.",
            ", ".join(proxy_vars),
        )


# Build SSL requests config from environment (used by _get_redmine_client)
def _build_requests_config() -> dict:
    requests_config = {}
    verify = _resolve_ssl_verify()
    if verify is False:
        requests_config["verify"] = False
        logger.warning("SSL verification is DISABLED - use only for development!")
    elif verify is not True:
        requests_config["verify"] = verify
        logger.info(f"Using custom SSL certificate: {verify}")

    client_cert = _resolve_client_cert()
    if client_cert is not None:
        requests_config["cert"] = client_cert
        logger.info("Using client certificate for mutual TLS")

    if "verify" in requests_config:
        _warn_on_conflicting_ssl_env()
        # requests fills an unset per-request `verify` from REQUESTS_CA_BUNDLE
        # / CURL_CA_BUNDLE, and that value beats `session.verify`. Since
        # python-redmine never passes a per-request verify, an env CA bundle
        # would silently override an explicit REDMINE_SSL_VERIFY/REDMINE_SSL_CERT
        # choice. Ignoring the environment keeps our decision authoritative;
        # proxies are carried over by hand because trust_env covers those too.
        requests_config["trust_env"] = False
        proxies = _proxies_from_env()
        if proxies:
            requests_config["proxies"] = proxies

    user_agent = get_redmine_user_agent()
    if user_agent:
        # python-redmine and our own sessions setattr() this onto
        # `session.headers`, which replaces requests' defaults (Accept,
        # Accept-Encoding, Connection) rather than adding to them: start
        # from those defaults so only the agent changes.
        from requests.utils import default_headers

        headers = default_headers()
        headers["User-Agent"] = user_agent
        requests_config["headers"] = headers

    return requests_config


def url_address(url: str) -> str:
    """Scheme, host and port of a URL that Redmine redirected to.

    The rest is whatever the answering server put there, and may carry
    credentials.
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    try:
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:  # not a number, or out of range
        port = ""
    return f"{parsed.scheme}://{host}{port}"


def is_other_host(url: str) -> bool:
    """Whether a URL is somewhere credentials for Redmine must not go."""
    try:
        # As requests writes it: an internationalised host name in punycode.
        redmine = requests.Request("GET", REDMINE_URL).prepare().url
    except requests.exceptions.RequestException:
        redmine = ""
    return requests.Session().should_strip_auth(redmine, url)


class RedirectRefusedError(Exception):
    """Redmine answered an API request with a redirect to another address."""

    def __init__(self, url: str) -> None:
        self.address = url_address(url)
        super().__init__(f"Redirect to {self.address} refused")


class _RedmineSession(requests.Session):
    """A session that keeps Redmine credentials with the configured Redmine.

    On a redirect to another host or port, or from https to http, requests
    drops ``Authorization`` but resends every other header, the API key among
    them, and the body on a 307 or 308. ``rebuild_auth`` runs before each
    redirected request is sent, so raising there means nothing leaves.
    """

    # An API call is refused: past the credentials, its body and its answer
    # belong to Redmine too. A download may be redirected to file storage, so
    # it goes on without the credentials.
    follow_to_other_hosts = False

    def rebuild_auth(self, prepared_request, response):
        # Compared with the first request too, not only the previous one: a
        # second redirect within the other host has not come back to Redmine.
        first = response.history[0] if response.history else response
        if any(
            self.should_strip_auth(r.request.url, prepared_request.url)
            for r in (first, response)
        ):
            if not self.follow_to_other_hosts:
                raise RedirectRefusedError(prepared_request.url)
            for header in (
                "X-Redmine-API-Key",
                "X-Redmine-Switch-User",
                "Authorization",
                "Cookie",
            ):
                prepared_request.headers.pop(header, None)
            # Not super(): it adds a .netrc login, which ignores the port.
            return
        super().rebuild_auth(prepared_request, response)

    def send(self, request, **kwargs):
        # requests reuses the first request's certificate settings for every
        # redirect, but REDMINE_SSL_* describes Redmine only. Another host is
        # always checked, and never sees the client certificate.
        if not is_other_host(request.url):
            return super().send(request, **kwargs)
        configured = kwargs.get("verify")
        kwargs["cert"] = None
        kwargs["verify"] = (
            os.getenv("REQUESTS_CA_BUNDLE") or os.getenv("CURL_CA_BUNDLE") or True
        )
        try:
            return super().send(request, **kwargs)
        except requests.exceptions.SSLError:
            # Storage may also share Redmine's private CA.
            if not isinstance(configured, str) or configured == kwargs["verify"]:
                raise
            kwargs["verify"] = configured
            return super().send(request, **kwargs)


class TimeoutSyncEngine(SyncEngine):
    """SyncEngine that puts REDMINE_TIMEOUT on every request.

    redminelib drops a ``requests={"timeout": ...}`` config on the floor:
    ``SyncEngine.create_session()`` setattr()s it onto a ``requests.Session``,
    which has no ``timeout`` attribute that is read at request time, and
    ``BaseEngine.construct_request_kwargs()`` never builds one. Without this
    class a Redmine that accepts the connection and never answers hangs the
    call forever (issue #214).

    Injecting here rather than monkeypatching ``session.request`` matters:
    ``Redmine.session()`` re-instantiates ``engine.__class__``, and
    ``Redmine.download()`` uses that context manager, so a patched method
    would be silently dropped for attachment downloads. A subclass survives.

    The timeout is read per request, not captured at construction, so the
    cached legacy client picks up an env change without being rebuilt.

    Its sessions are ``_RedmineSession``, for the same reason: every client
    and every ``Redmine.session()`` copy gets the redirect rules.
    """

    def __init__(self, **options):
        super().__init__(**options)
        # Only Redmine.download() asks for the raw response.
        self.session.follow_to_other_hosts = self.return_raw_response

    @staticmethod
    def create_session(**params):
        session = _RedmineSession()
        for param, value in params.items():
            setattr(session, param, value)
        return session

    def process_response(self, response):
        # python-redmine rejects any redirect between http and https. File
        # storage is often on https when Redmine is not, so a download may go
        # that way; the check reads the history, and nothing else does.
        if (
            self.return_raw_response
            and response.history
            and response.history[0].request.url.startswith("http:")
            and response.request.url.startswith("https:")
        ):
            response.history = []
        return super().process_response(response)

    @staticmethod
    def construct_request_kwargs(method, headers, params, data):
        kwargs = SyncEngine.construct_request_kwargs(method, headers, params, data)
        timeout = get_redmine_timeout()
        if timeout is not None:
            kwargs.setdefault("timeout", timeout)
        return kwargs


def _new_client(**kwargs) -> Redmine:
    """Build a Redmine client with this server's connection-level defaults.

    Every client must carry ``engine=TimeoutSyncEngine`` and the SSL/proxy
    config from ``_build_requests_config()``. Routing all construction through
    here keeps that true for auth modes added later; the previous shape
    repeated each branch with and without a ``requests=`` config, so a new
    connection setting could reach half the call sites.

    A caller-supplied ``requests`` dict (the OAuth Authorization header) is
    merged on top of the shared config rather than replacing it.
    """
    g = globals()
    requests_config = _build_requests_config()
    caller_requests = kwargs.pop("requests", None)
    if caller_requests:
        merged = {**requests_config, **caller_requests}
        # The caller's headers (an Authorization header) must not drop the
        # shared ones (REDMINE_USER_AGENT), nor the other way round.
        if "headers" in requests_config and "headers" in caller_requests:
            headers = requests_config["headers"].copy()
            headers.update(caller_requests["headers"])
            merged["headers"] = headers
        requests_config = merged
    if requests_config:
        kwargs["requests"] = requests_config
    return g["Redmine"](g["REDMINE_URL"], engine=TimeoutSyncEngine, **kwargs)


def httpx_ssl_kwargs(url: Optional[str] = None) -> dict:
    """Return `verify`/`cert`/`headers` kwargs for an httpx client talking to Redmine.

    httpx defaults to full verification and knows nothing about
    REDMINE_SSL_VERIFY / REDMINE_SSL_CERT, so every httpx call site aimed at
    the configured Redmine server has to pass these explicitly. The same goes
    for REDMINE_USER_AGENT, carried as a client-level ``headers`` entry:
    a caller that sets client-level headers of its own must merge them.

    When ``url`` is given, the settings apply only if it points at the
    configured Redmine host, so a relaxed setting never follows a download
    to a third-party host.
    """
    if url is not None and not _is_redmine_host(url):
        return {}

    kwargs: dict = {}
    verify = _resolve_ssl_verify()
    if verify is not True:
        kwargs["verify"] = verify
    client_cert = _resolve_client_cert()
    if client_cert is not None:
        kwargs["cert"] = client_cert
    user_agent = get_redmine_user_agent()
    if user_agent:
        kwargs["headers"] = {"User-Agent": user_agent}
    return kwargs


def _is_redmine_host(url: str) -> bool:
    """Whether `url` points at the same host:port as REDMINE_URL."""
    redmine_url = globals()["REDMINE_URL"]
    if not redmine_url:
        return False
    try:
        target = urlparse(url)
        configured = urlparse(redmine_url)
    except ValueError:
        return False
    return (target.hostname, target.port, target.scheme) == (
        configured.hostname,
        configured.port,
        configured.scheme,
    )


# Warn at import time if Redmine config is missing or incomplete.
if not REDMINE_URL:
    logger.warning(
        "REDMINE_URL not set. "
        "Please create a .env file in your working directory with REDMINE_URL defined."
    )
elif REDMINE_AUTH_MODE not in {
    "oauth",
    "oauth-proxy",
    "legacy-per-user",
    "api-key-login",
} and not (REDMINE_API_KEY or (REDMINE_USERNAME and REDMINE_PASSWORD)):
    logger.warning(
        "No Redmine authentication configured. "
        "Please set REDMINE_API_KEY or REDMINE_USERNAME/REDMINE_PASSWORD "
        "in your .env file, or set REDMINE_AUTH_MODE=oauth or oauth-proxy."
    )

if REDMINE_AUTH_MODE == "legacy-per-user" and REDMINE_API_KEY:
    logger.info(
        "legacy-per-user mode: ignoring REDMINE_API_KEY from env; per-request "
        "X-Redmine-API-Key headers are used instead."
    )
if REDMINE_AUTH_MODE == "api-key-login" and REDMINE_API_KEY:
    logger.info(
        "api-key-login mode: ignoring REDMINE_API_KEY from env; each caller "
        "brings their own key through the browser login."
    )


# Test-compatibility hook: existing unit tests patch this module-level variable
# directly. When non-None, _get_redmine_client() returns it immediately.
# In production this stays None and per-request auth is always used.
redmine: Optional[Redmine] = None

# Cached legacy-mode client — avoids recreating Redmine() on every tool call
# when running without OAuth.
#
# Tests patch this module attribute directly, so it stays the authoritative
# override: when it is not None it is returned as is. The automatic cache lives
# in a threading.local() instead, because tools now run in worker threads and
# a requests.Session is not documented as thread-safe (issue #216).
_legacy_client: Optional[Redmine] = None

_legacy_client_local = threading.local()


def _reset_legacy_client_cache() -> None:
    """Drop the per-thread cached legacy client.

    Used by the test suite so a test patching ``_legacy_client`` to None gets a
    freshly built client rather than one cached by an earlier test.
    """
    if hasattr(_legacy_client_local, "client"):
        del _legacy_client_local.client


def _build_legacy_client() -> Redmine:
    """Build a Redmine client using legacy credentials (API key or user/pass).

    Resolves REDMINE_URL / REDMINE_API_KEY / REDMINE_USERNAME / REDMINE_PASSWORD
    and the `Redmine` class via this module's attributes so tests patching
    ``_client.REDMINE_*`` / ``_client.Redmine`` are honored.
    """
    # Read attributes via globals() so tests using patch.object(_client, ...)
    # observe the override at call time.
    g = globals()
    if g["REDMINE_API_KEY"]:
        return _new_client(key=g["REDMINE_API_KEY"])
    elif g["REDMINE_USERNAME"] and g["REDMINE_PASSWORD"]:
        return _new_client(
            username=g["REDMINE_USERNAME"],
            password=g["REDMINE_PASSWORD"],
        )
    else:
        raise RuntimeError(
            "No Redmine authentication available. "
            "Set REDMINE_AUTH_MODE=oauth or oauth-proxy, or configure "
            "REDMINE_API_KEY / REDMINE_USERNAME+REDMINE_PASSWORD."
        )


# When true, _get_redmine_client() skips the event-loop check. Only for
# callers that are provably non-blocking or for tests exercising the client
# factory directly.
_loop_thread_allowed: ContextVar[bool] = ContextVar(
    "_loop_thread_allowed", default=False
)


@contextlib.contextmanager
def allow_loop_thread():
    """Temporarily permit _get_redmine_client() on the event loop thread."""
    token = _loop_thread_allowed.set(True)
    try:
        yield
    finally:
        _loop_thread_allowed.reset(token)


def _reject_event_loop_thread() -> None:
    """Fail loudly if a blocking client is being built on the event loop.

    python-redmine is synchronous, so every call made through this client
    blocks whichever thread it runs on. On the event loop that stalls every
    other request, including the /health probe (issue #216). Tools must go
    through ``@offloaded`` or ``in_thread()``; inside a worker thread there is
    no running loop, so this check is a no-op there.
    """
    if _loop_thread_allowed.get():
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError(
        "_get_redmine_client() was called on the event loop thread. Blocking "
        "Redmine calls must run inside @offloaded or in_thread() so a hung "
        "server cannot stall other requests. See issue #216."
    )


@dataclass(frozen=True)
class RequestCredential:
    """The Redmine credential the current request carries (#440).

    ``kind`` names the auth path it came from; exactly one of ``api_key``,
    ``bearer`` or ``basic`` is set.
    """

    kind: Literal["api-key-login", "bearer", "per-user", "legacy"]
    api_key: Optional[str] = None
    bearer: Optional[str] = None
    basic: Optional[tuple[str, str]] = None

    def httpx_kwargs(self) -> dict:
        """Keyword arguments that authenticate an httpx request with it."""
        if self.api_key:
            return {"headers": {"X-Redmine-API-Key": self.api_key}}
        if self.bearer:
            return {"headers": {"Authorization": f"Bearer {self.bearer}"}}
        return {"auth": self.basic}

    def cache_key(self) -> str:
        """A stable key that never contains the secret itself."""
        secret = self.api_key or self.bearer or "\0".join(self.basic or ())
        return f"{self.kind}:" + hashlib.sha256(secret.encode()).hexdigest()


def resolve_request_credential(*, strict: bool) -> Optional[RequestCredential]:
    """Work out whose Redmine credential this request carries, without I/O.

    The branch order is the one ``_get_redmine_client`` has always used.
    ``strict=True`` raises ``PerUserAuthError`` where the client builder
    must refuse; ``strict=False`` returns ``None`` instead. Legacy mode with
    no credentials returns ``None`` in both, since ``_build_legacy_client``
    owns that error.
    """
    from ._per_user import PerUserAuthError

    g = globals()

    # api-key-login: the caller's own Redmine key rides on the verified
    # token's claims. This must be checked BEFORE the bearer branch below,
    # which fires on the mere presence of an access token without comparing
    # the mode -- in this mode one is always present, so the bearer would be
    # forwarded to Redmine, which knows nothing about it.
    if g["REDMINE_AUTH_MODE"] == "api-key-login":
        token = g["get_access_token"]()
        claims = getattr(token, "claims", None) if token is not None else None
        key = claims.get("redmine_api_key") if isinstance(claims, dict) else None
        if not isinstance(key, str) or not key:
            if not strict:
                return None
            raise PerUserAuthError(
                "api-key-login: no Redmine API key is bound to this request. "
                "Reconnect to sign in again."
            )
        return RequestCredential(kind="api-key-login", api_key=key)

    # trusted-header: the request runs as the user the proxy names, through
    # the administrator key plus X-Redmine-Switch-User, which only
    # _get_redmine_client sets up, after a Redmine lookup. No credential here
    # can carry that, and falling through would hand out the bare
    # administrator key as a legacy one.
    if g["REDMINE_AUTH_MODE"] == "trusted-header":
        if not strict:
            return None
        raise PerUserAuthError(
            "trusted-header: the request carries no credential of its own; "
            "Redmine calls go through _get_redmine_client."
        )

    # OAuth mode: per-request bearer token from FastMCP's native auth.
    # get_access_token() returns None outside an authenticated request
    # (e.g., legacy mode, or background tasks).
    access_token = g["get_access_token"]()
    if access_token is not None and access_token.token:
        return RequestCredential(kind="bearer", bearer=access_token.token)

    # legacy-per-user mode: per-request key from the X-Redmine-API-Key header.
    if g["REDMINE_AUTH_MODE"] == "legacy-per-user":
        from ._per_user import resolve_per_user_key

        try:
            request = g["get_http_request"]()
        except RuntimeError:
            request = None
        try:
            key = resolve_per_user_key(request)
        except PerUserAuthError:
            if strict:
                raise
            return None
        return RequestCredential(kind="per-user", api_key=key)

    if g["REDMINE_API_KEY"]:
        return RequestCredential(kind="legacy", api_key=g["REDMINE_API_KEY"])
    if g["REDMINE_USERNAME"] and g["REDMINE_PASSWORD"]:
        return RequestCredential(
            kind="legacy", basic=(g["REDMINE_USERNAME"], g["REDMINE_PASSWORD"])
        )
    return None


def _get_redmine_client() -> Redmine:
    _reject_event_loop_thread()

    # Read this module's attributes via globals() so tests patching
    # `_client.redmine`, `_client._legacy_client`, and `_client.Redmine`
    # are observed at call time.
    g = globals()

    if g["redmine"] is not None:
        return g["redmine"]

    # trusted-header: an authenticating proxy names the caller's Redmine
    # login in a request header, and every call switches to that user through
    # the administrator key, once Redmine confirms the key is still an
    # administrator's. Decided by the mode alone, before
    # resolve_request_credential, which would hand back the bare
    # administrator key as a legacy credential.
    if g["REDMINE_AUTH_MODE"] == "trusted-header":
        from ._trusted_header import resolve_trusted_login

        try:
            request = get_http_request()
        except RuntimeError:
            request = None
        login = resolve_trusted_login(request)  # raises PerUserAuthError
        return _new_client(key=g["REDMINE_API_KEY"], impersonate=login)

    cred = resolve_request_credential(strict=True)

    if cred is not None and cred.kind == "api-key-login":
        return _new_client(key=cred.api_key)

    if cred is not None and cred.kind == "bearer":
        # Per-request client with Bearer token (cannot be cached)
        headers = {"Authorization": f"Bearer {cred.bearer}"}
        return _new_client(requests={"headers": headers})

    if cred is not None and cred.kind == "per-user":
        from ._per_user import maybe_log_identity, validate_key_with_redmine

        # Redmine serves an unknown key as anonymous on public data (#290).
        validate_key_with_redmine(cred.api_key)  # raises PerUserAuthError on 401
        client = _new_client(key=cred.api_key)
        maybe_log_identity(client, cred.api_key)
        return client

    # Legacy mode: an explicitly set module attribute wins (tests patch it),
    # otherwise use the per-thread cache.
    if g["_legacy_client"] is not None:
        return g["_legacy_client"]

    client = getattr(_legacy_client_local, "client", None)
    if client is None:
        client = _build_legacy_client()
        _legacy_client_local.client = client
    return client
