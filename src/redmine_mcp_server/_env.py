"""Environment-variable accessor helpers."""

import os
from collections.abc import Callable
from pathlib import Path


def _is_true_env(var_name: str, default: str = "false") -> bool:
    """Parse common truthy env-var values."""
    return os.getenv(var_name, default).strip().lower() in {"1", "true", "yes", "on"}


def _is_read_only_mode() -> bool:
    """Check if the server is in read-only mode."""
    return _is_true_env("REDMINE_MCP_READ_ONLY", "false")


def _is_delete_disabled() -> bool:
    """Check if delete operations are refused (REDMINE_MCP_DISABLE_DELETE)."""
    return _is_true_env("REDMINE_MCP_DISABLE_DELETE", "false")


def _is_last_seen_journal_id_required() -> bool:
    """Check if update_redmine_issue requires last_seen_journal_id (#479)."""
    return _is_true_env("REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID", "false")


def _is_agile_enabled() -> bool:
    """Check if RedmineUP Agile plugin support is enabled."""
    return _is_true_env("REDMINE_AGILE_ENABLED", "false")


def _is_tags_enabled() -> bool:
    """Check if AlphaNodes additional_tags plugin support is enabled."""
    return _is_true_env("REDMINE_TAGS_ENABLED", "false")


def _is_checklists_enabled() -> bool:
    """Check if RedmineUP Checklists plugin support is enabled."""
    return _is_true_env("REDMINE_CHECKLISTS_ENABLED", "false")


def _is_products_enabled() -> bool:
    """Check if RedmineUP Products plugin support is enabled."""
    return _is_true_env("REDMINE_PRODUCTS_ENABLED", "false")


def _is_orders_enabled() -> bool:
    """Check if RedmineUP Products *orders* support is enabled.

    Separate from :func:`_is_products_enabled` even though orders ship inside
    the same plugin, because the plugin declares them as a project module of
    their own (``project_module :orders``, beside ``:products``) with their
    own permissions, so a deployment may enable one without the other. The
    flag also advertises the order OAuth scopes, and a Redmine OAuth
    application that does not grant an advertised scope fails consent for the
    whole list, so turning on orders has to be an opt-in of its own rather
    than a change under the products flag.
    """
    return _is_true_env("REDMINE_ORDERS_ENABLED", "false")


def _is_invoices_enabled() -> bool:
    """Check if RedmineUP Invoices plugin support is enabled.

    A flag of its own, apart from :func:`_is_finance_enabled`, because the two
    plugins need different minimum CRM versions (Invoices PRO 4.4.x needs CRM
    4.5.0, Finance PRO 2.2.x needs 4.4.8) and, under OAuth, advertise
    different permissions: a Redmine OAuth application that does not grant an
    advertised scope fails consent for the whole list.
    """
    return _is_true_env("REDMINE_INVOICES_ENABLED", "false")


def _is_finance_enabled() -> bool:
    """Check if RedmineUP Finance (accounts and operations) support is enabled."""
    return _is_true_env("REDMINE_FINANCE_ENABLED", "false")


def _is_crm_enabled() -> bool:
    """Check if RedmineUP CRM (Contacts) plugin support is enabled."""
    return _is_true_env("REDMINE_CRM_ENABLED", "false")


def _is_deals_enabled() -> bool:
    """Check if RedmineUP CRM *deals* support is enabled.

    Separate from :func:`_is_crm_enabled` even though deals ship inside the
    same plugin, because they are absent from the CRM plugin's Light
    edition: it declares no ``project_module :deals`` and therefore none of
    the ``*_deals`` permissions. Redmine builds its OAuth scope list from
    ``Redmine::AccessControl.permissions`` and applies
    ``enforce_configured_scopes``, so advertising a deal scope on a Light
    install is not merely useless -- the OAuth application cannot hold the
    scope, and a client requesting it fails consent with ``invalid_scope``,
    which would break contacts too. One flag per plugin would therefore
    regress a working Light deployment on upgrade.
    """
    return _is_true_env("REDMINE_DEALS_ENABLED", "false")


