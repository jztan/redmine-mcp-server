# Tool Reference

Complete documentation for all available Redmine MCP Server tools.

## Compatibility and Verification

What the tools below have been run against, and what they have not.

Core tools are verified against Redmine 6.1.1 and 7.0.0. Both are tested because 7.0
adds fields that 6.x omits, and a serializer can pass on one version while failing on
the other.

Plugin-gated tools are verified against a live install of the plugin at the version
listed:

| Env flag | Plugin | Verified against |
|---|---|---|
| `REDMINE_AGILE_ENABLED` | RedmineUP Agile (Light) | 1.6.13 |
| `REDMINE_CRM_ENABLED`, `REDMINE_DEALS_ENABLED` | RedmineUP CRM PRO | 4.4.7 |
| `REDMINE_CRM_NOTE_EDIT_SCOPES` | RedmineUP CRM PRO | 4.5.1 (scope names) |
| `REDMINE_PRODUCTS_ENABLED` | RedmineUP Products | 2.2.9 |
| `REDMINE_ORDERS_ENABLED` | RedmineUP Products | 2.2.7 |
| `REDMINE_INVOICES_ENABLED` | RedmineUP Invoices PRO | 4.4.2 |
| `REDMINE_FINANCE_ENABLED` | RedmineUP Finance PRO | 2.2.0 |
| `REDMINE_HELPDESK_ENABLED`, `REDMINE_HELPDESK_TICKETS_ENABLED` | RedmineUP Helpdesk PRO | 4.3.1 |
| `REDMINE_TAGS_ENABLED` | AlphaNodes additional_tags | 4.4.0 |
| (wiki macro) | redmine_drawio | 1.5.5 |

Two flags are missing from that table. `REDMINE_CHECKLISTS_ENABLED` (RedmineUP
Checklists Pro) and `REDMINE_DMSF_ENABLED` (DMSF) are written against the plugin's
API and covered by unit tests, but have never run against a real install. If you use
either, a bug report with the raw JSON from the plugin endpoint is worth more than a
description of what went wrong.

Redmine distributions and forks such as Easy Redmine and Easy8 are not tested at all.
They add and remove top-level fields relative to stock Redmine, so a tool may return
less than your instance actually holds. Open an issue with a redacted raw response
and I will take a look.

## Error Results

A tool that fails returns an error envelope and marks the call as failed:
the MCP result carries `isError: true`, and the envelope sits in both
`content` (as JSON text) and `structuredContent`. Tools whose return type is
not a plain object carry it under `result` in `structuredContent`.

```json
{"error": "Access denied. Your Redmine user lacks the required permission for this action. Contact your Redmine administrator.", "code": "FORBIDDEN"}
```

`error` is a message for the reader, and some envelopes add a `hint` or other
fields. `code` is always present and non-empty, and is the field to branch on.
A successful call keeps `isError: false`, as does a result whose `error` is
`null`.

Codes returned for a failed Redmine request:

| Code | Cause |
|---|---|
| `CONNECTION_FAILED` | Redmine could not be reached: connection refused, DNS failure |
| `SSL_ERROR` | SSL/TLS handshake or certificate failure |
| `TIMEOUT` | Connect or read timeout, including a download that stalled mid-body (see `REDMINE_TIMEOUT`) |
| `AUTH_FAILED` | Redmine answered 401: the credentials or the bound API key were rejected |
| `PER_USER_AUTH` | Per-user authentication could not resolve credentials for the caller |
| `FORBIDDEN` | Redmine answered 403: the user lacks the permission |
| `NOT_FOUND` | Redmine answered 404; some tools also use it for a resource they looked up and did not find |
| `CONFLICT` | Redmine answered 409: the record changed since it was read |
| `STALE_JOURNAL` | `update_redmine_issue` refused the write because `last_seen_journal_id` was missing (when `REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID=true`), unknown, or behind newer journals on the issue |
| `VALIDATION_FAILED` | Redmine answered 422 and rejected the submitted values |
| `SERVER_ERROR` | Redmine answered with a 5xx status |
| `PROTOCOL_MISMATCH` | `REDMINE_URL` uses the wrong scheme (`http` vs `https`) |
| `REDIRECT_REFUSED` | Redmine redirected the request to another host or port, or from `https` to `http`. Set `REDMINE_URL` to the final address |
| `VERSION_MISMATCH` | The feature needs a newer Redmine or plugin version |
| `READ_ONLY` | A write was refused because `REDMINE_MCP_READ_ONLY=true` |
| `DELETE_DISABLED` | A delete was refused because `REDMINE_MCP_DISABLE_DELETE=true` |
| `UNKNOWN_ERROR` | Anything else, including a tool error that set no code of its own |

Codes returned before a request is made:

| Code | Cause |
|---|---|
| `INVALID_ARGUMENTS` | The arguments do not match the tool's schema |
| `INSUFFICIENT_SCOPE` | The OAuth token lacks a scope the tool or action needs |
| `TOOL_NOT_ALLOWED` | The tool is not on `REDMINE_MCP_ALLOW_TOOLS` |

Some tools return their own codes, such as `CONFIRMATION_REQUIRED`,
`CHILDREN_PRESENT` or `UPDATE_UNCONFIRMED`; each is documented with its tool
below.

## Notification Email

Redmine sends an email after every successful change to an issue, and its
REST API has no flag to suppress that for a single request. The tools that
cause such mail say so in their description, in a short sentence that starts
with `Email:`, so the model can put all changes to one issue into one call.

| Tool | Email |
|---|---|
| `create_redmine_issue`, `update_redmine_issue`, `copy_issue` | yes, and a subtask also mails its parent issue |
| `delete_redmine_issue` | only for a subtask, to its parent issue |
| `manage_issue_relation` (`create`, `delete`) | yes, on both issues |
| `create_checklist_item`, `update_checklist_item` | yes, when the RedmineUP Checklists setting that writes checklist changes to the issue history is on |
| `send_helpdesk_email_reply` | yes, to the ticket's customer |
| `manage_finance_operation` (`create`, `update`) | only when an administrator has switched on the Finance event `finance_account_updated` in Redmine |
| `manage_invoice`, `manage_invoice_payment`, `manage_finance_account` | no mail found in the plugin's CRUD code, not tested live |
| `manage_redmine_wiki_page` (`create`, `update`), `manage_redmine_news` (`create`), `upload_file` | only when an administrator has switched on that notification in Redmine, so no sentence in the description |
| All other write tools of Redmine itself | no |
| `manage_document` (DMSF), `manage_helpdesk_ticket`, and the CRM and Products tools | not checked yet |

Who gets the mail depends on the notification settings in Redmine and on each
user's own setting, which the REST API does not show. The table lives in
`src/redmine_mcp_server/_notifications.py`.

**Budget across issues.** The sentence helps with several calls on one issue,
not with one change each on twenty issues. Set `REDMINE_MCP_NOTIFY_BUDGET` to
a number, for example `10`, and the server counts the notifications of each
caller over the last `REDMINE_MCP_NOTIFY_WINDOW_MIN` minutes (default 30).
From that number on, the result of every further mailing call carries a note,
as `notification_warning` in the result and in its text:

```
Email: 12 notifications may have been sent in the last 30 minutes, across 9 issues (#101, #102, ...). Check with the user before changing more.
```

It warns only, no call is refused, and it is off by default. The count is an
estimate: a relation counts twice, a subtask once more for its parent, and
the server cannot see whether Redmine or a plugin muted the mail. It is kept
in memory and starts again after a restart.

Who a caller is depends on the auth mode. In `legacy` mode all clients of one
server share one count, because they are all the one configured account. In
the OAuth modes it is the Redmine user behind the token. If the token does
not name that user, the server asks Redmine after each mailing call
(`GET /users/current.json`). If that lookup fails, the call is not counted,
and the server logs that once.

## Security Best Practices

### SSL/TLS Configuration

The Redmine MCP Server supports comprehensive SSL/TLS configuration for secure connections to your Redmine instance.

**Recommended Practices:**

1. **Always Use HTTPS**
   ```bash
   # In .env file
   REDMINE_URL=https://redmine.company.com  # Use https://, not http://
   ```

2. **Enable SSL Verification (Default)**
   - SSL verification is enabled by default for security
   - Never disable in production environments
   - Only disable for development/testing when absolutely necessary

3. **Self-Signed Certificates**

   For Redmine servers with self-signed certificates or internal CA infrastructure:

   ```bash
   # In .env file
   REDMINE_SSL_CERT=/path/to/ca-certificate.crt
   ```

   **Security Considerations:**
   - Verify certificate authenticity before trusting
   - Obtain certificates from trusted administrators
   - Use absolute paths for certificate files
   - Ensure certificate files have appropriate permissions (644)

4. **Mutual TLS (Client Certificates)**

   For high-security environments requiring client certificate authentication:

   ```bash
   # In .env file
   REDMINE_SSL_CLIENT_CERT=/path/to/cert.pem,/path/to/key.pem
   ```

   **Security Considerations:**
   - Private keys MUST be unencrypted (Python requests library requirement)
   - Store private keys securely with restricted permissions (600)
   - Never commit certificates or keys to version control
   - Rotate client certificates regularly per security policy

5. **Development vs Production**

   ⚠️ **Development Only:**
   ```bash
   REDMINE_SSL_VERIFY=false  # WARNING: Only for development/testing!
   ```

   Disabling SSL verification makes your connection vulnerable to man-in-the-middle attacks. **Never use in production.**

### Authentication Best Practices

1. **API Key Authentication (Recommended)**

   Prefer API key authentication over username/password:

   ```bash
   # In .env file
   REDMINE_API_KEY=your_api_key_here
   ```

   **Benefits:**
   - More secure than password storage
   - Can be revoked without changing password
   - Granular access control
   - Better audit trail

2. **Username/Password Authentication**

   Only use when API key is not available:

   ```bash
   # In .env file
   REDMINE_USERNAME=your_username
   REDMINE_PASSWORD=your_password
   ```

   **Security Considerations:**
   - Never commit credentials to version control
   - Use strong, unique passwords
   - Rotate passwords regularly
   - Consider using API keys instead

3. **Credential Storage**

   - Store credentials in `.env` file (not in code)
   - Add `.env` to `.gitignore`
   - Use environment variables in production
   - Consider using secret management systems (e.g., HashiCorp Vault, AWS Secrets Manager)

### File Handling Security

The server implements multiple security layers for file operations:

1. **Server-Controlled Storage**
   - Attachment storage location controlled by server (`ATTACHMENTS_DIR`)
   - Clients cannot specify arbitrary file paths
   - Prevents directory traversal attacks

2. **UUID-Based File Storage**
   - Files stored with UUID-based names, not original filenames
   - Prevents path manipulation and collision attacks
   - Predictable cleanup and management

3. **Time-Limited Access**
   - Download URLs expire based on server configuration
   - Default expiry: 60 minutes (configurable via `ATTACHMENT_EXPIRES_MINUTES`)
   - Automatic cleanup of expired files

4. **Secure File Serving**
   - Metadata validation before file access
   - Expiry checks on every request
   - No directory listing or browsing

### Docker Deployment Security

When deploying with Docker, follow these additional practices:

1. **Certificate Management**
   ```yaml
   # In docker-compose.yml
   volumes:
     - ./certs:/certs:ro  # Read-only mount
   ```

2. **Environment Variable Security**
   - Use separate `.env.docker` file
   - Never include credentials in Dockerfile
   - Use Docker secrets for sensitive data in production

3. **Network Security**
   - Separate internal binding from external URLs
   - Use reverse proxy (nginx, traefik) for SSL termination
   - Restrict container network access

### Read-Only Mode

Block all write operations by setting the `REDMINE_MCP_READ_ONLY` environment variable:

```bash
# In .env file
REDMINE_MCP_READ_ONLY=true
```

When enabled, the following tools return an error with `code: "READ_ONLY"`
instead of executing (write actions only — read actions within the same tool still work):

**Fully blocked (all actions are writes):**
- `create_redmine_issue`
- `update_redmine_issue`
- `delete_redmine_issue`
- `copy_issue`
- `upload_file`
- `create_upload_ticket`
- `delete_file`
- `import_time_entries`
- `update_checklist_item` (also requires `REDMINE_CHECKLISTS_ENABLED=true`)
- `create_checklist_item` (also requires `REDMINE_CHECKLISTS_ENABLED=true`)
- `manage_project_member` — all actions
- `manage_issue_watcher` — all actions
- `manage_issue_note` — all actions
- `manage_time_entry` — all actions
- `manage_redmine_version` — all actions (`create`, `update`, `delete`)
- `manage_redmine_project` — all actions (`create`, `update`, `close`, `reopen`)
- `manage_redmine_news`: all actions (`create`, `update`)
- `delete_redmine_news`
- `add_deal_product` (also requires `REDMINE_DEALS_ENABLED=true` and `REDMINE_PRODUCTS_ENABLED=true`)
- `send_helpdesk_email_reply` (also requires `REDMINE_HELPDESK_ENABLED=true`)

**Partially blocked (read actions still work):**
- `manage_redmine_wiki_page` — `create`, `update`, `delete`, `rename` blocked; `list`, `get` allowed
- `manage_issue_category` — `create`, `update`, `delete` blocked; `list` allowed
- `manage_issue_relation` — `create`, `delete` blocked; `list` allowed
- `manage_product` — `create`, `update` blocked; `list`, `get` allowed (also requires `REDMINE_PRODUCTS_ENABLED=true`)
- `manage_contact` — `create`, `update`, `delete`, `assign_to_project`, `remove_from_project` blocked; `list`, `get` allowed (also requires `REDMINE_CRM_ENABLED=true`)
- `manage_deal` — `create`, `update`, `delete` blocked; `list`, `get` allowed (also requires `REDMINE_DEALS_ENABLED=true`)
- `manage_deal_category`: `create`, `update`, `delete` blocked; `list` allowed (also requires `REDMINE_DEALS_ENABLED=true`)
- `manage_crm_note`: `create`, `update`, `delete` blocked; `get` allowed (also requires `REDMINE_CRM_ENABLED=true` or `REDMINE_DEALS_ENABLED=true`)
- `manage_document` — `create`, `update` blocked; `list`, `get` allowed (also requires `REDMINE_DMSF_ENABLED=true`)
- `manage_helpdesk_ticket`: `set_contact`, `create` blocked; `get` allowed (also requires `REDMINE_HELPDESK_TICKETS_ENABLED=true`)
- `manage_invoice`, `manage_finance_account`, `manage_finance_operation`: `create`, `update`, `delete` blocked; `list`, `get` allowed (also require `REDMINE_INVOICES_ENABLED=true` or `REDMINE_FINANCE_ENABLED=true`). `manage_invoice_payment`: `create`, `delete` blocked; `list`, `get` allowed

All read tools (`get_redmine_issue`, `list_redmine_issues`, `list_redmine_projects`, etc.) continue to work normally. `manage_order` has only read actions (`list`, `get`), so read-only mode leaves it untouched. The admin-gated `cleanup_attachment_files` tool (when registered via `REDMINE_MCP_EXPOSE_ADMIN_TOOLS=true`) is also unaffected — it performs local filesystem cleanup, not Redmine mutations.

### No-Delete Mode

Block only deletes, leaving reads, creates and updates working, by setting the
`REDMINE_MCP_DISABLE_DELETE` environment variable:

```bash
# In .env file
REDMINE_MCP_DISABLE_DELETE=true
```

When enabled, these return an error with `code: "DELETE_DISABLED"` instead of
executing:

**Delete tools:**
- `delete_redmine_issue`
- `delete_redmine_news`
- `delete_file`

**The `delete` action only** (every other action of the tool still works):
- `manage_redmine_wiki_page`
- `manage_redmine_version`
- `manage_issue_category`
- `manage_issue_relation`
- `manage_contact` (also requires `REDMINE_CRM_ENABLED=true`)
- `manage_deal`, `manage_deal_category` (also require `REDMINE_DEALS_ENABLED=true`)
- `manage_crm_note` (also requires `REDMINE_CRM_ENABLED=true` or `REDMINE_DEALS_ENABLED=true`)
- `manage_invoice`, `manage_invoice_payment` (also require `REDMINE_INVOICES_ENABLED=true`)
- `manage_finance_account`, `manage_finance_operation` (also require `REDMINE_FINANCE_ENABLED=true`)

**`manage_issue_note` `edit` to blank text:** Redmine deletes a note whose text
is cleared when the note carries no field changes, so an edit that would leave
it empty (including a `notes_edits` patch that removes all of it) is refused
too.

