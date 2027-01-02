"""OAuth scope advertisement for the Redmine MCP server.

This module is the single source of truth for the ``scopes_supported``
list returned by ``/.well-known/oauth-protected-resource`` and
``/.well-known/oauth-authorization-server/mcp``.

Scope identifiers are Redmine Doorkeeper scope names. In stock Redmine
6.x they match the permission name from ``lib/redmine/access_control.rb``.

Maintenance:
    1. When adding a new MCP tool, identify the underlying python-redmine
       endpoint it calls and the Redmine permission gating that endpoint.
    2. Verify the permission name is registered in
       ``lib/redmine/access_control.rb`` (Redmine 6.x source tree).
    3. Add the permission to ``READ_SCOPES`` if the tool is read-only,
       or ``WRITE_SCOPES`` if the tool mutates state.

Exclusions:
    - ``admin`` is never advertised. Tokens with admin scope bypass
      per-permission checks; default-advertising it would mean every
      consent screen requests full administrative access.
    - Vendor plugin scopes (Easy Redmine, RedmineUP, agile, checklists,
      CRM, products) are excluded from ``READ_SCOPES`` and
      ``WRITE_SCOPES``. They vary by deployment; advertising scopes a
      Redmine doesn't recognize causes consent errors. Where a tool
      cannot function without them, they live in a feature-gated list
      (``AGILE_READ_SCOPES``, ``TAGS_READ_SCOPES``,
      ``TAGS_WRITE_SCOPES``, ``CRM_READ_SCOPES``, ``CRM_WRITE_SCOPES``,
      ``DEALS_READ_SCOPES``, ``DEALS_WRITE_SCOPES``,
      ``CRM_NOTES_WRITE_SCOPES``, ``CRM_NOTES_EDIT_SCOPES``,
      ``ORDERS_READ_SCOPES``)
      and are advertised only when that feature's env flag is set.
"""

import os
from typing import Dict, Iterable, Optional, Union

from ._env import (
    _is_agile_enabled,
    _crm_note_edit_scopes_enabled,
    _is_crm_enabled,
    _is_deals_enabled,
    _is_helpdesk_enabled,
    _is_finance_enabled,
    _is_helpdesk_tickets_enabled,
    _is_invoices_enabled,
    _is_orders_enabled,
    _is_read_only_mode,
    _is_tags_enabled,
)
from ._helpdesk_filters import helpdesk_filters_in, wants_helpdesk_ticket

# Redmine permissions used by the read-only MCP tools.
READ_SCOPES: list[str] = [
    "view_project",  # list_redmine_projects, summarize_project_status,
    # get_project_modules
    "search_project",  # search_entire_redmine, search_redmine_issues
    "view_members",  # list_project_members
    "view_issues",  # list_redmine_issues, get_redmine_issue,
    # list_subtasks, get_gantt_chart,
    # list_redmine_queries, list_redmine_versions,
    # summarize_project_status (issue queries).
    # Note: list_redmine_versions uses view_issues
    # because Redmine gates GET /projects/.../versions.json
    # on view_issues, not manage_versions (which is
    # a write permission).
    "view_documents",  # manage_document(action=list|get)
    "view_files",  # get_redmine_attachment, list_files
    "view_wiki_pages",  # manage_redmine_wiki_page(action=get|list)
    "view_news",  # list_redmine_news, get_redmine_news
    "view_time_entries",  # list_time_entries, list_time_entry_activities
    "view_private_notes",  # get_private_notes
    "view_issue_watchers",  # get_redmine_issue(include_watchers=True)
]

# Redmine permissions used by the mutation MCP tools.
WRITE_SCOPES: list[str] = [
    "add_issues",  # create_redmine_issue; copy_issue (target project)
    "copy_issues",  # copy_issue (Redmine copy_from / allowed_to?(:copy_issues))
    "edit_issues",  # update_redmine_issue
    "delete_issues",  # delete_redmine_issue
    "manage_subtasks",  # update_redmine_issue when parent_issue_id changes
    "manage_issue_relations",  # manage_issue_relation
    "add_issue_watchers",  # manage_issue_watcher(action=add)
    "delete_issue_watchers",  # manage_issue_watcher(action=remove)
    "add_issue_notes",  # update_redmine_issue notes-only carve-out
    "edit_issue_notes",  # manage_issue_note(action=edit)
    "edit_own_issue_notes",  # manage_issue_note(action=edit), own notes only
    "set_notes_private",  # manage_issue_note(action=set_private)
    # manage_time_entry(action=create), import_time_entries,
    # update_redmine_issue(time_entry)
    "log_time",
    "edit_time_entries",  # manage_time_entry(action=update)
    "manage_versions",  # manage_redmine_version
    "manage_categories",  # manage_issue_category
    "manage_wiki",  # wiki administration; not required by any MCP tool today
    "edit_wiki_pages",  # manage_redmine_wiki_page(action=create|update)
    "rename_wiki_pages",  # manage_redmine_wiki_page(action=rename)
    "delete_wiki_pages",  # manage_redmine_wiki_page(action=delete)
    "add_documents",  # manage_document(action=create)
    "edit_documents",  # manage_document(action=update)
    "delete_documents",  # advertised for parity; manage_document has no
    # delete action yet
    "manage_news",  # manage_redmine_news, delete_redmine_news -- Redmine has
    # no separate create/edit/delete split for news
    "manage_files",  # upload_file, delete_file
    "manage_members",  # manage_project_member
    # --- the project record itself: manage_redmine_project ---
    "add_project",  # manage_redmine_project(action=create)
    "add_subprojects",  # manage_redmine_project(action=create) with parent_id;
    # Redmine gates a subproject on the parent's
    # add_subprojects rather than on add_project
    "edit_project",  # manage_redmine_project(action=update)
    "close_project",  # manage_redmine_project(action=close|reopen)
    # The two permissions below gate a *safe attribute*, not an endpoint:
    # Project's safe_attributes blocks require select_project_publicity for
    # is_public and select_project_modules for enabled_module_names. Redmine
    # silently drops an attribute the caller may not set instead of refusing
    # the request, so a token without them still edits every other field.
    # Advertised so a token can carry them, and deliberately not required in
    # TOOL_SCOPES -- advertised is not the same as required.
    "select_project_publicity",  # manage_redmine_project is_public
    "select_project_modules",  # manage_redmine_project enabled_module_names
    # archive/unarchive are absent by design: Redmine gates
    # ProjectsController#archive and #unarchive on require_admin, and admin is
    # never advertised (see the module docstring). delete_project is absent
    # because no tool deletes a project.
]