def _crm_note_edit_scopes_enabled() -> bool:
    """Check if the CRM note *edit* permissions should be advertised (#450).

    CRM PRO 4.5.1 checks ``edit_notes`` (or ``edit_own_notes`` for the
    author) when a note is edited, so an OAuth token needs them for
    ``manage_crm_note(action="update")``. Earlier CRM versions do not define
    either permission, and Redmine fails OAuth consent with ``invalid_scope``
    for the whole list if one requested scope is unknown, so advertising them
    unconditionally would break OAuth on every older CRM install. The REST
    API does not expose plugin versions, so this is an opt-in flag rather
    than a runtime check. It has no effect unless a CRM flag is on.
    """
    return _is_true_env("REDMINE_CRM_NOTE_EDIT_SCOPES", "false")


def _crm_edition() -> str:
    """Which build of the RedmineUP CRM plugin this Redmine runs.

    ``light`` (the default) or ``pro``. The plugin ships two builds whose
    ``ContactQuery`` differs: the Pro build registers 22 contact query filters,
    the Light build registers ``tags`` and nothing else. Redmine drops an
    unregistered filter parameter without complaining --
    ``Query#build_from_params`` only walks ``available_filters``, and
    ``add_short_filter`` returns early on anything outside it -- so forwarding a
    filter the build does not register answers ``200`` with the whole
    collection, which a caller cannot tell from a filter that matched
    everything.

    The build cannot be detected: Redmine exposes plugin versions only through
    ``admin/plugins``, which is HTML and admin-only. Hence a setting, and it
    defaults to the build that registers less, so an unconfigured deployment
    refuses a filter it may not be able to apply rather than answering wrongly.
    """
    value = os.getenv("REDMINE_CRM_EDITION", "light").strip().lower()
    if value not in {"light", "pro"}:
        raise RuntimeError(
            f"REDMINE_CRM_EDITION must be 'light' or 'pro', got '{value}'."
        )
    return value


TEXT_FORMATTING_VALUES = ("auto", "textile", "markdown", "common_mark", "none")


def get_text_formatting() -> str:
    """Which markup the Redmine server renders text with (#440).

    Redmine renders notes, descriptions, wiki pages and news with one global
    Text formatting setting, and the REST API has no settings endpoint, so
    the server cannot ask for it. ``auto`` (the default) detects it once from
    an issue page; any other value pins it and skips detection.
    """
    value = os.getenv("REDMINE_TEXT_FORMATTING", "").strip().lower() or "auto"
    if value not in TEXT_FORMATTING_VALUES:
        raise RuntimeError(
            "REDMINE_TEXT_FORMATTING must be one of "
            f"{', '.join(TEXT_FORMATTING_VALUES)}, got '{value}'."
        )
    return value


def _is_dmsf_enabled() -> bool:
    """Check if DMSF (document management) plugin support is enabled."""
    return _is_true_env("REDMINE_DMSF_ENABLED", "false")


def _is_helpdesk_enabled() -> bool:
    """Check if RedmineUP Helpdesk plugin support is enabled."""
    return _is_true_env("REDMINE_HELPDESK_ENABLED", "false")


def _is_helpdesk_tickets_enabled() -> bool:
    """Check if RedmineUP Helpdesk *ticket* support is enabled (#378).

    Separate from :func:`_is_helpdesk_enabled`, which gates only
    ``send_helpdesk_email_reply``. Turning this on also advertises the
    Helpdesk ticket OAuth scopes, and a Redmine OAuth application that does
    not grant an advertised scope fails consent for the whole list, so it
    has to be an opt-in of its own rather than a change under the older
    flag.
    """
    return _is_true_env("REDMINE_HELPDESK_TICKETS_ENABLED", "false")