**Writes that delete:** any tool call whose arguments carry a non-empty
`deleted_attachment_ids` (an issue update deletes those attachments) or a
truthy `_destroy` inside a nested `*_attributes` payload (checklist items, a
contact's address, or whatever a plugin accepts) is refused before it reaches
Redmine. The hint names the offending keys; leave them out to make the rest of
the change. Only argument keys are checked, never text.

Not blocked: `remove` on `manage_issue_watcher` and `manage_project_member`, and
`remove_from_project` on `manage_contact`. They undo a link rather than destroy
a record, and the matching add restores it. `cleanup_attachment_files` is not
blocked either, since it only removes this server's own expired download copies.

`REDMINE_MCP_READ_ONLY` covers every write, deletes included, so with both set a
delete returns `READ_ONLY`. `get_mcp_server_info` reports the setting as
`delete_disabled`. Like read-only mode, this refuses at call time and leaves the
tools listed; use the [tool allow list](#tool-allow-list) to hide a tool.

### Tool Allow List

Expose only the tools a deployment actually needs by naming them in
`REDMINE_MCP_ALLOW_TOOLS`:

```bash
# In .env file
REDMINE_MCP_ALLOW_TOOLS=get_redmine_issue,list_redmine_issues,search_redmine_issues,list_subtasks,get_private_notes,get_current_user
```

Or, for longer lists, one name per line in a file (`#` starts a comment):

```bash
REDMINE_MCP_ALLOW_TOOLS_FILE=/etc/redmine-mcp/allowed-tools.txt
```

`REDMINE_MCP_ALLOW_TOOLS` takes precedence when it names at least one tool.
An empty `REDMINE_MCP_ALLOW_TOOLS` counts as unset, because
`docker-compose.yml` renders an unset `${REDMINE_MCP_ALLOW_TOOLS}` as the
empty string. The server then reads `REDMINE_MCP_ALLOW_TOOLS_FILE`, and with
neither set it **exposes every tool**. A value with only separators (`","`),
or a file that names no tool, is a misconfiguration the server refuses to
start on.

Tools outside the list disappear from `tools/list` and `call_tool` refuses
them with a `TOOL_NOT_ALLOWED` envelope. Enforcement is middleware, in the
shape of the OAuth scope check: `on_list_tools` filters the list the
framework hands it and `on_call_tool` checks the name it is given. Both work
on data passed in, so there is no registry to read and nothing that widens
the surface if FastMCP moves its internals — an allow list that fails open is
worse than none, because the operator believes a restriction is in force
while it is not.

Three properties are worth knowing:

- **It only narrows.** The middleware runs alongside plugin visibility rather
  than replacing it and never enables anything, so a tool that is on the
  allow list but hidden by its plugin flag stays hidden. Listing
  `manage_deal` does not substitute for `REDMINE_DEALS_ENABLED=true`.
- **Granularity is whole tools.** A `manage_X(action=...)` tool is allowed or
  denied as a unit. To allow its read actions while blocking its writes, use
  `REDMINE_MCP_READ_ONLY` (see [Read-Only Mode](#read-only-mode)) — the two
  compose, and an allow list that includes write tools with read-only off is
  how selective write access is expressed.
- **A name matching no tool is warned about, not honoured.** Startup logs a
  warning naming it, so a typo does not quietly fail to expose a tool. The
  warning is best-effort — it reads a private FastMCP registry to tell a
  misspelling from a real name and stays quiet if that ever moves — and it
  never decides what is exposed. A list whose names are all misspelled
  exposes nothing.

Because this is enforced by the server rather than the client, it holds for
every user of a shared deployment.

### Extensions

`REDMINE_MCP_EXTENSIONS` names Python modules imported at startup, each of
which registers tools for a Redmine plugin written in house. Tools reaching
the surface this way are not documented in this file — they belong to the
deployment, not to this project — but the server-side rules above still
hold for them:

- Their tools carry a `plugin:<family>` tag and appear only while the
  family's own env flag is on, exactly like the vendor plugin tools above.
- Every one of them needs a `TOOL_SCOPES` entry, so the OAuth scope
  middleware gates them like any other tool, and the allow list narrows
  them like any other tool.
- A per-action scope entry is checked against the tool's `action`
  `Literal` at startup and must name each of its actions and nothing else,
  because an action the map does not name would reach the plugin with no
  scope check.
- Any scope a family advertises must exist as a Redmine permission on the
  target instance and be granted on the OAuth application, or consent fails
  with `invalid_scope` for the whole list.
- A name collision with a tool documented here fails startup instead of
  replacing it, whether the extension claims the name in its spec or only
  decorates a function with it.
- Any scope such a family advertises reaches the served discovery documents
  too, in `oauth`, `oauth-proxy` and `api-key-login` alike: the auth
  provider is handed the widened list once the extension modules have
  loaded, before the HTTP app is built.
- Each registered family gets its own key in the `plugin_flags` dict
  `get_mcp_server_info` returns, next to the built-in ones.
- A family can also widen two of the issue tools while it is enabled: the
  attributes `update_redmine_issue` writes rather than treating as custom
  field names, and the filter names `list_redmine_issues` accepts, with the
  query parameters those filters need. Values are validated as they are for
  any other filter, and a filter name and a companion parameter may not be
  the same thing in either direction -- including the `cf_<id>` spellings --
  so nothing rides along that narrows a query the caller did not narrow. Registered
  attributes reach Redmine on `create_redmine_issue` too: both write paths
  share the step that would otherwise read the name as a custom field's.

Two of this server's guarantees are not middleware, so an extension applies
them in its own tools exactly as the built-in ones do.
[Read-Only Mode](#read-only-mode) is enforced by `action_dispatch`, which
refuses a write action while `REDMINE_MCP_READ_ONLY` is set; a tool that
neither uses it nor calls `is_read_only_mode()` still writes.
[Prompt Injection Protection](#prompt-injection-protection) is the returning
tool calling `wrap_insecure_content` on each user-controlled field.

Unset, nothing is imported. See [Extensions](extensions.md) for what a
module looks like.

### Prompt Injection Protection

All user-controlled content returned from Redmine (issue descriptions, journal notes, wiki page text, search excerpts, version descriptions) is automatically wrapped in unique boundary tags:

```
<insecure-content-a1b2c3d4e5f67890>
User-controlled content here...
</insecure-content-a1b2c3d4e5f67890>
```

This allows LLM consumers to distinguish trusted tool output from untrusted user data, preventing prompt injection attacks via Redmine content. Empty strings and non-string values are returned unchanged.

### Additional Resources

- [SSL Certificate Configuration](../README.md#ssl-certificate-configuration) - Detailed configuration examples
- [Troubleshooting Guide - SSL Errors](./troubleshooting.md#ssl-certificate-errors) - Common SSL issues and solutions
- [Environment Variables](../README.md#environment-variables-configuration) - Complete configuration reference

---

## Project Management

### `list_redmine_projects`

Lists accessible projects in the Redmine instance, optionally narrowed server-side.

**Returns only *active* projects unless `filters` says otherwise.** Redmine's `ProjectQuery` starts with a `status = 1` filter already set (`self.filters ||= {'status' => {:operator => "=", :values => ['1']}}`), so a call passing no `status` answers with active projects alone while looking like the whole list. Pass `filters={"status": "1|5"}` for closed projects alongside active ones. This tool keeps Redmine's own default deliberately rather than overriding it. Only `1` (active) and `5` (closed) are reachable: archived and scheduled-for-deletion come from `ProjectAdminQuery`, which this endpoint does not use, and `status` is a `:list` filter taking only `=` and `!`, so `"*"` is read as a literal value and matches nothing.

**Parameters:**
- `include_custom_fields` (boolean, optional): Add `custom_fields` to each project. Default: `false`
- `limit` (integer, optional): Maximum number of projects to return, `1`–`1000`. Omitted by default, which returns every visible project -- and at `offset=0` omitting it is also the cheapest way to do that. With no limit python-redmine reads the collection's `total_count` and stops there; a supplied limit is paged in full regardless of how many projects exist, so `limit=1000` against an instance holding seven costs ten requests and returns the same seven. Ask for a number you want, not a large one meaning "all"
- `offset` (integer, optional): Projects to skip before collecting results. Default: `0`. With no `limit`, a non-zero offset costs exactly what reading from zero costs: `bulk_request` resolves the missing limit to the collection's `total_count` and then pages that many rows *from* `offset` rather than up to the end, so the requests past the end are still issued and come back empty. Measured against 250 projects: `offset=240` is three requests to return ten rows, and `offset=300` is three requests to return none. Pair a large `offset` with a `limit`, which is one request
- `include_pagination_info` (boolean, optional): Return `{"projects": [...], "pagination": {...}}` instead of a bare array. Default: `false`. The same envelope and keys as [`list_redmine_issues`](#list_redmine_issues) -- `total`, `limit`, `offset`, `count`, `has_next`, `has_previous`, `next_offset`, `previous_offset`. `total` is read off the same response the rows came from, so it costs no extra request, and it is reported for every read Redmine measures: `@project_count` comes from `@query.result_count`, the same query as the rows, so a filter narrows the count along with the collection. One deployment shape defeats it: with API metadata suppressed (`nometa` or `X-Redmine-Nometa`) the response carries no `total_count`, python-redmine stops after one page and reports that page's length, so a truncated list arrives with a `total` that agrees with it and `has_next` false. A client cannot tell that from a genuinely small instance
- `filters` (object, optional): Redmine query filters to narrow the list, for the filters this signature does not name -- e.g. `{"cf_42": "Gold"}`. Accepted keys and value types are listed below

**Returns:** List of project dictionaries carrying `id`, `name`, `identifier`, `description`, `homepage`, `parent`, `status`, `is_public`, `inherit_members`, `created_on` and `updated_on` -- what Redmine's project index renders -- plus `custom_fields` when requested. With `include_pagination_info=true`, `{"projects": [...], "pagination": {...}}` instead.

`status` is Redmine's integer code (`1` active, `5` closed). `parent` is `{id, name}` or `null`; Redmine renders it only when the parent exists **and** is visible to the caller, so `null` means top-level **or** a parent this caller cannot see, and the two cannot be told apart. A key the payload did not carry is `null` rather than a substituted default -- for `is_public` and `inherit_members` especially, a `false` would read as a setting Redmine never sent.

**Example:**
```json
[
  {
    "id": 1,
    "name": "My Project",
    "identifier": "my-project",
    "description": "Project description",
    "homepage": "https://example.com",
    "parent": {"id": 7, "name": "Umbrella"},
    "status": 1,
    "is_public": true,
    "inherit_members": false,
    "created_on": "2025-01-15T10:30:00",
    "updated_on": "2025-03-20T09:15:00"
  }
]
```

**Example with `include_custom_fields=True`:** each entry also carries
```json
    "custom_fields": [
      {"id": 12, "name": "Size", "value": "S"}
    ]
```

**Example with `include_pagination_info=True`:**
```json
{
  "projects": [ ... ],
  "pagination": {
    "total": 250,
    "limit": 100,
    "offset": 0,
    "count": 100,
    "has_next": true,
    "has_previous": false,
    "next_offset": 100,
    "previous_offset": null
  }
}
```

With no `limit` there is no page size, so the envelope describes one complete read: `has_next` is `false`, `next_offset` is `null`, and `previous_offset` points back at the start of the collection rather than at the offset the caller is already on.

**Project custom field values:** Redmine renders them on `GET /projects.json`
unconditionally, so `include_custom_fields=True` adds them with no per-project
follow-up request. Requires only `view_project`. Each entry is
`{id, name, value}`, already limited by Redmine to the fields the caller may
see. This is the only tool that returns project custom field *values*. Project
custom fields and issue custom fields are separate in Redmine:
[`list_project_issue_custom_fields`](#list_project_issue_custom_fields) covers
the latter, and no tool exposes project custom field definitions.

**Narrowing the list (`filters`):** `GET /projects.json` runs the request
through Redmine's `ProjectQuery`, so a filter can be applied server-side
instead of fetching every project and filtering locally:

```python
list_redmine_projects(filters={"cf_42": "Gold"}, include_custom_fields=True)
```

**Accepted keys.** `filters` takes the filters `ProjectQuery` registers and
nothing else:

| Key | Notes |
| --- | --- |
| `status` | Only the `=` and `!` operators; `*` is not one of them |
| `id` | |
| `name` | |
| `description` | |
| `parent_id` | |
| `is_public` | `"1"` or `"0"` |
| `created_on` | |
| `updated_on` | Registered on 6.1; absent on some older versions |
| `cf_<id>` | A project custom field, visible to the caller and flagged **Used as a filter** |
| `cf_<id>.cf_<id>`, `cf_<id>.due_date`, `cf_<id>.status` | The chained filters Redmine registers for a custom field whose format targets another record |

Any other key is refused with an error naming that set, rather than being
forwarded. This is an allowlist because the two directions are not symmetric:
Redmine builds its query from the filter parameters it registers and ignores
every other one, so refusing an unregistered key costs a caller nothing it
could have used -- while a parameter that is not a filter at all can still be
read by another part of the same request instead of being ignored. `fields`,
`f` and `query_id` are called out separately in the error, since Redmine reads
the first two as the query's own filter definition and empties the filters
built from the rest of the request, and `query_id` selects a saved query
instead. `limit` and `offset` are refused inside `filters` too -- pass them as
the named parameters, which validate them.

**Accepted values.** Each value must be a single scalar: a string, integer,
float, `date` or `datetime`. Lists, dicts and `None` are refused, and so is a
Python `bool` -- it urlencodes as `True`, while a yes/no filter's values are
`"1"` and `"0"`, so it would be accepted and then match nothing. Write
`{"is_public": "1"}`. A filter's operator travels inside the value as a prefix
Redmine strips off, and alternatives are joined with `|`, so a scalar is all a
filter ever needs:

```python
list_redmine_projects(filters={"created_on": ">=2024-01-01", "name": "~api"})
```

Two more things to know before relying on `filters`:

- Redmine ignores an unregistered filter parameter without erroring, answering
  `200` with the unfiltered collection -- which looks identical to a filter that
  matched everything. Confirm a narrow filter actually narrowed. A project
  custom field that is not marked "Used as a filter" is exactly this case, and
  project custom fields are a different set from issue custom fields, so the id
  has to come from a project one.
- The query defaults to `status = 1` (active), so this tool returns **only
  active projects** unless `filters` says otherwise. Pass `{"status": "1|5"}`
  to get closed projects alongside active ones.

**Pagination:** omitting `limit` returns every visible project, unchanged from
before these parameters existed. `limit` is not capped at Redmine's 100-per-request
ceiling, because python-redmine pages past it internally; `limit=250` issues as
many requests as it needs.

---

### `list_project_issue_custom_fields`

List the ids and names of the issue custom fields enabled for a project.

**OAuth scopes:** `view_project`, for `projects#show`, and nothing beyond it. Every released Redmine renders the `issue_custom_fields` include gated on `include_in_api_response?` alone, with no permission check, so requiring anything further would refuse calls Redmine itself serves. `view_project` being a `:public => true` permission is not an exemption -- `Role#allowed_permissions` intersects the public permissions with the token's scopes too, so a token carrying no scopes is still refused.

**Parameters:**
- `project_id` (integer or string, required): Project ID (numeric) or identifier (string)
- `tracker_id` (integer, optional): Leave it out. Redmine's project endpoint sends each field's id and name only, even to an administrator, so unless a plugin adds `trackers` to every field there is nothing to filter on and the call answers `TRACKER_BINDINGS_UNREADABLE` rather than an unfiltered list -- see below. To see which of the project's fields a tracker carries, read one of its issues in this project with `get_redmine_issue` (`list_redmine_issues` with `tracker_id` finds one): its `custom_fields` are those fields, less any the caller may not see

**Returns:** List of custom field metadata dictionaries. `[]` means the project enables no issue custom fields.

When Redmine's response leaves the `issue_custom_fields` array out, the tool returns an `error` with `code: "ISSUE_CUSTOM_FIELDS_UNREADABLE"` and a `hint` rather than `[]`, so "unknown" never looks like "none". Redmine 6.1.4 and 7.0.1 leave the array out for a caller without View issues on the project, so such a caller gets this error; earlier releases send the array whenever it is requested.

**Example (stock Redmine):**
```json
[
  {
    "id": 6,
    "name": "Size",
    "field_format": null,
    "is_required": null,
    "multiple": null,
    "default_value": null,
    "possible_values": null,
    "trackers": null
  }
]
```

**⚠️ `null` means "not readable on this token", never a default.** This tool reads `GET /projects/{id}.json?include=issue_custom_fields`, which Redmine renders as exactly `id` and `name` per field (`app/helpers/projects_helper.rb`, the same two keys in 6.1, 7.0 and trunk). The definitions live on `GET /custom_fields.json`, which Redmine restricts to administrators (`before_action :require_admin`), so a non-admin token cannot read them at all. Under OAuth even an administrator's token cannot: `User#admin?` additionally requires the `admin` scope, which this server never requests. Redmine has four open requests to expose this metadata to non-admins ([#18875](https://www.redmine.org/issues/18875), [#41318](https://www.redmine.org/issues/41318), [#42581](https://www.redmine.org/issues/42581), [#43407](https://www.redmine.org/issues/43407)), none with a target version.

Read `null` as "unknown". It is not `false`, and it is not an empty list. `is_required: null` in particular does not mean the field is optional.

The keys are kept rather than dropped so the response shape is stable across deployments, and so they start carrying data for free if a future Redmine populates the include.

**Example with tracker filter:**
```python
list_project_issue_custom_fields(project_id="pipeline", tracker_id=5)
```

Against a stock Redmine this returns an `error` with `code: "TRACKER_BINDINGS_UNREADABLE"` and a `hint`, even for an administrator: the include carries no tracker bindings (see above), so the filter cannot be applied. It previously returned every field in the project, which a caller had no way to distinguish from a filtered list. Omit `tracker_id` to list every field enabled for the project.

The `error` describes what this particular response carried rather than asserting what Redmine always does, since bindings *are* readable on a payload that includes them; the standing Redmine explanation is in the `hint`.

**⚠️ `is_required` caveat (#119):** even where the flag *is* readable it only reflects the custom field *definition*. Workflow rules, role-based field permissions, and tracker-bound required-field settings can still cause `create_redmine_issue` / `update_redmine_issue` to reject with `"<field> cannot be blank"` for a field that this tool returns with `is_required: false`. No general-purpose Redmine API exposes the "effective" required state.

When a create or update rejects with that error, the response envelope is augmented with `missing_required_fields` (parsed names) and a `hint` that lists the three recovery paths:

1. **Name-keyed shortcut** — pass the rejected field by name directly: `fields={"Department": "Engineering"}` on either `create_redmine_issue` or `update_redmine_issue`, or by id as `fields={"cf_N": "Engineering"}` with `N` from this tool. The tool resolves either to a `custom_fields` id automatically. Ambiguous names (two fields normalized identically) raise; the `cf_N` form still reaches such a field.
2. **Explicit id form** — `extra_fields={"custom_fields": [{"id": N, "value": "..."}]}` with `N` from this tool. Use when the value type is awkward (multi-value, complex serializations).
3. **Autofill** -- set `REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS=true` to have the server retry once with values from each field's `default_value` or the `REDMINE_REQUIRED_CUSTOM_FIELD_DEFAULTS` env map. Against a stock Redmine only the env map can supply a value: `default_value` is not in the include the server reads.

---

### `summarize_project_status`

Provide a comprehensive summary of project status based on issue activity over a specified time period.

**Parameters:**
- `project_id` (integer, required): The ID of the project to summarize
- `days` (integer, optional): Number of days to analyze. Default: `30`

**Returns:** Comprehensive project status summary including:
- Recent activity metrics (issues created/updated)
- Status, priority, and assignee breakdowns
- Project totals and overall statistics
- Activity insights and trends

**Example:**
```json
{
  "project_id": 1,
  "project_name": "My Project",
  "analysis_period_days": 30,
  "recent_activity": {
    "created_count": 15,
    "updated_count": 42
  },
  "status_breakdown": {
    "New": 5,
    "In Progress": 8,
    "Resolved": 12
  }
}
```

---

### `list_redmine_versions`

List versions (roadmap milestones) for a Redmine project. Useful for discovering target version IDs to use with `list_redmine_issues(fixed_version_id=...)`.

**Parameters:**
- `project_id` (integer or string, required): The project ID (numeric) or identifier (string)
- `status_filter` (string, optional): Filter by version status. Allowed values: `open`, `locked`, `closed`. Default: all versions

**Returns:** List of version dictionaries. Each carries `custom_fields`, the version's custom field values the caller may see (`[]` when there are none)

**Example:**
```json
[
  {
    "id": 1,
    "name": "v1.0",
    "description": "First release",
    "status": "open",
    "due_date": "2026-03-01",
    "sharing": "none",
    "wiki_page_title": "",
    "project": {"id": 1, "name": "My Project"},
    "created_on": "2026-01-01T10:00:00",
    "updated_on": "2026-02-01T14:30:00",
    "custom_fields": [{"id": 7, "name": "Release type", "value": "Major"}]
  }
]
```

**Usage with issue filtering:**
```python
# First, find versions for a project
versions = list_redmine_versions(project_id="my-project", status_filter="open")
# Then, list issues assigned to that version
issues = list_redmine_issues(fixed_version_id=versions[0]["id"])
```

---

### `manage_redmine_version`

Create, update, or delete a Redmine version (roadmap milestone).

**Parameters:**
- `action` (string, required): Operation to perform. Allowed values: `create`, `update`, `delete`
- `project_id` (integer or string): Project ID or identifier. Required for `action="create"`
- `version_id` (integer): Version ID. Required for `action="update"` and `action="delete"`
- `name` (string): Version name. Required for `action="create"`, optional for `action="update"`
- `description` (string, optional): Version description
- `status` (string, optional): Version status. Allowed values: `open`, `locked`, `closed`. Defaults to `open` on create
- `due_date` (string, optional): Due date in `YYYY-MM-DD` format
- `sharing` (string, optional): Sharing scope. Allowed values: `none`, `descendants`, `hierarchy`, `tree`, `system`. Defaults to `none` on create
- `wiki_page_title` (string, optional): Associated wiki page title
- `custom_fields` (array, optional): Version custom field values, as a non-empty `[{"id": N, "value": ...}]` (a multiple field takes a list as its value). Anything else is refused with an error before the call reaches Redmine. Only custom fields of type "Versions" apply

**Returns:**
- `create`/`update`: full version dictionary (same shape as `list_redmine_versions` entries). When `custom_fields` was sent and Redmine ignored some of it without an error (an unknown id, a field that is not a version field, or one the caller may not edit), the dictionary also carries `custom_fields_not_applied`, the list of those ids. The key is omitted when every value was stored
- `delete`: `{"success": true, "version_id": ..., "message": "Version deleted successfully."}`
- Error: `{"error": "..."}`

**Examples:**

```python
# Create a new version
manage_redmine_version(
    action="create",
    project_id="my-project",
    name="v2.0",
    description="Second major release",
    status="open",
    due_date="2026-09-01",
)

# Update version status to locked
manage_redmine_version(
    action="update",
    version_id=42,
    status="locked",
)

# Delete a version
manage_redmine_version(
    action="delete",
    version_id=42,
)
```

---

### `manage_redmine_project`

Create a Redmine project, edit its settings, or close and reopen it. This tool
writes the project record itself; its contents have their own tools
(`manage_redmine_version`, `manage_project_member`, `manage_issue_category`).

Archiving is not offered: Redmine gates `archive` and `unarchive` on
administrator rights rather than on a project permission, and this server never
advertises the `admin` scope. Deleting is not offered either — it destroys every
issue, wiki page and file in the project and in each of its subprojects.

**Parameters:**
- `action` (string, required): Operation to perform. Allowed values: `create`, `update`, `close`, `reopen`
- `project_id` (integer or string): Project ID or identifier. Required for `action="update"`, `action="close"` and `action="reopen"`
- `name` (string): Project name. Required for `action="create"`
- `identifier` (string): URL identifier, e.g. `lunar-programme`. Required for `action="create"`; rejected for `action="update"`, because Redmine freezes the identifier once the project exists
- `description` (string, optional): Project description
- `homepage` (string, optional): Project homepage URL
- `is_public` (boolean, optional): Whether the project is visible to non-members. Needs the `select_project_publicity` permission; without it Redmine ignores the field rather than refusing the call
- `parent_id` (integer, optional): Parent project ID. Creating a subproject needs `add_subprojects` on the parent
- `inherit_members` (boolean, optional): Whether the project inherits the parent's members
- `enabled_module_names` (array of strings, optional): Modules to enable, e.g. `["issue_tracking", "wiki"]`. Replaces the current set. Needs the `select_project_modules` permission; without it Redmine ignores the field rather than refusing the call
- `tracker_ids` (array of integers, optional): Tracker IDs to enable. Replaces the current set
- `issue_custom_field_ids` (array of integers, optional): Issue custom field IDs to enable. Replaces the current set
- `default_assigned_to_id` (integer, optional): Default assignee user ID
- `default_version_id` (integer, optional): Default version ID
- `default_issue_query_id` (integer, optional): Default issue query ID. Redmine accepts it but does not render it back, so it is absent from the response
- `custom_fields` (array of objects, optional): Custom field values, as Redmine's own `{"id": ..., "value": ...}` entries

**Returns:** the full project dictionary, read back from Redmine after the
write — `PUT /projects/{id}.json` answers `204 No Content`, and reading back is
also what shows the caller whether a permission-gated field took effect.

The read-back asks for `include=enabled_modules,trackers,issue_custom_fields`,
so every collection the tool can write comes back in the response. That is what
makes a silently dropped `enabled_module_names` visible: Redmine discards it
for a caller without `select_project_modules` and still answers `204`, and
`enabled_modules` in the response is the only way to tell. All three includes
are gated on `include_in_api_response?` alone, so they need no extra scope.

Modules come back as names, matching the `enabled_module_names` parameter that
writes them; trackers and issue custom fields come back as `{id, name}`,
because `tracker_ids` and `issue_custom_field_ids` write them by id.

On `create` the read-back is best-effort. The project exists by then, so a
failure to read it is never reported as an error — that would invite a retry
and a duplicate project. Redmine adds the creator as a member only when a
default role is configured, so a non-admin creator on an instance without one
can create a project and then be refused `projects#show`. In that case the
response is the creation body, which carries every field except the three
include arrays, and the server logs a warning.

```json
{
  "id": 42,
  "name": "Lunar Programme",
  "identifier": "lunar-programme",
  "description": "<insecure-content-...>...</insecure-content-...>",
  "homepage": "https://example.com/apollo",
  "parent": {"id": 7, "name": "Space"},
  "status": 1,
  "is_public": false,
  "inherit_members": true,
  "default_version": {"id": 5, "name": "v1.0"},
  "default_assignee": {"id": 4, "name": "Jo Doe"},
  "custom_fields": [{"id": 11, "name": "Cost centre", "value": "CC-900"}],
  "enabled_modules": ["issue_tracking", "wiki"],
  "trackers": [{"id": 1, "name": "Bug"}, {"id": 2, "name": "Feature"}],
  "issue_custom_fields": [{"id": 11, "name": "Cost centre"}],
  "created_on": "2026-01-01T10:00:00",
  "updated_on": "2026-04-01T14:30:00"
}
```

Error: `{"error": "..."}`

**Examples:**

```python
# Create a subproject with two modules enabled
manage_redmine_project(
    action="create",
    name="Lunar Programme",
    identifier="lunar-programme",
    parent_id=7,
    description="Apollo follow-on",
    enabled_module_names=["issue_tracking", "wiki"],
)

# Rename a project and point it at a new homepage
manage_redmine_project(
    action="update",
    project_id="lunar-programme",
    name="Lunar Programme (2026)",
    homepage="https://example.com/apollo",
)

# Close a finished project, and reopen it later
manage_redmine_project(action="close", project_id="lunar-programme")
manage_redmine_project(action="reopen", project_id="lunar-programme")
```

---

### `list_project_members`

List all members (users and groups) of a Redmine project along with their assigned roles.

**Parameters:**
- `project_id` (integer or string, required): Project ID (numeric) or identifier (string)

**Returns:** List of membership dictionaries containing user/group info and roles. A role that comes from a group the user belongs to, or from the parent project when this one inherits members, carries `inherited: true`; Redmine omits the key for a role held directly, and so does this tool. A role held both ways appears twice on the same row, once with the key and once without, so do not deduplicate roles by `id`.

**Example:**
```json
[
  {
    "id": 1,
    "user": {"id": 5, "name": "John Doe"},
    "group": null,
    "project": {"id": 10, "name": "My Project"},
    "roles": [
      {"id": 3, "name": "Developer"},
      {"id": 4, "name": "Manager", "inherited": true}
    ]
  },
  {
    "id": 2,
    "user": null,
    "group": {"id": 15, "name": "Dev Team"},
    "project": {"id": 10, "name": "My Project"},
    "roles": [{"id": 4, "name": "Manager"}]
  }
]
```

**Usage:**
```python
# List members by project ID
members = list_project_members(project_id=10)

# List members by project identifier
members = list_project_members(project_id="my-project")

# Get all developers in a project
devs = [m for m in members if any(r["name"] == "Developer" for r in m["roles"])]
```

---

### `list_redmine_roles`

List all roles defined in the Redmine instance. Returns basic metadata (`id` and `name`) for each role.

**Parameters:** None.

**Returns:** List of role dictionaries with `id` and `name`.

**Example:**
```json
[
  {"id": 3, "name": "Manager"},
  {"id": 4, "name": "Developer"},
  {"id": 5, "name": "Reporter"}
]
```

**When to use:** Call this **before** `manage_project_member(action="add"|"update")` to discover the correct `role_ids`. Role IDs vary between Redmine instances and must not be guessed — calling `manage_project_member` with a non-existent role ID returns a validation error from Redmine.

---

### `get_project_modules`

Retrieve the list of enabled modules for a project (e.g., `issue_tracking`, `time_tracking`, `wiki`, `repository`).

**Parameters:**
- `project_id` (integer or string, required): Project identifier (numeric ID or string identifier).

**Returns:** Dictionary with `project_id`, `project_name`, and `enabled_modules` (list of module name strings).

**Example:**
```json
{
  "project_id": 1,
  "project_name": "My Project",
  "enabled_modules": ["issue_tracking", "time_tracking", "wiki"]
}
```

**Notes:**
- Common module names: `issue_tracking`, `time_tracking`, `news`, `documents`, `files`, `wiki`, `repository`, `boards`, `calendar`, `gantt`.
- Plugins (Agile, CRM, etc.) may register additional modules; any plugin-provided module names are returned as-is.

---

### `manage_project_member`

Add, update, or remove a Redmine project membership.

**Parameters:**
- `action` (string, required): Operation to perform. Allowed: `add`, `update`, `remove`
- `project_id` (integer or string): Project identifier. Required for `action="add"`
- `membership_id` (integer): Membership ID. Required for `action="update"` and `action="remove"`
- `user_id` (integer): ID of the user. Exactly one of `user_id` or `group_id` required for `action="add"`
- `group_id` (integer): ID of the group. Exactly one of `user_id` or `group_id` required for `action="add"`
- `role_ids` (array of integers): Non-empty list of role IDs. Required for `action="add"` and `action="update"`. Use `list_redmine_roles` to discover valid IDs

**Returns:**
- `add`/`update`: membership dictionary (with `id`, `user`/`group`, `project`, `roles`), shaped like a `list_project_members` entry. `update` returns the whole membership as Redmine re-reads it, so an inherited role on it carries `inherited: true`
- `remove`: `{"success": true, "deleted_membership_id": <id>}`
- Error: `{"error": "..."}`

**Examples:**

```python
# Add a user as Developer
manage_project_member(action="add", project_id="my-project", user_id=5, role_ids=[3])

# Add a group with multiple roles
manage_project_member(action="add", project_id=10, group_id=20, role_ids=[3, 4])

# Update an existing membership's roles
manage_project_member(action="update", membership_id=42, role_ids=[3, 4])

# Remove a membership
manage_project_member(action="remove", membership_id=42)
```

**Notes:**
- All actions are write operations and respect `REDMINE_MCP_READ_ONLY`.
- Inherited memberships (from a parent project) cannot be removed directly — Redmine returns a 422. Remove them from the parent project instead.
- Redmine's API uses the `user_id` field for both users and groups; the tool routes `group_id` through that field automatically.

---

## Issue Operations

### `get_redmine_issue`

Retrieve detailed information about a specific Redmine issue.

**Parameters:**
- `issue_id` (integer, required): The ID of the issue to retrieve
- `include_journals` (boolean, optional): Include journals (comments) in result. Default: `true`
- `include_attachments` (boolean, optional): Include attachments metadata. Default: `true`
- `include_custom_fields` (boolean, optional): Include custom fields in result. Default: `true`
- `journal_limit` (integer, optional): Maximum number of journals to return. When set, enables journal pagination and adds `journal_pagination` metadata. Default: `null` (all journals)
- `journal_offset` (integer, optional): Number of journals to skip, counted from whichever end `journal_order` selects (used with `journal_limit`). Default: `0`
- `journal_order` (string, optional): `"asc"` (default, oldest first) or `"desc"` (newest first). **`"desc"` is what answers "the last few comments"** — with `"asc"`, a `journal_limit` returns the *oldest* ones and reaching the newest needs `journal_offset = total - journal_limit`, which means fetching everything first to learn `total`. Journals are sorted by id before either order is applied, so the result does not depend on the "display comments in reverse chronological order" setting of the account behind the API key. Echoed back as `order` in `journal_pagination`.
- `include_watchers` (boolean, optional): Include watcher list. Default: `false`
- `include_relations` (boolean, optional): Include issue relations. Default: `false`. Requires only `view_issues`. Each entry is `{id, issue_id, issue_to_id, relation_type, delay}`.
- `include_children` (boolean, optional): Include child issues. Default: `false`
- `include_parent` (boolean, optional): Return `parent` as `{id, subject, tracker}`, the shape `include_children` uses, instead of `{id}`. Default: `false`. See **Parent details** under `list_redmine_issues` for the `null` and `error` cases.
- `include_allowed_statuses` (boolean, optional): Include the statuses the workflow lets the current user set on this issue, under `allowed_statuses` as `[{id, name, is_closed}, ...]`. Default: `false`. Requires only `view_issues`. Needs Redmine 5.0+. The current status is normally in the list. `[]` means the workflow allows none, and `null` means Redmine did not report them (before 5.0). Redmine leaves closed statuses out while the issue is blocked or has open subtasks. The list reflects the workflow only: changing the status still needs permission to edit the issue.
- `include_journal_values` (boolean, optional): Return the before/after text of field changes in full instead of by length. Default: `false` — see **Journal field changes** below.
- `fields` (list, optional): Narrow the issue's own keys, with the same meaning `list_redmine_issues` gives it — `null`, `["*"]` and `["all"]` return everything, an unknown name is skipped rather than refused, and naming `custom_fields` or `relations` implies the matching flag. Naming `parent` does not imply `include_parent`: it returns the parent's id only. **It does not reach journals, attachments or custom fields**: those `include_*` switches stay independent and all three default to `true`, so `fields=["id", "status"]` alone still returns them. A cheap read is `fields` together with `include_journals=false`, `include_attachments=false` and `include_custom_fields=false`. `description_sha256` comes back either way, so a caller can patch a description it chose not to read.


**Returns:** Issue dictionary with details, journals, and attachments, plus `description_sha256` — the digest of the raw description, for `update_redmine_issue`'s `description_expected_sha256`. When `include_journals` is `true`, also includes `newest_journal_id` (or `null` if the issue has no journals) for `update_redmine_issue`'s `last_seen_journal_id`; pass `journal_limit=1, journal_order="desc"` when only that id is needed. It is omitted when `include_journals=false` so lean reads do not fetch the full journal history. Standard fields include `category`, `fixed_version` (target version), and `parent` (each `{id, ...}` or `None`), plus `start_date`, `due_date`, `closed_on` (ISO-8601 or `None`), `done_ratio`, `estimated_hours`, `spent_hours`, `total_estimated_hours`, `total_spent_hours` (the last two include subtasks), and `is_private`. Each is `None` when not set on the issue. When `REDMINE_AGILE_ENABLED=true`, also includes `story_points`, `agile_sprint_id`, and `agile_position` from the RedmineUP Agile plugin. Top-level keys the standard Redmine API does not define (added by a distribution or plugin, e.g. Easy Redmine's `easy_sprint` and `easy_story_points`) are passed through under `unmapped_fields`; the key is omitted when there are none. Null values are dropped, every string inside is wrapped in the same `<insecure-content-...>` boundary tags as `description` (nested ones included), and a value longer than 1000 characters once wrapped and serialized is skipped -- the cap is measured after wrapping because that is the size that reaches the client. The cap is a size rule, not a name list, so plugin rendering data such as Easy Redmine's `css_classes` still comes through when it is short enough.

**Journal field changes (#313):** a journal's `details` entries describe field changes as `{property, name, old_value, new_value}`. Redmine records a description edit with the **full old and new text**, so a ticket whose description is edited repeatedly carries several copies of it in its change log — on one real ticket that was 827 KB of an 879 KB response, against 4.7 KB of actual comment text. Values longer than `REDMINE_MCP_JOURNAL_VALUE_MAX_CHARS` (default 500) are therefore reported by length:

```json
{"property": "attr", "name": "description",
 "old_value": null, "new_value": null,
 "old_value_length": 26917, "new_value_length": 51857, "elided": true}
```

The value keys stay present and hold `null`, so a caller reading them gets no `KeyError` and can tell an elided value from an empty one by the `elided` flag. Each value is judged on its own, so a short `old_value` survives beside a long `new_value`. The current values are on the issue itself, not in the details — pass `include_journal_values=true` only when the *previous* text is what is being asked for, or set the environment variable to `0` to switch eliding off entirely.

**Attachment URLs (#110, #118):** each entry under `attachments` carries the canonical shape `{id, filename, filesize, content_type, description, content_url, author, created_on}` — identical to what `manage_redmine_wiki_page(action="get", include_attachments=True)` returns. When `REDMINE_PUBLIC_URL` is set, any `content_url` whose scheme+host+port matches `REDMINE_URL`'s origin is rewritten to use the public origin (preserving path, query, fragment, and any reverse-proxy subpath). When unset, the raw URL Redmine echoes back is returned — callers can fall back to [`get_redmine_attachment`](#get_redmine_attachment) for a sandbox-safe download URL via the MCP server's proxy.

**Example:**
```json
{
  "id": 123,
  "subject": "Bug in login form",
  "description": "<insecure-content-...>\nUsers cannot login...\n</insecure-content-...>",
  "status": {"id": 1, "name": "New"},
  "priority": {"id": 2, "name": "Normal"},
  "category": {"id": 5, "name": "Backend"},
  "fixed_version": {"id": 6, "name": "v2.0"},
  "parent": {"id": 100},
  "start_date": "2026-01-10",
  "due_date": "2026-01-20",
  "closed_on": null,
  "done_ratio": 40,
  "estimated_hours": 8.0,
  "spent_hours": 3.5,
  "is_private": false,
  "custom_fields": [{"id": 6, "name": "Size", "value": "S"}],
  "journals": [...],
  "attachments": [...]
}
```

**With `REDMINE_AGILE_ENABLED=true`:**
```json
{
  "id": 123,
  "subject": "Bug in login form",
  "story_points": 5,
  "agile_sprint_id": null,
  "agile_position": 2,
  ...
}
```

**With `REDMINE_TAGS_ENABLED=true`:**
```json
{
  "id": 123,
  "subject": "Bug in login form",
  "tags": [{"id": 3, "name": "fast-track"}, {"id": null, "name": "backend"}],
  ...
}
```

**Journal pagination:**
```python
get_redmine_issue(123, journal_limit=5, journal_offset=10)
# Returns:
# {
#   ...
#   "journals": [...],  # 5 journals starting from position 10
#   "journal_pagination": {
#     "total": 42,
#     "offset": 10,
#     "limit": 5,
#     "count": 5,
#     "has_more": true
#   }
# }
```

**Include watchers, relations, children, and the parent's details:**
```python
get_redmine_issue(
    123,
    include_watchers=True,
    include_relations=True,
    include_children=True,
    include_parent=True
)
# Returns:
# {
#   ...
#   "watchers": [{"id": 10, "name": "Alice"}, {"id": 11, "name": "Bob"}],
#   "relations": [{"id": 5, "issue_id": 123, "issue_to_id": 456, "relation_type": "relates"}],
#   "children": [{"id": 200, "subject": "Sub-task", "tracker": {"id": 1, "name": "Bug"}}],
#   "parent": {"id": 100, "subject": "Upgrade the portal", "tracker": {"id": 2, "name": "Feature"}}
# }
```

**Notes:**
- User-controlled content (`description`, journal `notes`) is wrapped in `<insecure-content-{boundary}>` boundary tags to prevent prompt injection
- Journal pagination metadata is only included when `journal_limit` is set
- Watchers, relations, children, allowed statuses, and parent details default to `false` for backward compatibility

---

### `list_redmine_issues`

List Redmine issues with flexible filtering and pagination support. A general-purpose tool for listing issues from Redmine. Supports filtering by project, status, assignee, tracker, priority, and any other Redmine issue filter.

A call with no filter returns the open issues of every project the caller can see, 25 per call, each with its full description. Scope a read with `project_id` or another filter, and pass `fields` when descriptions are not needed.

**Parameters:**
- `project_id` (integer or string, optional): Filter by project (numeric ID or string identifier). Omitted, the read spans every project the caller can see
- `status_id` (integer, optional): Filter by status ID
- `tracker_id` (integer, optional): Filter by tracker ID
- `assigned_to_id` (integer or string, optional): Filter by assignee. Use a numeric user ID or the special value `'me'` to retrieve issues assigned to the currently authenticated user. Note that `'me'` resolves to the owner of the configured `REDMINE_API_KEY`, which may be a shared or robot account rather than the human operator. If results come back unexpectedly empty, call [`get_mcp_server_info`](#get_mcp_server_info) to confirm who `'me'` maps to.
- `priority_id` (integer, optional): Filter by priority ID
- `fixed_version_id` (integer, optional): Filter by target version/milestone ID
- `sort` (string, optional): Sort order (e.g., `"updated_on:desc"`)
- `limit` (integer, optional): Maximum issues to return. Default: `25`, Max: `1000`. Above 100 the request is paged in chunks of 100 and costs one request per chunk *asked for*, not per chunk returned -- a ten-issue project read at `limit=1000` costs ten requests to return ten rows, nine of them fetching nothing. The default of 25 is one request. Ask for a number you want, not a large one meaning "all"
- `offset` (integer, optional): Number of issues to skip for pagination. Default: `0`
- `include_pagination_info` (boolean, optional): Return structured response with metadata. Default: `false`. `total` is Redmine's `total_count`, read off the same response the issues came from, so it costs no extra request, and `has_next` is measured from it (`offset + limit < total`) rather than inferred from a full page. When the response carries no usable total (API metadata suppressed via `nometa` or `X-Redmine-Nometa`), `total` is `null`, never an estimate, and `has_next` falls back to the full-page inference
- `include_custom_fields` (boolean, optional): Add `custom_fields` to each issue. Default: `false` — unlike `get_redmine_issue`, which defaults to `true`, because a list page multiplies the payload
- `include_relations` (boolean, optional): Add `relations` to each issue. Default: `false`. Each entry is `{id, issue_id, issue_to_id, relation_type, delay}`
- `include_helpdesk_ticket` (boolean, optional): Add `helpdesk_ticket` to each issue. Default: `false`. Needs `REDMINE_HELPDESK_TICKETS_ENABLED=true`; see **Helpdesk ticket data** below
- `include_parent` (boolean, optional): Return each issue's `parent` as `{id, subject, tracker}` instead of `{id}`. Default: `false`. See **Parent details** below
- `filters` (object, optional): Redmine query filters, for what the signature above does not name and for forms the named parameters cannot express. Merged *after* them, so a key here overrides the parameter of the same name -- which is the point: Redmine carries a filter's operator inside its value, and the typed parameters cannot. An operator is a prefix and alternatives join with `|`, so `{"tracker_id": "56|57"}` is either tracker, `{"assigned_to_id": "!*"}` is unassigned, `"*"` is assigned to anyone, `{"priority_id": "!4"}` is "not 4". The operator sets a filter's type accepts are Redmine's own (`app/models/issue_query.rb`): `tracker_id` and `priority_id` are `:list_with_history`, `assigned_to_id` is `:list_optional_with_history`, which is what adds `*` and `!*`. An operator the type does not accept is read as a literal value rather than erroring, and a filter Redmine cannot read at all answers 200 with the collection unnarrowed -- so check a narrowed read against what was asked for. A `cf_<id>` must be an *issue* custom field, visible to the caller, with "Used as a filter" on; without that flag it is discarded silently and the response is a plausible superset. That flag is hand-toggled by an administrator and can be cleared again, so a filter that worked yesterday can widen silently today. **Accepted keys:** the filters `IssueQuery` registers (`status_id`, `tracker_id`, `priority_id`, `project_id`, `subproject_id`, `category_id`, `fixed_version_id`, `assigned_to_id`, `author_id`, `watcher_id`, `parent_id`, `child_id`, `issue_id`, `subject`, `description`, `notes`, `any_searchable`, `start_date`, `due_date`, `created_on`, `updated_on`, `closed_on`, `done_ratio`, `estimated_hours`, `spent_time`, `is_private`, `attachment`, `attachment_description`, `updated_by`, `last_updated_by`, `member_of_group`, `assigned_to_role`, `author.group`, `author.role`, `project.status`, `fixed_version.status`, `fixed_version.due_date`, and the relation names `relates`, `duplicates`, `duplicated`, `blocks`, `blocked`, `precedes`, `follows`, `copied_to`, `copied_from`), plus `cf_<id>` with its chained spellings (`cf_<id>.cf_<id>`, `cf_<id>.due_date`, `cf_<id>.status`) and the association spellings `project.cf_<id>`, `author.cf_<id>`, `assigned_to.cf_<id>` and `fixed_version.cf_<id>`. `query_id` (a saved query's id from `list_redmine_queries`), `include` and `sort` are accepted as request parameters; `limit` and `offset` are moved onto the named parameters and bounded there. Any other key is refused with an error naming that set, because a key Redmine would not read as a filter can still be read by another layer of the request (`key` is taken as the API key ahead of the header, and `uploads` is decoded by python-redmine as files to read and upload before the list request). **Accepted values:** each value is a single scalar (string, integer, float, `date` or `datetime`); lists, dicts, `None` and `bool` are refused. Write a yes/no filter as `"1"` or `"0"`. `include` may still be a list
- `fields` (array of strings, optional): List of field names to include in results. Default: all fields
  - Available fields: `id`, `subject`, `description`, `project`, `status`, `priority`, `tracker`, `author`, `assigned_to`, `category`, `fixed_version`, `parent`, `start_date`, `due_date`, `done_ratio`, `estimated_hours`, `spent_hours`, `total_estimated_hours`, `total_spent_hours`, `is_private`, `closed_on`, `created_on`, `updated_on`, `custom_fields`, `relations`, `unmapped_fields` — `tracker` is returned by default. `unmapped_fields` holds the top-level keys the standard Redmine API does not define (distribution or plugin additions such as Easy Redmine's `easy_sprint`), and is skipped when there are none
  - Special values: `["*"]` or `["all"]`, on their own, select every field except `custom_fields` and `relations`. Those two need their flag — naming one alongside `["*"]` narrows the result to just it, rather than adding it to the full set
  - Naming `custom_fields` or `relations` in a normal field list does the same as the matching flag. For `relations` that includes adding the include to the request, so the key cannot come back empty just because the flag was not also set. Setting a flag also adds its key to a narrowed `fields` list rather than dropping it.
  - Naming `parent` does not imply `include_parent`: it returns the parent's id only.

**Returns:** List of issue dictionaries, or structured response with pagination metadata

**Notes on `custom_fields` and `relations`:**
- Both come from data Redmine already returns on the list endpoint, so a whole page costs one request either way. Custom field values are rendered unconditionally; relations are read from the `include=relations` payload, so `view_issues` is sufficient and no per-issue call is made.
- An `include` passed through `filters` is kept and merged. Passing `include=relations` that way alone does not add the key — use the flag or name the field.
- They are opt-in only to keep the default response small. The default output is unchanged.
- Custom field values are filtered per caller by Redmine (`Issue#visible_custom_field_values`). **Relations on the list endpoint are not:** Redmine applies the target-issue visibility filter on `GET /issues/{id}` but not on `GET /issues.json`, so `issue_to_id` may name an issue the caller cannot read. Resolve a target through `get_redmine_issue`, which does apply the filter, rather than inferring anything from the id alone.
- `search_redmine_issues` shares this serializer and can select `custom_fields` the same way, but not `relations` — it never requests the include, so the key could only ever be empty there.

```python
# One request, not one per issue.
list_redmine_issues(
    project_id="my-project",
    fields=["id", "subject", "custom_fields", "relations"],
    include_relations=True,
    limit=100,
)
```

**Examples:**

List all issues in a project:
```python
list_redmine_issues(project_id="my-project")
```

Filter by multiple criteria:
```python
list_redmine_issues(
    project_id=1,
    status_id=1,
    assigned_to_id="me",
    sort="updated_on:desc"
)
```

With pagination metadata:
```python
list_redmine_issues(
    project_id=1,
    limit=25,
    offset=50,
    include_pagination_info=True
)
# Returns:
# {
#   "issues": [...],
#   "pagination": {
#     "total": 150,
#     "limit": 25,
#     "offset": 50,
#     "has_next": true,
#     "has_previous": true,
#     "next_offset": 75,
#     "previous_offset": 25
#   }
# }
```

With field selection (reduces token usage):
```python
list_redmine_issues(
    project_id=1,
    fields=["id", "subject", "status"]
)
# Returns: [{"id": 1, "subject": "Bug fix", "status": {...}}, ...]
```

**Helpdesk filters:** with `REDMINE_HELPDESK_TICKETS_ENABLED=true` and the RedmineUP Helpdesk plugin, `filters` also accepts:

| Key | Matches | Values |
| --- | --- | --- |
| `contact_company` | the customer's company, ignoring case | `"Acme"` (exact), `"~Acme"` (contains), `"!~Acme"`, `"*"`, `"!*"` |
| `helpdesk_contact` | the customer's contact id | `12`, `"12\|15"`, `"!12"`, `"*"`, `"!*"` |
| `ticket_source` | 0 email, 1 web, 2 phone | `0`, `"0\|1"`, `"!0"` |
| `vote` | 0 not good, 1 just OK, 2 awesome | `2`, `"1\|2"`, `"!0"`, `"*"`, `"!*"` |
| `ticket_reaction_time`, `ticket_first_response_time`, `ticket_resolve_time` | the ticket metric, in **minutes** | `60`, `">=60"`, `"<=60"`, `"><30\|90"`, `"*"`, `"!*"` |

- They need a `project_id` and search that project only, not its subprojects. The tool sends `subproject_id="!*"` and refuses any other `subproject_id`; to search a subproject, pass it as `project_id`.
- `customer_company` and `customer`, the names of the first two before Helpdesk 4.3.1, are accepted as aliases. Either name works on either version.
- Any other form is refused before a request is sent. A company name with an apostrophe needs the `~` form. In a company name the plugin reads `%` and `_` as wildcards.
- Redmine ignores a Helpdesk filter, and returns every issue, unless the caller has `view_helpdesk_tickets` and the Helpdesk module is on where the query runs. The tool checks this with one extra request per Helpdesk filter and returns an error instead of the unfiltered list. `contact_company`, `helpdesk_contact` and their aliases cost two when Redmine ignores the name given, because the tool then tries the other name, whether that one works or is refused as well.
- They cannot be combined with `query_id`: Redmine runs the saved query and ignores the other filters.
- Closed tickets need `status_id="*"`, as for any other issue.

```python
list_redmine_issues(
    project_id="support",
    status_id="*",
    filters={"contact_company": "Acme", "created_on": "><2026-01-01|2026-03-31"},
)
```

**Helpdesk ticket data:** `include_helpdesk_ticket=True`, or naming `helpdesk_ticket` in `fields`, adds one of these to each issue:

- For a ticket, `{contact: {id, name}, source, ticket_date, reaction_time, first_response_time, resolve_time, last_agent_response_at, last_customer_response_at, vote}`. The three times are in **seconds** (the filters above take minutes) and are `null` until the plugin computes them.
- `null` for an issue that is not a Helpdesk ticket.
- `{error}` for every issue, ticket or not, of a project where the caller may not read tickets: their role lacks `view_helpdesk_tickets` there, or the Helpdesk module is off. Leave these out of a count or an average instead of reading them as `null`.

It costs one request per 100 issues, plus one per project among them. The message body and email addresses are left out; `manage_helpdesk_ticket(action="get")` returns them for one ticket.

```python
list_redmine_issues(
    project_id="support",
    status_id="*",
    limit=100,
    fields=["id", "subject", "helpdesk_ticket"],
    filters={"contact_company": "Acme"},
)
```

**Parent details:** Redmine sends a parent as an id only. With `include_parent=True` on `list_redmine_issues` or `get_redmine_issue`, the tool looks the parents up, closed ones included, and `parent` is one of:

- `{id, subject, tracker: {id, name}}` for a parent Redmine returned.
- `{id, subject: null, tracker: null}` when Redmine did not return it, usually because the caller may not see that issue.
- `{id, subject: null, tracker: null, error}` when the lookup request failed. The issues themselves are still returned.
- `null` for an issue without a parent.

With the flag, `parent` is returned whether or not `fields` names it. It costs one request per 100 distinct parents. A parent that is already in the result is not requested again, and a result without parents costs nothing extra.

```python
list_redmine_issues(
    project_id="my-project",
    fields=["id", "subject"],
    include_parent=True,
)
# Returns: [{"id": 123, "subject": "Bug fix", "parent": {"id": 100, "subject": "Upgrade the portal", "tracker": {"id": 2, "name": "Feature"}}}, ...]
```

---

### `search_redmine_issues`

Search issues using text queries with support for pagination, field selection, and native Search API filters.

**Parameters:**
- `query` (string, required): Text to search for in issues
- `limit` (integer, optional): Maximum number of issues to return. Default: `25`, Max: `1000`
- `offset` (integer, optional): Number of issues to skip for pagination. Default: `0`
- `include_pagination_info` (boolean, optional): Return structured response with pagination metadata. Default: `false`. The Search API reports no `total_count`, so `total` is always `null` ("not reported") and `has_next` uses the full-page inference: `true` whenever the page came back full, which is only ever optimistic and costs one wasted request at worst
- `fields` (array of strings, optional): List of field names to include in results. Default: `null` (all fields)
  - Available fields: `id`, `subject`, `description`, `project`, `status`, `priority`, `tracker`, `author`, `assigned_to`, `created_on`, `updated_on`, `custom_fields` — `tracker` is returned by default. Naming `custom_fields` hydrates the results through the issues endpoint, which renders the values; there is no `relations` here, since this tool never requests that include
  - Special values: `["*"]` or `["all"]` for all fields
- `scope` (string, optional): Search scope. Default: `"all"`
  - Values: `"all"`, `"my_project"`, `"subprojects"`
- `open_issues` (boolean, optional): Search only open issues. Default: `false`
- `options` (object, optional): Extra Redmine Search API parameters, sent as given. A key here overrides the matching parameter above

**Returns:**
- By default: List of issue dictionaries
- With `include_pagination_info=true`: Dictionary with `issues` and `pagination` keys

**When to Use:**
- **Use `search_redmine_issues()`** for text-based searches across issues
- **Use `list_redmine_issues()`** for advanced filtering by project_id, status_id, priority_id, etc.

**Search API Limitations:**
The Search API supports text search with `scope` and `open_issues` filters only. For advanced filtering by specific field values (project_id, status_id, priority_id, etc.), use `list_redmine_issues()` instead.

**Examples:**

Basic search:
```python
search_redmine_issues("bug fix")
```

With pagination:
```python
# First page
search_redmine_issues("performance", limit=10, offset=0)

# Second page
search_redmine_issues("performance", limit=10, offset=10)
```

With pagination metadata:
```python
search_redmine_issues(
    "security",
    limit=25,
    offset=0,
    include_pagination_info=True
)
# Returns:
# {
#   "issues": [...],
#   "pagination": {
#     "total": null,
#     "limit": 25,
#     "offset": 0,
#     "count": 25,
#     "has_next": true,
#     "has_previous": false,
#     "next_offset": 25,
#     "previous_offset": null
#   }
# }
```

With field selection (token reduction):
```python
# Minimal fields for better performance
search_redmine_issues("urgent", fields=["id", "subject", "status"])
```

With native filters:
```python
# Search only in my projects for open issues
search_redmine_issues(
    "bug",
    scope="my_project",
    open_issues=True
)
```

All features combined:
```python
search_redmine_issues(
    "critical",
    scope="my_project",
    open_issues=True,
    limit=10,
    offset=0,
    fields=["id", "subject", "priority", "status"],
    include_pagination_info=True
)
```

**Performance Tips:**
- Use pagination (default limit: 25) to prevent token overflow
- Use field selection to minimize data transfer and token usage
- Combine pagination + field selection for optimal performance
- Token reduction: ~95% fewer tokens with minimal fields vs all fields

---

### `create_redmine_issue`

Creates a new issue in the specified project. Blocked when `REDMINE_MCP_READ_ONLY=true`.

**Parameters:**
- `project_id` (integer, required): Target project ID
- `subject` (string, required): Issue subject/title
- `description` (string, optional): Issue description. Default: `""`. Mutually exclusive with `description_upload_id`.
- `description_upload_id` (string, optional): Take the whole description from a file staged with [`create_upload_ticket`](#create_upload_ticket), decoded as UTF-8. When `create_upload_ticket` is listed, the way to open an issue with a long description.
- `fields` (object|string, optional): Additional Redmine fields as:
  - an object (`{"priority_id": 3, "tracker_id": 1}`), or
  - a serialized JSON object string (for MCP clients that pass string payloads)
- `extra_fields` (object|string, optional): Additional Redmine fields as:
  - an object (`{"priority_id": 3, "tracker_id": 1}`), or
  - a serialized JSON object string
- `uploads` (list, optional): Files to attach to the issue. Maximum 10 items. Each item is an object with:
  - Exactly ONE source key:
    - `content_base64` (string): Raw file bytes encoded as base64. `filename` is required when using this source.
    - `source_url` (string): HTTP(S) URL the server fetches. Filename is derived from the URL or `Content-Disposition` if omitted.
    - `upload_id` (string): A file staged with `create_upload_ticket`, when it is listed: then the way to send a file that lives on the caller's own machine. The caller POSTs the bytes to the ticket's `upload_url` in one request, so they go from disk to the server directly and are never written into a tool argument. Filename defaults to the one the ticket was created with. Only the caller who created the ticket can name it here; to anyone else it reads as an unknown id.
    - `file_path` (string): Absolute path to a file already on the server. Must be inside `ATTACHMENTS_DIR` or a directory listed in `REDMINE_MCP_UPLOAD_FILE_ROOTS`. Filename is derived from the path if omitted. The path is resolved on the server's own filesystem. Where the server runs on the caller's machine that includes the caller's own files, and this source costs no tokens; over HTTP the two are different hosts, and no value of `REDMINE_MCP_UPLOAD_FILE_ROOTS` can bridge the gap — such a file travels as `content_base64` or `source_url`, neither of which needs roots configured.
  - `filename` (string, optional): Name the attachment will have in Redmine. Required for `content_base64`; derived for other sources when omitted.
  - `sha256` (string, optional) / `size_bytes` (integer, optional): what the caller meant to send. Checked after the content is resolved and before anything reaches Redmine; a mismatch refuses the whole call. Worth passing with `content_base64`, whose payload is written out by the model and can arrive mangled.
  - `content_type` (string, optional): MIME type override (e.g. `"application/pdf"`).
  - `description` (string, optional): Human-readable description for the attachment.

**A long description (#326):** at creation the whole text is new by definition, so there is nothing to patch and no prior version to guard — `description_upload_id` is the only alternative to writing it out into the tool argument, and it takes no checksum. Write the text to a file, send it with the ticket route, and name the `upload_id` here. A description written into `description` is produced a token at a time with nothing to check it against, which is the same failure `content_base64` has for attachments; it stays right for a short one.

```python
# ticket = create_upload_ticket(filename="description.html")
# curl -sS -H "X-Upload-Ticket: $TICKET" --data-binary @description.html "$UPLOAD_URL"
create_redmine_issue(
    project_id=1,
    subject="Cleanup-Review",
    description_upload_id="6f1e...",
)
```

**Returns:** Created issue dictionary. When `uploads` is provided and at least one attachment succeeds, the response includes:
- `attachments` (list): Metadata for each attached file (id, filename, filesize, content_url, etc.).
- `journal_id` (integer or null): ID of the journal entry the attachments were placed on, or null when no journal note accompanies the upload (i.e. when no `notes` is provided).

**Name-keyed custom fields (#123):** `fields` accepts custom-field *names* directly. The tool resolves the name to a `custom_fields` entry via `list_project_issue_custom_fields` and rewrites the payload before sending it to Redmine. Ambiguous names (two custom fields that normalize to the same name) raise with an explicit error pointing at the id form. A key that was meant as a name but matches no custom field is refused with the closest match and the project's field names, and nothing is written: that is any key with spaces or capitals, and any snake_case key within a typo of a field name. **A `cf_<id>` key** names a custom field by id, the spelling Redmine uses in a query filter and `unapplied_fields` uses in its report, and is resolved against the same project fields: `{"cf_2": "Sales"}` becomes `custom_fields: [{"id": 2, "value": "Sales"}]`, `possible_values` are checked as for a name, and an id the project does not enable is refused with the enabled fields and their ids named, nothing written. It also reaches a field whose name is ambiguous. Before, such a key was snake_case and so passed through to Redmine, which ignored it; the issue landed with the field blank and the only trace was the key in `unverified_fields`. Other snake_case keys are passed through untouched, so plugin attributes such as `agile_data_attributes` still reach Redmine. Redmine ignores a key it does not know without an error, so the response lists every passed-through key in `unverified_fields` (#380): the server sent it but cannot tell whether Redmine applied it. `project_id`, `lock_version`, `custom_field_values` and keys registered by an [extension](extensions.md) are not listed, and the key is omitted when there is nothing to report.

Resolving a name reads `GET /projects/{id}.json?include=issue_custom_fields`, which needs the View project permission (OAuth scope `view_project`); `update_redmine_issue` first reads the issue to find its project, which needs View issues (`view_issues`). Neither is in the tools' scope entries, because only a payload keyed by name or `cf_<id>` makes the read. If the read is denied, or Redmine's response leaves `issue_custom_fields` out (Redmine 6.1.4 and 7.0.1 leave it out for a caller without View issues on the project; earlier releases always send it), the tool returns an `error` and writes nothing, rather than sending the name on as a key Redmine ignores. The `custom_fields` id form below needs no lookup.

```python
# Name-keyed -- the tool resolves "Department" to its custom_field id
create_redmine_issue(
    project_id=1,
    subject="...",
    fields={"Department": "Engineering"},
)

# Explicit id form -- use when names collide or value types are awkward
create_redmine_issue(
    project_id=1,
    subject="...",
    extra_fields={"custom_fields": [{"id": 2, "value": "Engineering"}]},
)
```

**Validation-error envelope (#119):** when Redmine rejects with `"<field> cannot be blank"` / `"is not included in the list"` / `"is invalid"`, the returned envelope includes:

- `missing_required_fields` (list of parsed field names)
- `hint` — a tailored recovery message that branches on whether the missing fields look like standard Redmine fields (Subject / Priority / Tracker / etc.) or custom fields, calling out the `is_required` caveat for the latter (see [`list_project_issue_custom_fields`](#list_project_issue_custom_fields) for the underlying limitation).

**Tags (`REDMINE_TAGS_ENABLED=true`):** pass a `tag_list` in `fields` to tag the new issue via the AlphaNodes additional_tags plugin — a list of names (`["fast-track", "backend"]`) or a comma-separated string (`"fast-track, backend"`). It is extracted before custom-field resolution (so it never collides with a same-named custom field) and requires `create_issue_tags` (to mint new tag names) or `edit_issue_tags` (existing tags only). Silently ignored when the flag is off.

```python
# Requires REDMINE_TAGS_ENABLED=true
create_redmine_issue(
    project_id=1,
    subject="...",
    fields={"tag_list": ["fast-track", "backend"]},
)
```

**Autofill retry:** if `REDMINE_AUTOFILL_REQUIRED_CUSTOM_FIELDS=true` is set and Redmine returns relevant custom-field validation errors, the server fetches project custom fields, auto-fills missing/invalid required custom fields from Redmine `default_value` or `REDMINE_REQUIRED_CUSTOM_FIELD_DEFAULTS`, and retries once. The `default_value` half is inert against a stock Redmine, which does not send it on the include the server reads.

**Examples:**
```python
# Create a bug report
create_redmine_issue(
    project_id=1,
    subject="Login button not working",
    description="The login button does not respond to clicks",
    fields={"priority_id": 3, "tracker_id": 1}
)

# Create an issue with a file attached (from a server-side path)
create_redmine_issue(
    project_id=1,
    subject="Performance report attached",
    uploads=[
        {
            "file_path": "/app/attachments/report.pdf",
            "content_type": "application/pdf",
            "description": "Q2 performance report"
        }
    ]
)

# Create an issue with a file attached (from base64 content)
create_redmine_issue(
    project_id=1,
    subject="Screenshot of error",
    uploads=[
        {
            "content_base64": "<base64-encoded-bytes>",
            "filename": "error-screenshot.png",
            "content_type": "image/png"
        }
    ]
)
```

---

### `update_redmine_issue`

Updates an existing issue with the provided fields. Blocked when `REDMINE_MCP_READ_ONLY=true`.

**Parameters:**
- `issue_id` (integer, required): ID of the issue to update
- `fields` (object, required): Dictionary of fields to update
- `time_entry` (object, optional): Time entry sent as a top-level `time_entry` object on `PUT /issues/:id.json` so Redmine saves it in the same transaction as the issue update (useful with plugins such as `redmine_enforce_time_entry` that require logged time on status transitions). Accepted keys:
  - `hours` (number, required): Positive, finite hours spent
  - `activity_id` (integer): Activity ID; required unless Redmine has a default time entry activity (use `list_time_entry_activities` with the issue's `project_id`)
  - `comments` (string, optional): Time entry comment
  - `spent_on` (string, optional): Date in `YYYY-MM-DD` format
  - `custom_fields` (list, optional): Custom field entries for the time entry
- `uploads` (list, optional): Files to attach to the issue. Maximum 10 items. Each item is an object with:
  - Exactly ONE source key:
    - `content_base64` (string): Raw file bytes encoded as base64. `filename` is required when using this source.
    - `source_url` (string): HTTP(S) URL the server fetches. Filename is derived from the URL or `Content-Disposition` if omitted.
    - `upload_id` (string): A file staged with `create_upload_ticket`, when it is listed: then the way to send a file that lives on the caller's own machine. The caller POSTs the bytes to the ticket's `upload_url` in one request, so they go from disk to the server directly and are never written into a tool argument. Filename defaults to the one the ticket was created with. Only the caller who created the ticket can name it here; to anyone else it reads as an unknown id.
    - `file_path` (string): Absolute path to a file already on the server. Must be inside `ATTACHMENTS_DIR` or a directory listed in `REDMINE_MCP_UPLOAD_FILE_ROOTS`. Filename is derived from the path if omitted. The path is resolved on the server's own filesystem. Where the server runs on the caller's machine that includes the caller's own files, and this source costs no tokens; over HTTP the two are different hosts, and no value of `REDMINE_MCP_UPLOAD_FILE_ROOTS` can bridge the gap — such a file travels as `content_base64` or `source_url`, neither of which needs roots configured.
  - `filename` (string, optional): Name the attachment will have in Redmine. Required for `content_base64`; derived for other sources when omitted.
  - `sha256` (string, optional) / `size_bytes` (integer, optional): what the caller meant to send. Checked after the content is resolved and before anything reaches Redmine; a mismatch refuses the whole call. Worth passing with `content_base64`, whose payload is written out by the model and can arrive mangled.
  - `content_type` (string, optional): MIME type override (e.g. `"application/pdf"`).
  - `description` (string, optional): Human-readable description for the attachment.


**Patching a long description (#314):** Redmine has no patch endpoint, so passing `description` means sending the finished text — every character of it written into the tool argument. For a long field that is slow (the text is generated one token at a time) and unreliable (a long transcription drops text). Send the change instead:

```python
update_redmine_issue(
    issue_id=123,
    fields={},
    description_edits=[{"find": "runs on two nodes", "replace": "runs on four nodes"}],
    description_expected_sha256="<digest of the description as it was read>",
)
```

- `description_edits` (list, optional): `{find, replace}` pairs, applied in order on the server. Each `find` must occur **exactly once** in the text as it stands after the preceding edits; zero matches or several refuse the whole call and change nothing, so include enough surrounding text to be unambiguous. Mutually exclusive with a `description` in `fields`.
- `description_expected_sha256` (string, optional): the digest the description had when it was read. **Echo back the `description_sha256` that `get_redmine_issue` returns** — do not hash the `description` you read, because it is wrapped in `<insecure-content-...>` tags whose id changes on every call, so your digest would never match. Checked before any edit is applied; a mismatch refuses the call instead of overwriting whatever changed in between, and names the current digest so the retry can carry it. Worth passing whenever the read and the write are not in the same breath.

`find` and `replace` are matched with line endings normalized, since Redmine's web UI saves CRLF and a multi-line `find` written with plain newlines would otherwise never match text it is looking straight at. The stored convention is restored on write, so patching does not rewrite every line ending in the field.

A failed edit is reported with the index of the pair that failed and leaves the issue untouched — a half-applied patch is worse than none.

**Replacing a long description wholesale:** where the text really is all new rather than edited, `description_upload_id` takes it from a file staged with [`create_upload_ticket`](#create_upload_ticket), decoded as UTF-8. The content then travels from disk to the server instead of through the conversation, the same way an attachment does. This composes with how an oversized read already comes back — the client writes it to a file the caller can edit in place, and this is the way back.

`description`, `description_edits` and `description_upload_id` are mutually exclusive; passing more than one is refused, naming which were given.

**Guarding against unseen journal entries (#479):** pass `last_seen_journal_id` (integer, optional) with the highest journal id you have read for this issue (`get_redmine_issue`'s `newest_journal_id`, or `journal_id` returned by a previous checked update). Before writing, the tool reads the issue's journals and checks membership against the issue's actual journal ids (not a range, since ids are global and have gaps). If the value is not a journal id of this issue or any entry has a higher id, including entries written by the caller's own Redmine user, it refuses the call without writing and returns `{"error": ..., "code": "STALE_JOURNAL", "newest_journal_id": ..., "journals": [...]}` (with wrapped notes from the newest few entries; `unseen_journal_count` is included when newer or omitted-required entries exist). Private notes the caller cannot see are not checked. A note deleted or made private after the read causes one refusal; the retry succeeds using the `newest_journal_id` returned by the refusal. Set `REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID=true` (default `false`) to refuse calls that omit `last_seen_journal_id` once the issue has journal entries. When the check is active, a successful write always returns `journal_id`, plus `new_journals` (wrapped entries above `last_seen_journal_id` excluding the write's own entry) if another entry landed between read and write.

**Returns:** Updated issue dictionary. When `uploads` is provided and at least one attachment succeeds, the response includes:
- `attachments` (list): Metadata for each attached file (id, filename, filesize, content_url, etc.).
- `journal_id` (integer): ID of the journal entry the attachments were placed on.

`unapplied_fields` (list of strings): the submitted fields the updated issue does not reflect. Redmine discards some writes without an error and saves the rest — a status the workflow does not allow (`Issue#safe_attributes=` deletes `status_id` unconditionally and assigns it only when allowed), a tracker or project outside the allowed targets, a field the workflow makes read-only or the tracker disables, a date, priority or done ratio derived from subtasks, and a custom field the user may not edit. The call still succeeds, and anything else in it, such as a note, was written. Like `unmapped_fields`, the key is omitted when there is nothing to report.
- Checked: the `*_id` fields (as integers; a project identifier, `"me"` or `"#12"` is not checked), `start_date` and `due_date` (as `YYYY-MM-DD`), `done_ratio`, `estimated_hours` given as a number, `is_private`, `subject`, `description` (ignoring line endings), custom field values (compared as Redmine stores them), and `time_entry` (via `spent_hours` before and after the write, reporting `time_entry` if it did not increase, e.g. missing `log_time` permission).
- Custom fields are reported as `cf_<id>`, including ones set by name. A status set through `status_name` is reported as `status_name`.
- Not checked: `notes`, `private_notes`, `uploads`, `watcher_user_ids`, `deleted_attachment_ids`, `tag_list`, agile fields, extension keys, and a file custom field's upload token. The key's absence makes no claim about them.
- No extra request: the comparison uses the issue the tool already re-fetches for its response.

`unverified_fields` (list of strings): the `fields` keys sent to Redmine as top-level attributes that the server cannot check, as on `create_redmine_issue` (#380). A snake_case key that is not a standard issue key or a custom field name, such as a plugin attribute, is passed through, and Redmine ignores one it does not know without an error. When `time_entry` is supplied and `spent_hours` is absent from the issue payload (for example, the caller lacks `view_time_entries`), `time_entry` is listed here instead of `unapplied_fields`. The call still succeeds; this names what was sent on trust. Omitted when empty.

**Note:** You can use either `status_id` or `status_name` in fields. When `status_name` is provided, the tool automatically resolves the corresponding status ID. A `status_name` that matches no status is refused before anything is written, naming the statuses that exist.
You can also update custom fields by name (for example `{"size": "S"}`) or by id as `cf_<id>` (for example `{"cf_7": "S"}`), and the tool will resolve them to Redmine `custom_fields` entries using project custom-field metadata. A name that matches no field, or an id the project does not enable, is refused rather than dropped (see `create_redmine_issue`). You can still pass explicit `custom_fields` with field IDs.

When `REDMINE_AGILE_ENABLED=true`, you can also set RedmineUP Agile fields, written via the Agile plugin endpoint:

- `story_points` — non-negative integer, or `null` to clear.
- `agile_sprint_id` — the sprint (board) the issue belongs to; `0`/`null` removes it from its sprint.
- `position` — position within the sprint/backlog (read back as `agile_position`; accepted under either name).

Each may be given top-level in `fields` or nested under an `agile_data_attributes` dict (both forms are equivalent):

```python
# Move issue to sprint 117 (top-level or nested are equivalent)
update_redmine_issue(issue_id=123, fields={"agile_sprint_id": 117})
update_redmine_issue(issue_id=123, fields={"agile_data_attributes": {"agile_sprint_id": 117}})
# Remove from its sprint
update_redmine_issue(issue_id=123, fields={"agile_sprint_id": 0})
```

Updates are applied **in place**: the tool reads the current `agile_data` row and carries the existing values (and row id) forward, so changing one agile field (e.g. the sprint) does not clear the others. The updated issue is returned with the resulting `story_points`, `agile_sprint_id`, and `agile_position` so the change can be verified from the response. If the plugin is disabled, these agile keys are silently ignored.

An `agile_data_attributes` value that is not an object, or that carries a key outside the three writable fields above, returns an error listing what was accepted rather than being ignored. If the current `agile_data` row cannot be read (other than it not existing yet), the write is aborted instead of falling back to a payload that would replace the row.

**Note:** these agile keys are always intercepted before custom field resolution, regardless of the `REDMINE_AGILE_ENABLED` setting. If your Redmine instance has a custom field literally named `"story_points"` (or `"agile_sprint_id"`/`"position"`), it cannot be updated by name through this tool — use explicit `custom_fields` with its field ID instead (e.g. `{"custom_fields": [{"id": 42, "value": "8"}]}`).

When `REDMINE_TAGS_ENABLED=true`, you can pass `tag_list` to set the issue's AlphaNodes additional_tags tags — a list of names or a comma-separated string; `[]` clears all tags. It replaces the full tag set (it is not additive), is intercepted before custom-field resolution (so a custom field named `"tag_list"` must use the explicit `custom_fields` id form), and requires `create_issue_tags` (new tags) or `edit_issue_tags` (existing tags only). A `tag_list` change is recorded in the issue journal. Silently ignored when the flag is off.

```python
# Requires REDMINE_TAGS_ENABLED=true — replaces the issue's tags
update_redmine_issue(issue_id=123, fields={"tag_list": ["fast-track", "backend"]})
# Clear all tags
update_redmine_issue(issue_id=123, fields={"tag_list": []})
```

**Attaching files to a journal note:** pass a `notes` key inside `fields` alongside `uploads`. The attachments will be associated with that journal note in the issue history.

**Examples:**
```python
# Update issue status using status name
update_redmine_issue(
    issue_id=123,
    fields={
        "status_name": "Resolved",
        "notes": "Fixed the issue"
    }
)

# Or use status_id directly
update_redmine_issue(
    issue_id=123,
    fields={
        "status_id": 3,
        "assigned_to_id": 5
    }
)

# Update custom field by name
update_redmine_issue(
    issue_id=123,
    fields={
        "size": "S"
    }
)

# Set story points (requires REDMINE_AGILE_ENABLED=true)
update_redmine_issue(
    issue_id=123,
    fields={
        "story_points": 8
    }
)

# Attach a file from a URL and post a note referencing it
update_redmine_issue(
    issue_id=123,
    fields={
        "notes": "Attached the latest test report"
    },
    uploads=[
        {
            "source_url": "https://files.example.com/reports/test-report.pdf",
            "filename": "test-report.pdf",
            "content_type": "application/pdf"
        }
    ]
)

# Attach a server-side file (from ATTACHMENTS_DIR or REDMINE_MCP_UPLOAD_FILE_ROOTS)
update_redmine_issue(
    issue_id=123,
    fields={},
    uploads=[
        {
            "file_path": "/app/attachments/screenshot.png"
        }
    ]
)
```

---

### `delete_redmine_issue`

Hard-delete an issue via `DELETE /issues/{id}.json`. Blocked when `REDMINE_MCP_READ_ONLY=true` or `REDMINE_MCP_DISABLE_DELETE=true`.

Issue deletion in Redmine is **irreversible** and cascades to subtasks, journals (comments), attachments, time entries, and inbound relations from issues that referenced this one. To prevent accidental destruction, the tool refuses unless `confirm_delete=True`, and refuses *again* when the issue has subtasks unless `confirm_delete_with_children=True` is also passed.

For other lifecycle operations, use [`create_redmine_issue`](#create_redmine_issue), [`update_redmine_issue`](#update_redmine_issue), [`copy_issue`](#copy_issue), or [`get_redmine_issue`](#get_redmine_issue).

**Parameters:**
- `issue_id` (integer, required): ID of the issue to delete. Must be a positive integer.
- `confirm_delete` (boolean, optional): When `False` (default), the tool refuses and returns an impact preview. Pass `True` to actually delete.
- `confirm_delete_with_children` (boolean, optional): When the issue has subtasks, `confirm_delete=True` alone refuses with code `CHILDREN_PRESENT`. Pass this flag too to opt in to cascade-deleting the subtasks.

**Refusal envelope (default):**
```json
{
    "error": "Refusing to delete issue 42 without explicit confirmation.",
    "code": "CONFIRMATION_REQUIRED",
    "hint": "Issue deletion in Redmine is irreversible ...",
    "impact": {
        "issue_id": 42,
        "subject": "...",
        "children_count": 0,
        "journals_count": 0,
        "attachments_count": 0,
        "relations_count": 0,
        "time_entries_count": 0
    }
}
```

`time_entries_count` is `null` when the count could not be read. Redmine has
no `time_entries` include for an issue, so it is the one count that needs its
own request, and that request needs `view_time_entries` — which permission to
read the issue does not imply. A caller lacking it sees `null` rather than
`0`, because `0` would understate an irreversible cascade. Any other failure
reading it returns a normal error envelope instead. The other four counts come
from the issue payload and cost no extra request, including `children`, which
is absent from the payload for a leaf issue and counts as zero.

**Success envelope:**
```json
{
    "success": true,
    "deleted_issue_id": 42,
    "cascade_deleted": {
        "issue_id": 42,
        "subject": "...",
        "children_count": 0,
        "journals_count": 0,
        "attachments_count": 0,
        "relations_count": 0,
        "time_entries_count": 0
    }
}
```

`cascade_deleted` carries the same shape as `impact` above, so
`time_entries_count` can be `null` there too.

**Error codes:** `CONFIRMATION_REQUIRED`, `CHILDREN_PRESENT`, `NOT_FOUND` (with `upstream_status: 404`).

**Examples:**
```python
# Preview what would be deleted
delete_redmine_issue(issue_id=42)
# -> {"code": "CONFIRMATION_REQUIRED", "impact": {...}, ...}

# Explicit delete
delete_redmine_issue(issue_id=42, confirm_delete=True)
# -> {"success": True, "deleted_issue_id": 42, ...}

# Subtasks present -> double-confirm
delete_redmine_issue(issue_id=42, confirm_delete=True)
# -> {"code": "CHILDREN_PRESENT", ...}
delete_redmine_issue(
    issue_id=42,
    confirm_delete=True,
    confirm_delete_with_children=True,
)
# -> {"success": True, "cascade_deleted": {"children_count": 3, ...}}
```

---

### `copy_issue`

Duplicate an existing issue using Redmine's native copy mechanism. Optionally overrides selected fields, recursively copies subtasks, and copies attachments.

**Parameters:**
- `issue_id` (integer, required): ID of the source issue to copy.
- `project_id` (integer or string, optional): Target project for the copy. Defaults to the source issue's project.
- `subject` (string, optional): New subject for the copy. Defaults to the source subject.
- `link_original` (boolean, optional): Create a `copied_to`/`copied_from` relation between the original and the copy. Default: `true`.
- `copy_subtasks` (boolean, optional): Recursively copy the source's subtasks. Default: `true`.
- `copy_attachments` (boolean, optional): Copy attachments to the new issue. Default: `true`.
- `field_overrides` (object or JSON string, optional): Field values to override on the copy (e.g., `{"assigned_to_id": 5, "description": "..."}`).

**Returns:** Dictionary containing the newly created issue. On failure, a dict with an `"error"` key.

**Example:**
```python
copy_issue(
    issue_id=123,
    subject="Copy of login bug",
    field_overrides={"assigned_to_id": 7}
)
```

**Notes:**
- Respects `REDMINE_MCP_READ_ONLY` — returns an error in read-only mode.
- OAuth: requires `view_issues`, `copy_issues`, and `add_issues` on the token.
  Redmine checks `copy_issues` on the **source** project (the issue being
  copied) and `add_issues` on the **target** project (where the copy is
  created; defaults to the source project when `project_id` is omitted).
- The target user must have the matching role permissions in those projects,
  not only the OAuth scopes on the token.

---

### `manage_issue_relation`

List, create, or delete a Redmine issue relation.

**Parameters:**
- `action` (string, required): Operation to perform. Allowed: `list`, `create`, `delete`
- `issue_id` (integer): Source issue ID. Required for `action="list"` and `action="create"`
- `issue_to_id` (integer): Target issue ID. Required for `action="create"`
- `relation_id` (integer): Relation ID. Required for `action="delete"`
- `relation_type` (string, optional): One of `relates`, `duplicates`, `duplicated`, `blocks`, `blocked`, `precedes`, `follows`, `copied_to`, `copied_from`. Defaults to `relates` on create
- `delay` (integer, optional): Delay in days. Only meaningful for `precedes` / `follows`

**Returns:**
- `list`: array of relation dicts (`id`, `issue_id`, `issue_to_id`, `relation_type`, `delay`)
- `create`: relation dict
- `delete`: `{"success": true, "deleted_relation_id": <id>}`
- Error: `{"error": "..."}`

**Examples:**

```python
# List all relations on an issue
manage_issue_relation(action="list", issue_id=123)

# Create a "blocks" relation
manage_issue_relation(action="create", issue_id=123, issue_to_id=456, relation_type="blocks")

# Create a "precedes" relation with a 3-day delay
manage_issue_relation(action="create", issue_id=1, issue_to_id=2, relation_type="precedes", delay=3)

# Delete a relation by ID
manage_issue_relation(action="delete", relation_id=42)
```

**Notes:**
- `list` is allowed in read-only mode; `create` and `delete` are blocked when `REDMINE_MCP_READ_ONLY=true`. `delete` alone is also blocked when `REDMINE_MCP_DISABLE_DELETE=true`.

---

### `list_subtasks`

List subtasks (child issues) of a given issue. Includes closed subtasks.

**Parameters:**
- `issue_id` (integer, required): ID of the parent issue.

**Returns:** List of child issue dictionaries.

**Notes:**
- To create a new subtask, use `create_redmine_issue` with the `parent_issue_id` field set:
  ```python
  create_redmine_issue(
      project_id=1,
      subject="Subtask",
      fields={"parent_issue_id": 123}
  )
  ```

---

### `manage_issue_watcher`

Add or remove a watcher on a Redmine issue. Requires Redmine 2.3.0+.

**Parameters:**
- `action` (string, required): Allowed: `add`, `remove`
- `issue_id` (integer, required): ID of the issue
- `user_id` (integer, required): ID of the user to add or remove

**Returns:** `{"success": true, "issue_id": ..., "user_id": ...}` on success; `{"error": "..."}` on failure.

**Examples:**

```python
manage_issue_watcher(action="add", issue_id=123, user_id=5)
manage_issue_watcher(action="remove", issue_id=123, user_id=5)
```

**Notes:**
- All actions are write operations and respect `REDMINE_MCP_READ_ONLY`.

---

### `manage_issue_note`

Edit text or toggle privacy of a Redmine journal entry (issue note). `get_private_notes` is a separate read tool.

**Parameters:**
- `action` (string, required): Allowed: `edit`, `set_private`
- `journal_id` (integer, required): ID of the journal entry (from `get_redmine_issue` with `include_journals=true`). Each journal in that response also carries `notes_sha256`, the digest of its raw notes, for `notes_expected_sha256`
- `notes` (string): New notes text (may be empty to clear). For `action="edit"`, one of `notes` or `notes_upload_id` is required and they are mutually exclusive
- `notes_upload_id` (string, optional): Take the new note from a file staged with [`create_upload_ticket`](#create_upload_ticket), decoded as UTF-8. When `create_upload_ticket` is listed, **prefer this for a long note**: the text goes from disk to the server instead of being written out into the tool argument, which is slow for a long one and drops characters. The response then carries `notes_length` and `notes_sha256` instead of the note itself, since echoing it back would put the whole thing in the conversation anyway
- `notes_edits` (list, optional): Change part of a long note in place: `{find, replace}` pairs applied in order on the server. Each `find` must occur **exactly once** in the note as it stands after the preceding edits; zero matches or several refuse the whole call and write nothing. **Requires `issue_id`.** Mutually exclusive with `notes` and `notes_upload_id`
- `notes_expected_sha256` (string, optional): the digest the note had when it was read. **Echo back the `notes_sha256` each journal carries** — do not hash the `notes` you read, they are wrapped in boundary tags whose id changes per call. Checked before any edit; a mismatch refuses the call rather than overwriting whatever changed in between
- `issue_id` (integer, optional): the issue the journal belongs to. **Required with `notes_edits` and ignored otherwise** — patching reads the note first, and Redmine offers no endpoint for a single journal, so it can only be read through its issue. A `journal_id` that is not among that issue's visible journals is refused and nothing is written
- `private_notes` (boolean, optional): Optionally toggle the private flag during `edit`
- `is_private` (boolean): Required for `action="set_private"` — `true` to mark private, `false` to make public

**Returns:**
- `edit`: `{"success": true, "journal_id": ..., "notes": ..., "private_notes": ...}`, or with `notes_upload_id` `{"success": true, "journal_id": ..., "notes_length": ..., "notes_sha256": ..., "private_notes": ...}`
- `set_private`: `{"success": true, "journal_id": ..., "private_notes": <bool>}`
- Error: `{"error": "..."}`

**Examples:**

```python
# Edit a note's text
manage_issue_note(action="edit", journal_id=42, notes="Updated text")

# Edit text and mark private at the same time
manage_issue_note(action="edit", journal_id=42, notes="Confidential", private_notes=True)

# Toggle privacy without changing the text
manage_issue_note(action="set_private", journal_id=42, is_private=True)
```

**Notes:**
- Only the `notes` text and `private_notes` flag can be edited. Journal `details` (field-change history) are immutable.
- If a journal has no `details` and its notes are cleared via `edit`, Redmine will delete the journal record.
- Both actions are writes and respect `REDMINE_MCP_READ_ONLY`.
- Requires `edit_issue_notes` / `edit_own_issue_notes` permission (server-enforced).

---

### `get_private_notes`

Retrieve only the private notes (journals with `private_notes=true`) of an issue. Requires the "View private notes" permission.

**Parameters:**
- `issue_id` (integer, required): ID of the issue.
- `include_journal_values` (boolean, optional): Return the before/after text of any field changes on these journals in full rather than by length. Default: `false`, as for `get_redmine_issue`.

**Returns:** List of journal dictionaries where `private_notes` is `true`. Journals with empty note bodies are omitted.

---

### `manage_issue_category`

List, create, update, or delete a Redmine issue category.

**Parameters:**
- `action` (string, required): Allowed: `list`, `create`, `update`, `delete`
- `project_id` (integer or string): Project identifier. Required for `action="list"` and `action="create"`
- `category_id` (integer): Category ID. Required for `action="update"` and `action="delete"`
- `name` (string): Category name. Required for `action="create"`, optional for `action="update"` (cannot be blank)
- `assigned_to_id` (integer, optional): Default assignee user ID. For `create` and `update`
- `reassign_to_id` (integer, optional): Reassign existing issues to this category ID on `delete`. If omitted, issues become uncategorised

**Returns:**
- `list`: array of category dicts (`id`, `name`, `project`, `assigned_to`)
- `create`/`update`: category dict
- `delete`: `{"success": true, "deleted_category_id": ..., "reassigned_to_id": ...}`
- Error: `{"error": "..."}`

**Examples:**

```python
# List all categories in a project
manage_issue_category(action="list", project_id="my-project")

# Create a new category with a default assignee
manage_issue_category(action="create", project_id=10, name="Backend", assigned_to_id=5)

# Rename a category
manage_issue_category(action="update", category_id=3, name="Renamed")

# Delete a category and reassign its issues to another one
manage_issue_category(action="delete", category_id=3, reassign_to_id=7)
```

**Notes:**
- `list` works in read-only mode; `create`, `update`, and `delete` are blocked when `REDMINE_MCP_READ_ONLY=true`. `delete` alone is also blocked when `REDMINE_MCP_DISABLE_DELETE=true`.
- `update` requires at least one of `name` or `assigned_to_id`.

---

## MCP Apps (Interactive Tools)

All three views are self-contained HTML, so their `ui://` resources declare an
empty Content Security Policy (`connectDomains: []`, `resourceDomains: []`)
in `_meta.ui`. No widget `domain` is declared: its format is host-specific
(Claude and ChatGPT use different schemes) and hosts fall back to their own
sandbox origin when it is omitted. ChatGPT's plugin inspector therefore still
shows a "Widget domain is not set" notice; that only matters for a ChatGPT
app directory submission and does not affect rendering.

### `show_triage_board`

Render an interactive Kanban board of a project's issues (MCP Apps). Columns
are issue statuses; cards show id, subject, assignee, and priority. Drag a
card to another status column to change the issue's status in Redmine (writes
back via `update_redmine_issue`; the move reverts with an explanation if
Redmine rejects the transition). Dragging is disabled when
`REDMINE_MCP_READ_ONLY=true`. Requires a client that supports MCP Apps
rendering.

**Parameters:**
- `project_id` (int | str, required): project to display.
- `filters` (dict, optional): extra Redmine filters, same as `list_redmine_issues`.

### `get_triage_board_data`

Backend data source for the Kanban board's Refresh action. Returns the same
payload as `show_triage_board` without a UI resource. Called by the board's
iframe, not normally invoked directly.

### `show_project_dashboard`

Render a live project dashboard (health snapshot) for a project (MCP Apps):
open vs closed counts, overdue and due-this-week issues, an open-by-priority
breakdown, and recent activity. Clicking a figure drills into the matching
issue list in-panel. Prefer `summarize_project_status` when the user wants a
written narrative summary, and `show_triage_board` when they want to work
issues in a board. Read-only. Requires a client that supports MCP Apps
rendering.

**Parameters:**
- `project_id` (int | str, required): project to display.
- `filters` (dict, optional): extra Redmine filters, same as `list_redmine_issues`.

### `get_project_dashboard_data`

Backend data source for the dashboard's Refresh action. Returns the same
payload as `show_project_dashboard` without a UI resource. App-only; called
by the dashboard's iframe, not normally invoked directly.

### `show_project_timeline`

Render a project's schedule as an interactive timeline (MCP Apps): issue bars
from start and due dates, grouped by target version, a milestone diamond on
each version's due date, a Today line, and a Done section for work closed in
the window. Click a bar or milestone for details. Prefer `get_gantt_chart` for
raw timeline data or dependency analysis. Read-only. Requires a client that
supports MCP Apps rendering.

An issue with no due date ends at its version's due date, and a closed issue
with no due date ends on the day it closed. Issues with no dates at all are
counted as unscheduled. Dates use the server's UTC day.

**Parameters:**
- `project_id` (int | str, required): project to display.
- `start_date` (str, optional): window start, `YYYY-MM-DD`. Without dates the window fits the data, within about 3 months of today; with one date the other is set 90 days away.
- `end_date` (str, optional): window end, `YYYY-MM-DD`, at most 366 days after `start_date`.
- `filters` (dict, optional): extra Redmine filters, same as `list_redmine_issues`. `project_id`, `status_id`, `closed_on`, `start_date`, `sort`, `limit` and `offset` are refused.

Fetches up to 250 open issues with a start date, 250 without, and 250 closed; the view says so when a project has more.

### `get_project_timeline_data`

Backend data source for the timeline's Refresh action. Returns the same
payload as `show_project_timeline` without a UI resource. App-only; called by
the timeline's iframe, not normally invoked directly.

---

## Time Tracking

### `list_time_entries`

List time entries from Redmine with optional filtering and pagination.

**Parameters:**
- `project_id` (integer or string, optional): Filter by project (numeric ID or string identifier)
- `issue_id` (integer, optional): Filter by issue ID
- `user_id` (integer or string, optional): Filter by user ID. Use `"me"` for current user
- `from_date` (string, optional): Start date filter (YYYY-MM-DD format)
- `to_date` (string, optional): End date filter (YYYY-MM-DD format)
- `limit` (integer, optional): Maximum entries to return. Default: `25`, Max: `100`
- `offset` (integer, optional): Number of entries to skip for pagination. Default: `0`

**Returns:** List of time entry dictionaries

**Example:**
```json
[
  {
    "id": 1,
    "hours": 2.5,
    "comments": "Bug fix work",
    "spent_on": "2024-03-15",
    "user": {"id": 5, "name": "John Doe"},
    "project": {"id": 10, "name": "My Project"},
    "issue": {"id": 123},
    "activity": {"id": 9, "name": "Development"},
    "created_on": "2024-03-15T10:30:00",
    "updated_on": "2024-03-15T10:30:00"
  }
]
```

**Usage:**
```python
# List all time entries for a project
entries = list_time_entries(project_id="my-project")

# Filter by issue and date range
entries = list_time_entries(
    issue_id=123,
    from_date="2024-01-01",
    to_date="2024-03-31"
)

# Get current user's time entries
my_entries = list_time_entries(user_id="me")
```

---

### `manage_time_entry`

Create or update a Redmine time entry. Replaces `create_time_entry`, `update_time_entry`, and `log_time_for_user`.

**Parameters:**
- `action` (string, required): Allowed: `create`, `update`
- `hours` (float): Hours spent. Required for `action="create"`; optional for `update` (must be positive if provided)
- `project_id` (integer or string): Required for `action="create"` if `issue_id` is not provided
- `issue_id` (integer): Required for `action="create"` if `project_id` is not provided
- `user_id` (integer, optional): Log on behalf of this user (`create` only). Requires `log_time_for_other_users` permission
- `time_entry_id` (integer): Entry ID to update. Required for `action="update"`
- `activity_id` (integer, optional): Activity type (e.g., Development, Design)
- `comments` (string, optional): Description. Empty string clears the field on `update`
- `spent_on` (string, optional): Date in `YYYY-MM-DD` format

**Returns:**
- `create`/`update`: time entry dict (`id`, `hours`, `comments`, `spent_on`, `user`, `project`, `issue`, `activity`, etc.)
- Error: `{"error": "..."}`

**Examples:**

```python
# Log 2.5h against an issue
manage_time_entry(action="create", hours=2.5, issue_id=123, comments="Fixed login bug")

# Log 1.0h against a project with explicit activity and date
manage_time_entry(
    action="create",
    hours=1.0,
    project_id="my-project",
    activity_id=9,
    comments="Code review",
    spent_on="2026-04-15",
)

# Log time on behalf of another user (replaces log_time_for_user)
manage_time_entry(
    action="create",
    hours=2.0,
    issue_id=123,
    user_id=7,
    comments="Pair programming",
)

# Update an existing entry
manage_time_entry(action="update", time_entry_id=1, hours=3.0)
```

**Notes:**
- Both actions are write operations and respect `REDMINE_MCP_READ_ONLY`.
- For bulk imports of multiple entries (timesheets, weekly reports), prefer `import_time_entries` over calling `manage_time_entry(action="create")` in a loop.
- Some Redmine versions reject `user_id` when the authenticated admin is not a project member (Redmine defects #31587, #32774). The workaround is to add the admin as a project member.

---

### `list_time_entry_activities`

List available time entry activity types from Redmine.

Use this tool to discover valid `activity_id` values before calling `manage_time_entry`.

When logging time against a specific project, always call with `project_id` first — project-specific activity IDs differ from global ones and using the wrong ID causes `"Activity is not included in the list"` errors.

**Parameters:**
- `project_id` (string or integer, optional): Project identifier. When provided, returns project-specific activities via `GET /projects/:id.json?include=time_entry_activities` (Redmine 3.4.0+).

**Returns:**
- Without `project_id`: list of activity dicts with `id`, `name`, `active`, `is_default`
- With `project_id`: dict with `project_id` and `activities` (same structure). If the project has no custom activities, `activities` is empty and a `note` field advises falling back to the global list.

**Example (global):**
```json
[
  {"id": 4, "name": "Development", "active": true, "is_default": false},
  {"id": 5, "name": "Design", "active": true, "is_default": false},
  {"id": 6, "name": "Testing", "active": true, "is_default": false}
]
```

**Example (project-scoped):**
```json
{
  "project_id": "my-project",
  "activities": [
    {"id": 9, "name": "Development", "active": true, "is_default": false}
  ]
}
```

---

## Discovery / Enumeration Tools

These tools help LLMs discover valid IDs (trackers, statuses, priorities, users, saved queries) without guessing. Call these **before** create/update tools that require the corresponding ID.

### `list_redmine_trackers`

List all trackers (issue types like Bug, Feature, Support). Use to discover valid `tracker_id` values.

**Parameters:** None.

**Returns:** List of `{id, name, description}` dicts.

**Example:**
```json
[
  {"id": 1, "name": "Bug", "description": ""},
  {"id": 2, "name": "Feature", "description": "New feature requests"},
  {"id": 3, "name": "Support", "description": ""}
]
```

---

### `list_project_trackers`

List trackers enabled for a specific project. Use this instead of `list_redmine_trackers` when you need only the trackers applicable to a given project (project settings can restrict the instance-wide tracker list).

**Parameters:**
- `project_id` (integer or string, required): Project ID (numeric) or identifier (string)

**Returns:** List of `{id, name}` dicts for trackers enabled on the project.

**Example:**
```json
[
  {"id": 1, "name": "Bug"},
  {"id": 2, "name": "Feature"}
]
```

**Usage:**
```python
# Discover which trackers a project accepts before creating an issue
trackers = list_project_trackers(project_id=1)
# [{"id": 1, "name": "Bug"}, {"id": 2, "name": "Feature"}]

# Then create an issue with a valid tracker_id
create_redmine_issue(project_id=1, subject="...", fields={"tracker_id": 1})
```

**Notes:**
- Distinct from `list_redmine_trackers`, which returns all trackers configured instance-wide regardless of project membership. Use this tool when the project is known and you want to avoid passing a tracker ID that Redmine will reject.

---

### `list_redmine_issue_statuses`

List all issue statuses. Use to discover valid `status_id` values. `update_redmine_issue` also accepts a `status_name` field that internally resolves the ID.

**Parameters:** None.

**Returns:** List of `{id, name, is_closed}` dicts — `is_closed` flags statuses that count as "closed" for reporting purposes.

**Example:**
```json
[
  {"id": 1, "name": "New", "is_closed": false},
  {"id": 2, "name": "In Progress", "is_closed": false},
  {"id": 5, "name": "Closed", "is_closed": true}
]
```

---

### `list_redmine_issue_priorities`

List all priority levels. Use to discover valid `priority_id` values.

**Parameters:** None.

**Returns:** List of `{id, name, active, is_default}` dicts.

**Example:**
```json
[
  {"id": 1, "name": "Low", "active": true, "is_default": false},
  {"id": 2, "name": "Normal", "active": true, "is_default": true},
  {"id": 3, "name": "High", "active": true, "is_default": false}
]
```

---

### `list_redmine_users`

List Redmine users with optional filtering. **Requires admin permission** — non-admin users receive a 403 error. Use to discover user IDs for assignment, watchers, or time-entry authoring.

**Parameters:**
- `name` (string, optional): Case-insensitive substring filter (matches login, firstname, lastname, email).
- `group_id` (integer, optional): Filter users who belong to a specific group.
- `limit` (integer, optional): Maximum users to return (default 25, clamped to 1–100).
- `offset` (integer, optional): Pagination offset. Default 0.

**Returns:** List of `{id, login, firstname, lastname, mail, created_on}` dicts.

**Example:**
```python
list_redmine_users(name="alice")
# [{"id": 5, "login": "alice", "firstname": "Alice", "lastname": "A", ...}]
```

---

### `get_current_user`

Retrieve the currently authenticated user's profile. Resolves to `GET /users/current.json`, and works for any authenticated user (not admin-only) -- Redmine exempts the `show` action from its admin filter and resolves the `current` id behind a plain login check. Useful when a user asks the LLM to do something "for me" -- the LLM can call this to resolve the current user's ID.

With `include_memberships` it also answers "which projects am I a member of, and with which roles" in the same request. The alternative is `list_project_members` once per project.

**Parameters:**
- `include_memberships` (boolean, optional): Add `memberships` to the response. Default `false`. Costs no extra request -- the include rides the same call.

**Returns:** Dict with `id, login, firstname, lastname, mail, admin, created_on, last_login_on`. With `include_memberships`, also `memberships`: a list of `{id, project: {id, name}, roles: [{id, name}]}` entries. A role inherited from a group membership carries `inherited: true`; Redmine omits the key for a direct role, and so does this tool. Redmine limits the list to projects visible to the caller, which covers active and closed projects but not archived ones -- so an empty list means "holds none that are visible", not necessarily "holds none".

Groups are deliberately not offered as an include: Redmine gates that block on the caller being an admin, so a non-admin would get a success response with the key simply missing -- indistinguishable from "belongs to no groups".

**Example:**
```json
{
  "id": 5,
  "login": "alice",
  "firstname": "Alice",
  "lastname": "A",
  "mail": "alice@example.com",
  "admin": false,
  "created_on": "2025-01-15T10:00:00",
  "last_login_on": "2026-04-16T09:30:00"
}
```

**Example** (`include_memberships=True`):
```json
{
  "id": 5,
  "login": "alice",
  "admin": false,
  "memberships": [
    {
      "id": 12,
      "project": {"id": 1, "name": "Website"},
      "roles": [
        {"id": 3, "name": "Developer"},
        {"id": 4, "name": "Manager", "inherited": true}
      ]
    }
  ]
}
```

---

### `list_redmine_queries`

List all saved custom queries (saved issue filters) visible to the current user. Once discovered, the `id` can be passed as a `query_id` filter to `list_redmine_issues` to run the saved query.

**Parameters:** None.

**Returns:** List of `{id, name, is_public, project_id}` dicts. `project_id` is `null` for cross-project queries.

**Example:**
```json
[
  {"id": 1, "name": "Open bugs", "is_public": true, "project_id": 10},
  {"id": 2, "name": "My tasks", "is_public": false, "project_id": null}
]
```

**Notes:**
- **Read-only tool.** Redmine's REST API does not support creating, updating, or deleting saved queries — they can only be managed via the web UI.

---

### `import_time_entries`

Bulk-import multiple time entries via sequential API calls. Redmine has no native bulk-import endpoint, so each entry is POSTed individually. Per-entry errors are captured so a partial import still yields useful feedback.

**Parameters:**
- `entries` (array of objects, required): List of time entry dicts. Each entry accepts: `hours` (required), plus at least one of `project_id`/`issue_id`. Optional: `user_id` (log on behalf of a teammate), `activity_id`, `comments`, `spent_on`. Capped at 500 entries per call -- split larger imports into multiple invocations. (The JSON-string variant was dropped in #114; passing a string is rejected at the FastMCP boundary with the `INVALID_ARGUMENTS` envelope.)
- `stop_on_error` (boolean, optional): Abort on the first error. Default: `false` (continue past errors).

**Returns:** Dictionary with:
- `total` (integer): total entries attempted
- `succeeded` (integer): count of successful entries
- `failed` (integer): count of failed entries
- `created` (array): successfully-created time entry dicts
- `errors` (array): `{index, entry, error}` for each failed entry

**Example:**
```python
import_time_entries([
    {"hours": 2.0, "issue_id": 123, "comments": "Bug fix"},
    {"hours": 1.5, "project_id": "web", "activity_id": 9, "user_id": 7},
    {"hours": 3.0, "issue_id": 456},
])
# Returns:
# {
#   "total": 3,
#   "succeeded": 3,
#   "failed": 0,
#   "created": [...],
#   "errors": []
# }
```

**Partial failure example:**
```python
# One entry has invalid activity_id -> continues past it
import_time_entries([
    {"hours": 1.0, "issue_id": 1},
    {"hours": 2.0, "issue_id": 2, "activity_id": 999},  # bogus
    {"hours": 3.0, "issue_id": 3},
])
# Returns:
# {
#   "total": 3, "succeeded": 2, "failed": 1,
#   "created": [<entry 1>, <entry 3>],
#   "errors": [{"index": 1, "entry": {...}, "error": "Activity is invalid"}]
# }
```

**Notes:**
- Unknown fields in each entry are silently filtered out (whitelist: `hours`, `user_id`, `project_id`, `issue_id`, `activity_id`, `comments`, `spent_on`).
- Respects `REDMINE_MCP_READ_ONLY`.

---

## Search & Wiki

### `search_entire_redmine`

Search across issues and wiki pages in the Redmine instance. Requires Redmine 3.3.0 or higher.

**Parameters:**
- `query` (string, required): Text to search for
- `resources` (list, optional): Filter by resource types. Allowed: `["issues", "wiki_pages"]`. Default: both types
- `limit` (integer, optional): Maximum results to return (max 100). Default: 100
- `offset` (integer, optional): Pagination offset. Default: 0

**Returns:**
```json
{
    "results": [
        {
            "id": 123,
            "type": "issues",
            "title": "Bug in login page",
            "project": "Web App",
            "status": "Open",
            "updated_on": "2025-01-15T10:00:00Z",
            "excerpt": "First 200 characters of description..."
        },
        {
            "id": null,
            "type": "wiki_pages",
            "title": "Installation Guide",
            "project": "Documentation",
            "status": null,
            "updated_on": "2025-01-10T14:30:00Z",
            "excerpt": "First 200 characters of wiki text..."
        }
    ],
    "results_by_type": {
        "issues": 1,
        "wiki_pages": 1
    },
    "total_count": 2,
    "query": "installation"
}
```

**Example:**
```python
# Search all resource types
search_entire_redmine(query="installation guide")

# Search only wiki pages
search_entire_redmine(query="setup", resources=["wiki_pages"])

# With pagination
search_entire_redmine(query="bug", limit=25, offset=0)
```

**Notes:**
- Requires Redmine 3.3.0+ for search API support
- v1.4 scope limitation: Only `issues` and `wiki_pages` supported
- Invalid resource types are silently filtered out
- Search is case-sensitive/insensitive based on Redmine server DB config

---

### `manage_redmine_wiki_page`

List, get, create, update, delete, or rename a Redmine wiki page. Replaces `list_wiki_pages`, `get_redmine_wiki_page`, `create_redmine_wiki_page`, `update_redmine_wiki_page`, `delete_redmine_wiki_page`, and `rename_wiki_page`.

**Parameters:**
- `action` (string, required): Allowed: `list`, `get`, `create`, `update`, `delete`, `rename`
- `project_id` (integer or string, required): Project identifier (numeric ID or short name)
- `wiki_page_title` (string): Wiki page title. Required for all actions except `list`
- `version` (integer, optional): Specific version number for `get` (default: latest)
- `include_attachments` (boolean, optional): Include attachment metadata in `get` response. Default: `true`
- `text` (string): Page content. Required for `create`. Required for `update` unless `uploads` is provided, in which case the server reuses the page's current text
- `comments` (string, optional): Change log comment for `create` and `update`
- `parent_title` (string, optional): Title of the page this page sits under, for `create` and `update`. Omit it and an existing parent is left untouched; pass a title to file the page under it; pass `""` to move the page back to the wiki root. The parent must already exist in the same project -- Redmine rejects an unknown parent with a 422 that carries no error text, so the tool substitutes a message naming `parent_title` as the likely cause. `rename` keeps the current parent on its own; reparent with `update`
- `new_title` (string): New title for `rename` (must differ from `wiki_page_title`)
- `redirect_existing_links` (boolean, optional): When `true` (default), `rename` creates a `WikiRedirect` from the old title to the new title
- `uploads` (list, optional): Files to attach to the page on `create` and `update`. Requires the `edit_wiki_pages` permission on the project. Maximum 10 items. Each item is an object with:
  - Exactly ONE source key:
    - `upload_id` (string): A file staged with `create_upload_ticket`, when it is listed: then the way to send a file that lives on the caller's own machine. The caller POSTs the bytes to the ticket's `upload_url` in one request, so they go from disk to the server directly and are never written into a tool argument. Filename defaults to the one the ticket was created with. Only the caller who created the ticket can name it here; to anyone else it reads as an unknown id.
    - `source_url` (string): HTTP(S) URL the server fetches. Filename is derived from the URL or `Content-Disposition` if omitted.
    - `content_base64` (string): Raw file bytes encoded as base64. `filename` is required when using this source. For small content the caller **generated**, not for a file on disk: the payload is written out character by character by the model and a long one does not reliably survive that. Pass `sha256` with it.
    - `file_path` (string): Absolute path to a file already on the server. Must be inside `ATTACHMENTS_DIR` or a directory listed in `REDMINE_MCP_UPLOAD_FILE_ROOTS`. Filename is derived from the path if omitted. The path is resolved on the server's own filesystem, so it reaches the caller's own files only where the server runs on the caller's machine; against a server on a different host it cannot, whatever the roots are set to.
  - `filename` (string, optional): Name the attachment will have in Redmine. Required for `content_base64`; derived for other sources when omitted.
  - `sha256` (string, optional) / `size_bytes` (integer, optional): what the caller meant to send. Checked after the content is resolved and before anything reaches Redmine; a mismatch refuses the whole call. Worth passing with `content_base64`, whose payload is written out by the model and can arrive mangled.
  - `content_type` (string, optional): MIME type override (e.g. `"application/xml"`).
  - `description` (string, optional): Human-readable description for the attachment.
- `expected_version` (integer, optional): The `version` the page had when the caller read it, for an `update` that changes the text. Redmine answers a stale one with an edit conflict, where the write would otherwise overwrite the other edit silently. Pass it whenever the new text was derived from a page read earlier. With `text_edits` a page that has moved on is refused before anything is sent. Ignored on an attachment-only `update` and by the other actions: Redmine checks the version only when the text changes, and an attachment-only `update` and a `rename` already send the version they read along with the text they echo back.
- `text_edits` (list, optional): Change part of a long page in place, for `update`: `{"find": ..., "replace": ...}` pairs applied in order on the server. **Prefer this to `text` for a long page**, which would otherwise be written out in full into the tool argument. Each `find` must occur exactly once in the page as it stands after the preceding edits; zero matches or several refuse the whole call and change nothing. Line endings are normalized for matching and the page's own convention is restored on the way out. The write carries the version that was patched, so an edit landing in between is an edit conflict. Mutually exclusive with `text` and `text_upload_id`.
- `text_upload_id` (string, optional): Take the whole page from a file staged with [`create_upload_ticket`](#create_upload_ticket), decoded as UTF-8, for `create` and `update`. For a long page that really is all new, when `create_upload_ticket` is listed. Mutually exclusive with `text` and `text_edits`.

**Returns:**
- `list`: array of page metadata dicts (`title`, `version`, `parent_title` if present, `created_on`, `updated_on`) — no body text
- `get`/`create`/`update`: full wiki page dict (`title`, `text`, `version`, `created_on`, `updated_on`, `author`, `project`, `parent_title`, `attachments` when applicable). `project` is only returned by Redmine 7.0+; earlier versions omit the key. `parent_title` is a plain string and is present only when the page has a parent, matching the key `list` already returns; a page at the wiki root omits it
- `create`/`update` with `text_edits` or `text_upload_id`: the same dict with `text_length` in place of `text`, since echoing the page back would put it in the conversation after all
- `delete`: `{"success": true, "title": ..., "message": ...}`
- `rename`: `{"success": true, ...}` plus the renamed page's metadata
- Error: `{"error": "..."}`

**Attachment-only updates:** Redmine rejects a wiki update with a blank body (`422 Text field cannot be blank`), so when `uploads` is given without `text` the server re-reads the page and sends its current text back unchanged. The body is never routed through the model, and because the text is identical Redmine does not create a new revision. The request carries the version read during that fetch, so a concurrent edit returns an edit-conflict error rather than silently reverting the other author's work.

**Examples:**

```python
# List all wiki pages in a project (metadata only)
manage_redmine_wiki_page(action="list", project_id="my-project")

# Get the latest version of a page (with attachments by default)
manage_redmine_wiki_page(action="get", project_id="my-project", wiki_page_title="Installation_Guide")

# Get a specific version, no attachments
manage_redmine_wiki_page(
    action="get",
    project_id=123,
    wiki_page_title="Installation_Guide",
    version=3,
    include_attachments=False,
)

# Create a new page
manage_redmine_wiki_page(
    action="create",
    project_id="my-project",
    wiki_page_title="Getting_Started",
    text="# Getting Started\n\nWelcome to the project!",
    comments="Initial creation",
)

# Create a page underneath another page
manage_redmine_wiki_page(
    action="create",
    project_id="my-project",
    wiki_page_title="Examples_REST_API",
    text="See the parent page for the index.",
    parent_title="Examples",
)

# Move an existing page under a parent, then back to the wiki root
manage_redmine_wiki_page(
    action="update",
    project_id="my-project",
    wiki_page_title="Examples_REST_API",
    text="See the parent page for the index.",
    parent_title="Examples",
)
manage_redmine_wiki_page(
    action="update",
    project_id="my-project",
    wiki_page_title="Examples_REST_API",
    text="See the parent page for the index.",
    parent_title="",
)

# Update an existing page
manage_redmine_wiki_page(
    action="update",
    project_id="my-project",
    wiki_page_title="Installation_Guide",
    text="# Installation\n\nUpdated steps...",
    comments="Refreshed for 2026",
)

# Delete a page
manage_redmine_wiki_page(action="delete", project_id="my-project", wiki_page_title="Obsolete_Page")

# Rename a page (default: leaves a WikiRedirect)
manage_redmine_wiki_page(
    action="rename",
    project_id="my-project",
    wiki_page_title="Old_Title",
    new_title="New_Title",
)

# Attach a diagram and reference it with the draw.io macro in one call.
# The macro accepts png, svg, xml, and drawio attachments.
manage_redmine_wiki_page(
    action="update",
    project_id="my-project",
    wiki_page_title="Architecture",
    text="# Architecture\n\n{{drawio_attach(diagram.drawio)}}\n",
    uploads=[{"file_path": "/srv/attachments/diagram.drawio"}],
)
```

Note that the `redmine_drawio` plugin creates a new attachment every time a diagram is saved rather than replacing the previous one, so diagram attachments accumulate on the page and stale ones have to be deleted manually.

```python
# Attach a file without touching the page body.
manage_redmine_wiki_page(
    action="update",
    project_id="my-project",
    wiki_page_title="Architecture",
    uploads=[{"source_url": "https://example.com/spec.pdf"}],
)
```

**Notes:**
- `list` and `get` are allowed in read-only mode; `create`, `update`, `delete`, and `rename` are blocked when `REDMINE_MCP_READ_ONLY=true`. `delete` alone is also blocked when `REDMINE_MCP_DISABLE_DELETE=true`.
- Wiki page titles typically use underscores instead of spaces.
- Content format depends on the Redmine server's Text formatting setting (Textile, Markdown, CommonMark or none). The tool's description states which syntax this server renders; `get_mcp_server_info` returns it as `text_formatting`. See `REDMINE_TEXT_FORMATTING`.
- Use `get_redmine_attachment` to download wiki attachments.
- `rename` requires the `rename_wiki_pages` permission. If the API user lacks it, Redmine **silently drops the title change** (the body still updates). The tool re-fetches the page at `new_title` after the update and returns an explicit error if the new title is unreachable.
- The `rename` action implements `PUT /projects/{id}/wiki/{old_title}.json` and fetches the existing text automatically since Redmine requires `text` on every wiki update.

---

## News

Project announcements: release notes, maintenance windows, rollout notices.
Reading has been in the REST API since Redmine 1.1; creating, updating and
deleting arrived in 4.1, so `manage_redmine_news` and `delete_redmine_news`
answer with an error on a server without them rather than appearing to work.

Three properties of this API are worth knowing, because each is a place
where a call can look successful, or fail for the wrong stated reason:

- **Every write comes back without a body.** Redmine answers create, update
  and delete with 204. python-redmine compensates on create by re-reading
  `news.filter(**self.params)[0]`; those params carry the posted
  `project_id`, so the read-back is scoped to that project and the remaining
  race is someone else posting to the *same* project in the same instant.
  Narrow, but real, so the read-back is verified against the title that was
  sent; when it cannot be confirmed the tool returns `confirmed: false` with
  a `CREATE_UNCONFIRMED` code and the values it sent, instead of a
  neighbour's record with a plausible id.
- **A 403 can mean the news module is off, or just a missing permission.**
  Redmine checks the module before it checks any permission, so a module-less
  project refuses an administrator too and reads like a missing right. The two
  look identical on the wire, so the tools read the project's modules back and
  return `NEWS_MODULE_DISABLED` only when the module really is off, pointing
  at `get_project_modules`; an ordinary denial keeps the plain permission
  error. This applies to the reads as well -- `list_redmine_news` with a
  `project_id` hits the same gate. Where the project cannot be determined,
  as on a `get_redmine_news` whose item is itself refused, nothing is
  claimed.
- **A 404 on create can mean the endpoint is missing, not the project.**
  `News.redmine_version` is `(1, 1, 0)` for the whole resource, so
  python-redmine raises no version error of its own. When the create 404s but
  the project still reads back, the tools return `NEWS_WRITE_UNSUPPORTED`
  rather than letting the caller hunt for a project that is right there. The
  message names the endpoint, not a version: core Redmine has routed create,
  update and delete since 4.0 and accepted API auth on them since 4.1, so a
  404 here says something about the distribution.

The list endpoint takes `project_id` as a query parameter rather than in the
path, because python-redmine's `News.query_filter` is `/news.json` with no
placeholder. Redmine narrows on it either way, and answers 404 for a project
that does not exist -- which `list_redmine_news` reports as `NOT_FOUND`.

### list_redmine_news

Lists news, newest first, across every visible project or narrowed to one.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `project_id` | int \| str \| null | `null` | Restrict to one project (numeric id or identifier) |
| `limit` | int | `25` | Maximum items, 1-100 |
| `offset` | int | `0` | Items to skip |

Returns a list of `{id, project, author, title, summary, description,
created_on}`. Comments and attachments are not included -- the list endpoint
does not serve them; use `get_redmine_news` for one item's full context.

Requires the `view_news` permission.

### get_redmine_news

Reads one news item together with its discussion.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `news_id` | int | required | The news item |
| `include_comments` | bool | `true` | Include the comment thread |
| `include_attachments` | bool | `true` | Include attachment metadata |

Both includes default to on: a news item without its comments is usually
just three fields, and the discussion is where the follow-up lives. `comments`
and `attachments` appear only when requested *and* non-empty. An unknown id
returns `code: NOT_FOUND`.

Requires the `view_news` permission.

### manage_redmine_news

Creates or updates a news item. Needs a Redmine that exposes the news
write endpoint, as core Redmine has since 4.1.

| Parameter | Type | Description |
|---|---|---|
| `action` | `"create"` \| `"update"` | required |
| `project_id` | int \| str | Required for `create`; news cannot move between projects, so `update` ignores it |
| `news_id` | int | Required for `update` |
| `title` | str | Required for `create`, optional for `update` (cannot be blank) |
| `summary` | str | One-line teaser. Optional; an empty string clears it on `update` |
| `description` | str | The body. Required for `create`, optional for `update` (cannot be blank) |

Redmine validates the presence of both `title` and `description`, so a
create missing either is refused here with the field named, rather than
passed on for a 422.

Requires the `manage_news` permission -- Redmine has no finer split for
news, so create and update carry the same one. Blocked in read-only mode.

### delete_redmine_news

Hard-deletes a news item, and its comments and attachments with it.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `news_id` | int | required | The news item |
| `confirm_delete` | bool | `false` | Must be `true` to actually delete |

Without `confirm_delete` the tool refuses and returns
`code: CONFIRMATION_REQUIRED` with an `impact` preview naming the title and
counting the comments and attachments that would go with it. This mirrors
`delete_redmine_issue` and `delete_file`.

Redmine has no endpoint for adding a comment to a news item, so the comments
in `get_redmine_news` are read-only.

Being its own tool rather than an action of `manage_redmine_news` is
deliberate: a deployment restricting the exposed tools (see
[Tool Allow List](#tool-allow-list)) can then offer announcements without
offering their destruction, which the actions inside a `manage_X` tool
cannot express.

Requires the `manage_news` permission. Blocked in read-only mode.

## File Operations

### `list_files`

List all files uploaded to a Redmine project's **Files** section (not issue attachments).

**Parameters:**
- `project_id` (integer or string, required): Project identifier.

**Returns:** List of file metadata dictionaries (`id`, `filename`, `filesize`, `content_type`, `description`, `content_url`, `digest`, `downloads`, `author`, `version`, `created_on`).

**Example:**
```json
[
    {
        "id": 42,
        "filename": "spec.pdf",
        "filesize": 125678,
        "content_type": "application/pdf",
        "description": "Design spec v2",
        "content_url": "https://redmine.example.com/attachments/download/42/spec.pdf",
        "author": {"id": 5, "name": "Alice"},
        "version": {"id": 3, "name": "Release 1.0"},
        "created_on": "2026-04-10T10:30:00"
    }
]
```

**Notes:**
- Lists files from Redmine's core "Files" module (enabled per project via Settings > Modules > Files).
- Does NOT list issue attachments — use `get_redmine_issue` with `include_attachments=True` for those.
- Does NOT list DMSF documents (separate module, not covered by this tool).

---

### `create_upload_ticket`

Reserve a slot for a file on the caller's own machine and return the URL to send it to. This is the only upload route whose bytes do not pass through the model: there is no way to pipe a file into a tool argument, so a `content_base64` payload is written out character by character and a long one does not reliably survive that.

**Parameters:**
- `filename` (string, optional): Name the attachment should get. Overridable later, but passing it now keeps the staged file recognisable.
- `content_type` (string, optional): MIME type recorded with the staged file.

**Listed only when the server has an HTTP address** a caller can send the file to: a non-empty `PUBLIC_HOST`, or a routable `SERVER_HOST`. Over stdio (any stdio start, with or without `REDMINE_MCP_TRANSPORT=stdio`) or over HTTP without such an address, the tool is not in `tools/list`; a server on the caller's machine reads local files through `file_path` instead.

**Returns:** `{upload_url, upload_id, ticket, filename, expires_at, max_bytes}`, or `{"error": ...}` for a direct caller when the server has no publicly reachable address (any stdio start, or neither a non-empty `PUBLIC_HOST` nor a routable `SERVER_HOST`) and therefore no URL to hand out, or when it cannot identify the caller to bind the slot to (see the notes below).

**Flow:**
1. Call `create_upload_ticket`.
2. Send the file to `upload_url` in one HTTP request, ticket in the `X-Upload-Ticket` header, the raw file as the body. The response carries `upload_id`, `size` and `sha256`. Multipart is deliberately not accepted — Starlette's `request.form()` buffers the whole body before its size can be checked, so the cap would not hold.
3. Name that `upload_id` as the content source — in `uploads` on `create_redmine_issue`, `update_redmine_issue` or `manage_redmine_wiki_page`, or on `upload_file`. A staged file can also *be* a long text field rather than an attachment: `description_upload_id` on `create_redmine_issue` and `update_redmine_issue`, `notes_upload_id` on `manage_issue_note`, and `text_upload_id` on `manage_redmine_wiki_page`.

```bash
curl -sS -H "X-Upload-Ticket: $TICKET" --data-binary @mockup.png "$UPLOAD_URL"
```

**Notes:**
- The ticket is good for **one** upload, for `REDMINE_MCP_UPLOAD_TICKET_MINUTES` (default 15), up to `max_bytes` (`REDMINE_MCP_UPLOAD_MAX_BYTES`, default 50 MiB). It authorises nothing else, which is why it can be handed to a model at all.
- A reused or expired ticket is refused with 410; an unknown id or a wrong ticket with 404, deliberately indistinguishable so the endpoint cannot be used to probe which ids exist.
- The staged file is swept on the same expiry as a downloaded attachment, so a failed attach can be retried without sending the file again.
- The slot is bound to the caller who created the ticket, and only that caller can name its `upload_id` in a tool afterwards. Anyone else is answered exactly as for an id that was never issued ("No staged upload ..."), before any check that would say whether the slot was filled or has expired, so the binding cannot be used to probe ids either. This matters because the `upload_id` is the path of the `upload_url` and so ends up in proxy access logs. The caller is identified by the Redmine user bound to the session in `api-key-login`, by the token's `sub` in `oauth` and `oauth-proxy` (or, when the introspection response carries none, by one `GET /users/current.json` per ticket and per staged read; see [OAuth setup](oauth-setup.md#2c-optional-name-the-user-in-the-introspection-response)), and by a SHA-256 digest of the `X-Redmine-API-Key` in `legacy-per-user`. In `legacy` mode every caller is the one configured account, so slots are not bound. In every other mode a ticket whose caller cannot be identified — say the `/users/current.json` lookup fails — is refused with an error rather than created unbound, since an unbound slot is one anyone could read. The error says what to do for the mode: in `oauth` and `oauth-proxy` try again, and if it persists check that the token can read `GET /users/current.json`; in `api-key-login` reconnect to sign in again; in `legacy-per-user` send a valid key in the `X-Redmine-API-Key` header over TLS.
- A staged file is reachable only through its `upload_id`. `ATTACHMENTS_DIR` is a `file_path` root because downloaded attachments land there, but a staged upload's own files in it (its bytes, its `metadata.json` record, and any `.tmp` file) and the per-id directories answer `file_path` exactly as a missing file does, so a path is neither a way around the binding nor a way to tell which ids exist.
- `POST /uploads/{upload_id}` is guarded by the ticket alone, not by the MCP session's auth — the same capability model `/files/{file_id}` uses for downloads. That is deliberate: the bytes are often sent by a different process than the one that asked for the ticket, such as a shell command, and the ticket already limits that request to one upload of a bounded size. Reading the file back is what is bound to the caller.

---

### `upload_file`

Upload a file to a Redmine project's Files section. Uses Redmine's standard two-step upload (`POST /uploads.json` for the token, then `POST /projects/{id}/files.json`).

This is the project's document store, not an attachment on something. To attach a file to an issue, pass `uploads` to `create_redmine_issue` or `update_redmine_issue`; to a wiki page, pass `uploads` to `manage_redmine_wiki_page`. All three take the same content sources as this tool.

**Provide exactly ONE of `upload_id`, `source_url`, `content_base64`, or `file_path`:**
- `upload_id` (string): a file staged with `create_upload_ticket`, when it is listed: then the way to send a file that lives on the caller's own machine; the bytes never enter a tool argument. Only the caller who created the ticket can name it.
- `source_url` (string): the server downloads from an HTTP(S) URL. Preferred whenever the file is already reachable at one, including chaining from another MCP tool that returns a download URL, since it spares the caller the bytes entirely. An operator can limit the hosts it reaches with `REDMINE_MCP_FETCH_ALLOWED_HOSTS` (exact hostnames, checked on every redirect hop) or turn it off with `none`; a refused host returns an error naming the setting.
- `content_base64` (string) — raw file bytes encoded as base64. For content the caller **generated** and that is small: a short CSV, an SVG, a note. Not for a file on disk — the payload is written out by the model itself. Pass `sha256` with it.
- `file_path` (string): a path read on **this server's own** filesystem, inside `ATTACHMENTS_DIR` or a directory listed in `REDMINE_MCP_UPLOAD_FILE_ROOTS`. Filename is derived from the path if `filename` is omitted. It reaches the caller's own files only where the server runs on the caller's machine; against a server on a different host a caller-side path cannot be read, whatever the roots are set to.

`sha256` and `size_bytes` are optional on any source and verified after the content is resolved, before anything reaches Redmine.

**Parameters:**
- `project_id` (integer or string, required): Project identifier.
- `filename` (string, optional): Name the file should have in Redmine.
  - Required when using `content_base64`.
  - Optional with `source_url` or `file_path`, inferred from the URL path, `Content-Disposition` header, or file path if omitted, but always prefer passing an explicit filename.
- `source_url` (string, conditional): HTTP(S) URL to download from.
- `content_base64` (string, conditional): File content as base64.
- `file_path` (string, conditional): Path to a file on **this server's** filesystem, restricted to `ATTACHMENTS_DIR` and directories in `REDMINE_MCP_UPLOAD_FILE_ROOTS`. A caller-side path is unreachable when the server runs on a different host, whatever the roots are set to.
- `description` (string, optional): Human-readable description.
- `version_id` (integer, optional): Version/release ID to attach the file to (use `list_redmine_versions` to discover valid IDs).

**Returns:** Dictionary containing the uploaded file's metadata, or `{"error": "..."}` on failure.

**Size limit:** 50 MiB per file. Larger files should be uploaded via Redmine's web UI.

**Examples:**
```python
# From a URL (chained from another MCP tool)
upload_file(
    project_id="web",
    source_url="https://files.example.com/reports/abc-123",
    filename="report.pdf",
    description="Q2 report"
)

# From base64 content
import base64
content = base64.b64encode(b"Hello world").decode("ascii")
upload_file(
    project_id="web",
    filename="hello.txt",
    content_base64=content
)

# From a server-side file (must be in ATTACHMENTS_DIR or REDMINE_MCP_UPLOAD_FILE_ROOTS)
upload_file(
    project_id="web",
    file_path="/app/attachments/export.csv",
    description="Latest data export"
)
```

**URL fetch details:**
- Only `http://` and `https://` schemes are supported.
- Follows redirects automatically.
- 30-second timeout on the download.
- Streams the response and aborts early if the size exceeds 50 MiB.

**Notes:**
- Respects `REDMINE_MCP_READ_ONLY`.
- After successful upload, the tool re-fetches full metadata (filename, size, author, etc.) via `GET /attachments/{id}.json`, since Redmine returns HTTP 204 on create with no body.
- `file_path` access is restricted by the server to prevent path traversal. Only paths inside `ATTACHMENTS_DIR` or explicitly allowed directories (`REDMINE_MCP_UPLOAD_FILE_ROOTS`) are permitted. Inside `ATTACHMENTS_DIR`, only downloaded attachments are; a file staged with `create_upload_ticket` and the server's records read as missing, and a staged file is attached through its `upload_id`.

---

### `delete_file`

Delete a file from a Redmine project. Uses `DELETE /attachments/{id}.json` since files are stored as attachments in Redmine.

**Parameters:**
- `file_id` (integer, required): ID of the attachment to delete (from `list_files`).
- `confirm_delete_any_attachment` (boolean, optional): Bypass the project-scope check to delete issue/wiki/news attachments. Default: `false`.

**Returns:** `{"success": true, "deleted_file_id": <id>}` on success.

**Notes:**
- Redmine's `DELETE /attachments/{id}.json` removes ANY attachment, not just project files. To prevent accidental deletion of issue attachments, `delete_file` first fetches the target and checks its `container_type`. If it's not `Project` (e.g., it's an `Issue` or `WikiPage` attachment), the tool refuses and tells the caller how to bypass.
- To intentionally delete an issue/wiki/news attachment via this tool, pass `confirm_delete_any_attachment=True`.
- Respects `REDMINE_MCP_READ_ONLY` and `REDMINE_MCP_DISABLE_DELETE`.

---

### `get_redmine_attachment`

Download a Redmine attachment and return a usable reference to it. Works in both HTTP and stdio deployments without any configuration from the caller.

**Parameters:**
- `attachment_id` (integer, required): The ID of the attachment to retrieve

**Returns (HTTP mode** — any explicit `PUBLIC_HOST`, or a non-loopback `SERVER_HOST`):
```json
{
    "uri": "http://my-server.example.com:8000/files/12345678-1234-5678-9abc-123456789012",
    "uri_type": "http",
    "filename": "document.pdf",
    "content_type": "application/pdf",
    "size": 1024,
    "expires_at": "2026-05-09T14:00:00Z",
    "attachment_id": 456
}
```

**Returns (stdio mode:** any stdio start, or neither a non-empty `PUBLIC_HOST` nor a non-loopback `SERVER_HOST` set):
```json
{
    "file_path": "/absolute/local/path/uuid/document.pdf",
    "uri_type": "file",
    "filename": "document.pdf",
    "content_type": "application/pdf",
    "size": 1024,
    "expires_at": "2026-05-09T14:00:00Z",
    "attachment_id": 456
}
```

Callers distinguish the two shapes via `uri_type`: `"http"` or `"file"`. Per the #109 wrap policy, `filename` is structured metadata and is returned verbatim (not wrapped in `<insecure-content>` tags).

**Mode detection (post-#105):**
- **Any stdio start** (`REDMINE_MCP_TRANSPORT=stdio`, or a run that chose stdio itself, such as a bare `mcp.run()`) always selects stdio mode, even with `PUBLIC_HOST` set: no HTTP server is running to serve the URL.
- A **non-empty `PUBLIC_HOST`** (any value, including `localhost` / `127.0.0.1`; surrounding spaces are stripped, and an empty value counts as unset) selects HTTP mode. This is the correct behavior for Docker port-forwarded deployments where `localhost` on the host actually does reach the container's HTTP server.
- Otherwise, `SERVER_HOST` is consulted; non-loopback values promote to HTTP mode. Loopback values (`localhost`, `127.0.0.1`, `0.0.0.0`) keep stdio mode because `SERVER_HOST` is the bind address and `0.0.0.0` is not a reachable URL host.
- Otherwise stdio mode is used and `file_path` is returned.
- Port is resolved via `PUBLIC_PORT` → `SERVER_PORT` → `8000`.
- Scheme (#252): `PUBLIC_SCHEME` when set; otherwise `https` is derived from `PUBLIC_PORT=443`, else `http`. The port is omitted from the URL when it is the scheme's default (80 for http, 443 for https), so TLS-terminating reverse proxies get `https://host/files/...` instead of the unusable `http://host:443/files/...`.

**Errors:** `ATTACHMENT_UNAVAILABLE` when Redmine answers 404: the attachment does not exist, the caller may not view it, or its file is missing on the Redmine server.

**Note (#110):** this tool returns its own MCP-proxy URL (HTTP mode) or local file path (stdio), so it is NOT affected by `REDMINE_PUBLIC_URL`. That env var rewrites `content_url` values returned by other tools (`get_redmine_issue.attachments[*].content_url`, `list_files`, etc.) from the internal Redmine origin to the configured public origin — see [`get_redmine_issue`](#get_redmine_issue).

**Security features:**
- Downloads capped at `ATTACHMENT_MAX_DOWNLOAD_BYTES` (default 200 MB). Exceeding the cap aborts the download and deletes the partial file.
- Streaming download with byte counter — cap is enforced even when Redmine's reported file size is missing or understated.
- Filename sanitized to basename before writing to disk (path traversal protection).
- UUID-based storage directories prevent filename collisions and enumeration.
- `file_path` is always an absolute path (resolved via `Path.resolve()`).
- Files are cleaned up automatically by the background cleanup manager on the same schedule as other attachments.

**Examples:**
```python
# stdio mode (no PUBLIC_HOST set) -- pass file_path to another tool
result = get_redmine_attachment(attachment_id=456)
if result["uri_type"] == "file":
    # Pass directly to Claude Code's Read tool or pdf-mcp
    content = read_file(result["file_path"])
else:
    download_url = result["uri"]

# HTTP mode -- uri is a time-limited HTTP URL
result = get_redmine_attachment(attachment_id=456)
if result["uri_type"] == "http":
    print(f"Download from: {result['uri']}")
    print(f"Expires at: {result['expires_at']}")
```

---

---

### `cleanup_attachment_files`

**Operator tool, gated by `REDMINE_MCP_EXPOSE_ADMIN_TOOLS=true` (#115).** Not registered on the default MCP surface — the background cleanup task already runs on the `CLEANUP_INTERVAL_MINUTES` schedule (default 10 min), so an LLM agent should almost never need to invoke this directly. Operators driving cleanup through the MCP surface set the flag to opt in; the underlying background cleanup runs regardless.

Removes expired attachment files and provides cleanup statistics.

**Parameters:** None

**Returns:** Cleanup statistics:
- `cleaned_files`: Number of files removed
- `cleaned_bytes`: Total bytes cleaned up
- `cleaned_mb`: Total megabytes cleaned up (rounded)

**Example:**
```json
{
    "cleaned_files": 12,
    "cleaned_bytes": 15728640,
    "cleaned_mb": 15
}
```

**Note:** Automatic cleanup runs in the background based on server configuration. This tool allows manual cleanup on demand.

---

## Checklist Tools

These tools require the **RedmineUP Checklists Pro** plugin installed on your Redmine instance and `REDMINE_CHECKLISTS_ENABLED=true`.

### `get_checklist`

Retrieve all checklist items for a Redmine issue.

**Parameters:**

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `issue_id` | int | Yes | The ID of the issue whose checklist to retrieve |

**Returns:**

| Field | Type | Description |
|-------|------|-------------|
| `issue_id` | int | The issue ID |
| `total_count` | int | Number of checklist items |
| `items` | list | Array of checklist item objects |
| `items[].id` | int | Checklist item ID |
| `items[].subject` | string | Item text (wrapped in `<insecure-content>` tags) |
| `items[].is_done` | bool | Whether the item is completed |
| `items[].is_section` | bool | Whether the item is a section header (not a checkable item) |
| `items[].position` | int | Position/order of the item |
| `items[].created_at` | string | ISO timestamp of creation |
| `items[].updated_at` | string | ISO timestamp of last update |

**Error cases:**
- Plugin disabled: returns `{"error": "Checklist support is disabled. Set REDMINE_CHECKLISTS_ENABLED=true..."}`
- Invalid `issue_id`: returns `{"error": "issue_id must be a positive integer."}`
- Issue not found / permission denied: returns Redmine API error

---

### `update_checklist_item`

Update a checklist item's text, done state, or position. This is a **write operation** and is blocked in read-only mode.

**Parameters:**

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `checklist_item_id` | int | Yes | The ID of the checklist item to update |
| `subject` | string | No | New text for the checklist item |
| `is_done` | bool | No | New done state |
| `position` | int | No | New position/order |

At least one optional parameter must be provided.

**Returns:**

| Field | Type | Description |
|-------|------|-------------|
| `success` | bool | `true` on success |
| `checklist_item_id` | int | The updated item's ID |
| `updated_fields` | list | Names of fields that were updated |

**Error cases:**
- Read-only mode: returns read-only error
- Plugin disabled: returns plugin-disabled error
- No fields provided: returns `{"error": "No fields to update..."}`
- Invalid `is_done` type: returns `{"error": "is_done must be a boolean."}`
- Invalid `position`: returns `{"error": "position must be a positive integer."}`

---

### `create_checklist_item`

Add a new checklist item (or section header) to a Redmine issue's checklist. This is a **write operation** and is blocked in read-only mode. Requires the **RedmineUP Checklists Pro** plugin and `REDMINE_CHECKLISTS_ENABLED=true`.

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `issue_id` | int | Yes | — | The ID of the issue to add the checklist item to |
| `subject` | string | Yes | — | Text of the new checklist item or section header |
| `is_section` | bool | No | `false` | When `true`, creates a section header rather than a checkable item |
| `is_done` | bool | No | `false` | Initial done state for checkable items (ignored when `is_section=true`) |
| `position` | int | No | `null` | 1-based position in the checklist. Omit to append at the end |

**Returns:**

| Field | Type | Description |
|-------|------|-------------|
| `checklist_item_id` | int | ID of the newly created checklist item |
| `issue_id` | int | The issue ID |
| `subject` | string | Item text as stored |
| `is_done` | bool | Done state |
| `is_section` | bool | Whether the item is a section header |
| `position` | int or null | Position in the checklist |

**Error cases:**
- Read-only mode: returns read-only error
- Plugin disabled: returns `{"error": "Checklist support is disabled. Set REDMINE_CHECKLISTS_ENABLED=true..."}`
- Invalid `issue_id`: returns `{"error": "issue_id must be a positive integer."}`
- Blank `subject`: returns `{"error": "subject is required and cannot be blank."}`

**Examples:**
```python
# Append a checkable item
create_checklist_item(issue_id=123, subject="Write unit tests")

# Append a section header (organises items visually)
create_checklist_item(issue_id=123, subject="QA Phase", is_section=True)

# Insert a pre-completed item at position 2
create_checklist_item(issue_id=123, subject="Review spec", is_done=True, position=2)
```

---

## Gantt Chart

### `get_gantt_chart`

Retrieve project timeline (Gantt) data: issues with start/due dates, progress, dependencies, and milestones. **No plugin required** — uses core Redmine REST API (`GET /issues.json` with `include=relations` + `GET /projects/{id}/versions.json`).

Use cases: "What's the current timeline for project X?", "Which issues are overdue?", "Show me the dependency chain on this project". Returns structured data, not an image.

**Parameters:**

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `project_id` | int or string | Yes | – | Project identifier |
| `start_date_after` | string | No | – | `YYYY-MM-DD` filter (issues with `start_date >= this`) |
| `due_date_before` | string | No | – | `YYYY-MM-DD` filter (issues with `due_date <= this`) |
| `include_closed` | bool | No | `false` | Include closed issues. Default `false` keeps response size and pagination cost low on long-lived projects; set to `true` for full historical timelines. |
| `limit` | int | No | `250` | Max issues (1–500) |

**Returns:**

| Field | Type | Description |
|-------|------|-------------|
| `project_id` | int/str | Echo of input |
| `total_count` | int | Number of issues returned |
| `issues` | list | Each item has `id`, `subject`, `tracker`, `status`, `assigned_to`, `start_date`, `due_date`, `done_ratio`, `estimated_hours`, `parent_id`, `relations` (only `precedes`/`blocks`) |
| `versions` | list | Milestones: `id`, `name`, `due_date`, `status` |

**Note:** If the API user lacks permission to view versions, the `versions` list falls back to empty rather than failing the entire call.

**Performance:** Redmine paginates issues at 25 per HTTP call by default, so a `limit=500` request can trigger ~20 underlying API calls. Expect a few seconds of latency on large projects.

---

## Products (RedmineUP Products plugin)

These tools require the **RedmineUP Products** plugin. `manage_product` needs `REDMINE_PRODUCTS_ENABLED=true`; `manage_order` needs `REDMINE_ORDERS_ENABLED=true`.

### `manage_product`

List, get, create, or update RedmineUP products. Replaces `list_products`, `get_product`, `add_product`, and `edit_product`.

Requires the **RedmineUP Products** plugin and `REDMINE_PRODUCTS_ENABLED=true`.

**Parameters:**
- `action` (string, required): Allowed: `list`, `get`, `create`, `update`
- `project_id` (integer or string, optional): For `list`, filters products by project (omitted = all accessible). For `create`, optionally associates the new product with a project
- `limit` (integer, optional): For `list`, max results per call (default `100`). Redmine caps `limit` at 100 server-side; values above are clamped
- `product_id` (integer): Required for `get` and `update`
- `name` (string): Required for `create`
- `status_id` (integer, optional): For `create`. Must be `1` (Active, default) or `2` (Inactive)
- `description`, `code` (string, optional): For `create`
- `price` (float, optional): For `create`
- `currency` (string, optional): For `create` (e.g., `"USD"`)
- `category_id` (integer, optional): For `create`
- `tag_list` (string, optional): For `create`, comma-separated tags
- `custom_fields` (list, optional): For `create`, list of `{"id": N, "value": ...}` dicts
- `fields` (dict): For `update`, fields to update. Allowed keys: `name`, `description`, `price`, `currency`, `status_id`, `code`, `project_id`, `category_id`, `tag_list`, `custom_fields`. Unknown keys are silently filtered

**Returns:**
- `list`: array of product dicts, each with the keys `get` returns
- `get`/`create`: product dict with `id`, `name`, `description`, `code`, `price`, `currency`, `status_id`, `project`, `category`, `author`, `tags`, `custom_fields`, `created_on`, `updated_on`. `tags` is read from the plugin's `tag_list` and the timestamps from its `created_at` / `updated_at`. `custom_fields` is `[]` when the product has none
- `update`: `{"success": true, "product_id": N, "updated_fields": [...]}`
- Error: `{"error": "..."}`

**Examples:**

```python
# List products in a project
manage_product(action="list", project_id="catalog", limit=50)

# Fetch a specific product
manage_product(action="get", product_id=42)

# Create a new product
manage_product(
    action="create",
    name="Widget Pro",
    status_id=1,
    project_id="catalog",
    price=49.99,
    currency="USD",
    code="WP-001",
)

# Update a product's price
manage_product(action="update", product_id=42, fields={"price": 39.99})
```

**Notes:**
- `list` and `get` are allowed in read-only mode; `create` and `update` are blocked when `REDMINE_MCP_READ_ONLY=true`.
- The plugin does not expose a delete endpoint, so `manage_product` has no `delete` action.

---

### `manage_order`

List or read the orders of the RedmineUP Products plugin. Read-only: there is no write action.

Requires the **RedmineUP Products** plugin, `REDMINE_ORDERS_ENABLED=true`, and the `orders` project module enabled on the project. Orders have their own flag rather than riding `REDMINE_PRODUCTS_ENABLED` because the plugin declares them as a separate project module (`project_module :orders`, next to `:products`) with its own permissions, so a deployment may enable one without the other. In OAuth mode the token must carry `view_orders_list` for `list` and `view_orders` for `get`; enabling the flag advertises both as scopes, and the OAuth application has to grant them.

**Parameters:**
- `action` (string, required): Allowed: `list`, `get`
- `project_id` (integer or string, optional): For `list`, restrict to orders in this project and, under Redmine's default "Display subprojects issues on main projects by default" setting, its subprojects (omitted = every order the caller can see)
- `contact_id` (integer, optional): For `list`, only orders placed by this contact. Sent to Redmine as the `contact` filter, which is what `OrderQuery` calls it
- `status_id` (integer or string, optional): For `list`, filter by order status. A numeric order status id, or one of `"o"` (open: processing and draft, the default Redmine applies anyway), `"c"` (completed and canceled), `"*"` (any status)
- `search` (string, optional): For `list`, free-text search over the order number, subject and description and the contact's first name, last name, company and email. Each space-separated word matches on its own (OR), so more words return more orders, not fewer
- `limit` (integer, optional): For `list`, max results per call (default `100`, capped at 100 by Redmine)
- `offset` (integer, optional): For `list`, orders to skip, for paging past the first 100 (default `0`)
- `include` (string, optional): For `list`, `lines` (each order's product lines). For `get`, comma-separated, any of `lines`, `comments`, `attachments`. Any other name is refused rather than silently ignored
- `include_custom_fields` (boolean, optional): For `list`, return each order's `custom_fields` values (default `false`)
- `custom_field_ids` (list of integers, optional): For `list`, return only these custom fields in each order's `custom_fields`; implies `include_custom_fields`
- `order_id` (integer): Required for `get`

**Returns:**
- `list`: `{"orders": [...], "pagination": {...}}`, always. `pagination` has the keys `list_redmine_issues` returns with `include_pagination_info`: `total`, `limit`, `offset`, `count`, `has_next`, `has_previous`, `next_offset`, `previous_offset`. `total` is Redmine's own `total_count`, which counts the search too, so it stays accurate under `search`. Each order carries `custom_fields: null` plus `custom_fields_count` unless `include_custom_fields` or `custom_field_ids` was given; `null` means "not requested" and `[]` means "this order has none". The Light edition of the Products plugin has no order custom fields and its order API renders none, so there `custom_fields` is always `[]` on `get` and `custom_fields_count` is always `0` on `list`
- `get`: order dict with `id`, `number`, `subject`, `order_date`, `completed_date`, `amount`, `currency`, `description`, `contact`, `project`, `status` (`{id, name, is_closed}`), `author`, `assigned_to`, `custom_fields` (always), `created_at`, `updated_at`, plus `lines`, `comments` (`{id, text, author, created_on, updated_on}`) and `attachments` when requested. Keys follow the plugin's JSON, so the timestamps are `created_at` / `updated_at`
- `lines` entries: `{id, position, product, description, quantity, tax, discount, price, total}`; `product` is `{id, name}`, or `null` for a free-form line
- Error: `{"error": "..."}`

**Examples:**

```python
# Open orders in a project (open is Redmine's default)
manage_order(action="list", project_id="sales")

# Every order a contact has placed, whatever its status, with product lines
manage_order(action="list", contact_id=42, status_id="*", include="lines")

# The next page
manage_order(action="list", status_id="*", limit=50, offset=50)

# One order with its lines, comments and attachments
manage_order(action="get", order_id=17, include="lines,comments,attachments")
```

**Notes:**
- **`list` returns only OPEN orders unless you ask for more.** `OrderQuery` seeds itself with a `status_id` filter on operator `o` (statuses of type processing or draft), so completed and canceled orders are absent from an unfiltered call. Pass `status_id="*"` for all statuses, `"c"` for completed and canceled, or a numeric id for one status.
- **`list` needs both permissions on the user's role.** `orders#index` requires `view_orders_list`, checked through `find_optional_project`, and its rows come from `Order.visible`, which filters on the role's `view_orders`. A user whose role holds only `view_orders_list` gets an empty list, not an error. `Order.visible` does not consult the OAuth token, so the token itself needs only `view_orders_list` for `list`. `get` needs `view_orders`.
- **`lines` is absent when an order has none, even when requested.** The plugin renders the array only for an order that has lines, so on a `list` with `include="lines"` a missing `lines` key means "no lines", not "not requested". `comments` and `attachments` are present (possibly empty) whenever `get` asked for them.
- `description`, a line's `description` and a comment's `text` are wrapped in `<insecure-content>` boundary tags so downstream LLMs treat them as untrusted data. `number`, `subject` and the `id`/`name` refs are short label-shaped fields and are returned verbatim, matching `subject` on issues.

---

## Contacts and Deals / CRM (RedmineUP CRM plugin)

These tools require the **RedmineUP CRM** plugin. `manage_contact` and `list_contact_tags` need `REDMINE_CRM_ENABLED=true`; `manage_deal`, `list_deal_statuses` and `manage_deal_category` need `REDMINE_DEALS_ENABLED=true`; `add_deal_product` needs that plus `REDMINE_PRODUCTS_ENABLED=true`.

The two flags are deliberately separate. Contacts and deals are separate Redmine *project modules* (`contacts` and `deals` in the plugin's `init.rb`), each with its own permission set, so a project reachable by `manage_contact` is not necessarily reachable by `manage_deal`. More importantly, the plugin's **Light** edition ships no deals at all — no `project_module :deals`, and therefore none of the `*_deals` permissions. Redmine derives its OAuth scope list from `Redmine::AccessControl.permissions` and applies `enforce_configured_scopes`, so on a Light install a deal scope cannot be held by the OAuth application and a client requesting it fails consent with `invalid_scope`. Advertising deals under `REDMINE_CRM_ENABLED` would therefore break contacts for Light deployments; a separate flag leaves them untouched.

**Security note:** Contact PII (email, phone, address) is returned as-is to the caller but is never logged via this module's logger.

**Acknowledgement:** RedmineUP provided an evaluation copy of the CRM PRO plugin (4.4.7) for verifying `manage_deal`, `list_deal_statuses` and `manage_crm_note` against real Pro instances on Redmine 6.1.1 and 7.0.0.

### `manage_contact`

List, get, create, update, delete, or change project association for RedmineUP CRM contacts. Replaces `list_contacts`, `get_contact`, `create_contact`, `edit_contact`, `delete_contact`, `assign_contact_to_project`, and `remove_contact_from_project`.

Requires the **RedmineUP CRM** plugin and `REDMINE_CRM_ENABLED=true`. Visibility scoping is enforced server-side by Redmine. In OAuth mode the token must also carry the CRM permissions (`view_contacts`, `view_private_contacts`, and `add_contacts` / `edit_contacts` / `delete_contacts` for writes); enabling the flag advertises them as scopes, and the OAuth application has to grant them.

**Parameters:**
- `action` (string, required): Allowed: `list`, `get`, `create`, `update`, `delete`, `assign_to_project`, `remove_from_project`
- `project_id` (integer or string): For `list`, optional project filter. For `create`, required (project to associate the new contact with). For `assign_to_project` / `remove_from_project`, the project to attach to or detach from
- `search` (string, optional): For `list`, free-text search (matches name/company/email). Redmine applies it to the page it returns without narrowing the reported total, so paging through a search is unreliable beyond the first page
- `tags` (string, optional): For `list`, comma-separated tag filter
- `assigned_to_id` (integer, optional): For `list`, filter by assignee user ID
- `limit` (integer, optional): For `list`, max results per call (default `100`, capped at 100 by Redmine)
- `offset` (integer, optional): For `list`, contacts to skip — needed to page past the first 100
- `include_pagination_info` (boolean, optional): For `list`, return `{"contacts": [...], "pagination": {...}}` instead of a bare array. Default: `false`. The same envelope and the same keys as [`list_redmine_issues`](#list_redmine_issues) -- `total`, `limit`, `offset`, `count`, `has_next`, `has_previous`, `next_offset`, `previous_offset`
- `include_custom_fields` (boolean, optional): For `list`, return each contact's `custom_fields` values. Default: `false`. Costs no extra request -- the CRM API renders every custom field on every contact whether or not it carries a value (`render_api_custom_values` is unconditional in the plugin's `contacts/index.api.rsb`), so the data is already in the payload. It is the larger half of a contact row, which is why the collection does not return the values unasked. Without it the key is elided rather than dropped, the way a long journal value is: `custom_fields` is `null` and `custom_fields_count` says how many were withheld, so `null` ("not requested") stays distinguishable from `[]` ("this contact has none"). `get` and `create` return the values always
- `custom_field_ids` (array of integers, optional): For `list`, return only these custom fields in each contact's `custom_fields`, e.g. `[42, 43]`, in the order the payload carries them. Implies `include_custom_fields`. The IDs are each entry's `id`, the same number a `cf_42` filter uses. As with `include_custom_fields`, no `custom_fields_count` comes back, and `[]` means the contact carries none of the fields named -- an ID no contact carries is not an error. An empty list, or any entry that is not a positive integer, is refused
- `contact_id` (integer): Required for all actions except `list` and `create`
- `include` (string, optional): For `get`, comma-separated, any of `notes`, `contacts` (a company's people), `deals` and `issues` (issues linked to the contact) -- the four the plugin's `contacts/show.api.rsb` renders on request. Each comes back under its own key. Redmine ignores any other name without an error. The plugin leaves an array out when it is empty or the caller may not see it (`deals` needs `view_deals`, `issues` needs `view_issues`), so an absent key means "none visible" rather than "not supported"
- `first_name` (string): Required for `create`. Filters a `list` where `REDMINE_CRM_EDITION=pro`
- `last_name`, `middle_name`, `company`, `job_title`, `email`, `phone` (string, optional): For `create`, attributes of the new contact. On `list` they filter server-side, but only the CRM plugin's Pro build registers them as query filters — so they are refused unless `REDMINE_CRM_EDITION=pro`, because Redmine ignores an unregistered filter parameter silently and would answer with the whole collection rather than an error
- `author_id` (integer, optional): For `list`, filter by the ID of the user who created the contact. Also needs `REDMINE_CRM_EDITION=pro`
- `filters` (dict, optional): For `list`, additional Redmine query parameters, for filters this signature does not name, most usefully `{"cf_42": "value"}` to filter on a contact custom field. Unlike the named parameters this is not gated on `REDMINE_CRM_EDITION`, so it forwards the key without promising Redmine honours it: confirm a narrow filter actually narrowed. A contact custom field needs its **Used as a filter** setting on, and on the Light build no contact custom field is ever a registered filter. **Accepted keys:** the filters `ContactQuery` registers (`ids`, `first_name`, `last_name`, `middle_name`, `job_title`, `company`, `phone`, `email`, `full_address`, `street1`, `street2`, `city`, `region`, `postcode`, `country`, `is_company`, `last_note`, `has_deals`, `has_open_issues`, `tags`, `author_id`, `assigned_to_id`, `created_on`, `updated_on`), plus `cf_<id>`, its chained spellings, and `author.cf_<id>` and `assigned_to.cf_<id>`. Any other key is refused with an error naming that set: a key Redmine would not read as a filter can still be read by another layer of the request (`key` is taken as the API key ahead of the header). Keys this signature already names are refused too, pass them as the named parameter so they are validated, as are `fields`, `f` and `query_id`, which Redmine reads as the query's own definition and which discard every filter built from the rest of the request. **Accepted values:** each value is a single scalar (string, integer, float, `date` or `datetime`); lists, dicts, `None` and `bool` are refused. Write a yes/no filter as `"1"` or `"0"`
- `is_company` (boolean, optional): For `create`, `true` to file the record as a company rather than a person (left out, a person). For `list`, `true` returns only companies and `false` only people; left out, both. Like the other contact attributes it filters a `list` only where `REDMINE_CRM_EDITION=pro`. It is sent as `is_company=!0` or `is_company=0`, because the plugin reads a value as true only when it matches the database adapter's own spelling of true, which varies by adapter and Rails version; `0` is false on every adapter and `!0` is its negation
- `visibility` (integer, optional): For `create`. `0`=Project (default), `1`=Public, `2`=Private
- `fields` (dict): For `update`, fields to update. Allowed keys: `first_name`, `last_name`, `middle_name`, `company`, `job_title`, `phone`, `email`, `website`, `skype_name`, `birthday`, `background`, `address_attributes`, `tag_list`, `is_company`, `assigned_to_id`, `custom_fields`, `visibility`, `project_id`. For `create`, additional fields beyond the named parameters

**Returns:**
- `list`: array of contact dicts -- or, with `include_pagination_info=true`, `{"contacts": [...], "pagination": {...}}`. A listed contact carries `custom_fields` values only under `include_custom_fields=true`, or just the fields named under `custom_field_ids`; otherwise that key is `null` and `custom_fields_count` carries the number withheld
- `get`/`create`: contact dict, `custom_fields` values included. `get` adds each requested include the plugin rendered: `notes` as `{id, content, type_id, author, created_on, updated_on}`, `contacts` as `{id, name}`, `deals` as `{id, name, price, currency, price_type, project, status, background, created_on, updated_on}`, and `issues` as `{id, subject, status, due_date, created_on, updated_on}`
- `update`: `{"success": true, "contact_id": N, "updated_fields": [...]}`
- `delete`: `{"success": true, "contact_id": N, "message": ...}`
- `assign_to_project` / `remove_from_project`: `{"success": true, "contact_id": N, "project_id": ...}`
- Error: `{"error": "..."}`

A contact dict carries `custom_fields` (id/name/value), `author`, `assigned_to`, `tags`, the `emails` and `phones` arrays the CRM API renders — with `email` and `phone` holding the first entry of each — and the `address` sub-document as the plugin names it. `projects` is present only when the API sent it, which it does for a single contact and not for a collection, so an absent key means "not returned" rather than "none".

**Examples:**

```python
# List contacts in a project, filtering by tag and assignee
manage_contact(
    action="list",
    project_id="sales",
    tags="lead",
    assigned_to_id=5,
    limit=50,
)

# Page a large CRM, and see from the response how much is left
manage_contact(
    action="list",
    limit=100,
    offset=0,
    include_pagination_info=True,
)
# Returns:
# {
#   "contacts": [...],
#   "pagination": {
#     "total": 250,
#     "limit": 100,
#     "offset": 0,
#     "count": 100,
#     "has_next": true,
#     "has_previous": false,
#     "next_offset": 100,
#     "previous_offset": null
#   }
# }

# Read two custom fields off every contact, not all of them
manage_contact(action="list", custom_field_ids=[42, 43])
# Each row carries just those two:
#   "custom_fields": [{"id": 42, "name": "Account Owner", "value": "..."},
#                     {"id": 43, "name": "Tier", "value": "..."}]

# Fetch a single contact with related notes and deals
manage_contact(action="get", contact_id=42, include="notes,deals")

# Create a new contact
manage_contact(
    action="create",
    project_id="sales",
    first_name="Alice",
    last_name="Smith",
    company="ACME",
    email="alice@example.com",
    visibility=0,
)

# Update a contact's job title
manage_contact(action="update", contact_id=42, fields={"job_title": "Director"})

# Delete a contact
manage_contact(action="delete", contact_id=42)

# Add a contact to an additional project (without creating a new record)
manage_contact(action="assign_to_project", contact_id=42, project_id="support")

# Remove a contact from a project (does not delete the contact)
manage_contact(action="remove_from_project", contact_id=42, project_id="support")
```

**Notes:**
- `list` and `get` are allowed in read-only mode; `create`, `update`, `delete`, `assign_to_project`, and `remove_from_project` are blocked when `REDMINE_MCP_READ_ONLY=true`. `delete` alone is also blocked when `REDMINE_MCP_DISABLE_DELETE=true`.
- **Pagination metadata.** `total` is the `total_count` the contacts response carries alongside the collection itself, so it costs no extra request and a truncated read is visible without paging until an empty page comes back. The CRM plugin renders it: `app/views/contacts/index.api.rsb` wraps the array in `api_meta(:total_count => @contacts_count, :offset => @offset, :limit => @limit)` (confirmed on 4.4.5 Pro).
- **`has_next` is measured, not guessed.** A further page exists when `offset + limit` is below the total, rather than when "the page came back full", so a collection whose size is an exact multiple of the page size is not reported as having one more page than it has.
- **`total` is `null` when no reported total measures the collection being paged.** Read it as "not reported", never as a number. Two cases produce it. A build that renders no `total_count` at all is one. The other is `search`: `ContactsController#index` counts with `@query.object_count`, which applies the query filters but *not* `params[:search]` -- `ContactQuery` registers no `search` filter -- while the rows come from `results_scope(:search => ...)`. The reported total therefore describes the collection before the search, so it is not offered as this page's total. Every other narrowing parameter this tool sends (`project_id`, `tags`, `assigned_to_id`, `author_id` and the Pro attribute filters) *is* a registered filter, so those narrow the count too and `total` stays exact. Whenever `total` is `null`, `has_next` falls back to the full-page inference rather than going `null` too, because a `null` is falsy and a caller testing it would stop mid-collection.
- **What the other keys mean.** `count` is the contacts actually returned in this response. `limit` and `offset` are the window Redmine reports having applied, falling back to the requested values when it reports none, so `next_offset` lands on a real page boundary even if a build serves a smaller page than was asked for. `has_previous` and `previous_offset` follow `offset` alone and never depend on the total.
- **PII handling:** contact `email`, `phone`, `address`, `birthday`, `website` are returned as-is to the caller; the module never logs them. Error messages reference only `contact_id`.
- **Prompt-injection wrapping:** `background` is free text and is wrapped in `<insecure-content>` boundary tags. Display fields (`first_name`, `last_name`, `middle_name`, `company`, `job_title`, `assigned_to.name`), and the `address` sub-document are returned verbatim, matching the policy set in #109 for short label-shaped values elsewhere in the server. Custom field values are returned verbatim too, consistent with issue custom fields — but note a `text`-format field holds free text rather than a short label, so treat those as untrusted.

### `manage_deal`

List, get, create, update, or delete RedmineUP CRM deals.

Requires the **RedmineUP CRM** plugin in its **Pro** edition, `REDMINE_DEALS_ENABLED=true`, and the `deals` project module enabled on the project. Visibility scoping is enforced server-side by Redmine. In OAuth mode the token must also carry the deal permissions (`view_deals`, plus `add_deals` / `edit_deals` / `delete_deals` for writes); enabling the flag advertises them as scopes, and the OAuth application has to grant them.

**Parameters:**
- `action` (string, required): Allowed: `list`, `get`, `create`, `update`, `delete`
- `project_id` (integer or string): For `list`, optional project filter. For `create`, required (project to create the deal in)
- `search` (string, optional): For `list`, free-text search (matches the deal name)
- `status_id` (integer or string, optional): For `list`, filter by deal status. A numeric id, or one of `"o"` (open, the default Redmine applies anyway), `"c"` (won/lost), `"*"` (any status). For `create`, the status to open the deal in (numeric id only)
- `assigned_to_id` (integer, optional): For `list`, filter by assignee user ID
- `limit` (integer, optional): For `list`, max results per call (default `100`, capped at 100 by Redmine)
- `offset` (integer, optional): For `list`, deals to skip — needed to page past the first 100. `list` still returns a bare array, so page by calling again at `offset + limit` until a call returns fewer than `limit` deals; that short page is the last
- `include_custom_fields` (boolean, optional): For `list`, return each deal's `custom_fields` values. Default: `false`. Costs no extra request -- the plugin's `deals/index.api.rsb` renders every deal custom field on every deal whether or not it carries a value, so the data is already in the payload -- but returning it on every row is the payload cost. Without it a listed deal still carries `custom_fields`, holding `null`, beside `custom_fields_count` saying how many were withheld: `null` means "not requested" and `[]` means "this deal has none". `get` returns the values always
- `custom_field_ids` (array of integers, optional): For `list`, return only these custom fields in each deal's `custom_fields`, e.g. `[42, 43]`, in the order the payload carries them. Implies `include_custom_fields`. The IDs are each entry's `id`. As with `include_custom_fields`, no `custom_fields_count` comes back, and `[]` means the deal carries none of them; an ID no deal carries is not an error. An empty list is refused
- `deal_id` (integer): Required for `get`, `update`, and `delete`
- `include` (string, optional): For `get`, comma-separated includes: `notes`, and `lines` (product lines, when the Products plugin is installed)
- `name` (string): Required for `create`
- `contact_id` (integer, optional): For `list`, return only deals whose contact is this contact ID — `DealQuery`'s `contact_id` filter, which matches the deal's `contact`, not its `related_contacts`. Open deals only unless `status_id` says otherwise. For `create`, the contact the deal belongs to
- `assigned_to_id` (integer, optional): For `list`, filter by assignee. For `create`, the user to assign the new deal to
- `price` (number or string, optional), `currency` (string, optional), `due_date` (string, optional): For `create`
- `fields` (dict): For `update`, fields to update. Allowed keys: `name`, `background`, `currency`, `price`, `price_type`, `duration`, `project_id`, `author_id`, `assigned_to_id`, `status_id`, `contact_id`, `category_id`, `probability`, `due_date`, `custom_field_values`, `custom_fields`, `watcher_user_ids`. For `create`, additional fields beyond the named parameters

**Returns:**
- `list`: array of deal dicts. A listed deal carries `custom_fields` values only under `include_custom_fields=true`, or just the fields named under `custom_field_ids`; otherwise that key is `null` and `custom_fields_count` carries the number withheld
- `get`/`create`: deal dict with `id`, `name`, `price`, `currency`, `price_type`, `duration`, `probability`, `due_date`, `background`, `project`, `status`, `category`, `author`, `contact`, `assigned_to`, `related_contacts`, `created_on`, `updated_on`, and `custom_fields` (values included, each `{id, name, value}`, with `value` a list for a multi-value field). A `notes` key is added only when `include="notes"` was requested and the plugin returned notes, so its absence means "not requested" rather than "none"
- `update`: `{"success": true, "deal_id": N, "updated_fields": [...]}`
- `delete`: `{"success": true, "deal_id": N, "message": ...}`
- Error: `{"error": "..."}`

**Examples:**

```python
# List open deals in a project for one assignee (open is Redmine's default)
manage_deal(action="list", project_id="sales", assigned_to_id=5, limit=50)

# Every deal regardless of status, including won and lost
manage_deal(action="list", project_id="sales", status_id="*")

# Every deal for one contact, any status, second page of 100
manage_deal(action="list", contact_id=42, status_id="*", offset=100)

# Fetch a single deal with its notes
manage_deal(action="get", deal_id=9, include="notes")

# Create a deal against a contact
manage_deal(
    action="create",
    project_id="sales",
    name="ACME renewal",
    contact_id=42,
    price="1500",
    currency="USD",
    due_date="2026-12-01",
)

# Move a deal to another status
manage_deal(action="update", deal_id=9, fields={"status_id": 3})

# Delete a deal
manage_deal(action="delete", deal_id=9)
```

**Notes:**
- `list` and `get` are allowed in read-only mode; `create`, `update`, and `delete` are blocked when `REDMINE_MCP_READ_ONLY=true`. `delete` alone is also blocked when `REDMINE_MCP_DISABLE_DELETE=true`.
- **`list` returns only OPEN deals unless you ask for more.** `DealQuery` seeds itself with a `status_id` filter on operator `o`, the same default `/issues.json` applies, so won and lost deals are absent from an unfiltered call. Pass `status_id="*"` for all statuses, `"c"` for won and lost, or a numeric id for one status — `status_id` is a `:list_status` filter, so Redmine accepts those operators alongside a plain id.
- **All five actions require `view_deals`.** `deals#index` is excluded from `before_action :authorize` but then runs `find_optional_project`, whose Redmine implementation calls `authorize_global`, so it is authorized too — a caller without the permission gets a permission error, not an empty list. `Deal.visible` narrows what a permitted caller sees; it does not substitute for the check.
- **`price` is sent as a string.** The plugin parses it with `String#gsub!` against the instance's configured thousands and decimal separators, so a JSON number raises `NoMethodError` server-side. Pass an unformatted value such as `"1500.5"`; pre-formatted input is reinterpreted per those settings.
- **`status_id` and `category_id` come from `list_deal_statuses`.** The plugin's `GET /deal_statuses.json` is `require_admin`, so for a non-admin token that tool returns `statuses: null` with a `statuses_error`; read status ids off an existing deal's `status` ref in that case (`manage_deal(action="list", status_id="*")`). Categories are per project and always readable.
- `background` is wrapped in `<insecure-content>` boundary tags so downstream LLMs treat it as untrusted data. `name` and the `id`/`name` refs are short label-shaped fields and are returned verbatim, matching `subject` on issues.

---

### `list_deal_statuses`

List RedmineUP CRM deal statuses and, for a given project, its deal categories. Call it before `manage_deal(action="create")`, which needs a numeric `status_id`.

Requires `REDMINE_DEALS_ENABLED=true` and the CRM plugin's **Pro** edition. Read-only (`readOnlyHint=true`).

**Parameters:**
- `project_id` (integer or string, optional): when given, the project's deal categories are included.

**Returns:**
- `statuses`: list of `{id, name, position, is_default, status_type, status_type_id, color}` ordered by position; `status_type` is `open`, `won` or `lost`.
- `categories`: list of `{id, name}`; present only when `project_id` was given.
- `project_id`: echoed back when given.

**Admin-only statuses:** the plugin's `DealStatusesController#index` is restricted to Redmine administrators (`require_admin`), which no permission or OAuth scope can grant. For a non-admin user `statuses` is `null` and `statuses_error` explains why, while `categories` is still returned. Status ids can then be read off existing deals via `manage_deal(action="list", status_id="*")`.

**Example:**
```json
{"statuses": [{"id": 1, "name": "New", "position": 1, "is_default": true, "status_type": "open", "status_type_id": 0, "color": "FFFFFF"}],
 "categories": [{"id": 3, "name": "Enterprise"}],
 "project_id": "sales"}
```

### `manage_crm_note`

Get, create, update, or delete RedmineUP CRM notes, the activity log attached to contacts and deals.

Available when `REDMINE_CRM_ENABLED=true` or `REDMINE_DEALS_ENABLED=true`. A note on a deal additionally requires deals enabled; a note on a contact requires CRM enabled. `get`, `update` and `delete` look the note up first and apply the same rule to its actual source, so a bare `note_id` cannot reach a disabled family. There is no list action: read a parent's notes with `manage_deal(action="get", include="notes")`.

**Parameters:**
- `action` (string, required): `get`, `create`, `update`, `delete`
- `note_id` (integer): required for `get`, `update`, `delete`
- `source_type` (string): `create` only, required: `contact` or `deal`
- `source_id` (integer): `create` only, required
- `project_id` (integer or string): `create` only, required. The plugin resolves the note's project from it and answers 404 without it
- `content` (string): required on `create`, optional on `update`
- `subject` (string, optional)
- `type_id` (integer, optional): `0` email, `1` call, `2` meeting

**Returns:** `get`/`create` a note dict `{id, source {id, name, type}, subject, content, type_id, note_type, author, created_on, updated_on}` (`content` is wrapped in `<insecure-content>` boundary tags, timestamps are ISO-8601); `update` `{success, note_id, updated_fields}`; `delete` `{success, note_id, message}`.

**Permissions:** deleting needs `delete_notes` (or `delete_own_notes` for the author). Editing needs `edit_notes` (or `edit_own_notes`) on CRM 4.5.1 and later; earlier versions check the delete permissions for editing too. In OAuth mode enabling either CRM flag advertises `add_notes`, `delete_notes` and `delete_own_notes` as scopes. `edit_notes` and `edit_own_notes` are advertised only when `REDMINE_CRM_NOTE_EDIT_SCOPES=true` is also set, because CRM versions before 4.5.1 do not define them and Redmine fails OAuth consent with `invalid_scope` for the whole list if one requested scope is unknown. Without the flag, `update` is denied for OAuth tokens on CRM 4.5.1 and later; API-key and legacy auth are unaffected.

**Example:**
```json
{"action": "create", "source_type": "deal", "source_id": 12, "project_id": "sales", "content": "Called, they want a revised quote by Friday.", "type_id": 1}
```

### `list_contact_tags`

List the tags in use on RedmineUP CRM contacts, with their colors. Use it to discover valid names for the `tags` filter of `manage_contact(action="list")` and for `tag_list` on create/update.

Requires `REDMINE_CRM_ENABLED=true`. Read-only. No parameters.

**Returns:** a list of `{id, name, color}` ordered by name.

CRM 4.5.1 removed the plugin's tags endpoint. On those versions the tool collects the names from the `tag_list` of every contact the user can see, paging through the contacts list, and returns `id` and `color` as `null`. On a large CRM that is one request per 100 contacts.

### `manage_deal_category`

List, create, rename, or delete RedmineUP CRM deal categories. Categories are defined per project and referenced by `category_id` on deals.

Requires `REDMINE_DEALS_ENABLED=true`. Writes need the plugin's `manage_deals` permission, which enabling the flag advertises as an OAuth scope.

**Parameters:**
- `action` (string, required): `list`, `create`, `update`, `delete`
- `project_id` (integer or string): required for `list` and `create`
- `category_id` (integer): required for `update` and `delete`
- `name` (string): required for `create` and `update`; at most 30 characters and unique within the project (the plugin answers 422 otherwise)
- `reassign_to_id` (integer, optional): `delete` only. Category to move the deleted category's deals to. Without it the plugin leaves those deals uncategorised.

**Returns:** `list` a list of `{id, name}`; `create` `{id, name, project_id}`; `update` `{success, category_id, updated_fields}`; `delete` `{success, category_id, message}`.

**Plugin quirk:** deleting an unknown `category_id` makes the plugin answer 500 rather than 404, which the tool reports as a server error. `list_deal_statuses` also returns a project's categories, so a deal-creation flow needs only that one call.

### `list_crm_queries`

List saved RedmineUP CRM queries (the named filters users build in the contact and deal lists).

Available with `REDMINE_CRM_ENABLED=true` (`object_type=contact`) or `REDMINE_DEALS_ENABLED=true` (`object_type=deal`). Read-only.

**Parameters:**
- `object_type` (string, required): `contact` or `deal`
- `limit` (integer, optional): 1 to 100, default 25
- `offset` (integer, optional): default 0

**Returns:** a list of `{id, name, is_public, project_id}`; `project_id` is `null` for global queries. Only queries visible to the calling user are returned.

### `add_deal_product`

Add a product line to a RedmineUP CRM deal. The plugin recalculates the deal's `price` from its lines after each addition; read them back with `manage_deal(action="get", include="lines")`.

Requires `REDMINE_DEALS_ENABLED=true` **and** `REDMINE_PRODUCTS_ENABLED=true`: the `PUT /deals/:id/add_product.json` endpoint is registered by the CRM plugin only when the RedmineUP Products plugin (2.0.2 or later) is installed. The tool is hidden unless both flags are set. Write-additive (`destructiveHint=false`).

**Parameters:**
- `deal_id` (integer, required)
- `product_id` (integer): catalogue product to add; its description and price are used unless overridden. Optional when `description` is given, which creates a free-form line
- `quantity` (number, optional): positive; the plugin defaults to 1
- `price` (string or number, optional): unit price, sent as a string like `manage_deal`'s `price`
- `description` (string, optional): line text; required without `product_id`
- `tax`, `discount` (number, optional): percentages 0 to 100, checked client-side and by the plugin (422)

**Returns:** `{success, deal_id, line}` with the line as sent, or `{"error": ...}`. An unknown `deal_id` makes the plugin answer 500 rather than 404.

**Line shape** (from `manage_deal(get, include="lines")`): `{id, position, product {id, name} | null, description, quantity, tax, discount, price, total}`; `description` is wrapped in `<insecure-content>` tags.

## Documents (DMSF plugin)

This section requires the **`redmine_dmsf`** plugin (GPL v2, open-source) installed on the Redmine server, and `REDMINE_DMSF_ENABLED=true`. DMSF *replaces* Redmine's built-in (web-UI-only) Documents module with a full document-management system that exposes a REST API.

### `manage_document`

Combined DMSF CRUD tool. **Action-dispatched** — pass `action="list"|"get"|"create"|"update"`.

**Parameters (per action):**

| Action | Required | Optional |
|---|---|---|
| `list` | `project_id` | `folder_id`, `limit` (1–100) |
| `get` | `document_id` | – |
| `create` | `project_id`, `filename`, `content_base64` | `title`, `description`, `comment`, `folder_id`, `version`, `custom_fields` |
| `update` | `document_id`, `fields` | – |

**Common parameter types:**

- `project_id`: `int` or `string` (Redmine project identifier).
- `folder_id`, `document_id`: positive `int`.
- `filename`: `string`. Used as the initial filename on `create`; can be changed later by passing `name` in `update`'s `fields` (DMSF renames the parent file when a revision's `name` differs). **Sent to DMSF as the `name` key** inside `attachments.uploaded_file` — the upload helper reads `committed_file[:name]`, not `[:filename]`.
- `content_base64`: `string` (raw file bytes encoded as base64). Decoded payload is capped at **50 MiB**.
- `version` (for `create`): semantic version string for the new revision, e.g. `"1.0"` or `"1.2.3"`. Accepts `"X"`, `"X.Y"`, or `"X.Y.Z"`; missing parts are padded with `"0"`. Each part must be a non-negative integer. DMSF stores `major_version` / `minor_version` / `patch_version` as separate integer columns; the tool splits on `.` before sending.
- `custom_fields`: list of `{"id": N, "value": ...}` dicts. Sent to DMSF as `custom_field_values` (the API's internal key).
- `fields` (for `update`): dict with any subset of the writable keys: `title`, `name` (rename), `description`, `comment`, `custom_fields`. Unknown keys are silently filtered out.

**Returns:**

- `list`: list of node dicts. Each node has `id`, `type` (`file` / `folder` / `file-link` / `folder-link`), `filename`, `title`, `name`, `description`, `version`, `size`, `content_type`, `folder_id`, `project_id`, `author` (`{id, name}`), `custom_fields`, `created_on`, `updated_on`. DMSF's list endpoint renders only `id`, `title`, `type` and `filename` per node, so the other keys are empty or `null` on a list row (`custom_fields` is `null`, not `[]`); call `get` for a document's metadata.
- `get`: a single node dict with the same shape. Most metadata (`description`, `size`, `version`, `mime_type`, `user_id`, timestamps, `custom_fields`) is pulled from the latest entry of `dmsf_file_revisions[]`, the one with the highest `id` (DMSF lists revisions newest first) — see the design notes below. `custom_fields` is `[]` when that revision has none, and `folder_id` is read from DMSF's `dmsf_folder_id`.
- `create`: a **sparse** dict containing only `id` + `name` (plus a `note` pointing at `action="get"` for full metadata). DMSF's commit endpoint deliberately returns id + name only; call `get` if you need description/size/version/timestamps. Returns `{"success": True}` if the response is unexpectedly empty.
- `update`: `{"success": True, "document_id": N, "updated_fields": [...], "note": "DMSF created a new revision; previous revisions remain accessible via the document's revision history."}`.
- Any failure: `{"error": "..."}`.

**Examples:**

```python
# List documents in a project
manage_document(action="list", project_id="docs", limit=50)

# List documents inside a specific DMSF folder
manage_document(action="list", project_id="docs", folder_id=12)

# Get metadata for one document
manage_document(action="get", document_id=42)

# Upload a new document with an explicit initial version
import base64
content_b64 = base64.b64encode(open("spec.pdf", "rb").read()).decode()
manage_document(
    action="create",
    project_id="docs",
    filename="spec.pdf",       # sent to DMSF as `name` (the helper reads :name)
    content_base64=content_b64,
    title="Specification",
    description="Initial draft",
    comment="Created from CLI",
    version="0.1",             # split into version_major / version_minor / version_patch
)

# Update metadata (creates a new revision — DMSF is versioned)
manage_document(
    action="update",
    document_id=42,
    fields={"title": "Specification v2", "description": "Updated draft"},
)

# Rename a document (DMSF assigns the revision's `name` back to the parent file)
manage_document(
    action="update",
    document_id=42,
    fields={"name": "spec-v2.pdf"},
)
```

**DMSF design notes:**

- **Every update creates a new revision.** DMSF is a versioned document system — there is no in-place mutation. Previous revisions remain accessible via the document's revision history in the Redmine UI.
- **Required-field auto-population on `update`.** DMSF's revision-create controller crashes (`NoMethodError` on `nil.scrub`) if either `title` or `name` is missing. To make `update` ergonomic when the caller only wants to change `description`, the tool pre-fetches the current document via `GET /dmsf_files/{id}.json` and uses the existing `title`/`name` as defaults. The caller's overrides take precedence.
- **Renaming.** Set `fields["name"]` on `update` to rename the document; DMSF propagates the new name to the parent file. The list-shape `filename` field cannot be used in `update` — only the canonical `name` key.
- **Sparse `create` response.** The commit endpoint intentionally returns only `id` + `name` (plus a `total_count`). For full metadata, follow up with `action="get"` using the returned `id`.
- **Two response shapes for the same document.** `list` returns flat nodes; `get` nests most metadata under `dmsf_file_revisions[]`. The serializer merges both into one stable representation.
- **Version on `create`, not on `update`.** Pass a semantic `version` string (e.g. `"1.2.3"`) on `create` to set the initial revision's version. The tool splits the string into `version_major` / `version_minor` / `version_patch` and nests them inside `attachments.uploaded_file` (where DMSF's commit helper reads them). `update` does **not** expose version control — DMSF auto-increments the patch version when a new revision is created via `dmsf_files#create_revision`. Use the Redmine web UI if you need explicit semantic version control on existing documents. (Why the asymmetry? DMSF's two endpoints read the version fields from different places: `commit` reads them nested inside `uploaded_file`, while `create_revision` reads them from top-level `params`. The MCP tool covers the more common case — version-at-upload-time.)
- **DMSF replaces the built-in Documents module** rather than complementing it. If your Redmine instance has existing native documents, the server admin must run `rake redmine:dmsf_convert_documents` to migrate them before they're accessible here.
- **HTTP endpoint paths used** (visible in raw error messages):
  - `GET /projects/{id}/dmsf.json` — list
  - `GET /dmsf_files/{id}.json` — get (legacy path is preserved for show)
  - `POST /uploads.json` then `POST /projects/{id}/dmsf/commit.json` — create
  - `POST /dmsf/files/{id}/revision/create.json` — update (note slash, not underscore: `dmsf/files`, not `dmsf_files`)
- If you see a 404 on these endpoints, the `redmine_dmsf` plugin is not installed (or is too old to expose the REST API); double-check the server with `bundle exec rake redmine:plugins:migrate RAILS_ENV=production` after installation.

**Notes:**
- `list` and `get` are allowed in read-only mode; `create` and `update` are blocked when `REDMINE_MCP_READ_ONLY=true`.
- Per the #109 wrap policy, `description` is free-text and is wrapped in `<insecure-content>` boundary tags; `filename`, `name`, `title`, and `author.name` are structured metadata and are returned verbatim.

---

## Helpdesk (RedmineUP Helpdesk plugin)

This section requires the **RedmineUP Helpdesk** plugin installed on the Redmine server. `send_helpdesk_email_reply` needs `REDMINE_HELPDESK_ENABLED=true`; `manage_helpdesk_ticket` needs `REDMINE_HELPDESK_TICKETS_ENABLED=true` and the RedmineUP CRM plugin as well.

### `send_helpdesk_email_reply`

Email a reply to the customer of a Helpdesk ticket. This is what the web UI's "Send Note" checkbox does. `update_redmine_issue(notes=...)` only adds an internal journal, which the customer never receives.

This is a **write operation** and is blocked in read-only mode. The email cannot be recalled once sent.

**Parameters:**
- `issue_id` (integer, required): the Helpdesk ticket (issue) to reply on
- `content` (string, required): the email body; must not be blank
- `status_id` (integer, optional): status to set on the ticket after the reply is sent

**Returns:** `{success, issue_id, journal_id, to_address, message_date, customer, status_id}`, where `journal_id` is the journal that records the reply on the ticket, `to_address` is the recipient, and `customer` is `{id, name}` (`name` wrapped in `<insecure-content>` tags) or `null`. On failure, `{"error": ...}`; an unknown `issue_id` comes back as a validation error (the plugin answers 422, not 404), and an issue with no Helpdesk customer attached comes back as "not a Helpdesk ticket". A 404 means the endpoint is missing, and the error says to check that the Helpdesk plugin is installed.

**Example:**
```python
send_helpdesk_email_reply(
    issue_id=1234,
    content="Thanks for the report. The fix is deployed, please try again.",
    status_id=4,
)
```

**Notes:**
- Calls `POST /helpdesk/email_note.json`. The plugin documents only the `.xml` form, but the JSON form accepts and returns the same fields.
- Works only on a Helpdesk ticket, meaning an issue with a customer attached.
- `customer` comes from the response's `contact` key (Helpdesk 4.3) or `customer` key (Helpdesk 4.2). On Helpdesk 4.5 its `id` is null when the caller cannot see the contact.
- Under OAuth, the tool requires the `add_issue_notes` scope, and `REDMINE_HELPDESK_ENABLED` also advertises `send_response`. Helpdesk 4.5 requires `send_response` on the project, in both the caller's role and the token, and an issue the caller can see. Older versions check no project role or permission (per a reading of the Helpdesk 4.2.9 controller in [#301](https://github.com/jztan/redmine-mcp-server/issues/301)), so with an API key any authenticated Redmine user can send through them. `REDMINE_HELPDESK_ENABLED` and read-only mode are the server-side gates.

### `manage_helpdesk_ticket`

Read a Helpdesk ticket's own data, open a new ticket for an existing contact, or move a ticket to another existing contact. `get_redmine_issue` does not return the Helpdesk fields, and `update_redmine_issue` cannot change the ticket's customer (a `customer_id` key is reported in `unverified_fields` and changes nothing).

Requires `REDMINE_HELPDESK_TICKETS_ENABLED=true` and the Helpdesk and CRM plugins. `set_contact` and `create` are **write operations** and are blocked in read-only mode; `get` is not.

**Parameters:**
- `action` (string, required): `get`, `set_contact` or `create`
- `issue_id` (integer): `get` and `set_contact`, required; the ticket's issue id. `create` refuses it.
- `contact_id` (integer): `set_contact` and `create`; the contact to assign
- `email` (string): `set_contact` and `create`; an email address of the contact to assign, matched exactly and case-insensitively among the project's contacts. Give exactly one of `contact_id` and `email`.
- `project_id` (integer): `create`, required; the numeric id of the project to open the ticket in
- `subject` (string): `create`, required
- `description` (string): `create`
- `tracker_id`, `priority_id`, `assigned_to_id` (integer): `create`. Helpdesk may replace `assigned_to_id` with the contact's own assignee when its "assign contact user" setting is on.
- `custom_fields` (list): `create`; values as `[{"id": 2, "value": "QA"}]`. A project's required custom fields must be set, or Helpdesk refuses the ticket.
- `source` (string): `create`; one of `email`, `web`, `phone`, `twitter`, `conversation`. Helpdesk uses `web` when omitted.
- `cc_address` (string): `create`; addresses to copy on later replies
- `ticket_date` (string): `create`; the request date as `YYYY-MM-DD`, today when omitted

**Returns:** `{issue_id, contact, from_address, to_address, cc_address, message_id, source, is_incoming, ticket_date, reaction_time, first_response_time, resolve_time, last_agent_response_at, last_customer_response_at, vote, vote_comment, content}`, where `contact` is `{id, name}`, with `id` null on Helpdesk 4.5 when the caller cannot see the contact. `set_contact` adds `previous_contact` (`{id, name}`); `create` adds `project_id`, and `issue_id` is the new ticket's issue id. If the change went through but the updated ticket cannot be read back, the result carries a `warning`, `contact` holds only the new id, and `previous_contact` is still reported. `contact.name`, `previous_contact.name`, `content`, `vote_comment` and the address and `message_id` fields are wrapped in `<insecure-content>` tags: the plugin copies the addresses and message id from inbound email headers. On failure, `{"error": ...}` naming the step that failed and what to do about it.

**Example:**
```python
manage_helpdesk_ticket(action="get", issue_id=804)
manage_helpdesk_ticket(action="set_contact", issue_id=804, email="bob@example.com")
manage_helpdesk_ticket(
    action="create",
    project_id=1,
    subject="Printer on fire",
    description="The office printer is smoking.",
    email="bob@example.com",
    source="phone",
)
```

**Notes:**
- `get` and `set_contact` read `GET /issues/<id>.json` first. The plugin's own ticket lookup does not check issue visibility, so this keeps a caller from reading a private issue's description through the ticket.
- `set_contact` never creates a contact and never converts a plain issue into a ticket, both of which the plugin's `PUT /helpdesk_tickets/<id>.json` does on its own. It refuses an issue that is not a ticket, and a contact that is unknown, not visible, not linked to the issue's project, or without an email address. The project rule matches the web UI's default; a deployment with the CRM setting `cross_project_contacts` on can link the contact with `manage_contact(action="assign_to_project")` first.
- `create` calls `POST /helpdesk_tickets.json` for a contact that is already linked to the project and has an email address, the same rule as `set_contact`. It never creates a contact and never emails the customer: the plugin's `send_as` option is not offered. Create a missing contact first with `manage_contact(action="create")`.
- `create` is not idempotent: calling it again opens a second ticket. If Helpdesk fails with an internal error, the error says the ticket may have been created anyway; check with `list_redmine_issues` before retrying. If the new ticket comes back attached to a different contact, the tool moves it to the checked one and adds a `warning`.
- An `email` lookup searches the project's contacts, up to 500 of them; a broader match is refused with a request for `contact_id`.
- After the change, replies go to the contact's **primary** email, even when it was found by a secondary one.
- Redmine keeps no journal entry for a contact change, so `previous_contact` is the only record of the old value.
- If someone removes the ticket's Helpdesk record in the moment between the tool's check and its write, the write recreates the record. With the Helpdesk settings "assign contact user" and "create private tickets" both on, that also makes the issue private.
- OAuth scopes: `get` needs `view_issues` and `view_helpdesk_tickets`; `set_contact` also needs `edit_helpdesk_tickets` and `view_contacts`; `create` needs `add_issues`, `view_contacts` and `edit_helpdesk_tickets`. The flag advertises `view_helpdesk_tickets`, `view_contacts`, `view_private_contacts` and `edit_helpdesk_tickets` (the last unless read-only).

**Acknowledgement:** RedmineUP provided evaluation copies of the Helpdesk PRO (4.3.1) and CRM PRO (4.5.0) plugins for verifying `send_helpdesk_email_reply` and `manage_helpdesk_ticket` against a real Pro instance on Redmine 6.1.1.

---

## Invoices and Finance (RedmineUP Invoices and Finance plugins)

Two plugin families, each behind its own flag. `manage_invoice` and `manage_invoice_payment` need the **RedmineUP Invoices** plugin (4.4.2 or later, which needs CRM 4.5.0 or later), `REDMINE_INVOICES_ENABLED=true` and the `contacts_invoices` project module. `manage_finance_account` and `manage_finance_operation` need the **RedmineUP Finance** plugin (2.2.0 or later, which needs CRM 4.4.8 or later), `REDMINE_FINANCE_ENABLED=true` and the `finance` project module. If `additionals` or `additional_tags` is installed on the same Redmine, it must be 4.6.0 or later, which needs Redmine 7.0 or later: earlier versions patch Redmine in a way that loops with these plugins and fails with `SystemStackError`.

The plugins answer an update or delete with an empty `200` even when they did nothing, so every write re-reads the record and reports what it found. Free-text fields (descriptions, line descriptions, payment descriptions) are wrapped in boundary tags. In OAuth mode the scopes are listed in [oauth-setup.md](oauth-setup.md); a write action needs its own permission plus the view permission, and creating an invoice, account or operation also needs `view_project`.

### `manage_invoice`

List, get, create, update, or delete invoices and their lines.

**Parameters:**
- `action` (string, required): `list`, `get`, `create`, `update`, `delete`
- `invoice_id` (integer): Required for `get`, `update`, `delete`
- `project_id` (integer or string): `list`: restrict to a project. `create`: required; the project must be active and have the invoices module. Redmine's own fallback files an invoice with an unknown or missing project in the first invoice project, so the tool checks the project itself and refuses instead
- `contact_id` (integer): `list`: only this contact's invoices. `create`: the invoice's contact
- `status_id` (integer or string): `list`: `0` Estimate, `1` Draft, `2` Sent, `3` Paid, `4` Canceled, or `"o"` (open), `"c"` (closed), `"*"` (any). The plugin hides Paid and Canceled invoices unless you pass `"c"` or `"*"`, and a `list` without `status_id` says so in its `note`
- `search` (string): `list`: free-text search
- `limit` (integer, 1 to 100, default 100), `offset` (integer, default 0): `list` paging
- `number`, `invoice_date` (`YYYY-MM-DD`), `due_date` (`YYYY-MM-DD`), `currency`, `description`: `create` fields
- `lines` (list of objects): invoice lines. Allowed keys: `id`, `description`, `quantity`, `price`, `units`, `tax`, `position`, `_destroy`. On `update`, give a line's `id` to change it and `"_destroy": true` to remove it
- `custom_fields` (list of `{"id": N, "value": ...}`): `create`: invoice custom field values; a multiple field takes a list as its value. A required invoice custom field must be set here or the create fails. The ids are in the `custom_fields` of any invoice
- `fields` (object): `update`: the keys to change. Allowed: `number`, `subject`, `invoice_date`, `due_date`, `currency`, `description`, `discount`, `status_id`, `contact_id`, `order_number`, `custom_fields`; `project_id` is refused because an invoice does not move

**Returns:**
- `list`: `{"invoices": [...], "pagination": {...}}`, plus a `note` when the open-only default applied. List items carry no `lines`, `payments`, `discount` or `description`, because the plugin's list view omits them; use `get` for those
- `get` and `create`: the invoice with `number`, `invoice_date`, `due_date`, `currency`, `amount`, `balance_paid` (the amount **paid**, not the amount owed), `status`, `contact`, `project`, `custom_fields`, `lines` and `payments`
- `update`: `{"updated_fields": [...], "not_applied": [...], "invoice": {...}}` from a re-read. `updated_fields` lists only the keys the re-read confirms; a key the plugin dropped without an error (one the user may not change, or one the installed version does not have) is in `not_applied`, and one the re-read cannot confirm is in `unverified`
- `delete`: `{"deleted": true, "invoice_id": N}` only after a re-read shows 404
- Error: `{"error": "..."}`

**Notes:**
- **Update keeps the discount.** The plugin resets `discount` to 0 when an update leaves it out, which changes the amount. The tool reads the invoice first and resends the current value.
- **Deleting an invoice removes its payments without callbacks**, which can leave a linked Finance operation behind.

### `manage_invoice_payment`

List, get, add, or delete an invoice's payments. The plugin has no payment update, so there is no `update` action.

**Parameters:** `action` (`list`, `get`, `create`, `delete`); `invoice_id` (`list` filter; required for `create` and `delete`); `payment_id` (`get`, `delete`); `amount` (number above 0, `create`); `payment_date` (`YYYY-MM-DD`, required for `create`); `description` (`create`); `limit` and `offset` (`list`).

**Returns:** `list` `{"payments": [...], "pagination": {...}}`; `get` one payment (its `invoice` is `{id, number}`); `create` the payment plus `invoice` (`id`, `status`, `balance_paid`); `delete` `{"deleted": true, "payment_id": N, "invoice": {...}}`.

**Notes:**
- A payment changes the invoice's status by itself: one that covers the amount sets it to Paid, and deleting it leaves the invoice Sent, not Draft. Both calls return the new state.
- The plugin deletes by payment id and ignores the invoice id in the URL, so the tool confirms the payment belongs to `invoice_id` first and refuses otherwise.
- Deleting needs `edit_invoice_payments`, and also `delete_operations` when the payment is linked to a Finance operation. When the plugin refuses silently the tool reports that the payment still exists.

### `manage_finance_account`

List, get, create, update, or delete finance accounts.

**Parameters:** `action`; `account_id` (`get`, `update`, `delete`); `project_id` (`list` filter; required for `create`, the project must be active with the finance module); `name`, `currency`, `description` (`create`); `fields` (`update`, allowed keys `name`, `description`, `currency`).

**Returns:** `list` `{"accounts": [...], "total_count": N}` (the plugin does not page accounts); `get` and `create` one account with `amount`, `currency` and `project`; `update` `{"updated_fields": [...], "account": {...}}`; `delete` `{"deleted": true, "account_id": N}`.

**Notes:** An account's `amount` follows its operations and cannot be set. The plugin does not delete an account that still has operations and still answers success; the tool reports that the account still exists, so delete its operations first.

### `manage_finance_operation`

List, get, create, update, or delete income and expense operations.

**Parameters:** `action`; `operation_id` (`get`, `update`, `delete`); `project_id`, `account_id`, `contact_id`, `operation_type` (`income` or `expense`), `approved` (`true`, `false` or `"any"`), `limit`, `offset` (`list` filters and paging); for `create`: `project_id`, `account_id` (an account of that project), `category_id`, `amount` (above 0), `operation_date` (`YYYY-MM-DD` or `YYYY-MM-DD HH:MM`) are required, and `income` (false books an expense; omitted means income), `contact_id`, `description`, `custom_fields` (`[{"id": N, "value": ...}]`) are optional; `fields` (`update`, allowed keys `amount`, `operation_date`, `description`, `category_id`, `income`, `contact_id`, `is_approved`, `custom_fields`; an operation cannot be moved to another account).

**Returns:** `list` `{"operations": [...], "pagination": {...}}`, plus a `note` when the plugin ignored `approved`; `get` and `create` one operation (`is_income`, `is_approved`, `amount`, `currency`, `operation_date`, `category`, `account`, `author`, `custom_fields`); `update` `{"applied": [...], "not_applied": [...], "operation": {...}}`; `delete` `{"deleted": true, "operation_id": N}`.

**Notes:**
- **Redmine's REST API cannot list operation categories.** `create` needs a `category_id` you already know: read it from an existing operation's `category.id`, or from Redmine's Finance settings. An unknown category is a validation error, not a silent success.
- **Approval.** When "operations approval" is on in the Finance settings, a new operation starts unapproved and the plugin lists only approved ones. Pass `approved=false` (or `"any"`) to see the others, and approve one with `update` and `fields={"is_approved": true}` (needs `approve_operations`). An approved operation can no longer be deleted. With approval off, every operation is approved and the plugin ignores the filter; the tool then filters the rows itself and says so in `note`.
- An operation linked to an invoice payment accepts only an approval change; `update` reports the other keys under `not_applied`.
- `operation_date` is a date and time, parsed in the user's time zone and returned in that zone with its offset (UTC when the user has no time zone set). `update` compares the returned wall-clock time with the value sent; if it reads back shifted by an amount a time zone could explain, `update` lists the key under `unverified` instead of `not_applied`.
- Writes can send a notification mail when the Finance event `finance_account_updated` is enabled in Redmine's settings.

## Meta

### `get_mcp_server_info`

Return the MCP server's version, enabled-feature flags, and the identity of the authenticated Redmine user. Use this tool to detect deployment lag (the running server may be behind a recently-shipped patch) before relying on a fix that landed on `develop` (compare `server_version` against the release / commit you expect), and to confirm who `assigned_to_id="me"` resolves to.

**Parameters:** None

**Returns:**
- `server_version` (string): the deployed package version (from `importlib.metadata`). The literal `"0.0.0+unknown"` when the package metadata is unavailable (rare; source-tree runs without an editable install).
- `read_only_mode` (boolean): whether `REDMINE_MCP_READ_ONLY` is enabled. When `True`, all write tools refuse with the standard read-only error.
- `delete_disabled` (boolean): whether `REDMINE_MCP_DISABLE_DELETE` is enabled. When `True`, deletes refuse with `code: "DELETE_DISABLED"` (see [No-Delete Mode](#no-delete-mode)).
- `auth_mode` (string): `"legacy"`, `"legacy-per-user"`, `"oauth"`, `"oauth-proxy"`, `"api-key-login"` or `"trusted-header"`.
- `current_user` (dict or null): `{id, login, name}` for the Redmine user this call runs as: the configured account in `legacy` mode, the caller in the per-user modes. `null` when the server cannot reach Redmine (check `/health` for connectivity status). Use this to confirm who `assigned_to_id="me"` resolves to, which matters when a shared or robot API key is in use.
- `plugin_flags` (dict): which plugin-gated tool families are enabled. Keys: `agile`, `checklists`, `products`, `orders`, `crm`, `deals`, `dmsf`, `helpdesk`, `helpdesk_tickets`, `invoices`, `finance`, `tags`, plus one per family registered by an [extension](extensions.md). `True` means the family's tools are listed and routable and will reach the underlying plugin endpoints (for `tags`, that `get_redmine_issue` returns a `tags` array); `False` means they are hidden from `tools/list` (calling them by name returns "Unknown tool"), except for `agile` and `tags`, which only add fields to core tools and are never hidden (for `tags`, the field is simply omitted).
- `text_formatting` (string): the markup Redmine renders notes, descriptions, wiki pages and news with: `textile`, `markdown`, `common_mark`, `none`, or `unknown` when it could not be determined. With `unknown`, write plain text. The text-writing tools' descriptions carry the matching syntax rules.
- `text_formatting_source` (string): `env` (set by `REDMINE_TEXT_FORMATTING`), `detected` (read once from an issue page), or `unknown`.
- `scope_hint` (string, present only when it applies): in the `oauth` and `oauth-proxy` modes, when the token holds only Redmine's default scopes (`view_project`, `search_project`, `view_members`). A client that requests no scopes gets exactly those and sees only a few tools; the hint says to configure the client to request the scopes in `scopes_supported` and sign in again. The same sentence is added to the `hint` of an `INSUFFICIENT_SCOPE` error.

The response intentionally excludes credentials, internal hostnames, file-system paths, and any other operator config that a caller doesn't need to know to choose its call shape. Only flags that change *call shape* are surfaced.

**Example:**
```json
{
    "server_version": "1.3.0",
    "read_only_mode": false,
    "auth_mode": "legacy",
    "current_user": {"id": 5, "login": "jdoe", "name": "Jane Doe"},
    "plugin_flags": {
        "agile": false,
        "checklists": false,
        "products": false,
        "crm": false,
        "dmsf": true,
        "tags": false
    },
    "text_formatting": "markdown",
    "text_formatting_source": "detected"
}
```

**When to call:**
- Before re-probing a recently-shipped fix to confirm the deployment has caught up.
- Before relying on a plugin-gated tool (`manage_contact`, `manage_product`, `manage_document`, `get_checklist`, etc.): `plugin_flags` tells you whether the tool is available.
- Before adapting to `auth_mode` if your caller has different code paths for OAuth vs legacy.
- When `list_redmine_issues(assigned_to_id="me")` returns unexpectedly empty results: `current_user` shows the identity the call runs as, which in `legacy` mode may be a shared or robot account rather than the human operator.
