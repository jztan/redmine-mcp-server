"""This server's externally reachable origin, if it has one.

Lives outside ``tools/`` because importing any tool module runs
``tools/__init__.py``, which registers every tool; the visibility pass, the
server's stdio hook and the staged-upload store all need this answer without
that side effect.
"""

import os
from typing import Optional

from ._env import _is_stdio_transport

# Bind addresses and loopback names: none of them is a URL a caller can reach.
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::", "::1"}


def _public_base_url() -> Optional[str]:
    """This server's externally reachable origin, or ``None`` when it has none.

    A non-empty ``PUBLIC_HOST`` always wins -- it is the operator saying the
    server is reachable there, as in a Docker port-forward where localhost
    really does work. Otherwise ``SERVER_HOST`` promotes only when it names
    something other than a bind address (it is commonly ``0.0.0.0``, which is
    not reachable as a URL). An empty or blank ``PUBLIC_HOST`` (an env-file
    line with no value) counts as unset; surrounding spaces are stripped.
    ``None`` means stdio-style deployment: there is
    no URL to hand anyone, so callers fall back to a local file path.

    Under any stdio start (``REDMINE_MCP_TRANSPORT=stdio``, or a run that
    chose stdio itself, see ``_env.mark_stdio_runtime``) the answer is
    always ``None``, even with ``PUBLIC_HOST`` set: no HTTP server is
    listening, so a URL built from it would lead nowhere.

    Scheme: explicit ``PUBLIC_SCHEME`` wins; otherwise port 443 implies a
    TLS-terminating proxy upstream (#252). Default ports are omitted so the
    URL survives that proxy.
    """
    if _is_stdio_transport():
        return None
    public_host_env = (os.environ.get("PUBLIC_HOST") or "").strip()
    server_host_env = os.environ.get("SERVER_HOST")
    if public_host_env:
        public_host = public_host_env
    elif server_host_env and server_host_env not in _LOOPBACK_HOSTS:
        public_host = server_host_env
    else:
        return None

    public_port = os.getenv("PUBLIC_PORT", os.getenv("SERVER_PORT", "8000"))
    public_scheme = os.getenv("PUBLIC_SCHEME") or (
        "https" if public_port == "443" else "http"
    )
    default_port = {"http": "80", "https": "443"}.get(public_scheme)
    netloc = (
        public_host if public_port == default_port else f"{public_host}:{public_port}"
    )
    return f"{public_scheme}://{netloc}"