# RedmineUP Agile plugin permissions, advertised only when the agile
# feature is explicitly enabled (see below). Kept out of READ_SCOPES so
# a non-agile deployment never advertises a scope Redmine can't resolve.
AGILE_READ_SCOPES: list[str] = [
    "view_agile_queries",  # get_redmine_issue agile fetch:
    # AgileBoardsController#agile_data (GET
    # /issues/{id}/agile_data.json)
]

# AlphaNodes additional_tags plugin permissions, advertised only when the
# tags feature is explicitly enabled (see below). Kept out of READ_SCOPES so
# a deployment without the plugin never advertises a scope Redmine can't
# resolve.
TAGS_READ_SCOPES: list[str] = [
    "view_issue_tags",  # get_redmine_issue tags array: the plugin injects
    # ``tags`` into GET /issues/{id}.json only when the
    # caller holds this permission.
]

# AlphaNodes additional_tags write permissions, advertised only when the tags
# feature is enabled AND the server is not read-only. create_redmine_issue /
# update_redmine_issue accept a ``tag_list``; the plugin's safe_attributes gate
# requires create_issue_tags (may add new tags) or edit_issue_tags (existing
# tags only), so both are advertised to cover either grant.
TAGS_WRITE_SCOPES: list[str] = [
    "create_issue_tags",
    "edit_issue_tags",
]

# RedmineUP CRM plugin permissions, advertised only when the CRM feature is
# explicitly enabled (see below). Kept out of READ_SCOPES so a deployment
# without the plugin never advertises a scope Redmine can't resolve.
#
# manage_contact cannot reach Redmine without these. Redmine intersects the
# token's scopes with the user's role permissions -- Role#allowed_permissions
# is literally ``unscoped & scope`` -- and every contacts endpoint the tool
# calls runs a scope-aware authorization check: ContactsController#index via
# find_optional_project -> authorize_global, #show via Contact#visible?, and
# create / update / destroy via authorize, Contact#editable? and
# Contact#deletable?. With the scopes absent from the token, all seven
# manage_contact actions are denied even for a user whose Redmine role grants
# the permission.
CRM_READ_SCOPES: list[str] = [
    "view_contacts",  # manage_contact(action=list|get): the plugin maps
    # contacts#index and contacts#show to this permission.
    "view_private_contacts",  # Contact.visible_condition also consults this
    # for visibility=2 contacts. Without it, list
    # and get silently omit private contacts that
    # the user's role can otherwise see.
]

# RedmineUP CRM write permissions, advertised only when the CRM feature is
# enabled AND the server is not read-only, matching the WRITE action modes
# manage_contact declares.
CRM_WRITE_SCOPES: list[str] = [
    "add_contacts",  # manage_contact(action=create)
    "edit_contacts",  # manage_contact(action=update), and both association
    # actions: the plugin maps contacts_projects#create
    # and #destroy to edit_contacts, and
    # ContactsProjectsController checks it directly.
    "delete_contacts",  # manage_contact(action=delete)
]

# RedmineUP CRM *deals* permissions, advertised only when the deals feature is
# explicitly enabled. Deals ship inside the CRM plugin but get their own flag
# rather than riding REDMINE_CRM_ENABLED, because the plugin's Light edition
# declares no ``project_module :deals`` and therefore none of these
# permissions. Redmine derives its OAuth scopes from
# ``Redmine::AccessControl.permissions`` and applies
# ``enforce_configured_scopes``, so on a Light install these names are not
# valid scopes at all: the OAuth application cannot hold them and a client
# requesting one fails consent with invalid_scope -- which would take
# manage_contact down with it. Gating separately keeps a Light deployment that
# already sets REDMINE_CRM_ENABLED working untouched.
#
# manage_deal cannot reach Redmine without these. DealsController runs
# ``before_action :authorize, :except => [:index]``, so #show / #create /
# #update / #destroy are denied outright.
# #index is authorized too, but through a different path -- DealsController
# excludes it from ``before_action :authorize`` and then runs
# ``find_optional_project``, whose Redmine implementation calls
# ``authorize_global``. So every action is denied without the permission;
# ``Deal.visible`` narrows what a permitted caller sees, it does not stand in
# for the check.
DEALS_READ_SCOPES: list[str] = [
    "view_deals",  # manage_deal(action=list|get): the plugin maps deals#index
    # and deals#show to this permission. Declared
    # ``:read => true``, so it also applies in closed and
    # archived projects. Also list_deal_statuses: deal_categories#index
    # maps to it; deal_statuses#index is admin-only and no scope grants it.
]

# RedmineUP CRM deal write permissions, advertised only when the deals feature
# is enabled AND the server is not read-only, matching the WRITE action modes
# manage_deal declares.
DEALS_WRITE_SCOPES: list[str] = [
    "add_deals",  # manage_deal(action=create): deals#create
    "edit_deals",  # manage_deal(action=update): deals#update
    "delete_deals",  # manage_deal(action=delete): deals#destroy
    "manage_deals",  # manage_deal_category(action=create|update|delete)
]

