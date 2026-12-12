"""RedmineUP Finance plugin tools (REDMINE_FINANCE_ENABLED gated).

``manage_finance_account`` covers accounts and ``manage_finance_operation``
covers the operations booked against them. The plugin is not a python-redmine
resource, so every call goes through :func:`.._plugin_rest.plugin_request`.

The plugin answers updates and deletes with an empty ``200`` even when it did
nothing (an account that still has operations is not deleted, for one), so
every write re-reads the record and reports what it found.
"""

from typing import Any, Dict, Literal, Optional, Union

from redminelib.exceptions import ResourceNotFoundError

from .._decorators import ActionMode, action_dispatch
from .._env import _is_finance_enabled
from .._errors import _handle_redmine_error
from .._offload import offloaded
from .._plugin_rest import as_dict, plugin_request, resolve_project
from .._plugin_visibility import plugin_tag
from .._serialization import _named_ref, _safe_isoformat, wrap_insecure_content
from .._validation import _is_positive_int, _is_valid_project_id
from ..server import mcp

_FINANCE_DISABLED_ERROR = {
    "error": (
        "Finance support is disabled. "
        "Set REDMINE_FINANCE_ENABLED=true to enable it. "
        "Requires the RedmineUP Finance plugin."
    )
}

# ``project_id`` and ``amount`` are also safe attributes of an account, but an
# account's project is fixed at creation here and its amount follows its
# operations, so neither is writable through update.
_ACCOUNT_WRITABLE_FIELDS = ("name", "description", "currency")


def _account_to_dict(account: Any) -> Dict[str, Any]:
    """Serialize a Finance plugin account into a stable dict.

    ``description`` is free text and is wrapped in boundary tags; ``name`` is
    label-shaped and returned verbatim.
    """
    if not isinstance(account, dict):
        return {}
    return {
        "id": account.get("id"),
        "name": account.get("name", ""),
        "description": wrap_insecure_content(account.get("description") or ""),
        "amount": account.get("amount"),
        "currency": account.get("currency"),
        "project": _named_ref(account.get("project")) or None,
        "assigned_to": _named_ref(account.get("assigned_to")) or None,
        "created_at": _safe_isoformat(account.get("created_at")),
        "updated_at": _safe_isoformat(account.get("updated_at")),
    }


def _read_account(account_id: int) -> Dict[str, Any]:
    return as_dict(
        as_dict(plugin_request("get", f"/accounts/{account_id}.json")).get("account")
    )


@offloaded
def _list_accounts_action(
    project_id: Optional[Union[str, int]] = None, **_: Any
) -> Dict[str, Any]:
    if project_id is not None and not _is_valid_project_id(project_id):
        return {
            "error": (
                "project_id must be a non-empty string identifier or "
                "positive integer."
            )
        }
    params: Dict[str, Any] = {}
    if project_id is not None:
        params["project_id"] = project_id
    try:
        envelope = as_dict(plugin_request("get", "/accounts.json", params=params))
        raw = envelope.get("accounts")
        raw = raw if isinstance(raw, list) else []
        accounts = [_account_to_dict(x) for x in raw]
        total = envelope.get("total_count")
        return {
            "accounts": accounts,
            "total_count": total if isinstance(total, int) else len(accounts),
        }
    except Exception as e:
        return _handle_redmine_error(
            e, "listing finance accounts", {"resource_type": "accounts"}
        )


@offloaded
def _get_account_action(account_id: Optional[int] = None, **_: Any) -> Dict[str, Any]:
    if not _is_positive_int(account_id):
        return {"error": "account_id must be a positive integer."}
    try:
        account = _read_account(account_id)
        if not account:
            return {"error": f"Account {account_id} not found."}
        return _account_to_dict(account)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"fetching account {account_id}",
            {"resource_type": "account", "resource_id": account_id},
        )


@offloaded
def _create_account_action(
    project_id: Optional[Union[str, int]] = None,
    name: Optional[str] = None,
    currency: Optional[str] = None,
    description: Optional[str] = None,
    **_: Any,
) -> Dict[str, Any]:
    if not isinstance(name, str) or not name.strip():
        return {"error": "name is required."}
    if project_id is None:
        return {"error": "project_id is required."}
    resolved = resolve_project(project_id, "finance")
    if isinstance(resolved, dict):
        return resolved
    body: Dict[str, Any] = {"name": name, "project_id": resolved}
    if currency is not None:
        body["currency"] = currency
    if description is not None:
        body["description"] = description
    try:
        payload = plugin_request("post", "/accounts.json", body={"account": body})
        account = as_dict(as_dict(payload).get("account"))
        return _account_to_dict(account) if account else {"success": True}
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"creating account '{name}'",
            {"resource_type": "account", "resource_id": name},
        )