# The built-in half of ``get_mcp_server_info``'s ``plugin_flags``: flag name
# -> the accessor whose answer that key carries, in the order the response
# lists them. Two things read it. The tool builds those keys from here
# instead of writing the calls out by hand, so the response and this table
# cannot drift. And ``extensions.register_extension`` refuses a family named
# after one of these keys, because the registered families are merged into
# the same dict and one of them would replace the built-in entry, leaving a
# client that reads the key to decide whether the built-in support is on
# with the extension's flag instead.
#
# Wider than ``_plugin_visibility.PLUGIN_FLAGS``, which holds only the
# families whose tools are hidden from ``tools/list``: ``agile`` and ``tags``
# add fields to core tools rather than tools of their own, so they are
# reported here and have nothing to hide.
SERVER_INFO_PLUGIN_FLAGS: dict[str, Callable[[], bool]] = {
    "agile": _is_agile_enabled,
    "checklists": _is_checklists_enabled,
    "products": _is_products_enabled,
    "orders": _is_orders_enabled,
    "invoices": _is_invoices_enabled,
    "finance": _is_finance_enabled,
    "crm": _is_crm_enabled,
    "deals": _is_deals_enabled,
    "dmsf": _is_dmsf_enabled,
    "helpdesk": _is_helpdesk_enabled,
    "helpdesk_tickets": _is_helpdesk_tickets_enabled,
    "tags": _is_tags_enabled,
}


def _is_scope_enforcement_enabled() -> bool:
    """Check if per-tool OAuth scope enforcement is enabled (#185).

    Default on. Set REDMINE_OAUTH_SCOPE_ENFORCEMENT=off to restore the
    pre-enforcement behavior (any active token can call any tool) while
    users re-consent tokens with the required scopes.
    """
    return _is_true_env("REDMINE_OAUTH_SCOPE_ENFORCEMENT", "true")


def _oauth_discovery_as() -> str:
    """Select the OAuth discovery profile (#188).

    ``redmine`` (default): advertise Redmine as the authorization server
    (issuer = REDMINE_URL), the post-#140 behavior. ``self``: advertise this
    MCP server as the authorization server (issuer = REDMINE_MCP_BASE_URL)
    while authorize/token stay on Redmine /oauth/*, for clients that probe the
    authorization server's canonical well-known location (e.g. Cursor).
    """
    value = os.getenv("REDMINE_OAUTH_DISCOVERY_AS", "redmine").strip().lower()
    if value not in {"redmine", "self"}:
        raise RuntimeError(
            "REDMINE_OAUTH_DISCOVERY_AS must be 'redmine' or 'self', " f"got '{value}'."
        )
    return value


def _admin_tools_enabled() -> bool:
    """Check if operator-facing admin tools are exposed on the MCP surface.

    Default ``False``. When unset, admin/cron-style tools
    (``cleanup_attachment_files`` and any future maintenance helpers)
    are not registered at import time and do not appear in
    ``tools/list``. Operators who want to drive cleanup through the
    MCP surface set ``REDMINE_MCP_EXPOSE_ADMIN_TOOLS=true`` to opt in;
    the underlying background cleanup task runs regardless of this flag.
    """
    return _is_true_env("REDMINE_MCP_EXPOSE_ADMIN_TOOLS", "false")


def get_allowed_tools() -> set[str] | None:
    """Tool names an operator allow-lists, or ``None`` when unrestricted.

    Reads ``REDMINE_MCP_ALLOW_TOOLS`` (comma-separated), falling back to
    ``REDMINE_MCP_ALLOW_TOOLS_FILE`` (one name per line, ``#`` starts a
    comment) -- the same env-var-wins-over-file precedence as
    :func:`get_secret`, and branching on truthiness for the same reason.
    ``docker-compose`` renders an unset ``${VAR}`` as the empty string, so an
    empty variable has to mean "not set" or it would shadow a perfectly good
    file.

    Returns ``None`` when neither carries anything, so callers can tell "no
    allow list configured" from "configured but empty". A variable holding
    only separators comes back as an empty set: that is not an unset value but
    a garbled one, and the caller rejects it rather than guessing.
    """
    raw = os.getenv("REDMINE_MCP_ALLOW_TOOLS")
    if raw:
        return {entry.strip() for entry in raw.split(",") if entry.strip()}

    file_name = os.getenv("REDMINE_MCP_ALLOW_TOOLS_FILE")
    if not file_name:
        return None
    try:
        raw_lines = Path(file_name).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeError(
            "Could not read tool allow list from "
            f"REDMINE_MCP_ALLOW_TOOLS_FILE ({file_name}): {exc}"
        ) from exc
    entries = [line.split("#", 1)[0] for line in raw_lines]
    return {entry.strip() for entry in entries if entry.strip()}