# RedmineUP Products *order* permissions, advertised only under
# REDMINE_ORDERS_ENABLED (see ``_env._is_orders_enabled`` for why orders do
# not ride the products flag). manage_order is read-only, so there is no
# write list.
#
# OrdersController authorizes #show against view_orders. #index skips
# ``authorize`` but runs ``find_optional_project``, whose ``authorize_global``
# checks view_orders_list against the token. The rows then come from
# ``Order.visible`` (``Project.allowed_to_condition(user, :view_orders)``),
# which reads the user's roles and not the token, so a token needs only
# view_orders_list to list while the user's role still needs view_orders to
# see any row.
ORDERS_READ_SCOPES: list[str] = [
    "view_orders",  # manage_order(action=get)
    "view_orders_list",  # manage_order(action=list)
]

# RedmineUP Invoices permissions, advertised only under
# REDMINE_INVOICES_ENABLED. The plugin declares them in its own project module
# (``contacts_invoices``). The write list is dropped in read-only mode.
# ``edit_own_invoices``, ``send_invoices`` and the import permissions are not
# advertised: the tools never need them, and a scope this list names that the
# installed plugin version does not define fails consent for the whole list.
INVOICES_READ_SCOPES: list[str] = [
    "view_invoices",  # manage_invoice(action=list|get), manage_invoice_payment
    # (action=list|get): index and show of invoices and invoice_payments
]
INVOICES_WRITE_SCOPES: list[str] = [
    "add_invoices",  # manage_invoice(action=create)
    "edit_invoices",  # manage_invoice(action=update)
    "delete_invoices",  # manage_invoice(action=delete)
    "edit_invoice_payments",  # manage_invoice_payment(action=create|delete)
]

# RedmineUP Finance permissions, advertised only under
# REDMINE_FINANCE_ENABLED (project module ``finance``). Accounts have no
# "add" permission of their own: create, update and bulk edit all check
# ``edit_accounts``.
FINANCE_READ_SCOPES: list[str] = [
    "view_finances",  # manage_finance_account / manage_finance_operation
    # (action=list|get)
]
FINANCE_WRITE_SCOPES: list[str] = [
    "add_operations",  # manage_finance_operation(action=create)
    "edit_operations",  # manage_finance_operation(action=update)
    "delete_operations",  # manage_finance_operation(action=delete)
    # The plugin drops is_approved without it, and refuses any edit of an
    # operation that is already approved (#540). Not required in TOOL_SCOPES:
    # with approval off in the Finance settings nothing checks it.
    "approve_operations",
    "edit_accounts",  # manage_finance_account(action=create|update)
    "delete_accounts",  # manage_finance_account(action=delete)
]

# RedmineUP CRM note permissions, advertised when contacts or deals are
# enabled and the server is not read-only. Reads reuse view_contacts /
# view_deals. notes#create has no authorize filter in the plugin, so
# add_notes is advertised for least surprise rather than because Redmine
# will intersect on it; notes#update and #destroy do check delete_notes.
CRM_NOTES_WRITE_SCOPES: list[str] = [
    "add_notes",  # manage_crm_note(action=create)
    "delete_notes",  # manage_crm_note(action=update|delete)
    "delete_own_notes",  # same, for the note's author
]

# RedmineUP CRM note *edit* permissions, advertised only when
# REDMINE_CRM_NOTE_EDIT_SCOPES is set on top of a CRM flag, and the server is
# not read-only (#450). CRM PRO 4.5.1 checks them for notes#update instead of
# delete_notes. Earlier versions do not define them, and an unknown scope in
# the advertised list fails consent with invalid_scope for every scope, so
# they cannot ride CRM_NOTES_WRITE_SCOPES.
CRM_NOTES_EDIT_SCOPES: list[str] = [
    "edit_notes",  # manage_crm_note(action=update) on CRM 4.5.1+
    "edit_own_notes",  # same, for the note's author
]

# RedmineUP Helpdesk reply permission, advertised when
# REDMINE_HELPDESK_ENABLED is set and the server is not read-only (#431).
# Helpdesk 4.5 denies helpdesk#email_note without send_response, and a token
# only holds the permissions it was granted, whatever the caller's role says.
HELPDESK_WRITE_SCOPES: list[str] = [
    "send_response",  # send_helpdesk_email_reply
]

# RedmineUP Helpdesk ticket permissions, advertised only when
# REDMINE_HELPDESK_TICKETS_ENABLED is set (#378). The flag is separate from
# REDMINE_HELPDESK_ENABLED so that a deployment that only uses
# send_helpdesk_email_reply does not need these: a Redmine OAuth application
# that does not grant an advertised scope fails consent with invalid_scope
# for the whole list.
#
# HelpdeskTicketsController runs ``before_action :authorize`` on show and
# update, and the plugin maps helpdesk_tickets#show to view_helpdesk_tickets
# and #update to edit_helpdesk_tickets. manage_helpdesk_ticket(set_contact)
# also looks the contact up through the CRM plugin, which maps contacts#index
# and #show to view_contacts; view_private_contacts keeps private contacts
# from silently dropping out of that search (the same gap noted for CRM
# above). advertised_scopes() deduplicates against the CRM lists.
HELPDESK_TICKETS_READ_SCOPES: list[str] = [
    # manage_helpdesk_ticket(action=get|set_contact), and the Helpdesk filters
    # and ticket data of list_redmine_issues
    "view_helpdesk_tickets",
    "view_contacts",  # manage_helpdesk_ticket(action=set_contact|create) lookup
    "view_private_contacts",  # same lookup, private contacts
]

