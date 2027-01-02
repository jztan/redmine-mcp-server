"""Error handling: redminelib exception → user-friendly dict translation."""

import logging
import re
from typing import Any, Dict, Optional

from redminelib.exceptions import (
    AuthError,
    ConflictError,
    ForbiddenError,
    HTTPProtocolError,
    ImpersonateError,
    ResourceNotFoundError,
    ServerError,
    UnknownError,
    ValidationError,
    VersionMismatchError,
)
from requests.exceptions import (
    ConnectionError as RequestsConnectionError,
    ConnectTimeout as RequestsConnectTimeout,
    SSLError as RequestsSSLError,
    Timeout as RequestsTimeout,
)
from urllib3.exceptions import TimeoutError as Urllib3TimeoutError

logger = logging.getLogger("redmine_mcp_server")


# Patterns for secrets that must never appear in returned error messages.
# Logs still see the raw message, but API responses get the redacted version.
_SECRET_SCRUB_PATTERNS = [
    # Redmine REST API key in URL query string: ?key=..., &key=...
    (re.compile(r"([?&]key=)[^&\s\"']+", re.IGNORECASE), r"\1[redacted]"),
    # X-Redmine-API-Key header values
    (re.compile(r"(X-Redmine-API-Key:\s*)\S+", re.IGNORECASE), r"\1[redacted]"),
    # Bearer tokens in Authorization headers or anywhere else
    (re.compile(r"(Bearer\s+)\S+", re.IGNORECASE), r"\1[redacted]"),
    # HTTP basic auth embedded in URL: https://user:pass@host
    (re.compile(r"(https?://)[^/@\s]+:[^/@\s]+@"), r"\1[redacted]@"),
    # Authorization: Basic <base64> header (username/password auth mode)
    (
        re.compile(r"(Authorization:\s*Basic\s+)[A-Za-z0-9+/=]+", re.IGNORECASE),
        r"\1[redacted]",
    ),
]


_READ_ONLY_ERROR = {
    "error": "This server is in read-only mode (REDMINE_MCP_READ_ONLY=true). "
    "Write operations are disabled.",
    "code": "READ_ONLY",
}

_DELETE_DISABLED_ERROR = {
    "error": "Deletes are disabled on this server "
    "(REDMINE_MCP_DISABLE_DELETE=true). Reads, creates and updates still work.",
    "code": "DELETE_DISABLED",
}


def _scrub_error_message(message: str) -> str:
    """Redact common secret patterns from an error message.

    Removes API keys, Bearer tokens, and basic-auth credentials that may
    appear when an exception stringifies a URL. Used before any error
    detail is returned to an MCP caller.
    """
    if not message:
        return message
    scrubbed = message
    for pattern, replacement in _SECRET_SCRUB_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    # Also redact the configured API key if it happens to appear verbatim.
    from . import _client  # lazy import to avoid circular

    redmine_api_key = _client.REDMINE_API_KEY
    if redmine_api_key and redmine_api_key in scrubbed:
        scrubbed = scrubbed.replace(redmine_api_key, "[redacted]")

    # In api-key-login mode the key that matters is not in the environment but
    # bound to this request's token, so the check above would miss it.
    for bound_key in _bound_api_keys():
        if bound_key in scrubbed:
            scrubbed = scrubbed.replace(bound_key, "[redacted]")
    return scrubbed


def _bound_api_keys() -> list:
    """The current request's bound Redmine key, if there is one.

    Reads a contextvar, which ``asyncio.to_thread`` copies into the worker, so
    this resolves on the offloaded path where tool errors are actually built.
    Any failure is swallowed: scrubbing must never be the reason a tool
    raises.
    """
    try:
        from fastmcp.server.dependencies import get_access_token

        token = get_access_token()
        claims = getattr(token, "claims", None) if token is not None else None
        key = claims.get("redmine_api_key") if isinstance(claims, dict) else None
        return [key] if isinstance(key, str) and key else []
    except Exception:
        return []


def _timeout_budget_hint() -> str:
    """Describe the configured timeout for inclusion in an error message."""
    from ._env import get_redmine_timeout  # lazy import avoids circular

    timeout = get_redmine_timeout()
    if timeout is None:
        return "REDMINE_TIMEOUT is disabled"
    connect, read = timeout
    return f"REDMINE_TIMEOUT: connect {connect:g}s, read {read:g}s"