def get_extension_modules() -> list[str]:
    """Python modules to import at startup so they can register tools.

    ``REDMINE_MCP_EXTENSIONS`` names them, comma- or whitespace-separated
    (the shape :func:`get_allowed_client_redirect_uris` already uses), and
    unset or blank means none, which is every stock deployment. Order is
    preserved and duplicates are left in: importing a module twice is a
    no-op to Python, so removing them would only hide a copy-paste mistake
    in the variable.

    See :mod:`.extensions` for what an extension module does once imported.
    """
    raw = os.getenv("REDMINE_MCP_EXTENSIONS", "")
    return [name for name in raw.replace(",", " ").split() if name]


TRANSPORTS = ("http", "stdio")


def get_transport() -> str:
    """How ``main()`` serves MCP: ``http`` (the default) or ``stdio``.

    ``REDMINE_MCP_TRANSPORT=stdio`` lets a client start the server as its own
    subprocess and talk to it over stdin/stdout, the one transport that
    Claude Desktop, Codex CLI and Kiro configure without a bridge. Any other
    value refuses to start rather than falling back to HTTP, so a typo does
    not leave the client waiting on a server it never reaches.

    Reads the env var only, unlike :func:`_is_stdio_transport`, which also
    honours a stdio run that has already started. Its one caller,
    ``main()``, runs before any run can start, so the two agree there.
    """
    value = os.getenv("REDMINE_MCP_TRANSPORT", "").strip().lower() or "http"
    if value not in TRANSPORTS:
        raise RuntimeError(
            f"REDMINE_MCP_TRANSPORT must be one of {', '.join(TRANSPORTS)}, "
            f"got '{value}'."
        )
    return value


# Set by the server's run_stdio_async hook: a run can choose stdio without
# the env var (a bare mcp.run() defaults to it, as does
# ``fastmcp run --transport stdio``), and then there is no URL either.
_STDIO_RUNTIME = False


def mark_stdio_runtime() -> None:
    """Record that this process is serving MCP over stdio (#480)."""
    global _STDIO_RUNTIME
    _STDIO_RUNTIME = True


def _reset_stdio_runtime() -> None:
    """Forget :func:`mark_stdio_runtime` (tests)."""
    global _STDIO_RUNTIME
    _STDIO_RUNTIME = False


def _is_stdio_transport() -> bool:
    """True when the server runs over stdio and so has no URL of its own.

    Either the env var says so, or a stdio run has started in this process
    (:func:`mark_stdio_runtime`).
    """
    if _STDIO_RUNTIME:
        return True
    return os.getenv("REDMINE_MCP_TRANSPORT", "").strip().lower() == "stdio"


def _get_int_env(var_name: str, default: int) -> int:
    """Parse an integer environment variable, falling back to default."""
    try:
        return int(os.getenv(var_name, str(default)))
    except (ValueError, TypeError):
        return default


def get_notification_budget() -> tuple[int, int]:
    """The notification budget and its window in minutes (#469).

    ``REDMINE_MCP_NOTIFY_BUDGET`` is how many notifications one caller may
    cause in the window before the result carries a warning. Unset or ``0``
    switches the warning off, which is the default.
    ``REDMINE_MCP_NOTIFY_WINDOW_MIN`` is the window, 30 minutes by default.

    Raises ``RuntimeError`` for a value that is not a whole number, a
    negative budget or a window below one minute, so a typo fails at startup
    instead of switching the warning off without a word.
    """

    def read(var_name: str, default: int, lowest: int) -> int:
        raw = os.getenv(var_name, "").strip()
        if not raw:
            return default
        if not raw.isdigit() or int(raw) < lowest:
            raise RuntimeError(
                f"{var_name} must be a whole number of at least {lowest}, got {raw!r}"
            )
        return int(raw)

    return (
        read("REDMINE_MCP_NOTIFY_BUDGET", 0, 0),
        read("REDMINE_MCP_NOTIFY_WINDOW_MIN", 30, 1),
    )