HELPDESK_TICKETS_WRITE_SCOPES: list[str] = [
    "edit_helpdesk_tickets",  # manage_helpdesk_ticket(action=set_contact|create)
]


def advertised_scopes() -> list[str]:
    """Return the OAuth scopes to advertise in discovery documents.

    Returns ``READ_SCOPES`` only when ``REDMINE_MCP_READ_ONLY`` is truthy
    (per :func:`_is_read_only_mode`); otherwise ``READ_SCOPES +
    WRITE_SCOPES``. When ``REDMINE_AGILE_ENABLED`` is truthy (per
    :func:`_is_agile_enabled`), the read-only :data:`AGILE_READ_SCOPES`
    are appended in both modes so the OAuth token can reach the agile
    endpoints. Gating on the same flag that gates the agile tools means a
    non-agile Redmine never sees an unrecognized plugin scope. The same
    applies to :data:`TAGS_READ_SCOPES` under ``REDMINE_TAGS_ENABLED``;
    :data:`TAGS_WRITE_SCOPES` are additionally appended unless the server
    is read-only, since they gate ``tag_list`` writes. :data:`CRM_READ_SCOPES`
    follow the same rule under ``REDMINE_CRM_ENABLED`` (per
    :func:`_is_crm_enabled`), with :data:`CRM_WRITE_SCOPES` appended unless
    the server is read-only, since ``manage_contact`` cannot pass Redmine's
    authorization checks without them. :data:`DEALS_READ_SCOPES` and
    :data:`DEALS_WRITE_SCOPES` follow the same shape under a flag of their
    own, ``REDMINE_DEALS_ENABLED`` (per :func:`_is_deals_enabled`), because
    the CRM plugin's Light edition does not define the deal permissions at
    all. :data:`CRM_NOTES_WRITE_SCOPES` are appended when either CRM flag is
    on unless the server is read-only, and :data:`CRM_NOTES_EDIT_SCOPES` on
    top of them only under ``REDMINE_CRM_NOTE_EDIT_SCOPES`` (per
    :func:`_crm_note_edit_scopes_enabled`), because CRM versions before PRO
    4.5.1 do not define the edit permissions. :data:`HELPDESK_WRITE_SCOPES`
    are appended under ``REDMINE_HELPDESK_ENABLED`` unless the server is
    read-only, and
    :data:`HELPDESK_TICKETS_READ_SCOPES` and
    :data:`HELPDESK_TICKETS_WRITE_SCOPES` follow the deals shape under
    ``REDMINE_HELPDESK_TICKETS_ENABLED``. :data:`ORDERS_READ_SCOPES` are
    appended under ``REDMINE_ORDERS_ENABLED`` in both modes; ``manage_order``
    has no write action, so there is no write list.
    :data:`INVOICES_READ_SCOPES` and :data:`INVOICES_WRITE_SCOPES` follow the
    deals shape under ``REDMINE_INVOICES_ENABLED``, and
    :data:`FINANCE_READ_SCOPES` and :data:`FINANCE_WRITE_SCOPES` under
    ``REDMINE_FINANCE_ENABLED``. Extensions registered through
    :mod:`.extensions` append their own lists last, under the same
    enabled/read-only rule, which is where a
    permission an in-house plugin declares for itself enters the list.
    Always returns a fresh list so callers cannot mutate the source of
    truth.
    """
    if _is_read_only_mode():
        scopes = list(READ_SCOPES)
    else:
        scopes = list(READ_SCOPES) + list(WRITE_SCOPES)
    if _is_agile_enabled():
        scopes += list(AGILE_READ_SCOPES)
    if _is_tags_enabled():
        scopes += list(TAGS_READ_SCOPES)
        if not _is_read_only_mode():
            scopes += list(TAGS_WRITE_SCOPES)
    if _is_crm_enabled():
        scopes += list(CRM_READ_SCOPES)
        if not _is_read_only_mode():
            scopes += list(CRM_WRITE_SCOPES)
    if _is_deals_enabled():
        scopes += list(DEALS_READ_SCOPES)
        if not _is_read_only_mode():
            scopes += list(DEALS_WRITE_SCOPES)
    if (_is_crm_enabled() or _is_deals_enabled()) and not _is_read_only_mode():
        scopes += list(CRM_NOTES_WRITE_SCOPES)
        if _crm_note_edit_scopes_enabled():
            scopes += list(CRM_NOTES_EDIT_SCOPES)
    if _is_helpdesk_enabled() and not _is_read_only_mode():
        scopes += list(HELPDESK_WRITE_SCOPES)
    if _is_helpdesk_tickets_enabled():
        scopes += list(HELPDESK_TICKETS_READ_SCOPES)
        if not _is_read_only_mode():
            scopes += list(HELPDESK_TICKETS_WRITE_SCOPES)
    if _is_orders_enabled():
        scopes += list(ORDERS_READ_SCOPES)
    if _is_invoices_enabled():
        scopes += list(INVOICES_READ_SCOPES)
        if not _is_read_only_mode():
            scopes += list(INVOICES_WRITE_SCOPES)
    if _is_finance_enabled():
        scopes += list(FINANCE_READ_SCOPES)
        if not _is_read_only_mode():
            scopes += list(FINANCE_WRITE_SCOPES)

    # Registered extensions come last, in registration order, so a stock
    # deployment -- where there are none -- gets exactly the list above.
    # Imported here rather than at module scope because this function runs
    # while ``server`` is still executing its own body, building the auth
    # provider; ``_extension_registry`` is the half of ``extensions`` that
    # carries no ``.server`` import, so reading it here cannot close a cycle.
    from ._extension_registry import extension_advertised_scopes

    scopes += extension_advertised_scopes()
    # An extension may well need a permission already advertised above.
    # dict.fromkeys keeps the first occurrence, so deduplicating cannot
    # reorder this module's own scopes.
    return list(dict.fromkeys(scopes))