def _read_timeout_error(redmine_url: str) -> Dict[str, Any]:
    """Build the "did not respond in time" error dict for a read timeout."""
    return {
        "error": (
            f"Redmine at {redmine_url} did not respond in time "
            f"({_timeout_budget_hint()}). The server may be overloaded or "
            "the request too large. Raise or disable the limit with "
            "REDMINE_TIMEOUT."
        ),
        "code": "TIMEOUT",
    }


def _handle_redmine_error(
    e: Exception, operation: str, context: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Convert exceptions to user-friendly error messages with actionable guidance.
    """
    from . import _client  # lazy import to avoid circular

    context = context or {}
    redmine_url = _client.REDMINE_URL or "REDMINE_URL not configured"

    from ._per_user import PerUserAuthError  # lazy import avoids circular

    if isinstance(e, PerUserAuthError):
        return {"error": e.message, "code": "PER_USER_AUTH"}

    if isinstance(e, _client.RedirectRefusedError):
        logger.error(f"Redirect to {e.address} refused during {operation}")
        return {
            "error": (
                f"Redmine at {redmine_url} redirected the request to "
                f"{e.address}. The redirect was not followed, because it would "
                "send the request to a different address. If Redmine has "
                "moved there, set REDMINE_URL to its new address."
            ),
            "code": "REDIRECT_REFUSED",
        }

    # Redmine answers 412 when X-Redmine-Switch-User names a login that does
    # not exist or is not active (trusted-header mode).
    if isinstance(e, ImpersonateError):
        logger.warning(f"Redmine refused to switch user during {operation}")
        return {
            "error": (
                "Redmine refused to run this request as the user named by the "
                "authenticating proxy: that login does not exist in Redmine or "
                "the account is not active."
            ),
            "code": "PER_USER_AUTH",
        }

    # Check SSLError BEFORE ConnectionError (SSLError inherits from ConnectionError)
    if isinstance(e, RequestsSSLError):
        if e.request is not None and _client.is_other_host(e.request.url):
            # Not the exception: it quotes the path, and a storage URL is
            # often signed.
            failed = _client.url_address(e.request.url)
            logger.error(f"SSL error during {operation}: redirected to {failed}")
            return {
                "error": (
                    f"SSL/TLS error connecting to {failed}, where Redmine "
                    "redirected the download. Its certificate is checked "
                    "whatever REDMINE_SSL_VERIFY says. If it comes from a "
                    "private CA, set REQUESTS_CA_BUNDLE to a file with that CA "
                    "and the public CAs: it replaces the default list."
                ),
                "code": "SSL_ERROR",
            }
        logger.error(f"SSL error during {operation}: {e}")
        return {
            "error": (
                f"SSL/TLS error connecting to {redmine_url}. "
                "Please check: 1) SSL certificate validity, "
                "2) REDMINE_SSL_VERIFY setting, 3) REDMINE_SSL_CERT path"
            ),
            "code": "SSL_ERROR",
        }

    # Check Timeout BEFORE ConnectionError: ConnectTimeout inherits from both,
    # so the ConnectionError branch would otherwise swallow it and blame the
    # URL when the real cause is a server that stopped answering (#214).
    if isinstance(e, RequestsTimeout):
        logger.error(f"Timeout during {operation}: {e}")
        if isinstance(e, RequestsConnectTimeout):
            return {
                "error": (
                    f"Timed out connecting to Redmine at {redmine_url} "
                    f"({_timeout_budget_hint()}). Please check: "
                    "1) The host and port are reachable, "
                    "2) No firewall or proxy is dropping the connection"
                ),
                "code": "TIMEOUT",
            }
        return _read_timeout_error(redmine_url)

    # A stalled streaming download (e.g. get_redmine_attachment) does NOT
    # raise ReadTimeout: requests' iter_content() catches urllib3's
    # ReadTimeoutError and re-raises it wrapped in a plain ConnectionError
    # (see requests/models.py). Left unhandled, that would fall into the
    # ConnectionError branch below and blame the URL for a server that
    # started answering and then went silent mid-body (#214). Detect the
    # wrapped urllib3 timeout here so it gets the read-timeout message
    # instead. A genuine ConnectionError (refused, DNS failure) has no such
    # wrapped cause and still falls through unchanged.
    if (
        isinstance(e, RequestsConnectionError)
        and e.args
        and isinstance(e.args[0], Urllib3TimeoutError)
    ):
        logger.error(f"Streaming read timeout during {operation}: {e}")
        return _read_timeout_error(redmine_url)

    # Connection-level errors (from requests library)
    if isinstance(e, RequestsConnectionError):
        logger.error(f"Connection error during {operation}: {e}")
        return {
            "error": (
                f"Cannot connect to Redmine at {redmine_url}. "
                "Please check: 1) URL is correct, 2) Network is accessible, "
                "3) Redmine server is running"
            ),
            "code": "CONNECTION_FAILED",
        }

    # HTTP-level errors (from redminelib)
    if isinstance(e, AuthError):
        logger.error(f"Authentication failed during {operation}")
        # The code is what BindingRevocationMiddleware matches on to drop a
        # binding whose key Redmine no longer accepts. python-redmine raises
        # AuthError only for HTTP 401; 403 is ForbiddenError, so a permission
        # problem never reaches here and never costs anyone their session.
        if _client.REDMINE_AUTH_MODE == "api-key-login":
            return {
                "error": (
                    "Redmine rejected the API key bound to this session. It was "
                    "most likely reset or revoked in Redmine. Reconnect to sign "
                    "in again."
                ),
                "code": "AUTH_FAILED",
            }
        return {
            "error": (
                "Authentication failed. Please check your credentials: "
                "1) REDMINE_API_KEY is valid, or "
                "2) REDMINE_USERNAME and REDMINE_PASSWORD are correct"
            ),
            "code": "AUTH_FAILED",
        }

    if isinstance(e, ForbiddenError):
        logger.error(f"Access denied during {operation}")
        return {
            "error": (
                "Access denied. Your Redmine user lacks the required permission "
                "for this action. Contact your Redmine administrator."
            ),
            "code": "FORBIDDEN",
        }

    if isinstance(e, ServerError):
        logger.error(f"Redmine server error during {operation}: {e}")
        return {
            "error": (
                "Redmine server returned an internal error (HTTP 500). "
                "Check the Redmine server logs or contact your administrator."
            ),
            "code": "SERVER_ERROR",
        }

    if isinstance(e, ResourceNotFoundError):
        resource_type = context.get("resource_type", "resource")
        resource_id = context.get("resource_id", "")
        if resource_id:
            return {
                "error": f"{resource_type.capitalize()} {resource_id} not found.",
                "code": "NOT_FOUND",
            }
        return {"error": f"Requested {resource_type} not found.", "code": "NOT_FOUND"}

    if isinstance(e, ValidationError):
        logger.warning(f"Validation error during {operation}: {e}")
        return {
            "error": f"Validation failed: {_scrub_error_message(str(e))}",
            "code": "VALIDATION_FAILED",
        }

    if isinstance(e, ConflictError):
        resource_type = context.get("resource_type", "resource")
        logger.warning(f"Edit conflict during {operation}: {e}")
        return {
            "error": (
                f"Edit conflict: this {resource_type} changed on the server "
                "since it was read. Re-read it and retry."
            ),
            "code": "CONFLICT",
        }

    if isinstance(e, VersionMismatchError):
        return {"error": _scrub_error_message(str(e)), "code": "VERSION_MISMATCH"}

    if isinstance(e, HTTPProtocolError):
        logger.error(f"HTTP protocol error during {operation}: {e}")
        return {
            "error": (
                "HTTP/HTTPS protocol mismatch. Ensure REDMINE_URL uses the correct "
                "protocol (http:// or https://) matching your server configuration."
            ),
            "code": "PROTOCOL_MISMATCH",
        }

    if isinstance(e, UnknownError):
        logger.error(f"Unknown HTTP error during {operation}: status={e.status_code}")
        # python-redmine raises ServerError for 500 only; every other 5xx
        # arrives here and is still a server-side failure.
        is_server_error = isinstance(e.status_code, int) and 500 <= e.status_code < 600
        return {
            "error": f"Redmine returned HTTP {e.status_code}. Check server logs.",
            "code": "SERVER_ERROR" if is_server_error else "UNKNOWN_ERROR",
        }

    # Fallback — scrub the raw message before returning it to the caller.
    logger.error(f"Unexpected error during {operation}: {type(e).__name__}: {e}")
    return {
        "error": (
            f"An unexpected error occurred while {operation}: "
            f"{_scrub_error_message(str(e))}"
        ),
        "code": "UNKNOWN_ERROR",
    }
