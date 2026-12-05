"""List ``create_upload_ticket`` only when the server has an address (#480).

The tool answers with an ``upload_url`` the caller POSTs a file to. A server
with no address a caller could reach (stdio, or HTTP without ``PUBLIC_HOST``
or a routable ``SERVER_HOST``) cannot hand one out, so offering the tool only
leads a model away from the routes that work there (``file_path``, inline
content). Tools that need the address register with :data:`ADDRESS_TAG`;
``main.py`` runs :func:`apply_address_visibility` once at startup, and the
server's stdio hook hides the tag again for any stdio start.

The tool's own "no address" error stays, for direct Python callers and the
unit tests, which invoke the function object.

Transforms are re-entrant (the later ``enable``/``disable`` wins), so tests
can change the environment and re-apply without reloading modules.
"""

import logging
from typing import Any

from ._env import _is_stdio_transport
from ._public_url import _public_base_url

logger = logging.getLogger(__name__)

ADDRESS_TAG = "needs-public-url"


def apply_address_visibility(mcp: Any) -> bool:
    """Show or hide the address-gated tools. Returns True when they are listed."""
    tags = {ADDRESS_TAG}
    if _public_base_url() is not None:
        mcp.enable(tags=tags)
        return True
    mcp.disable(tags=tags)
    # Hidden is the normal state over stdio; over HTTP it usually means
    # PUBLIC_HOST was left out, which an operator should notice.
    level = logging.DEBUG if _is_stdio_transport() else logging.INFO
    logger.log(
        level,
        "create_upload_ticket hidden from tools/list: this server has no "
        "address a caller could POST to (stdio, or no PUBLIC_HOST / routable "
        "SERVER_HOST)",
    )
    return False


def enable_address_gated_tools(mcp: Any) -> None:
    """List the address-gated tools regardless of the environment (tests)."""
    mcp.enable(tags={ADDRESS_TAG})