def configured_advertised_scopes() -> list[str]:
    """Return the advertised scopes, optionally narrowed by REDMINE_MCP_SCOPES.

    When ``REDMINE_MCP_SCOPES`` (space-separated) is set, discovery advertises
    exactly that subset instead of the full :func:`advertised_scopes`. This
    lets a deployment whose Redmine OAuth Application enables only a subset of
    permissions advertise a matching ``scopes_supported`` so consent does not
    request scopes the Application never grants (#189). Independent of #185,
    which gates on *token* scopes.

    Every requested scope must be a member of the current-mode
    :func:`advertised_scopes` (respecting read-only / agile / tags gating);
    an out-of-set or unknown entry raises ``RuntimeError`` so the server fails
    fast at boot rather than advertising a scope its own tools cannot use.
    The result preserves :func:`advertised_scopes` ordering and is duplicate
    free, so both discovery documents stay identical and deterministic.
    """
    full = advertised_scopes()
    raw = os.getenv("REDMINE_MCP_SCOPES")
    if raw is None or not raw.strip():
        return full

    requested = raw.split()
    allowed = set(full)
    invalid = [s for s in requested if s not in allowed]
    if invalid:
        raise RuntimeError(
            "REDMINE_MCP_SCOPES contains scope(s) not advertised in this "
            f"mode: {', '.join(dict.fromkeys(invalid))}. Allowed: {', '.join(full)}."
        )

    requested_set = set(requested)
    return [s for s in full if s in requested_set]


# ---------------------------------------------------------------------------
# Per-tool scope enforcement map (#185).
#
# Consumed by ScopeEnforcementMiddleware. Values are either:
#   - frozenset[str]: required scopes regardless of arguments, or
#   - dict[action, frozenset[str]]: per-action requirements for
#     manage_X(action=...) tools; unknown actions pass through so the
#     tool's own invalid-action error surfaces.
#
# Semantics: token must hold ALL scopes in the matching entry.
# frozenset() means any authenticated token may call the tool (no
# Redmine permission gates it, or Redmine itself requires admin and
# admin tokens bypass this map anyway).
#
# Boundary: this map gates each tool's base permission only. Argument-
# conditional permissions (manage_subtasks when parent_issue_id changes,
# create_issue_tags/edit_issue_tags for tag_list, plugin permissions for
# RedmineUP products/contacts/checklists) remain enforced by Redmine's
# own role and scope checks. set_notes_private is the exception, added
# per call by required_scopes_for_call (see _changes_note_privacy).
#
# Anti-drift: tests/test_scope_enforcement.py asserts every registered
# tool is mapped and every enforced scope is advertised.
# ---------------------------------------------------------------------------

ToolScopeEntry = Union[frozenset, Dict[str, frozenset]]