def get_redmine_timeout() -> tuple[float, float] | None:
    """Return the ``(connect, read)`` timeout for Redmine HTTP calls.

    ``REDMINE_TIMEOUT`` is a single seconds value (default 30). It is applied
    as a connect timeout of at most 10s plus a read timeout of the full value,
    which is the shape ``requests`` expects.

    Returns ``None`` when set to 0 or less, which restores the pre-#214
    behavior of waiting forever. That escape hatch exists for genuinely slow
    Redmine instances; it also reintroduces the hang, so it is not a default.

    Two properties of the requests timeout are worth knowing when tuning it:
    the read timeout is the gap between bytes, not a cap on total transfer
    time, so it does not limit large attachment downloads; and the connect
    timeout applies per IP address, so an unresponsive dual-stack host can
    take twice the connect budget before failing.
    """
    seconds = _get_int_env("REDMINE_TIMEOUT", 30)
    if seconds <= 0:
        return None
    return (min(10.0, float(seconds)), float(seconds))


def get_redmine_user_agent() -> str | None:
    """Return the ``User-Agent`` to send to Redmine, or ``None`` for the default.

    ``REDMINE_USER_AGENT`` exists for reverse proxies and WAFs in front of
    Redmine that refuse the stock ``python-requests/x.y`` / ``python-httpx/x.y``
    agents: without it every call fails with a 403 or a dropped connection
    that does not say why. Unset or blank keeps each library's own default.
    """
    value = (os.getenv("REDMINE_USER_AGENT") or "").strip()
    return value or None


def _get_upload_file_roots() -> list[str]:
    """Return realpath-resolved directory roots allowed as ``file_path`` upload
    sources.

    Always includes ``realpath(ATTACHMENTS_DIR)`` (default ``./attachments``),
    where downloaded attachments are written. Additional roots come from
    ``REDMINE_MCP_UPLOAD_FILE_ROOTS`` (``os.pathsep``-separated). Blank entries
    are skipped and duplicates are removed while preserving order.
    """
    roots: list[str] = []

    def _add(path: str) -> None:
        resolved = os.path.realpath(path)
        if resolved not in roots:
            roots.append(resolved)

    _add(os.getenv("ATTACHMENTS_DIR", "./attachments"))
    raw = os.getenv("REDMINE_MCP_UPLOAD_FILE_ROOTS", "")
    for entry in raw.split(os.pathsep):
        entry = entry.strip()
        if entry:
            _add(entry)
    return roots


def get_secret(var_name: str) -> str | None:
    """Return a secret from an env var or Docker/Kubernetes-style file env var."""
    value = os.getenv(var_name)
    if value:
        return value

    file_name = os.getenv(f"{var_name}_FILE")
    if not file_name:
        return None

    try:
        return Path(file_name).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(
            f"Could not read secret file for {var_name}_FILE " f"({file_name}): {exc}"
        ) from exc


def get_required(
    var_name: str,
    *,
    error_text: str | None = None,
) -> str:
    """Return a required environment variable or raise a clear RuntimeError."""
    value = os.getenv(var_name)
    if value:
        return value

    message = f"Missing required env var: {var_name}."
    if error_text:
        message = f"{message} {error_text}"
    raise RuntimeError(message)


def get_required_secret(
    var_name: str,
    *,
    error_text: str | None = None,
) -> str:
    """Return a required secret from env or a file env var."""
    value = get_secret(var_name)
    if value:
        return value

    message = f"Missing required secret env var: {var_name} or {var_name}_FILE."
    if error_text:
        message = f"{message} {error_text}"
    raise RuntimeError(message)


def get_introspection_credentials() -> tuple[str | None, str | None]:
    """Return (client_id, client_secret) for the Doorkeeper introspection client.

    Both values are required when REDMINE_AUTH_MODE=oauth. Returns
    (None, None) if neither is set. Callers that need fail-fast behaviour
    should use require_introspection_credentials().
    """
    return (
        os.getenv("REDMINE_INTROSPECT_CLIENT_ID") or None,
        get_secret("REDMINE_INTROSPECT_CLIENT_SECRET"),
    )