@offloaded
def _update_account_action(
    account_id: Optional[int] = None,
    fields: Optional[Dict[str, Any]] = None,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(account_id):
        return {"error": "account_id must be a positive integer."}
    if not isinstance(fields, dict) or not fields:
        return {"error": "fields must be a non-empty dict."}
    filtered = {k: v for k, v in fields.items() if k in _ACCOUNT_WRITABLE_FIELDS}
    if not filtered:
        return {
            "error": (
                "No writable fields provided. Allowed fields: "
                f"{list(_ACCOUNT_WRITABLE_FIELDS)}"
            )
        }
    try:
        plugin_request(
            "put", f"/accounts/{account_id}.json", body={"account": filtered}
        )
        return {
            "updated_fields": list(filtered.keys()),
            "account": _account_to_dict(_read_account(account_id)),
        }
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"updating account {account_id}",
            {"resource_type": "account", "resource_id": account_id},
        )


@offloaded
def _delete_account_action(
    account_id: Optional[int] = None, **_: Any
) -> Dict[str, Any]:
    if not _is_positive_int(account_id):
        return {"error": "account_id must be a positive integer."}
    context = {"resource_type": "account", "resource_id": account_id}
    try:
        plugin_request("delete", f"/accounts/{account_id}.json")
    except Exception as e:
        return _handle_redmine_error(e, f"deleting account {account_id}", context)
    try:
        still_there = _read_account(account_id)
    except ResourceNotFoundError:
        return {"deleted": True, "account_id": account_id}
    except Exception as e:
        return _handle_redmine_error(
            e, f"confirming delete of account {account_id}", context
        )
    if not still_there:
        return {"deleted": True, "account_id": account_id}
    return {
        "error": (
            f"Account {account_id} still exists after the delete request. The "
            "plugin refuses to delete an account that has operations, and still "
            "answers success: delete its operations first."
        )
    }


@action_dispatch(
    {
        "list": ActionMode.READ,
        "get": ActionMode.READ,
        "create": ActionMode.WRITE,
        "update": ActionMode.WRITE,
        "delete": ActionMode.DELETE,
    }
)
async def _manage_finance_account_dispatch(action: str, **kwargs: Any) -> Any:
    return {
        "list": _list_accounts_action,
        "get": _get_account_action,
        "create": _create_account_action,
        "update": _update_account_action,
        "delete": _delete_account_action,
    }


@mcp.tool(tags={plugin_tag("finance")})
async def manage_finance_account(
    action: Literal["list", "get", "create", "update", "delete"],
    account_id: Optional[int] = None,
    project_id: Optional[Union[str, int]] = None,
    name: Optional[str] = None,
    currency: Optional[str] = None,
    description: Optional[str] = None,
    fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """RedmineUP Finance plugin accounts tool. Combined CRUD-by-action.

    Actions: ``list``, ``get``, ``create``, ``update``, ``delete``. Requires
    ``REDMINE_FINANCE_ENABLED=true``, the RedmineUP Finance plugin and the
    ``finance`` project module on the project.

    The accounts list is not paged: the plugin returns every account the
    caller can see. An account's ``amount`` follows its operations and cannot
    be set. Every write returns what a re-read shows, because the plugin
    answers an empty success even when it did nothing.

    Args:
        action: Which operation to run.
        account_id: The account to act on. Required by ``get``, ``update``
            and ``delete``.
        project_id: ``list``: restrict to accounts of this project (identifier
            or id). ``create``: required, the project the account belongs to;
            it must be active and have the finance module.
        name: ``create`` only, required. The account's name.
        currency: ``create`` only. Currency code such as ``"USD"``.
        description: ``create`` only. Free text.
        fields: ``update`` only. Allowed keys: ``name``, ``description``,
            ``currency``. Any other key (including ``project_id`` and
            ``amount``) is dropped; check ``updated_fields``.

    Returns:
        ``list`` ``{"accounts": [...], "total_count": N}``; ``get`` and
        ``create`` one account dict; ``update`` ``{"updated_fields": [...],
        "account": {...}}``; ``delete`` ``{"deleted": true, "account_id": N}``
        only when the account is gone. An account that still has operations
        is not deleted: the result is an error naming that.
    """
    if not _is_finance_enabled():
        return dict(_FINANCE_DISABLED_ERROR)
    return await _manage_finance_account_dispatch(
        action,
        account_id=account_id,
        project_id=project_id,
        name=name,
        currency=currency,
        description=description,
        fields=fields,
    )