TOOL_SCOPES: Dict[str, ToolScopeEntry] = {
    # --- projects ---
    "list_redmine_projects": frozenset({"view_project"}),
    "get_project_modules": frozenset({"view_project"}),
    "list_project_trackers": frozenset({"view_project"}),
    "summarize_project_status": frozenset({"view_project", "view_issues"}),
    "list_project_members": frozenset({"view_members"}),
    # GET /roles.json needs authentication only.
    "list_redmine_roles": frozenset(),
    # Reads GET /projects/{id}.json?include=issue_custom_fields, so it needs
    # view_project for projects#show. Redmine up to 6.1.3 and 7.0.0 renders
    # the include with no permission check, so requiring view_issues would
    # refuse calls those versions serve, and hide the tool from tools/list for
    # those tokens. 6.1.4 and 7.0.1 omit the array without view_issues on the
    # project, and the tool reports that omission as an error rather than [].
    # view_project being :public => true is not an exemption:
    # Role#allowed_permissions intersects the public permissions with the
    # token's scopes too, so a token carrying no scopes is still refused. Not
    # /custom_fields.json, never called here.
    "list_project_issue_custom_fields": frozenset({"view_project"}),
    "manage_project_member": frozenset({"manage_members"}),
    # Redmine gates GET /projects/.../versions.json on view_issues.
    "list_redmine_versions": frozenset({"view_issues"}),
    "manage_redmine_version": frozenset({"manage_versions"}),
    # Each action's own endpoint gate, and nothing more. add_subprojects is
    # argument-conditional (create with a parent_id), and the two
    # select_project_* permissions gate individual fields, so both stay with
    # Redmine's own checks per the boundary stated above.
    "manage_redmine_project": {
        "create": frozenset({"add_project"}),
        "update": frozenset({"edit_project"}),
        "close": frozenset({"close_project"}),
        "reopen": frozenset({"close_project"}),
    },
    # --- issues ---
    "list_redmine_issues": frozenset({"view_issues"}),
    "get_redmine_issue": frozenset({"view_issues"}),
    "list_subtasks": frozenset({"view_issues"}),
    "list_redmine_queries": frozenset({"view_issues"}),
    "get_gantt_chart": frozenset({"view_issues"}),
    "search_redmine_issues": frozenset({"search_project"}),
    # A custom field passed by name in `fields` is resolved by reading
    # projects#show (view_project) -- and, on update, issues#show
    # (view_issues) first. Argument-conditional, so not required here; the
    # tools report a denied lookup themselves and write nothing.
    "create_redmine_issue": frozenset({"add_issues"}),
    "copy_issue": frozenset({"view_issues", "copy_issues", "add_issues"}),
    "update_redmine_issue": frozenset({"edit_issues"}),
    "delete_redmine_issue": frozenset({"delete_issues"}),
    "get_private_notes": frozenset({"view_issues", "view_private_notes"}),
    "manage_issue_relation": {
        "list": frozenset({"view_issues"}),
        "create": frozenset({"manage_issue_relations"}),
        "delete": frozenset({"manage_issue_relations"}),
    },
    "manage_issue_watcher": {
        "add": frozenset({"add_issue_watchers"}),
        "remove": frozenset({"delete_issue_watchers"}),
    },
    "manage_issue_note": {
        "edit": frozenset({"edit_issue_notes"}),
        "set_private": frozenset({"set_notes_private"}),
    },
    "manage_issue_category": {
        "list": frozenset({"view_issues"}),
        "create": frozenset({"manage_categories"}),
        "update": frozenset({"manage_categories"}),
        "delete": frozenset({"manage_categories"}),
    },
    # --- search ---
    "search_entire_redmine": frozenset({"search_project"}),
    # --- enumerations (authentication only, no Redmine permission) ---
    "list_redmine_trackers": frozenset(),
    "list_redmine_issue_statuses": frozenset(),
    "list_redmine_issue_priorities": frozenset(),
    # GET /users.json is admin-gated by Redmine itself.
    "list_redmine_users": frozenset(),
    # GET /users/current.json is exempt from UsersController's require_admin
    # filter and resolves 'current' behind a bare require_login, so any token
    # may call it. include_memberships does not change that: the memberships
    # block in app/views/users/show.api.rsb has no permission check, and
    # Redmine already narrows the list with Project.visible_condition for the
    # caller. view_members would be the wrong scope to require -- it gates
    # GET /projects/:id/memberships.json, i.e. reading who else is a member,
    # and demanding it would deny a call Redmine itself allows.
    "get_current_user": frozenset(),
    # --- meta ---
    "get_mcp_server_info": frozenset(),
    # --- files / attachments ---
    "get_redmine_attachment": frozenset({"view_files"}),
    "list_files": frozenset({"view_files"}),
    # Reserves a local staging slot and hands back a single-use ticket; it
    # touches no Redmine resource. Whatever the staged file is later
    # attached to is scoped where that attach happens.
    "create_upload_ticket": frozenset(),
    "upload_file": frozenset({"manage_files"}),
    "delete_file": frozenset({"manage_files"}),
    # Local attachment-store maintenance; no Redmine call. Registered
    # only when REDMINE_MCP_EXPOSE_ADMIN_TOOLS is truthy.
    "cleanup_attachment_files": frozenset(),
    # --- documents ---
    "manage_document": {
        "list": frozenset({"view_documents"}),
        "get": frozenset({"view_documents"}),
        "create": frozenset({"add_documents"}),
        "update": frozenset({"edit_documents"}),
    },
    # --- wiki ---
    "manage_redmine_wiki_page": {
        "list": frozenset({"view_wiki_pages"}),
        "get": frozenset({"view_wiki_pages"}),
        "create": frozenset({"edit_wiki_pages"}),
        "update": frozenset({"edit_wiki_pages"}),
        "rename": frozenset({"rename_wiki_pages"}),
        "delete": frozenset({"delete_wiki_pages"}),
    },
    # --- time tracking ---
    "list_time_entries": frozenset({"view_time_entries"}),
    "list_time_entry_activities": frozenset({"view_time_entries"}),
    "import_time_entries": frozenset({"log_time"}),
    "manage_time_entry": {
        "create": frozenset({"log_time"}),
        "update": frozenset({"edit_time_entries"}),
    },
    # --- news ---
    "list_redmine_news": frozenset({"view_news"}),
    "get_redmine_news": frozenset({"view_news"}),
    # Redmine gates every news mutation behind the single manage_news
    # permission, so the per-action split carries the same scope twice
    # rather than pretending there is a finer one.
    "manage_redmine_news": {
        "create": frozenset({"manage_news"}),
        "update": frozenset({"manage_news"}),
    },
    "delete_redmine_news": frozenset({"manage_news"}),
    # --- checklists (RedmineUP plugin; vendor scopes are not advertised,
    # so gate on the host-issue permissions; the plugin's own
    # view_checklists/edit_checklists checks remain with Redmine) ---
    "get_checklist": frozenset({"view_issues"}),
    "create_checklist_item": frozenset({"edit_issues"}),
    "update_checklist_item": frozenset({"edit_issues"}),
    # --- helpdesk (RedmineUP plugin; the reply is recorded as an issue
    # journal, so gate on add_issue_notes. Helpdesk 4.5 also checks
    # send_response; that is advertised but not required here, because older
    # versions check no permission of their own (#301) and requiring it would
    # hide the tool from a token that can still send. A status_id change is
    # left to Redmine) ---
    "send_helpdesk_email_reply": frozenset({"add_issue_notes"}),
    # Helpdesk tickets (#378). Both actions read /issues/:id first (the
    # plugin's own lookup skips issue visibility), then helpdesk_tickets#show,
    # which only view_helpdesk_tickets grants; set_contact adds the contact
    # lookup and helpdesk_tickets#update. The scopes are advertised under the
    # same flag that makes the tool visible, so requiring them cannot hide it
    # on a deployment that never advertises them. create reads the project
    # and the contact, then calls helpdesk_tickets#create, which the plugin
    # gates on edit_helpdesk_tickets alone; add_issues is required here as
    # well because the call creates an issue.
    "manage_helpdesk_ticket": {
        "get": frozenset({"view_issues", "view_helpdesk_tickets"}),
        "set_contact": frozenset(
            {
                "view_issues",
                "view_helpdesk_tickets",
                "edit_helpdesk_tickets",
                "view_contacts",
            }
        ),
        "create": frozenset({"add_issues", "view_contacts", "edit_helpdesk_tickets"}),
    },
    # --- products / CRM (RedmineUP plugins; Redmine enforces its own
    # plugin permissions, so these stay unrequired here. CRM scopes ARE
    # advertised when REDMINE_CRM_ENABLED is set, so the token can reach
    # the contacts and deals endpoints at all, but requiring them in this
    # map would gate the tool on a scope that a CRM-disabled deployment
    # never advertises; the same applies to manage_deal under
    # REDMINE_DEALS_ENABLED. Product scopes are not advertised at all yet.) ---
    "manage_product": frozenset(),
    "manage_contact": frozenset(),
    "list_contact_tags": frozenset(),
    "manage_deal": frozenset(),
    "list_deal_statuses": frozenset(),
    "manage_deal_category": frozenset(),
    "add_deal_product": frozenset(),
    "manage_crm_note": frozenset(),
    "list_crm_queries": frozenset(),
    # Products plugin orders. Unlike the CRM tools above, manage_order does
    # require its scopes: they are advertised only under REDMINE_ORDERS_ENABLED,
    # the same flag that lists the tool, so requiring them cannot hide it on a
    # deployment that never advertises them (the manage_helpdesk_ticket
    # precedent). Each action needs the one scope its controller action
    # checks against the token; see ORDERS_READ_SCOPES.
    "manage_order": {
        "list": frozenset({"view_orders_list"}),
        "get": frozenset({"view_orders"}),
    },
    # RedmineUP Invoices. Each write action also lists view_invoices because
    # the tool re-reads the invoice after every write; create also needs
    # view_project for the project check. Advertised only under
    # REDMINE_INVOICES_ENABLED, the flag that lists the tool.
    "manage_invoice": {
        "list": frozenset({"view_invoices"}),
        "get": frozenset({"view_invoices"}),
        "create": frozenset({"add_invoices", "view_invoices", "view_project"}),
        "update": frozenset({"edit_invoices", "view_invoices"}),
        "delete": frozenset({"delete_invoices", "view_invoices"}),
    },
    # Payments: create and delete check edit_invoice_payments; both re-read
    # the invoice, so they also need view_invoices.
    "manage_invoice_payment": {
        "list": frozenset({"view_invoices"}),
        "get": frozenset({"view_invoices"}),
        "create": frozenset({"edit_invoice_payments", "view_invoices"}),
        "delete": frozenset({"edit_invoice_payments", "view_invoices"}),
    },
    # RedmineUP Finance accounts. Writes also list view_finances (the tool
    # re-reads after every write); create also needs view_project for the
    # project check. Accounts have no add permission: create and update both
    # check edit_accounts.
    "manage_finance_account": {
        "list": frozenset({"view_finances"}),
        "get": frozenset({"view_finances"}),
        "create": frozenset({"edit_accounts", "view_finances", "view_project"}),
        "update": frozenset({"edit_accounts", "view_finances"}),
        "delete": frozenset({"delete_accounts", "view_finances"}),
    },
    # RedmineUP Finance operations. Writes also list view_finances (the tool
    # re-reads after every write); create also needs view_project for the
    # project check.
    "manage_finance_operation": {
        "list": frozenset({"view_finances"}),
        "get": frozenset({"view_finances"}),
        "create": frozenset({"add_operations", "view_finances", "view_project"}),
        "update": frozenset({"edit_operations", "view_finances"}),
        "delete": frozenset({"delete_operations", "view_finances"}),
    },
    # --- MCP Apps (read-only issue queries) ---
    "show_triage_board": frozenset({"view_issues"}),
    "get_triage_board_data": frozenset({"view_issues"}),
    "show_project_dashboard": frozenset({"view_issues"}),
    "get_project_dashboard_data": frozenset({"view_issues"}),
    "show_project_timeline": frozenset({"view_issues"}),
    "get_project_timeline_data": frozenset({"view_issues"}),
}