def require_introspection_credentials() -> tuple[str, str]:
    """Return (client_id, client_secret) or raise RuntimeError with a clear message.

    Used at OAuth-mode startup so the server fails fast instead of returning
    401 on every request.
    """
    error_text = (
        "OAuth mode requires Doorkeeper introspection credentials. "
        "Register a confidential OAuth client in Redmine and configure "
        "Doorkeeper's allow_token_introspection block to accept it "
        "(see docs/oauth-setup.md Step 2 for the walkthrough)."
    )
    return (
        get_required("REDMINE_INTROSPECT_CLIENT_ID", error_text=error_text),
        get_required_secret("REDMINE_INTROSPECT_CLIENT_SECRET", error_text=error_text),
    )


def get_health_introspection_ttl_seconds() -> int:
    """How long /health caches the Doorkeeper introspection probe result."""
    return _get_int_env("HEALTH_INTROSPECTION_TTL_SECONDS", 30)


def get_oauth_proxy_access_token_expiry_seconds() -> int | None:
    """Lifetime of the access token OAuthProxy issues to MCP clients.

    ``REDMINE_MCP_ACCESS_TOKEN_EXPIRY_SECONDS``, passed to FastMCP's
    ``OAuthProxy`` as ``fastmcp_access_token_expiry_seconds``. Unset, blank or
    ``0`` returns ``None``, which keeps FastMCP's default of mirroring
    Doorkeeper's ``expires_in`` (2 hours on stock Redmine).

    A longer lifetime cuts how often clients call ``/token`` to refresh. That
    matters because OAuthProxy rotates the refresh token on every refresh and
    rejects the old one, so several processes sharing one client's stored
    credentials (parallel sessions of the same CLI) race each other, and each
    loser is forced back through the browser login. The FastMCP token is only
    a reference: the upstream Redmine token is still validated on every
    request and refreshed server-side when it expires, so revoking the grant
    in Redmine still takes effect immediately.

    A value that is not a non-negative integer raises at startup rather than
    silently falling back, since the fallback would bring the re-auth churn
    back without any sign of why.
    """
    raw = os.getenv("REDMINE_MCP_ACCESS_TOKEN_EXPIRY_SECONDS")
    if raw is None or not raw.strip():
        return None
    try:
        seconds = int(raw.strip())
        if seconds < 0:
            raise ValueError(raw)
    except ValueError:
        raise RuntimeError(
            "REDMINE_MCP_ACCESS_TOKEN_EXPIRY_SECONDS must be a non-negative "
            f"integer number of seconds, got {raw!r}. Unset it or use 0 to "
            "mirror Redmine's expires_in."
        ) from None
    return seconds or None


def get_allowed_client_redirect_uris() -> list[str] | None:
    """Allowed client redirect-URI patterns for oauth-proxy mode.

    Controls which redirect URIs an MCP client may register and use via
    ``REDMINE_MCP_ALLOWED_CLIENT_REDIRECT_URIS``:

    - Unset: loopback-only default (``http://localhost:*`` and
      ``http://127.0.0.1:*``), which covers the common local-client case
      while blocking remote redirect targets.
    - A literal ``*``: returns ``None``, which tells FastMCP's ``OAuthProxy``
      to accept any redirect URI (the DCR-permissive default). Use only when
      hosted clients with non-loopback redirect URIs are required.
    - Otherwise: a comma- or space-separated list of glob patterns, e.g.
      ``https://app.example.com/*``.

    A blank value falls back to the loopback default rather than accepting
    none, since an empty allowlist would reject every client.
    """
    loopback = ["http://localhost:*", "http://127.0.0.1:*"]
    raw = os.getenv("REDMINE_MCP_ALLOWED_CLIENT_REDIRECT_URIS")
    if raw is None:
        return loopback
    if raw.strip() == "*":
        return None
    patterns = [p for p in raw.replace(",", " ").split() if p]
    return patterns or loopback
