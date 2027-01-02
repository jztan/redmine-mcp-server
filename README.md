# Redmine MCP Server

[![PyPI Version](https://img.shields.io/pypi/v/redmine-mcp-server.svg)](https://pypi.org/project/redmine-mcp-server/)
[![License](https://img.shields.io/github/license/jztan/redmine-mcp-server.svg)](LICENSE)
[![Python Version](https://img.shields.io/pypi/pyversions/redmine-mcp-server.svg)](https://pypi.org/project/redmine-mcp-server/)
[![Redmine Version](https://img.shields.io/badge/Redmine-6.1%20%7C%207.0-blue.svg)](#redmine-compatibility)
[![GitHub Issues](https://img.shields.io/github/issues/jztan/redmine-mcp-server.svg)](https://github.com/jztan/redmine-mcp-server/issues)
[![CI](https://github.com/jztan/redmine-mcp-server/actions/workflows/pr-tests.yml/badge.svg)](https://github.com/jztan/redmine-mcp-server/actions/workflows/pr-tests.yml)
[![Coverage](https://codecov.io/gh/jztan/redmine-mcp-server/branch/master/graph/badge.svg)](https://codecov.io/gh/jztan/redmine-mcp-server)
[![Downloads](https://pepy.tech/badge/redmine-mcp-server)](https://pepy.tech/project/redmine-mcp-server)

A Model Context Protocol (MCP) server that connects AI assistants to Redmine. It exposes your Redmine instance's projects, issues, time tracking, wiki pages, and files as MCP tools.

**mcp-name: io.github.jztan/redmine-mcp-server**

<p align="center">
  <a href="https://redmine-mcp-server.jztan.com">
    <img src="https://raw.githubusercontent.com/jztan/redmine-mcp-server/develop/assets/redmine-mcp-demo.gif" alt="An AI agent triaging a Redmine sprint backlog through redmine-mcp-server" width="820" />
  </a>
</p>

<p align="center"><sub>An AI agent triaging a Redmine sprint through redmine-mcp-server. <a href="https://redmine-mcp-server.jztan.com">Try the live demo →</a></sub></p>

## [Tool reference](./docs/tool-reference.md) | [Changelog](./CHANGELOG.md) | [Contributing](./docs/contributing.md) | [Troubleshooting](./docs/troubleshooting.md)

## Features

- **53 MCP tools on a stock Redmine, 73 with the RedmineUP and DMSF plugins** (plus 1 operator tool gated by `REDMINE_MCP_EXPOSE_ADMIN_TOOLS=true`): Issues, projects, news, time tracking, wiki, Gantt, file operations, membership management, products and orders, contacts and deals (CRM), DMSF documents, Helpdesk email replies and ticket contacts, and more
- **Interactive Kanban Board**: `show_triage_board` renders a live, drag-and-drop issue board right in the chat via the MCP Apps extension
- **Flexible Authentication**: API key, username/password, OAuth2 per-user tokens, or a browser login with each user's own API key on Redmines without OAuth
- **Prompt Injection Protection**: User-controlled content wrapped in boundary tags for safe LLM consumption
- **Read-Only Mode**: Restrict to read-only operations via `REDMINE_MCP_READ_ONLY` environment variable
- **No-Delete Mode**: Allow reads, creates and updates but refuse deletes via `REDMINE_MCP_DISABLE_DELETE`
- **HTTP File Serving**: Secure attachment access via UUID-based URLs with automatic expiry
- **Pagination Support**: Handle large result sets with configurable limits
- **MCP Compliant**: Built on FastMCP with HTTP transport
- **Docker Ready**: Dockerfile, docker-compose setup, and prebuilt images on GHCR

## Quick Start

1. **Install the package**
   ```bash
   pip install redmine-mcp-server
   ```
2. **Create a `.env` file** with your Redmine credentials (see [Installation](#installation) for template)
3. **Start the server**
   ```bash
   redmine-mcp-server
   ```
4. **Add the server to your MCP client** using one of the guides in [MCP Client Configuration](#mcp-client-configuration).

Once running, the server listens on `http://localhost:8000` with the MCP endpoint at `/mcp`, health check at `/health`, and file serving at `/files/{file_id}`.

## Installation

### Prerequisites

- Python 3.11+ (for local installation)
- Docker (alternative deployment, uses Python 3.15)
- Access to a Redmine instance

#### Redmine Compatibility

The integration suite passes in full against Redmine 6.1 and 7.0. Older
versions are untested. Individual tools list their own minimum where one is
known (global search needs 3.3.0+, issue watchers 2.3.0+, project time-entry
activities 3.4.0+), so on an older server those specific tools fail rather than
the whole server.

Per-user authentication works on any version: OAuth2 needs Redmine 6.1+ for
Doorkeeper, and the other per-user modes do not. See
[Authentication](#authentication) to pick a mode.

### Install from PyPI (Recommended)

```bash
# Install the package
pip install redmine-mcp-server

# Create configuration file .env
cat > .env << 'EOF'
# Redmine connection (required)
REDMINE_URL=https://your-redmine-server.com

# Authentication - Use either API key (recommended) or username/password
REDMINE_API_KEY=your_api_key
# OR use username/password:
# REDMINE_USERNAME=your_username
# REDMINE_PASSWORD=your_password

# Server configuration (optional, defaults shown)
# Set SERVER_HOST=0.0.0.0 to accept connections from other machines
SERVER_HOST=127.0.0.1
SERVER_PORT=8000

# Public URL for file serving (optional; without PUBLIC_HOST, downloads
# return a local file path instead of a URL)
PUBLIC_HOST=localhost
PUBLIC_PORT=8000

# File management (optional)
ATTACHMENTS_DIR=./attachments
AUTO_CLEANUP_ENABLED=true
CLEANUP_INTERVAL_MINUTES=10
ATTACHMENT_EXPIRES_MINUTES=60
EOF

# Edit .env with your actual Redmine settings
nano .env  # or use your preferred editor

# Run the server
redmine-mcp-server
# Or alternatively:
python -m redmine_mcp_server.main
```

The server runs on `http://localhost:8000` with the MCP endpoint at `/mcp`, health check at `/health`, and file serving at `/files/{file_id}`.

### Environment Variables Configuration

<details>
<summary><strong>Environment Variables</strong></summary>

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `REDMINE_URL` | Yes | – | Base URL of your Redmine instance |
| `REDMINE_AUTH_MODE` | No | `legacy` | Authentication mode: `legacy`, `legacy-per-user`, `oauth`, `oauth-proxy`, `api-key-login`, or `trusted-header` (see [Authentication](#authentication)) |
| `REDMINE_PER_USER_TRUST_PROXY` | Yes* | `false` | Required for `legacy-per-user` mode. Operator attestation: "this server sits behind TLS and my proxy does not forward client `X-Forwarded-Proto`." |
| `REDMINE_PER_USER_AUDIT_IDENTITY` | No | `false` | `legacy-per-user` only: resolve and log the Redmine user ID per request (adds one extra round-trip) |
| `REDMINE_API_KEY_LOGIN_ALLOW_ADMIN` | No | `false` | `api-key-login` only: accept the API keys of Redmine administrators. Tokens never carry the `admin` scope either way ([details](docs/api-key-login-auth.md#administrator-accounts)) |
| `REDMINE_API_KEY_LOGIN_ALLOW_HTTP` | No | `false` | `api-key-login` only: allow an `http://` `REDMINE_MCP_BASE_URL`. Local development only |
| `REDMINE_API_KEY_LOGIN_SESSION_DAYS` | No | `30` | `api-key-login` only: how long a session lasts before the user logs in again. Must be positive |
| `REDMINE_API_KEY_LOGIN_RATE_LIMIT` | No | `300` | `api-key-login` only: login attempts per minute, a process-wide safety ceiling |
| `REDMINE_API_KEY_LOGIN_BINDING_CRYPTO` | No | `server-secret` | `api-key-login` only: `server-secret` or `token-derived`. `token-derived` puts stored API keys beyond the reach of the volume plus the signing key, at the cost of any server-side read ([details](docs/api-key-login-auth.md#binding-protection)) |
| `REDMINE_TRUSTED_HEADER_TRUST_PROXY` | Yes‖ | `false` | Required for `trusted-header` mode. Operator attestation: "only my authenticating proxy can reach this server, and it overwrites the user header on every request." |
| `REDMINE_TRUSTED_HEADER_SECRET` | Yes‖ | – | Required for `trusted-header` mode: 32+ character ASCII secret shared with the authenticating proxy (`X-Trusted-Proxy-Secret`) |
| `REDMINE_TRUSTED_HEADER_ALLOW_ADMIN` | No | `false` | `trusted-header` only: allow running requests as Redmine administrators ([details](docs/trusted-header-auth.md#the-administrator-key)) |
| `REDMINE_TRUSTED_HEADER_NAME` | No | `X-Forwarded-User` | `trusted-header` only: the request header that names the user |
| `REDMINE_TRUSTED_HEADER_MATCH` | No | `login` | `trusted-header` only: `login` (the header carries the Redmine login) or `mail` (it carries the user's primary email address) ([details](docs/trusted-header-auth.md#matching-by-email)) |
| `REDMINE_API_KEY` | Yes†‖ | – | API key (legacy mode; in `trusted-header` mode, the key of a Redmine administrator) |
| `REDMINE_USERNAME` | Yes† | – | Username for basic auth (legacy mode only) |
| `REDMINE_PASSWORD` | Yes† | – | Password for basic auth (legacy mode only) |
| `REDMINE_MCP_BASE_URL` | Yes‡¶ | `http://localhost:3040` | Public base URL of this server, no trailing slash (OAuth modes and `api-key-login`) |
| `FASTMCP_STREAMABLE_HTTP_PATH` | No | `/mcp` | MCP transport path inside `REDMINE_MCP_BASE_URL` |
| `REDMINE_INTROSPECT_CLIENT_ID` | Yes‡ | – | Doorkeeper OAuth client ID used by the MCP server to introspect Bearer tokens (RFC 7662). Register a confidential OAuth app in Redmine (see [`docs/oauth-setup.md`](docs/oauth-setup.md) Step 2). |
| `REDMINE_INTROSPECT_CLIENT_SECRET` | Yes‡ | – | Secret for the introspection client |
| `REDMINE_MCP_JWT_SIGNING_KEY` | Yes§¶ | – | Stable signing/encryption key used by FastMCP OAuthProxy tokens and storage, and by the `api-key-login` store. Changing it signs everyone out |
| `REDMINE_OAUTH_CLIENT_ID` | No | – | Optional upstream Redmine OAuth client ID for `oauth-proxy`; defaults to `REDMINE_INTROSPECT_CLIENT_ID` |
| `REDMINE_OAUTH_CLIENT_SECRET` | No | – | Optional upstream Redmine OAuth client secret for `oauth-proxy`; defaults to `REDMINE_INTROSPECT_CLIENT_SECRET` |
| `FASTMCP_HOME` | No | platform default (`/app/data/fastmcp` in Docker) | FastMCP data directory. In `oauth-proxy` mode, encrypted OAuthProxy state is stored below `FASTMCP_HOME/oauth-proxy/`, and in `api-key-login` mode below `FASTMCP_HOME/api-key-login/`. Either must be on a persistent volume to survive a container rebuild |
| `REDMINE_MCP_ALLOWED_CLIENT_REDIRECT_URIS` | No | loopback only | `oauth-proxy` and `api-key-login` client redirect-URI allowlist (glob patterns, comma/space separated). Unset = `http://localhost:*` and `http://127.0.0.1:*`; `*` = allow any |
| `REDMINE_MCP_ACCESS_TOKEN_EXPIRY_SECONDS` | No | Redmine's `expires_in` (2h) | `oauth-proxy` only. Lifetime of the access token the proxy issues to clients. Raise it (e.g. `604800`) so clients rarely refresh; the upstream Redmine token is still refreshed server-side. Unset or `0` mirrors Redmine |
| `HEALTH_INTROSPECTION_TTL_SECONDS` | No | `30` | TTL (seconds) for the `/health` Doorkeeper introspection probe cache. Set to `0` to disable caching. |
| `SERVER_HOST` | No | `127.0.0.1` | Host/IP the MCP server binds to. The Docker image sets `0.0.0.0` |
| `SERVER_PORT` | No | `8000` | Port the MCP server listens on |
| `REDMINE_MCP_TRANSPORT` | No | `http` | `http` serves MCP at `/mcp`. `stdio` serves it over stdin/stdout to a client that starts the server itself, with no port and no bridge; `legacy` mode only. Any other value refuses to start ([details](#stdio-transport)) |
| `PUBLIC_HOST` | No | – | Hostname used when generating download and upload URLs. When unset, a `SERVER_HOST` other than a loopback or bind-all address is used; otherwise downloads return a local file path and `create_upload_ticket` is not listed |
| `PUBLIC_PORT` | No | `8000` | Public port used for download URLs |
| `PUBLIC_SCHEME` | No | derived | Scheme for download URLs (`http` or `https`). When unset, `https` is derived from `PUBLIC_PORT=443`, otherwise `http`. Set explicitly for TLS on a nonstandard port. Default ports (80/443) are omitted from generated URLs. |
| `REDMINE_PUBLIC_URL` | No | – | Publicly-reachable URL of your Redmine instance. When set, `content_url` values returned on attachments are rewritten from `REDMINE_URL`'s origin to this one (preserving path/query/fragment and any reverse-proxy subpath). Useful when `REDMINE_URL` is the internal container hostname unreachable from MCP clients. When unset, the raw URL Redmine echoes back is returned. |
| `ATTACHMENTS_DIR` | No | `./attachments` | Directory for downloaded attachments |
| `ATTACHMENT_MAX_DOWNLOAD_BYTES` | No | `209715200` (200 MB) | Cap applied to every `get_redmine_attachment` download regardless of content type. Exceeding the cap aborts the download mid-stream and deletes the partial file. |
| `REDMINE_MCP_UPLOAD_FILE_ROOTS` | No | – | Extra directories allowed as `file_path` upload sources (OS path separator-separated). `ATTACHMENTS_DIR` is always allowed. Unset restricts uploads to `ATTACHMENTS_DIR` only. |
| `REDMINE_MCP_UPLOAD_TICKET_MINUTES` | No | `15` | Minutes an upload ticket from `create_upload_ticket` and its staged file stay valid |
| `REDMINE_MCP_UPLOAD_MAX_BYTES` | No | `52428800` (50 MiB) | Size cap for one file uploaded with a ticket |
| `REDMINE_MCP_CONTENT_BASE64_MAX_BYTES` | No | the normal upload cap | Lower cap for files passed as `content_base64` |
| `AUTO_CLEANUP_ENABLED` | No | `true` | Toggle automatic cleanup of expired attachments |
| `CLEANUP_INTERVAL_MINUTES` | No | `10` | Interval for cleanup task (also deletes expired OAuth state in `oauth-proxy` and `api-key-login` modes) |
| `ATTACHMENT_EXPIRES_MINUTES` | No | `60` | Expiry window for generated download URLs |
| `REDMINE_MCP_JOURNAL_VALUE_MAX_CHARS` | No | `500` | Above this many characters, a journal field-change reports its before/after text as `old_value_length` / `new_value_length` with `elided: true` instead of in full. Redmine records a description edit with both texts, so a repeatedly edited ticket otherwise returns several copies of its description. `0` disables eliding; `get_redmine_issue` and `get_private_notes` take `include_journal_values=true` per call. |
| `REDMINE_MCP_NOTIFY_BUDGET` | No | `0` | Warn when one caller may have sent this many notification emails within the window, across all issues: the tool result then carries a short note, no call is refused. `0` switches it off. See [Notification Email](docs/tool-reference.md#notification-email). |
| `REDMINE_MCP_NOTIFY_WINDOW_MIN` | No | `30` | The window for `REDMINE_MCP_NOTIFY_BUDGET`, in minutes. |
| `REDMINE_MCP_EXPOSE_ADMIN_TOOLS` | No | `false` | Expose operator/admin tools on the MCP surface. Currently gates `cleanup_attachment_files`. The background cleanup task runs regardless of this flag. |
| `REDMINE_SSL_VERIFY` | No | `true` | Enable/disable SSL certificate verification |
| `REDMINE_SSL_CERT` | No | – | Path to custom CA certificate file |
| `REDMINE_SSL_CLIENT_CERT` | No | – | Path to client certificate for mutual TLS |
| `REDMINE_TIMEOUT` | No | `30` | Whole seconds to wait for a Redmine HTTP response before failing the call. Applied as a connect timeout of at most 10s plus a read timeout of the full value. Set to `0` to wait indefinitely, which restores the previous behavior and can hang the request. |
| `REDMINE_USER_AGENT` | No | – | `User-Agent` header sent on every request to Redmine. Set it when a reverse proxy or WAF in front of Redmine rejects the default `python-requests/x.y` / `python-httpx/x.y` agents (typically with a 403). Unset keeps the libraries' defaults. |
| `REDMINE_MCP_READ_ONLY` | No | `false` | Block all write operations (create/update/delete) when set to `true` |
| `REDMINE_MCP_DISABLE_DELETE` | No | `false` | Block only deletes when set to `true`: the delete tools and every `delete` action of a `manage_X` tool. Reads, creates and updates still work. `REDMINE_MCP_READ_ONLY` wins when both are set ([details](docs/tool-reference.md#no-delete-mode)) |
| `REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID` | No | `false` | Require `last_seen_journal_id` on `update_redmine_issue` once an issue has journal entries, refusing writes without it (`STALE_JOURNAL`). Note that the triage board changes status without this parameter, so turning the flag on breaks card moves. |
| `REDMINE_MCP_ALLOW_TOOLS` | No | – | Expose only these tools (comma-separated names). Unset or empty exposes all; a value with only separators (`,`) refuses to start. Narrows the surface only: a listed tool whose plugin flag is off stays hidden. Whole tools, so per-action control on `manage_X` remains `REDMINE_MCP_READ_ONLY`'s job. Names matching no tool are warned about at startup ([details](docs/tool-reference.md#tool-allow-list)) |
| `REDMINE_MCP_ALLOW_TOOLS_FILE` | No | – | Path to a file with one allowed tool name per line (`#` starts a comment). Used when `REDMINE_MCP_ALLOW_TOOLS` is unset or empty |
| `REDMINE_MCP_EXTENSIONS` | No | – | Python modules to import at startup so they can register tools for an in-house Redmine plugin (comma- or whitespace-separated, imported in order). Unset means none. A module that fails to import, or that claims a family or tool name already taken, stops the server ([details](docs/extensions.md)) |
| `REDMINE_OAUTH_SCOPE_ENFORCEMENT` | No | `on` | OAuth modes and `api-key-login` only: deny tool calls whose access token lacks the tool's Redmine permission scopes, and filter `tools/list` accordingly. Set to `off` temporarily while re-consenting older tokens ([details](docs/oauth-setup.md#scope-enforcement)) |
| `REDMINE_OAUTH_DISCOVERY_AS` | No | `redmine` | `oauth` mode only: which authorization server discovery advertises. `redmine` names your Redmine; `self` advertises this server (issuer = `REDMINE_MCP_BASE_URL`) and serves RFC 8414 metadata at its own canonical well-known location, which clients that probe there need, Cursor among them ([details](docs/oauth-setup.md#cursor-and-self-as-discovery)) |
| `REDMINE_MCP_SCOPES` | No | – | `oauth` and `api-key-login` modes only: advertise a subset of scopes in discovery, matching the permissions your Redmine OAuth Application actually enables. Avoids `invalid_scope` at consent when a client requests the full advertised list. In `api-key-login` it only narrows the scopes this server offers |
| `REDMINE_AGILE_ENABLED` | No | `false` | Enable RedmineUP Agile plugin support: `get_redmine_issue` returns `story_points`, `agile_sprint_id`, `agile_position`; `update_redmine_issue` accepts `story_points` |
| `REDMINE_CHECKLISTS_ENABLED` | No | `false` | Enable RedmineUP Checklists plugin support: `get_checklist`, `create_checklist_item`, `update_checklist_item` (requires Checklists Pro plugin) |
| `REDMINE_PRODUCTS_ENABLED` | No | `false` | Enable RedmineUP Products plugin support: `manage_product` (action=list/get/create/update) |
| `REDMINE_ORDERS_ENABLED` | No | `false` | Enable RedmineUP Products **orders** support: `manage_order` (action=list/get, read-only). Separate from `REDMINE_PRODUCTS_ENABLED` because the plugin declares orders as their own project module with their own permissions, so a deployment may enable one without the other. Requires the Products plugin, the `orders` project module enabled on the project, and the `view_orders_list` and `view_orders` permissions; under OAuth the flag advertises both, which the Redmine OAuth application must grant before the flag is turned on. |
| `REDMINE_CRM_ENABLED` | No | `false` | Enable RedmineUP CRM plugin support: `manage_contact` (action=list/get/create/update/delete/assign_to_project/remove_from_project) `list_contact_tags`, `manage_crm_note` (notes on contacts) and `list_crm_queries`. Requires the CRM plugin and the `view_contacts` / `view_private_contacts` permissions on the Redmine server, plus `add_contacts` / `edit_contacts` / `delete_contacts` for the write actions. In OAuth mode these are advertised as scopes only when this flag is set, so the OAuth application must grant them too. |
| `REDMINE_CRM_EDITION` | No | `light` | Which build of the CRM plugin the Redmine server runs: `light` or `pro`. The two register different contact query filters — the Pro build registers the contact fields, the Light build registers only `tags` — and Redmine ignores an unregistered filter parameter without erroring, answering with the whole collection instead. So `manage_contact` refuses `first_name`, `last_name`, `middle_name`, `company`, `job_title`, `email`, `phone` and `author_id` on `list` unless this is `pro`, rather than returning a silently unfiltered list. The build cannot be detected: Redmine exposes plugin versions only through `admin/plugins`, which is HTML and admin-only. |
| `REDMINE_TEXT_FORMATTING` | No | `auto` | Markup the Redmine server renders text with: `textile`, `markdown`, `common_mark` or `none`. `auto` detects it once from an issue page, and the text-writing tools' descriptions then tell the model which syntax to use. If detection can't run (for example the account can't edit or add notes to any visible issue), the model is told to write plain text; set the value explicitly to avoid that. |
| `REDMINE_DEALS_ENABLED` | No | `false` | Enable RedmineUP CRM **deals** support: `manage_deal` (action=list/get/create/update/delete), `list_deal_statuses`, `manage_deal_category`, `manage_crm_note` (notes on deals), `list_crm_queries` and, together with `REDMINE_PRODUCTS_ENABLED`, `add_deal_product`. Separate from `REDMINE_CRM_ENABLED` because the CRM plugin's Light edition ships no deals and defines none of the deal permissions, so advertising them there would make consent fail. Requires the CRM plugin's **Pro** edition, the `deals` project module enabled on the project, and the `view_deals` permission, plus `add_deals` / `edit_deals` / `delete_deals` for the write actions. |
| `REDMINE_CRM_NOTE_EDIT_SCOPES` | No | `false` | OAuth modes only: also advertise `edit_notes` and `edit_own_notes` as scopes when `REDMINE_CRM_ENABLED` or `REDMINE_DEALS_ENABLED` is set. CRM PRO 4.5.1 checks them for `manage_crm_note(action=update)`, so OAuth tokens need them there; earlier CRM versions do not define them, and one unknown scope in the advertised list fails consent with `invalid_scope` for every scope, so they are opt-in. Grant both on the Redmine OAuth application before turning this on. API-key and legacy auth do not need it. |
| `REDMINE_DMSF_ENABLED` | No | `false` | Enable DMSF document-management plugin support: `manage_document` (action=list/get/create/update). Requires `redmine_dmsf` plugin on the Redmine server. |
| `REDMINE_HELPDESK_ENABLED` | No | `false` | Enable RedmineUP Helpdesk plugin support: `send_helpdesk_email_reply` (emails a reply to the ticket's customer). Requires the Helpdesk plugin on the Redmine server. Under OAuth it advertises `send_response`, which the Redmine OAuth application must grant before the flag is turned on. |
| `REDMINE_HELPDESK_TICKETS_ENABLED` | No | `false` | Enable RedmineUP Helpdesk ticket support: `manage_helpdesk_ticket` (action=get/set_contact/create) reads a ticket's Helpdesk data, opens a new ticket for an existing contact, and moves a ticket to another existing contact; `list_redmine_issues` accepts the Helpdesk filters (`contact_company`, `helpdesk_contact` and others) and `include_helpdesk_ticket`. Requires the Helpdesk and CRM plugins. Separate from `REDMINE_HELPDESK_ENABLED` because under OAuth it advertises `view_helpdesk_tickets`, `view_contacts`, `view_private_contacts` and `edit_helpdesk_tickets`, which the Redmine OAuth application must grant before the flag is turned on. |
| `REDMINE_INVOICES_ENABLED` | No | `false` | Enable RedmineUP Invoices support: `manage_invoice` and `manage_invoice_payment`. In OAuth mode it also advertises `view_invoices`, `add_invoices`, `edit_invoices`, `delete_invoices` and `edit_invoice_payments` |
| `REDMINE_FINANCE_ENABLED` | No | `false` | Enable RedmineUP Finance support: `manage_finance_account` and `manage_finance_operation`. In OAuth mode it also advertises `view_finances`, `add_operations`, `edit_operations`, `delete_operations`, `approve_operations`, `edit_accounts` and `delete_accounts` |
| `REDMINE_TAGS_ENABLED` | No | `false` | Enable AlphaNodes additional_tags plugin support: `get_redmine_issue` returns a `tags` array, `create_redmine_issue`/`update_redmine_issue` accept a `tag_list`, and `list_redmine_issues` accepts a `tags` key in `filters`. Requires the `additional_tags` plugin and the `view_issue_tags` / `create_issue_tags` / `edit_issue_tags` permissions on the Redmine server. |
| `REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS` | No | `false` | Enable one retry of an issue create or update by filling missing required custom fields |
| `REDMINE_REQUIRED_CUSTOM_FIELD_DEFAULTS` | No | `{}` | JSON object mapping required custom field names to fallback values used when creating or updating issues |
| `REDMINE_MCP_FETCH_ALLOWED_HOSTS` | No | – | Hosts `source_url` may download from. Unset allows any public host; a comma-separated list allows only those hostnames (exact match, case ignored, checked on every redirect); `none` turns `source_url` off. A listed host must still resolve to a public address. |
| `REDMINE_ALLOW_PRIVATE_FETCH_URLS` | No | `false` | **Warning:** disables all SSRF protection for attachment fetching. Never set to `true` in production. |

*\* Required when `REDMINE_AUTH_MODE=legacy-per-user`.*
*† Required when `REDMINE_AUTH_MODE=legacy`. Either `REDMINE_API_KEY` or `REDMINE_USERNAME`+`REDMINE_PASSWORD` must be set. API key is recommended.*
*‡ Required when `REDMINE_AUTH_MODE=oauth` or `REDMINE_AUTH_MODE=oauth-proxy`.*
*§ Required when `REDMINE_AUTH_MODE=oauth-proxy`.*
*¶ Required when `REDMINE_AUTH_MODE=api-key-login`.*
*‖ Required when `REDMINE_AUTH_MODE=trusted-header`.*
Secret values can also be supplied with Docker/Kubernetes-style file variables: `REDMINE_INTROSPECT_CLIENT_SECRET_FILE`, `REDMINE_MCP_JWT_SIGNING_KEY_FILE`, and `REDMINE_OAUTH_CLIENT_SECRET_FILE`.

When `REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS=true`, `create_redmine_issue` and `update_redmine_issue` retry once on relevant custom-field validation errors (for example `<Field Name> cannot be blank` or `<Field Name> is not included in the list`) and fill values only from:
- the Redmine custom field `default_value`, or
- `REDMINE_REQUIRED_CUSTOM_FIELD_DEFAULTS`

In practice only the second one can fire. The server reads project custom fields from `GET /projects/{id}.json?include=issue_custom_fields`, which Redmine renders as id and name only, so it never sees `default_value` -- see [`list_project_issue_custom_fields`](docs/tool-reference.md#list_project_issue_custom_fields). Set the env map if you want autofill to have anything to work with.

Example:

```bash
REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS=true
REDMINE_REQUIRED_CUSTOM_FIELD_DEFAULTS='{"Required Field A":"Value A","Required Field B":"Value B"}'
```

</details>

### SSL Certificate Configuration

Configure SSL certificate handling for Redmine servers with self-signed certificates or internal CA infrastructure.

<details>
<summary><strong>Self-Signed Certificates</strong></summary>

If your Redmine server uses a self-signed certificate or internal CA:

```bash
# In .env file
REDMINE_URL=https://redmine.company.com
REDMINE_API_KEY=your_api_key
REDMINE_SSL_CERT=/path/to/ca-certificate.crt
```

Supported certificate formats: `.pem`, `.crt`, `.cer`

</details>

<details>
<summary><strong>Mutual TLS (Client Certificates)</strong></summary>

For environments requiring client certificate authentication:

```bash
# In .env file
REDMINE_URL=https://secure.redmine.com
REDMINE_API_KEY=your_api_key
REDMINE_SSL_CERT=/path/to/ca-bundle.pem
REDMINE_SSL_CLIENT_CERT=/path/to/cert.pem,/path/to/key.pem
```

**Note**: Private keys must be unencrypted (Python requests library requirement).

</details>

<details>
<summary><strong>Disable SSL Verification (Development Only)</strong></summary>

⚠️ **WARNING**: Only use in development/testing environments!

```bash
# In .env file
REDMINE_SSL_VERIFY=false
```

Disabling SSL verification makes your connection vulnerable to man-in-the-middle attacks.

</details>

For SSL troubleshooting, see the [Troubleshooting Guide](./docs/troubleshooting.md#ssl-certificate-errors).

## Authentication

The server supports six authentication modes, selected via `REDMINE_AUTH_MODE`. It defaults to `legacy`, so existing deployments keep working with no changes; OAuth2 support is purely additive.

| Your situation | Mode | Redmine |
|---|---|---|
| Single shared credential, simplest setup | `legacy` (default) | any |
| Multi-user, you control the MCP client | `oauth` | 6.1+ |
| Hosted server, clients self-register (DCR) | `oauth-proxy` | 6.1+ |
| Multi-user, no OAuth on your Redmine, users log in in a browser | `api-key-login` | any, incl. Easy Redmine |
| Multi-user, no OAuth on your Redmine, users set their key in the client | `legacy-per-user` | any |
| Multi-user, an authenticating proxy in front already knows the user | `trusted-header` | 4.0+ |

The advanced modes are collapsed below. For full setup, the [OAuth2 Setup Guide](./docs/oauth-setup.md) covers `oauth` and `oauth-proxy`, the [api-key-login guide](./docs/api-key-login-auth.md) covers `api-key-login`, the [legacy-per-user guide](./docs/legacy-per-user-auth.md) covers `legacy-per-user`, and the [trusted-header guide](./docs/trusted-header-auth.md) covers `trusted-header`.

### Legacy mode (default)

A single shared credential (API key or username/password) configured once in `.env`. Every request to Redmine uses the same identity.

```bash
REDMINE_AUTH_MODE=legacy        # or omit entirely; this is the default
REDMINE_URL=https://redmine.example.com
REDMINE_API_KEY=your_api_key
# OR:
# REDMINE_USERNAME=your_username
# REDMINE_PASSWORD=your_password
```

<details>
<summary><strong>OAuth2 mode</strong> (multi-user, Redmine 6.1+)</summary>

Each MCP request carries its own `Authorization: Bearer <token>`, so every user authenticates with their own Redmine account. The server validates each token against Doorkeeper's introspection endpoint before forwarding it, and exposes the OAuth2 discovery and `/revoke` endpoints clients need.

```bash
REDMINE_AUTH_MODE=oauth
REDMINE_URL=https://redmine.example.com
REDMINE_MCP_BASE_URL=https://redmine-mcp.example.com   # public URL of this server

# Confidential OAuth app registered in Redmine admin (see setup guide)
REDMINE_INTROSPECT_CLIENT_ID=...
REDMINE_INTROSPECT_CLIENT_SECRET=...
```

You register the OAuth app manually in Redmine admin → **Applications** (no Dynamic Client Registration). Full walkthrough, endpoint reference, and troubleshooting: [OAuth2 Setup Guide](./docs/oauth-setup.md).

</details>

<details>
<summary><strong>OAuthProxy mode</strong> (hosted deployments with client self-registration)</summary>

FastMCP acts as the MCP-facing authorization server: it handles DCR for MCP clients, then redirects users to Redmine as the upstream OAuth provider for consent. Use this when clients (e.g. Claude Desktop, VS Code) expect to register themselves.

```bash
REDMINE_AUTH_MODE=oauth-proxy
REDMINE_URL=https://redmine.example.com
REDMINE_MCP_BASE_URL=https://redmine-mcp.example.com   # public URL of this server

# Confidential OAuth app registered in Redmine admin (see setup guide)
REDMINE_INTROSPECT_CLIENT_ID=...
REDMINE_INTROSPECT_CLIENT_SECRET=...
REDMINE_MCP_JWT_SIGNING_KEY=...
```

The upstream Redmine app must register `${REDMINE_MCP_BASE_URL}/auth/callback` as its redirect URI. Storage, scaling, and credential-reuse notes are in the [OAuth2 Setup Guide](./docs/oauth-setup.md).

</details>

<details>
<summary><strong>api-key-login mode</strong> (per-user identity without OAuth: Easy Redmine, Redmine older than 6.1)</summary>

The server acts as its own OAuth authorization server, so MCP clients connect with nothing but its URL. On first use the client opens a browser, the user pastes their personal Redmine API key into a page this server serves, and every tool call from then on runs as that user. No key goes into any client configuration, and passwords are never asked for.

```bash
REDMINE_AUTH_MODE=api-key-login
REDMINE_URL=https://redmine.example.com
REDMINE_MCP_BASE_URL=https://redmine-mcp.example.com   # public https URL of this server
REDMINE_MCP_JWT_SIGNING_KEY=...                        # encrypts the stored keys
```

The server stores each user's key encrypted below `FASTMCP_HOME/api-key-login/`, so that directory needs a persistent volume and the mode runs as a single replica. OAuth scopes here are a narrowing the client asks for, not Redmine permissions; Redmine's own permissions stay the boundary. Read the [api-key-login guide](./docs/api-key-login-auth.md) for the security model, session rules and client setup before enabling it.

</details>

<details>
<summary><strong>legacy-per-user mode</strong> (Redmine older than 6.1)</summary>

For Redmine instances too old for OAuth, each user's MCP client sends its own Redmine API key in an `X-Redmine-API-Key` header. Each request runs as that user's identity with that user's permissions.

**This is an advanced, opt-in mode.** It requires TLS end-to-end and a correctly configured reverse proxy. Read [`docs/legacy-per-user-auth.md`](docs/legacy-per-user-auth.md) for the threat model, firewall guidance, and revocation runbook before enabling it.

**`mcp-remote` (recommended):**

```json
{ "mcpServers": { "redmine": {
  "command": "npx",
  "args": ["mcp-remote", "https://your-host/mcp",
           "--header", "X-Redmine-API-Key:${RM_KEY}"],
  "env": { "RM_KEY": "<your redmine api key>" }
}}}
```

Note the colon with no surrounding spaces in `X-Redmine-API-Key:${RM_KEY}`. This avoids an arg-escaping bug in Cursor and Claude Desktop on Windows.

**VS Code (`mcp.json`):**

Use `.vscode/mcp.json` (workspace file) or the user profile `mcp.json`. The workspace `.mcp.json` silently drops `headers` (see microsoft/vscode#319528), so do not use that file. Pin VS Code 1.102 or newer.

```json
{
  "servers": {
    "redmine": {
      "type": "http",
      "url": "https://your-host/mcp",
      "headers": { "X-Redmine-API-Key": "${input:rmKey}" }
    }
  },
  "inputs": [{ "id": "rmKey", "type": "promptString",
               "description": "Redmine API key", "password": true }]
}
```

**Unsupported:** any client that cannot set a custom request header, or that reserves the `Authorization` header for its own OAuth flow.

</details>

<details>
<summary><strong>trusted-header mode</strong> (behind an authenticating proxy that already knows the user)</summary>

An authenticating proxy in front of the server, such as an SSO gateway, names the user in a request header. The server calls Redmine with one administrator API key plus `X-Redmine-Switch-User`, Redmine's built-in user impersonation, so each request runs with that user's own permissions. No user handles an API key.

```bash
REDMINE_AUTH_MODE=trusted-header
REDMINE_URL=https://redmine.example.com
REDMINE_API_KEY=<API key of a Redmine administrator>
REDMINE_TRUSTED_HEADER_TRUST_PROXY=true
REDMINE_TRUSTED_HEADER_SECRET=<32+ character random ASCII secret>
# REDMINE_TRUSTED_HEADER_ALLOW_ADMIN=true        # allow requests targeting admin accounts
# REDMINE_TRUSTED_HEADER_NAME=X-Forwarded-User   # header that names the user
# REDMINE_TRUSTED_HEADER_MATCH=mail              # header carries an email address instead of a login
```

**This is an advanced, opt-in mode.** The server trusts the header, so only the proxy may reach it, and the proxy must overwrite the header on every request. Read [`docs/trusted-header-auth.md`](docs/trusted-header-auth.md) for the security requirements and the administrator key before enabling it.

</details>

## MCP Client Configuration

The server exposes an HTTP endpoint at `http://127.0.0.1:8000/mcp`. Register it with your preferred MCP-compatible agent using the instructions below. A client that starts MCP servers itself can run this one over stdio instead, with no running server and no bridge: see [stdio transport](#stdio-transport).

> The examples below assume `legacy` or `oauth` mode. In `legacy-per-user` mode each client must also send an `X-Redmine-API-Key` header; see [legacy-per-user mode](#authentication) above for header-aware configs.

<details>
<summary><strong>Visual Studio Code (Native MCP Support)</strong></summary>

VS Code has built-in MCP support via GitHub Copilot (requires VS Code 1.102+).

**Using CLI (Quickest):**
```bash
code --add-mcp '{"name":"redmine","type":"http","url":"http://127.0.0.1:8000/mcp"}'
```

**Using Command Palette:**
1. Open Command Palette (`Cmd/Ctrl+Shift+P`)
2. Run `MCP: Open User Configuration` (for global) or `MCP: Open Workspace Folder Configuration` (for project-specific)
3. Add the configuration:
   ```json
   {
     "servers": {
       "redmine": {
         "type": "http",
         "url": "http://127.0.0.1:8000/mcp"
       }
     }
   }
   ```
4. Save the file. VS Code will automatically load the MCP server.

**Manual Configuration:**
Create `.vscode/mcp.json` in your workspace (or `mcp.json` in your user profile directory):
```json
{
  "servers": {
    "redmine": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

</details>

<details>
<summary><strong>Claude Code</strong></summary>

Add to Claude Code using the CLI command:

```bash
claude mcp add --transport http redmine http://127.0.0.1:8000/mcp
```

Or configure manually in your Claude Code settings file (`~/.claude.json`):

```json
{
  "mcpServers": {
    "redmine": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

</details>

<details>
<summary><strong>Claude Desktop (macOS & Windows)</strong></summary>

Claude Desktop's config file supports stdio transport only. Use FastMCP's proxy via `uv` to bridge to this HTTP server.

**Setup:**
1. Open Claude Desktop
2. Click the **Claude** menu (macOS menu bar / Windows title bar) > **Settings...**
3. Click the **Developer** tab > **Edit Config**
4. Add the following configuration:

```json
{
  "mcpServers": {
    "redmine": {
      "command": "uv",
      "args": [
        "run",
        "--with", "fastmcp",
        "fastmcp",
        "run",
        "http://127.0.0.1:8000/mcp"
      ]
    }
  }
}
```

5. Save the file, then **fully quit and restart** Claude Desktop
6. Look for the tools icon in the input area to verify the connection

**Config file locations:**
- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

**Note:** The Redmine MCP server must be running before starting Claude Desktop.

</details>

<details>
<summary><strong>Cursor</strong></summary>

Cursor talks to HTTP MCP servers directly, with no bridge.

1. Create `~/.cursor/mcp.json` (available in every project) or `.cursor/mcp.json` in your project root (that project only):
   ```json
   {
     "mcpServers": {
       "redmine": {
         "url": "http://127.0.0.1:8000/mcp"
       }
     }
   }
   ```
2. Save the file. Cursor picks the server up automatically; its MCP settings list the server and the tools it loaded.

**Note:** Cursor identifies a remote server by a bare `url` and has no `type` field, unlike the VS Code and Claude Code configs above.

**In `legacy-per-user` mode**, add the API key header:

```json
{
  "mcpServers": {
    "redmine": {
      "url": "https://your-host/mcp",
      "headers": { "X-Redmine-API-Key": "<your redmine api key>" }
    }
  }
}
```

**In `oauth` mode**, set `REDMINE_OAUTH_DISCOVERY_AS=self` on the MCP server. Cursor looks for authorization server metadata at its own canonical well-known location, which the default (`redmine`) discovery profile does not serve, so the flow stalls without it ([#188](https://github.com/jztan/redmine-mcp-server/issues/188)). See [Cursor and self-AS discovery](docs/oauth-setup.md#cursor-and-self-as-discovery).

</details>

<details>
<summary><strong>Codex CLI</strong></summary>

Add to Codex CLI using the command:

```bash
codex mcp add redmine -- npx -y mcp-client-http http://127.0.0.1:8000/mcp
```

Or configure manually in `~/.codex/config.toml`:

```toml
[mcp_servers.redmine]
command = "npx"
args = ["-y", "mcp-client-http", "http://127.0.0.1:8000/mcp"]
```

**Note:** Codex CLI primarily supports stdio-based MCP servers. The above uses `mcp-client-http` as a bridge for HTTP transport.

</details>

<details>
<summary><strong>Kiro</strong></summary>

Kiro primarily supports stdio-based MCP servers. For HTTP servers, use an HTTP-to-stdio bridge:

1. Create or edit `.kiro/settings/mcp.json` in your workspace:
   ```json
   {
     "mcpServers": {
       "redmine": {
         "command": "npx",
         "args": [
           "-y",
           "mcp-client-http",
           "http://127.0.0.1:8000/mcp"
         ],
         "disabled": false
       }
     }
   }
   ```
2. Save the file and restart Kiro. The Redmine tools will appear in the MCP panel.

**Note:** Direct HTTP transport support in Kiro is limited. The above configuration uses `mcp-client-http` as a bridge to connect to HTTP MCP servers.

</details>

<details>
<summary><strong>Generic MCP Clients</strong></summary>

Most MCP clients use a standard configuration format. For HTTP servers:

```json
{
  "mcpServers": {
    "redmine": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

For clients that require a command-based approach with HTTP bridge:

```json
{
  "mcpServers": {
    "redmine": {
      "command": "npx",
      "args": ["-y", "mcp-client-http", "http://127.0.0.1:8000/mcp"]
    }
  }
}
```

</details>

### stdio transport

With `REDMINE_MCP_TRANSPORT=stdio` the client starts the server as its own process and talks to it over stdin/stdout. Nothing listens on a port, and the HTTP bridges above are not needed. This works in `legacy` mode only, since the other modes authenticate each HTTP request.

Claude Code:

```bash
claude mcp add redmine \
  -e REDMINE_URL=https://your-redmine-server.com \
  -e REDMINE_API_KEY=your_api_key \
  -e REDMINE_MCP_TRANSPORT=stdio \
  -e ATTACHMENTS_DIR=/absolute/path/to/redmine-attachments \
  -- uvx redmine-mcp-server
```

Claude Desktop, Codex CLI, Kiro and other command-based clients:

```json
{
  "mcpServers": {
    "redmine": {
      "command": "uvx",
      "args": ["redmine-mcp-server"],
      "env": {
        "REDMINE_URL": "https://your-redmine-server.com",
        "REDMINE_API_KEY": "your_api_key",
        "REDMINE_MCP_TRANSPORT": "stdio",
        "ATTACHMENTS_DIR": "/absolute/path/to/redmine-attachments"
      }
    }
  }
}
```

Without an HTTP server there are no URLs to hand out, so `get_redmine_attachment` returns a local `file_path` and `create_upload_ticket` is not listed; attach local files with `file_path` instead (allowed folders: `ATTACHMENTS_DIR` plus `REDMINE_MCP_UPLOAD_FILE_ROOTS`). Set `ATTACHMENTS_DIR` to an absolute path: the default `./attachments` is relative to the folder the client starts the server in, which is often the project you have open.

### Testing Your Setup

```bash
# Test connection by checking health endpoint
curl http://localhost:8000/health
```

## Supported Redmine Plugins

The server works against a stock Redmine instance. Nine optional plugins add
more, shown as twelve rows below because Products' orders, CRM's deals and
Helpdesk's tickets carry their own flags. To
use one, install it on your Redmine server and set the matching env var.
Skipping a plugin costs you only that plugin's features.

Plugin tools appear in the client's tool list only when their env var is set; with the flag off they are hidden and cannot be called.

| Plugin | Vendor | Env var | What it adds |
|---|---|---|---|
| [Agile](https://www.redmineup.com/pages/plugins/agile) | RedmineUP | `REDMINE_AGILE_ENABLED` | `get_redmine_issue` returns `story_points`, `agile_sprint_id`, `agile_position`; `update_redmine_issue` accepts `story_points` |
| [Checklists](https://www.redmineup.com/pages/plugins/checklists) | RedmineUP (Pro) | `REDMINE_CHECKLISTS_ENABLED` | 3 tools: `get_checklist`, `create_checklist_item`, `update_checklist_item` |
| [Products](https://www.redmineup.com/pages/plugins/products) | RedmineUP | `REDMINE_PRODUCTS_ENABLED` | 1 tool: `manage_product`; with `REDMINE_DEALS_ENABLED` also `add_deal_product` |
| [Products orders](https://www.redmineup.com/pages/plugins/products) | RedmineUP | `REDMINE_ORDERS_ENABLED` | 1 tool: `manage_order` (read-only). Same plugin as Products, with its own flag because orders are a separate project module and the flag adds OAuth scopes |
| [CRM](https://www.redmineup.com/pages/plugins/crm) | RedmineUP | `REDMINE_CRM_ENABLED` | 2 tools: `manage_contact`, `list_contact_tags`; plus the 2 shared CRM tools `manage_crm_note` and `list_crm_queries`, which either CRM flag enables (adds the `*_contacts` and note scopes to OAuth discovery when enabled) |
| [CRM deals](https://www.redmineup.com/pages/plugins/crm) | RedmineUP (Pro) | `REDMINE_DEALS_ENABLED` | 3 tools: `manage_deal`, `list_deal_statuses`, `manage_deal_category`; plus the 2 shared CRM tools above, and `add_deal_product` when `REDMINE_PRODUCTS_ENABLED` is also set (adds the `*_deals` and note scopes to OAuth discovery when enabled). Same plugin as CRM, but the Light edition has no deals |
| [DMSF](https://github.com/danmunn/redmine_dmsf) | danmunn (open source) | `REDMINE_DMSF_ENABLED` | 1 tool: `manage_document` |
| [Helpdesk](https://www.redmineup.com/pages/plugins/helpdesk) | RedmineUP | `REDMINE_HELPDESK_ENABLED` | 1 tool: `send_helpdesk_email_reply` |
| [Helpdesk tickets](https://www.redmineup.com/pages/plugins/helpdesk) | RedmineUP | `REDMINE_HELPDESK_TICKETS_ENABLED` | 1 tool: `manage_helpdesk_ticket`; `list_redmine_issues` accepts the Helpdesk filters and `include_helpdesk_ticket`. Same plugin as Helpdesk, with its own flag because it adds OAuth scopes |
| [Invoices](https://www.redmineup.com/pages/plugins/invoices) | RedmineUP (Pro) | `REDMINE_INVOICES_ENABLED` | 2 tools: `manage_invoice` (list, get, create, update, delete), `manage_invoice_payment` (list, get, create, delete). Needs Invoices 4.4.2 or later, which needs CRM 4.5.0 or later; `additionals` and `additional_tags`, if installed, need 4.6.0 or later (Redmine 7.0 or later) |
| [Finance](https://www.redmineup.com/pages/plugins/finance) | RedmineUP (Pro) | `REDMINE_FINANCE_ENABLED` | 2 tools: `manage_finance_account`, `manage_finance_operation` (each list, get, create, update, delete). Needs Finance 2.2.0 or later, which needs CRM 4.4.8 or later; `additionals` and `additional_tags`, if installed, need 4.6.0 or later (Redmine 7.0 or later) |
| [Additional Tags](https://github.com/alphanodes/additional_tags) | AlphaNodes (open source) | `REDMINE_TAGS_ENABLED` | `get_redmine_issue` returns a `tags` array; `create_redmine_issue` / `update_redmine_issue` accept `tag_list`; `list_redmine_issues` filters by `tags` |

Agile and Additional Tags add fields to tools you already have, so they
register no new tools. The other ten rows bring their own. Tags also needs the `view_issue_tags`, `create_issue_tags`, and
`edit_issue_tags` permissions on the Redmine server.

Tools for a Redmine plugin written in house can be added from a separate package without forking this server; see [Extensions](docs/extensions.md).

## Available Tools

A deployment can expose a subset of these with `REDMINE_MCP_ALLOW_TOOLS`; everything else disappears from `tools/list` and is refused by `call_tool`.

This MCP server provides 53 core tools for interacting with Redmine, plus 20 plugin tools that are listed only when the matching `REDMINE_*_ENABLED` flag is set (73 in total), and 1 operator tool exposed by `REDMINE_MCP_EXPOSE_ADMIN_TOOLS=true` (maximum of 74). A client connected to a vanilla Redmine sees just the 53 core tools. One of them, `create_upload_ticket`, is listed only when the server has an HTTP address to receive files at (`PUBLIC_HOST` or a routable `SERVER_HOST`, not stdio). For full documentation of every tool, see the [Tool Reference](./docs/tool-reference.md).

**Core tools (53, always available):** Project Management (10), Issue Operations (13), Time Tracking (4), Discovery / Enumeration (7), Search & Wiki (2), News (4), File Operations (5), Gantt (1), Interactive Apps (6), Meta (1).

**Plugin-gated tools (20, listed only when their flag is set):** Checklists (3), Products (1), Products orders (1), Contacts / CRM (2), Deals / CRM (3), shared CRM notes and saved queries (2, either CRM flag), deal product lines (1, deals plus products), Documents / DMSF (1), Helpdesk (1), Helpdesk tickets (1), Invoices (2), Finance (2). Each requires the matching Redmine plugin installed **and** its env flag set; with the flag off the tools are not registered on the MCP surface.

**Operator tools (1, admin-gated):** `cleanup_attachment_files`, registered only when `REDMINE_MCP_EXPOSE_ADMIN_TOOLS=true`.

<details>
<summary><strong>Full tool list with descriptions</strong></summary>

### Core tools (53, always available)

These tools require only a Redmine instance and credentials, with no extra plugins or feature flags.

- **Project Management** (10 tools)
  - [`list_redmine_projects`](docs/tool-reference.md#list_redmine_projects) - List accessible projects (active only unless `filters` asks for more), narrowed server-side and optionally paginated
  - [`list_project_issue_custom_fields`](docs/tool-reference.md#list_project_issue_custom_fields) - List issue custom fields configured for a project
  - [`list_redmine_versions`](docs/tool-reference.md#list_redmine_versions) - List versions/milestones for a project
  - [`manage_redmine_version`](docs/tool-reference.md#manage_redmine_version) - Create, update, or delete a version/milestone
  - [`manage_redmine_project`](docs/tool-reference.md#manage_redmine_project) - Create a project, edit its settings, or close and reopen it
  - [`list_project_members`](docs/tool-reference.md#list_project_members) - List members and roles of a project
  - [`summarize_project_status`](docs/tool-reference.md#summarize_project_status) - Get comprehensive project status summary
  - [`list_redmine_roles`](docs/tool-reference.md#list_redmine_roles) - List all roles defined in the Redmine instance (for discovering valid `role_ids`)
  - [`get_project_modules`](docs/tool-reference.md#get_project_modules) - Retrieve the enabled modules for a project
  - [`manage_project_member`](docs/tool-reference.md#manage_project_member) - Add, update, or remove a project membership

- **Issue Operations** (13 tools)
  - [`get_redmine_issue`](docs/tool-reference.md#get_redmine_issue) - Retrieve detailed issue information (supports journal pagination, watchers, relations, children, parent)
  - [`list_redmine_issues`](docs/tool-reference.md#list_redmine_issues) - List issues with flexible filtering (project, status, assignee, etc.)
  - [`search_redmine_issues`](docs/tool-reference.md#search_redmine_issues) - Search issues by text query
  - [`create_redmine_issue`](docs/tool-reference.md#create_redmine_issue) - Create new issues, with optional file attachments via the `uploads` parameter
  - [`update_redmine_issue`](docs/tool-reference.md#update_redmine_issue) - Update existing issues, with optional file attachments via the `uploads` parameter (combine with `notes` to attach files to a journal note)
  - [`delete_redmine_issue`](docs/tool-reference.md#delete_redmine_issue) - Hard-delete an issue with required confirmation flags and a cascade-impact preview before irreversible deletion.
  - [`copy_issue`](docs/tool-reference.md#copy_issue) - Duplicate an existing issue with optional field overrides
  - [`list_subtasks`](docs/tool-reference.md#list_subtasks) - List subtasks (child issues) of a given parent
  - [`get_private_notes`](docs/tool-reference.md#get_private_notes) - Retrieve private notes on an issue
  - [`manage_issue_relation`](docs/tool-reference.md#manage_issue_relation) - List, create, or delete issue relations
  - [`manage_issue_watcher`](docs/tool-reference.md#manage_issue_watcher) - Add or remove a watcher on an issue
  - [`manage_issue_note`](docs/tool-reference.md#manage_issue_note) - Edit a journal note's text or toggle its privacy
  - [`manage_issue_category`](docs/tool-reference.md#manage_issue_category) - List, create, update, or delete issue categories
  - Note: `get_redmine_issue` can include `custom_fields` and `update_redmine_issue` can update custom fields by name (for example `{"size": "S"}`).

- **Time Tracking** (4 tools)
  - [`list_time_entries`](docs/tool-reference.md#list_time_entries) - List time entries with filtering by project, issue, user, and date range
  - [`manage_time_entry`](docs/tool-reference.md#manage_time_entry) - Create or update a time entry (use `user_id` to log on behalf of another user)
  - [`list_time_entry_activities`](docs/tool-reference.md#list_time_entry_activities) - Discover available activity types for time entries
  - [`import_time_entries`](docs/tool-reference.md#import_time_entries) - Bulk import time entries via sequential API calls with per-entry error reporting

- **Discovery / Enumeration** (7 tools): help LLMs find valid IDs before calling create/update tools
  - [`list_redmine_trackers`](docs/tool-reference.md#list_redmine_trackers) - List all trackers (Bug, Feature, Support, etc.)
  - [`list_project_trackers`](docs/tool-reference.md#list_project_trackers) - List the trackers enabled for a specific project
  - [`list_redmine_issue_statuses`](docs/tool-reference.md#list_redmine_issue_statuses) - List all issue statuses with their `is_closed` flag
  - [`list_redmine_issue_priorities`](docs/tool-reference.md#list_redmine_issue_priorities) - List all priority levels
  - [`list_redmine_users`](docs/tool-reference.md#list_redmine_users) - Filter/list users (admin-only; supports name and group filters)
  - [`get_current_user`](docs/tool-reference.md#get_current_user) - Get the authenticated user's profile (works for non-admins)
  - [`list_redmine_queries`](docs/tool-reference.md#list_redmine_queries) - List saved custom queries (read-only)

- **Search & Wiki** (2 tools)
  - [`search_entire_redmine`](docs/tool-reference.md#search_entire_redmine) - Global search across issues and wiki pages (Redmine 3.3.0+)
  - [`manage_redmine_wiki_page`](docs/tool-reference.md#manage_redmine_wiki_page) - List, get, create, update, delete, or rename wiki pages

- **News** (4 tools): project announcements -- release notes, maintenance windows
  - [`list_redmine_news`](docs/tool-reference.md#list_redmine_news) - List news, optionally for one project
  - [`get_redmine_news`](docs/tool-reference.md#get_redmine_news) - Read one news item with its comments and attachments
  - [`manage_redmine_news`](docs/tool-reference.md#manage_redmine_news) - Create or update a news item (Redmine 4.1+)
  - [`delete_redmine_news`](docs/tool-reference.md#delete_redmine_news) - Delete a news item, with confirmation (Redmine 4.1+)

- **File Operations** (5 tools)
  - [`list_files`](docs/tool-reference.md#list_files) - List files uploaded to a project's Files section
  - [`create_upload_ticket`](docs/tool-reference.md#create_upload_ticket) - Reserve an upload slot and return a single-use URL, so a file on the caller's machine reaches the server without its bytes passing through the model
  - [`upload_file`](docs/tool-reference.md#upload_file) - Upload a new file to a project (from a staged `upload_id`, a URL, base64 content, or a server-side `file_path`), optionally tied to a version
  - [`delete_file`](docs/tool-reference.md#delete_file) - Delete a file from a project
  - [`get_redmine_attachment`](docs/tool-reference.md#get_redmine_attachment) - Download an attachment (works in both HTTP and stdio mode)

- **Gantt** (1 tool)
  - [`get_gantt_chart`](docs/tool-reference.md#get_gantt_chart) - Retrieve project timeline data: issues with dates, dependencies, and milestones

- **Interactive Apps** (6 tools): render live UI in the chat via the [MCP Apps extension](https://github.com/modelcontextprotocol/ext-apps) (requires a client that supports it)
  - [`show_triage_board`](docs/tool-reference.md#show_triage_board) - Render a project's issues as an interactive Kanban board grouped by status, with drag-to-change-status write-back
  - [`get_triage_board_data`](docs/tool-reference.md#get_triage_board_data) - Board data source backing the board's Refresh action
  - [`show_project_dashboard`](docs/tool-reference.md#show_project_dashboard) - Render a live project snapshot (open/closed, overdue, due this week, open-by-priority, recent activity) as an interactive dashboard, with click-through drill-ins to matching issue lists
  - [`get_project_dashboard_data`](docs/tool-reference.md#get_project_dashboard_data) - App-only data source backing the dashboard's Refresh action
  - [`show_project_timeline`](docs/tool-reference.md#show_project_timeline) - Render a project's schedule as an interactive timeline: issue bars by version, milestone diamonds, and a Today line
  - [`get_project_timeline_data`](docs/tool-reference.md#get_project_timeline_data) - App-only data source backing the timeline's Refresh action

- **Meta** (1 tool)
  - [`get_mcp_server_info`](docs/tool-reference.md#get_mcp_server_info) - Report server version, auth mode, read-only state, the authenticated user (`current_user`), and which plugin-gated tool families are enabled. Use to detect deployment lag before relying on a recently-shipped fix, or to confirm who `assigned_to_id="me"` resolves to.

### Plugin-gated tools (20, opt in via env var)

These tools require a corresponding Redmine plugin installed on the server **and** the matching environment variable set to `true` on the MCP server. They are listed in `tools/list` only when their flag is set; with the flag off they are not registered on the MCP surface (and a direct call still returns a feature-disabled error).

- **Checklists** (3 tools): set `REDMINE_CHECKLISTS_ENABLED=true`; requires the [RedmineUP Checklists Pro plugin](https://www.redmineup.com/pages/plugins/checklists)
  - [`get_checklist`](docs/tool-reference.md#get_checklist) - Retrieve all checklist items for an issue
  - [`create_checklist_item`](docs/tool-reference.md#create_checklist_item) - Add a new checklist item to an issue
  - [`update_checklist_item`](docs/tool-reference.md#update_checklist_item) - Update a checklist item's text, done state, or position

- **Products** (1 tool): set `REDMINE_PRODUCTS_ENABLED=true`; requires the [RedmineUP Products plugin](https://www.redmineup.com/pages/plugins/products)
  - [`manage_product`](docs/tool-reference.md#manage_product) - List, get, create, or update products

- **Products orders** (1 tool): set `REDMINE_ORDERS_ENABLED=true`; requires the [RedmineUP Products plugin](https://www.redmineup.com/pages/plugins/products) and its `orders` project module. In OAuth mode the flag also adds `view_orders` and `view_orders_list` to the advertised scopes, so grant them on the OAuth application
  - [`manage_order`](docs/tool-reference.md#manage_order) - List or read orders, with their product lines, comments and attachments (read-only)

- **Contacts (CRM)** (2 tools): set `REDMINE_CRM_ENABLED=true`; requires the [RedmineUP CRM plugin](https://www.redmineup.com/pages/plugins/crm). In OAuth mode the flag also adds the CRM permissions to the advertised scopes, so grant them on the OAuth application and have users re-consent. Set `REDMINE_CRM_EDITION=pro` on a Pro install to allow the contact `list` filters the Light build does not register
  - [`manage_contact`](docs/tool-reference.md#manage_contact) - List, get, create, update, delete, or assign/remove project association for contacts
  - [`list_contact_tags`](docs/tool-reference.md#list_contact_tags) - Tags in use on contacts, with colors, for the `tags` filter and `tag_list`

- **Deals (CRM)** (3 tools): set `REDMINE_DEALS_ENABLED=true`; requires the **Pro** edition of the same CRM plugin, and the `deals` project module enabled on the project. Deals have their own flag because the Light edition defines none of the deal permissions, so advertising them would break consent for Light deployments
  - [`manage_deal`](docs/tool-reference.md#manage_deal) - List, get, create, update, or delete deals
  - [`list_deal_statuses`](docs/tool-reference.md#list_deal_statuses) - Deal statuses (admin-only on the plugin side) and a project's deal categories, for use before creating a deal
  - [`manage_deal_category`](docs/tool-reference.md#manage_deal_category) - List, create, rename, or delete a project's deal categories

- **CRM notes and saved queries** (2 tools, shared): available when either `REDMINE_CRM_ENABLED` or `REDMINE_DEALS_ENABLED` is set; each call is gated on the flag matching the note's or query's source. On CRM PRO 4.5.1 and later, OAuth deployments also need `REDMINE_CRM_NOTE_EDIT_SCOPES=true` to edit notes
  - [`manage_crm_note`](docs/tool-reference.md#manage_crm_note) - Get, create, update, or delete CRM notes on contacts and deals
  - [`list_crm_queries`](docs/tool-reference.md#list_crm_queries) - Saved contact or deal queries

- **Deal product lines** (1 tool): needs both `REDMINE_DEALS_ENABLED=true` and `REDMINE_PRODUCTS_ENABLED=true`; the endpoint exists only when the Products plugin is installed next to CRM
  - [`add_deal_product`](docs/tool-reference.md#add_deal_product) - Add a catalogue or free-form product line to a deal

- **Documents (DMSF)** (1 tool): set `REDMINE_DMSF_ENABLED=true`; requires the [`redmine_dmsf` plugin](https://github.com/danmunn/redmine_dmsf)
  - [`manage_document`](docs/tool-reference.md#manage_document) - List, get, create (upload), or update (new revision) DMSF documents

- **Helpdesk** (1 tool): set `REDMINE_HELPDESK_ENABLED=true`; requires the [RedmineUP Helpdesk plugin](https://www.redmineup.com/pages/plugins/helpdesk)
  - [`send_helpdesk_email_reply`](docs/tool-reference.md#send_helpdesk_email_reply) - Email a reply to a Helpdesk ticket's customer, optionally changing the ticket status
- **Helpdesk tickets** (1 tool): set `REDMINE_HELPDESK_TICKETS_ENABLED=true`; requires the [RedmineUP Helpdesk plugin](https://www.redmineup.com/pages/plugins/helpdesk) and the RedmineUP CRM plugin
  - [`manage_helpdesk_ticket`](docs/tool-reference.md#manage_helpdesk_ticket) - Read a ticket's Helpdesk data, open a ticket for an existing contact, or move a ticket to another contact

- **Invoices** (2 tools): set `REDMINE_INVOICES_ENABLED=true`; requires the [RedmineUP Invoices plugin](https://www.redmineup.com/pages/plugins/invoices) (4.4.2 or later, which needs CRM 4.5.0 or later) and the `contacts_invoices` project module. In OAuth mode the flag also adds the invoice permissions to the advertised scopes, so grant them on the OAuth application
  - [`manage_invoice`](docs/tool-reference.md#manage_invoice) - List, get, create, update, or delete invoices, including their lines
  - [`manage_invoice_payment`](docs/tool-reference.md#manage_invoice_payment) - List, get, add, or delete an invoice's payments

- **Finance** (2 tools): set `REDMINE_FINANCE_ENABLED=true`; requires the [RedmineUP Finance plugin](https://www.redmineup.com/pages/plugins/finance) (2.2.0 or later, which needs CRM 4.4.8 or later) and the `finance` project module. In OAuth mode the flag also adds the finance permissions to the advertised scopes, so grant them on the OAuth application
  - [`manage_finance_account`](docs/tool-reference.md#manage_finance_account) - List, get, create, update, or delete finance accounts
  - [`manage_finance_operation`](docs/tool-reference.md#manage_finance_operation) - List, get, create, update, or delete income and expense operations

### Operator tools (1, admin-gated)

Hidden from `tools/list` by default. Set `REDMINE_MCP_EXPOSE_ADMIN_TOOLS=true` to register them on the MCP surface. The underlying background tasks run regardless of this flag; exposing them only adds the option to drive them through MCP.

- [`cleanup_attachment_files`](docs/tool-reference.md#cleanup_attachment_files) - Manually trigger cleanup of expired attachment files (the background cleanup task runs automatically regardless)

</details>


## Docker Deployment

### Quick Start with Docker

```bash
# Configure environment
cp .env.docker.example .env.docker
# Edit .env.docker with your Redmine settings

# Run with docker-compose
docker-compose up --build

# Or run directly
docker build -t redmine-mcp-server .
docker run -p 8000:8000 --env-file .env.docker redmine-mcp-server
```

### Use the Published Image

Prebuilt multi-architecture images (`linux/amd64`, `linux/arm64`) are published to
the GitHub Container Registry on each release, so you can run the server without
building it yourself:

```bash
docker pull ghcr.io/jztan/redmine-mcp-server:latest
docker run -p 8000:8000 --env-file .env.docker ghcr.io/jztan/redmine-mcp-server:latest
```

Pin to an exact version (e.g. `ghcr.io/jztan/redmine-mcp-server:2.2.0`) or track a
minor series (e.g. `:2.2`).

### Production Deployment

Use the automated deployment script:

```bash
chmod +x deploy.sh
./deploy.sh
```

## Troubleshooting

If you run into any issues, checkout our [troubleshooting guide](./docs/troubleshooting.md).

## Roadmap

See the [roadmap](docs/roadmap.md) for planned features and future development.

## Contributing

Contributions are welcome! Please see our [contributing guide](./docs/contributing.md) for details.

## Contributors

Thank you to everyone who has helped improve this project through code, reviews, testing, and feature requests:

<!-- contributors:start -->
[@sebastianelsner](https://github.com/sebastianelsner) · [@mihajlovicjj](https://github.com/mihajlovicjj) · [@timcomport](https://github.com/timcomport) · [@aadnehovda](https://github.com/aadnehovda) · [@Vitexus](https://github.com/Vitexus) · [@Bricklou](https://github.com/Bricklou) · [@martindglaser](https://github.com/martindglaser) · [@LaurensRietveld](https://github.com/LaurensRietveld) · [@pdostal](https://github.com/pdostal) · [@stevehollis-orderflow](https://github.com/stevehollis-orderflow) · [@knasiotis](https://github.com/knasiotis) · [@azelcs](https://github.com/azelcs) · [@fionnb](https://github.com/fionnb) · [@goizper](https://github.com/goizper) · [@mmahmed](https://github.com/mmahmed) · [@andilem](https://github.com/andilem) · [@gino8080](https://github.com/gino8080) · [@siva01c](https://github.com/siva01c) · [@chesterXalan](https://github.com/chesterXalan) · [@mliebischer](https://github.com/mliebischer) · [@slidonnici](https://github.com/slidonnici) · [@mival](https://github.com/mival) · [@EnesHasani](https://github.com/EnesHasani) · [@oussamach15](https://github.com/oussamach15) · [@leompxp](https://github.com/leompxp) · [@HotWater-015](https://github.com/HotWater-015) · [@sergiomorillo](https://github.com/sergiomorillo) · [@maratth](https://github.com/maratth) · [@sandrrero](https://github.com/sandrrero) · [@alexandermeindl](https://github.com/alexandermeindl) · [@ucsurf](https://github.com/ucsurf) · [@zt90nqm](https://github.com/zt90nqm) · [@ganeshjkale](https://github.com/ganeshjkale) · [@omertahaoztop](https://github.com/omertahaoztop)
<!-- contributors:end -->

<a href="https://github.com/jztan/redmine-mcp-server/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=jztan/redmine-mcp-server" alt="Contributors" />
</a>

Per-release contributor credits are listed in the [Changelog](./CHANGELOG.md).

Thanks also to [RedmineUP](https://www.redmineup.com) for providing evaluation copies of CRM PRO and Helpdesk PRO, which let the CRM and Helpdesk tools be verified against real Pro instances.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Blog posts

**The story behind the releases.** Building this server keeps surprising me: full API access that turned out to be a mistake, 69 tools that had to become 43, an OAuth scope bug that only surfaced when a contributor ran the flow against a real Redmine 6 instance. Plenty of the sharpest lessons arrived from other people's deployments rather than mine. I write about that thinking in [The Dispatch](https://blog.jztan.com/newsletter/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server). Come along if that's your kind of thing.

Background, design notes, and postmortems from building this server:

**Getting started**

- [Redmine MCP Server: Give AI Agents Live Project Data](https://blog.jztan.com/redmine-mcp-server-for-ai-agents/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): What the server does, why the tool surface is curated rather than a full API mirror, and how to choose a Redmine MCP server
- [How I linked a legacy system to a modern AI agent with MCP](https://blog.jztan.com/how-i-linked-a-legacy-system-to-a-modern-ai-agent/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): The problem that started this project, and the first two read-only tools

**Tool design & architecture**

- [Designing Reliable MCP Servers: 3 Hard Lessons in Agentic Architecture](https://blog.jztan.com/i-gave-my-ai-agent-full-api-access-it-was-a-mistak/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): Why full API access to an agent was a mistake, and what replaced it
- [MCP Tool Sprawl: How I Cut 69 Tools to 43 With a Decorator](https://blog.jztan.com/mcp-tool-sprawl-consolidation/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): The v2 consolidation that cut context overhead and sharpened agent tool selection

**Production**

- [MCP Tool Silent Failures: Verify the Write Actually Landed](https://blog.jztan.com/mcp-tool-silent-failures/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): Redmine can drop part of a write and still answer success, and how the server compares what was sent with what was stored to report it
- [MCP File Upload: Why Base64 Tool Arguments Can Corrupt Files](https://blog.jztan.com/mcp-file-upload-base64-corruption/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): Why a 3 KB PNG silently lost 32 characters when the model retyped its base64, and the side-channel upload with SHA-256 checks that replaced it
- [How to Evaluate an MCP Server With an LLM: 17 Bugs Found and Fixed](https://blog.jztan.com/evaluate-mcp-server-with-llm/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): Driving the server with an agent surfaced 17 problems the test suite missed, including a `role_ids=[True]` bug that quietly assigned an elevated role
- [What It Actually Takes to Ship a Production MCP Server for Redmine](https://blog.jztan.com/what-it-actually-takes-to-ship-a-production-mcp-server-for-redmine/?utm_source=github&utm_medium=referral&utm_campaign=redmine-mcp-server): The full journey from prototype to production