def scopes_for_action(
    entry: ToolScopeEntry, arguments: Optional[dict]
) -> Optional[frozenset]:
    """Resolve the scope requirement for one call.

    Flat entries apply regardless of arguments. Dict entries key on the
    call's ``action`` argument; an unknown or missing action returns
    ``None`` (pass through) so the tool's own invalid-action or
    missing-argument error surfaces instead of a scope denial.
    """
    if isinstance(entry, dict):
        action = (arguments or {}).get("action")
        if not isinstance(action, str):
            # Non-string actions cannot match a map key; pass through so
            # argument validation rejects them cleanly.
            return None
        return entry.get(action)
    return entry


def tool_visible(entry: ToolScopeEntry, token_scopes: set) -> bool:
    """True when a token can invoke the tool (any action, for dict entries)."""
    if isinstance(entry, dict):
        return any(req <= token_scopes for req in entry.values())
    return entry <= token_scopes


# update_redmine_issue carve-out (#185 review): a notes-only update is
# Redmine's "add a comment" operation. Redmine gates it on
# add_issue_notes (Issue#notes_addable?), not edit_issues, so a
# commenter token must pass and an edit-only token must be denied,
# mirroring Redmine's own check. Attaching uploads, touching any other
# field, or setting the description through description_edits or
# description_upload_id remains a real edit: the tool body turns those
# into a description write after this check has run.
_NOTES_ONLY_FIELDS = frozenset({"notes", "private_notes"})
_NOTES_ONLY_SCOPES = frozenset({"add_issue_notes"})
_UPDATE_WRITE_PARAMS = ("uploads", "description_edits", "description_upload_id")


def _is_notes_only_update(arguments: Optional[dict]) -> bool:
    args = arguments or {}
    fields = args.get("fields")
    if not isinstance(fields, dict) or not fields:
        return False
    if any(args.get(name) is not None for name in _UPDATE_WRITE_PARAMS):
        return False
    return set(fields) <= _NOTES_ONLY_FIELDS


# Note privacy: Redmine applies private_notes only for set_notes_private,
# and in api-key-login mode the key carries the user's whole role, so the
# token scope is the only thing narrowing it. A private note on an issue
# update, or any privacy change on a note edit, needs the scope too.
_NOTE_PRIVACY_SCOPES = frozenset({"set_notes_private"})


def _changes_note_privacy(tool_name: str, arguments: Optional[dict]) -> bool:
    args = arguments or {}
    if tool_name == "update_redmine_issue":
        fields = args.get("fields")
        return isinstance(fields, dict) and bool(fields.get("private_notes"))
    if tool_name == "manage_issue_note" and args.get("action") == "edit":
        return args.get("private_notes") is not None
    return False


# manage_issue_note edit carve-out (#460): Redmine's Journal#editable_by?
# allows edit_issue_notes, or edit_own_issue_notes when the note belongs to
# the user. A token with only edit_own_issue_notes must pass, and Redmine
# checks if the note belongs to the user.
_OWN_NOTE_EDIT_SCOPES = frozenset({"edit_own_issue_notes"})


def _is_note_edit(tool_name: str, arguments: Optional[dict]) -> bool:
    return (
        tool_name == "manage_issue_note" and (arguments or {}).get("action") == "edit"
    )


# list_redmine_issues with a Helpdesk filter or ticket data: Redmine ignores the
# filter, and refuses the data, for a token without this scope. Asked for only
# on the calls that need it.
_HELPDESK_ISSUE_LIST_SCOPES = frozenset({"view_helpdesk_tickets"})


def _reads_helpdesk_tickets(tool_name: str, arguments: Optional[dict]) -> bool:
    if tool_name != "list_redmine_issues" or not _is_helpdesk_tickets_enabled():
        return False
    args = arguments or {}
    if wants_helpdesk_ticket(args.get("include_helpdesk_ticket"), args.get("fields")):
        return True
    filters = args.get("filters")
    return isinstance(filters, dict) and bool(helpdesk_filters_in(filters))


_TIME_ENTRY_SCOPES = frozenset({"log_time"})


def _logs_time_on_update(tool_name: str, arguments: Optional[dict]) -> bool:
    if tool_name != "update_redmine_issue":
        return False
    time_entry = (arguments or {}).get("time_entry")
    return isinstance(time_entry, dict) and bool(time_entry)


def required_scopes_for_call(
    tool_name: str,
    entry: ToolScopeEntry,
    arguments: Optional[dict],
    token_scopes: Optional[set] = None,
) -> Optional[frozenset]:
    """Scope requirement for one call: per-tool carve-outs, then the map.

    ``token_scopes`` selects between alternative requirements. A note edit
    requires ``edit_own_issue_notes`` instead of ``edit_issue_notes`` when
    the token holds only the former.
    """
    required = _base_scopes_for_call(tool_name, entry, arguments, token_scopes)
    if required is not None and _changes_note_privacy(tool_name, arguments):
        required = required | _NOTE_PRIVACY_SCOPES
    if required is not None and _logs_time_on_update(tool_name, arguments):
        required = required | _TIME_ENTRY_SCOPES
    return required


def _base_scopes_for_call(
    tool_name: str,
    entry: ToolScopeEntry,
    arguments: Optional[dict],
    token_scopes: Optional[set],
) -> Optional[frozenset]:
    if tool_name == "update_redmine_issue" and _is_notes_only_update(arguments):
        return _NOTES_ONLY_SCOPES
    required = scopes_for_action(entry, arguments)
    if required is not None and _reads_helpdesk_tickets(tool_name, arguments):
        return required | _HELPDESK_ISSUE_LIST_SCOPES
    if (
        required is not None
        and token_scopes is not None
        and _is_note_edit(tool_name, arguments)
        and not required <= token_scopes
        and _OWN_NOTE_EDIT_SCOPES <= token_scopes
    ):
        return _OWN_NOTE_EDIT_SCOPES
    return required


# Redmine's OAuth default scopes are its public permissions
# (config/initializers/30-redmine.rb: default_scopes(*Redmine::AccessControl
# .public_permissions.map(&:name))), the same three on 6.1 and 7.0. A client
# that requests no scopes in the oauth modes ends up with exactly these, and
# then sees only the few tools they allow. A plugin that adds a public
# permission puts its grant outside this set, so the hint below stays silent.
REDMINE_DEFAULT_SCOPES = frozenset({"view_project", "search_project", "view_members"})
_DEFAULT_SCOPE_HINT_MODES = frozenset({"oauth", "oauth-proxy"})
_DEFAULT_SCOPE_HINT = (
    "This token has only Redmine's default scopes. If your client did not "
    "request any scopes, configure it to request the ones this server lists "
    "in scopes_supported, then sign in again."
)


def default_scope_hint(granted: Iterable[str], auth_mode: str) -> Optional[str]:
    """Explain a token that holds only Redmine's default scopes, or None.

    Only the oauth modes: in api-key-login a client that requests no scopes is
    granted the full advertised list, so the explanation would be wrong there.
    """
    if auth_mode not in _DEFAULT_SCOPE_HINT_MODES:
        return None
    granted_set = set(granted)
    if granted_set and granted_set <= REDMINE_DEFAULT_SCOPES:
        return _DEFAULT_SCOPE_HINT
    return None


def tool_visible_for(tool_name: str, entry: ToolScopeEntry, token_scopes: set) -> bool:
    """Visibility for tools/list, including per-tool carve-outs."""
    if tool_name == "update_redmine_issue":
        return tool_visible(entry, token_scopes) or (_NOTES_ONLY_SCOPES <= token_scopes)
    if tool_name == "manage_issue_note":
        return tool_visible(entry, token_scopes) or (
            _OWN_NOTE_EDIT_SCOPES <= token_scopes
        )
    return tool_visible(entry, token_scopes)
