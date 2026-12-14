"""RedmineUP Finance plugin tools (REDMINE_FINANCE_ENABLED gated).

``manage_finance_account`` covers accounts and ``manage_finance_operation``
covers the operations booked against them. The plugin is not a python-redmine
resource, so every call goes through :func:`.._plugin_rest.plugin_request`.

The plugin answers updates and deletes with an empty ``200`` even when it did
nothing (an account that still has operations is not deleted, for one), so
every write re-reads the record and reports what it found.
"""

import re
from datetime import date, datetime, timezone
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import Field
from redminelib.exceptions import ResourceNotFoundError

from .._decorators import ActionMode, action_dispatch
from .._env import _is_finance_enabled
from .._errors import _handle_redmine_error
from .._offload import offloaded
from .._plugin_rest import as_dict, plugin_request, resolve_project
from .._plugin_visibility import plugin_tag
from .._serialization import (
    _named_ref,
    _pagination_info,
    _payload_int,
    _safe_isoformat,
    wrap_insecure_content,
)
from .._validation import (
    _is_positive_int,
    _is_valid_project_id,
    _reject_non_scalar_filter_values,
)
from ..server import mcp
from ._plugin_custom_fields import (
    custom_fields_out,
    custom_fields_problem,
    custom_fields_state,
)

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

_OPERATION_WRITABLE_FIELDS = (
    "amount",
    "operation_date",
    "description",
    "category_id",
    "income",
    "contact_id",
    "is_approved",
    "custom_fields",
)
_OPERATION_TYPES = {"income": 1, "expense": 0}
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$")
# The widest gap between a user's time zone and UTC (UTC-12 to UTC+14).
_MAX_ZONE_OFFSET_SECONDS = 14 * 3600
_LIMIT_CAP = 100
_NO_CATEGORY_LIST = (
    "Redmine's REST API cannot list operation categories; use the category id "
    "shown on an existing operation (list or get) or in Redmine's Finance "
    "settings."
)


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


# --- operations --------------------------------------------------------------


def _operation_to_dict(operation: Any) -> Dict[str, Any]:
    """Serialize a Finance plugin operation into a stable dict.

    ``description`` is free text and is wrapped in boundary tags.
    ``operation_date`` is kept as the plugin sends it.
    """
    if not isinstance(operation, dict):
        return {}
    category = operation.get("category")
    return {
        "id": operation.get("id"),
        "is_income": operation.get("is_income"),
        "is_approved": operation.get("is_approved"),
        "amount": operation.get("amount"),
        "currency": operation.get("currency"),
        "operation_date": _safe_isoformat(operation.get("operation_date")),
        "description": wrap_insecure_content(operation.get("description") or ""),
        "category": (
            {**_named_ref(category), "full_name": category.get("full_name")}
            if isinstance(category, dict)
            else None
        ),
        "account": _named_ref(operation.get("account")) or None,
        "author": _named_ref(operation.get("author")) or None,
        "contact": _named_ref(operation.get("contact")) or None,
        "assigned_to": _named_ref(operation.get("assigned_to")) or None,
        "created_at": _safe_isoformat(operation.get("created_at")),
        "updated_at": _safe_isoformat(operation.get("updated_at")),
        "custom_fields": custom_fields_out(operation),
    }


def _read_operation(operation_id: int) -> Dict[str, Any]:
    return as_dict(
        as_dict(plugin_request("get", f"/operations/{operation_id}.json")).get(
            "operation"
        )
    )


def _checked_date(value: Any, name: str) -> Optional[str]:
    """An error message if ``value`` is not a real ``YYYY-MM-DD`` date."""
    if not isinstance(value, str) or not _DATE_PATTERN.match(value):
        return f"{name} must be YYYY-MM-DD."
    try:
        date.fromisoformat(value)
    except ValueError:
        return f"{name} is not a real date."
    return None


def _checked_operation_date(value: Any) -> Optional[str]:
    """An error message unless ``value`` is ``YYYY-MM-DD`` or with ``HH:MM``."""
    if isinstance(value, str) and _DATETIME_PATTERN.match(value):
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return "operation_date is not a real date and time."
        return None
    problem = _checked_date(value, "operation_date")
    if problem and "YYYY-MM-DD" in problem:
        return "operation_date must be YYYY-MM-DD or YYYY-MM-DD HH:MM."
    return problem


def _checked_amount(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return "amount must be a number greater than 0."
    return None


def _field_errors(fields: Dict[str, Any]) -> Optional[str]:
    """Validate the values of an operation payload; ``None`` when all are fine."""
    if "amount" in fields and _checked_amount(fields["amount"]):
        return _checked_amount(fields["amount"])
    if "operation_date" in fields:
        problem = _checked_operation_date(fields["operation_date"])
        if problem:
            return problem
    for key in ("category_id", "account_id", "contact_id"):
        if key in fields and not _is_positive_int(fields[key]):
            return f"{key} must be a positive integer."
    for key in ("income", "is_approved"):
        if key in fields and not isinstance(fields[key], bool):
            return f"{key} must be true or false."
    if "custom_fields" in fields:
        return custom_fields_problem(fields["custom_fields"])
    return None


def _operation_state(after: Dict[str, Any], key: str, wanted: Any) -> Optional[bool]:
    """Did the re-read show ``wanted`` for ``key``? ``None`` when it cannot say."""
    if key == "amount":
        try:
            return float(after.get("amount")) == float(wanted)
        except (TypeError, ValueError):
            return False
    if key == "operation_date":
        return _operation_date_state(after.get("operation_date"), wanted)
    if key == "is_approved":
        return after.get("is_approved") == wanted
    if key == "custom_fields":
        return custom_fields_state(after, wanted)
    if key == "description":
        return (after.get("description") or "") == wanted
    if key == "income":
        return after.get("is_income") == wanted
    refs = {"category_id": "category", "account_id": "account", "contact_id": "contact"}
    ref = after.get(refs[key])
    if not isinstance(ref, dict):
        return None if key == "contact_id" and "contact" not in after else False
    return ref.get("id") == wanted


def _operation_date_state(seen_raw: Any, wanted: str) -> Optional[bool]:
    """Compare a re-read ``operation_date`` with the value sent.

    The plugin parses the value in the user's time zone and the API renders
    UTC, so the stored moment can differ from what was sent by up to a time
    zone offset. An exact match is applied; a gap a time zone could explain is
    ``None`` (unverified); anything else is not applied.
    """
    text = str(seen_raw or "")
    if len(wanted) == 10:
        try:
            seen_day = date.fromisoformat(text[:10])
            asked_day = date.fromisoformat(wanted)
        except ValueError:
            return False
        if seen_day == asked_day:
            return True
        return None if abs((seen_day - asked_day).days) == 1 else False
    try:
        seen = datetime.fromisoformat(text.replace("Z", "+00:00"))
        asked = datetime.fromisoformat(wanted)
    except ValueError:
        return False
    if seen.tzinfo is not None:
        seen = seen.astimezone(timezone.utc).replace(tzinfo=None)
    gap = abs((seen - asked).total_seconds())
    if gap == 0:
        return True
    return None if gap <= _MAX_ZONE_OFFSET_SECONDS else False


def _approval_query(
    approved: Any, params: Dict[str, Any], filters: Dict[str, Any]
) -> Dict[str, Any]:
    """Build the long-form ``f[]`` query that can widen the approval filter.

    With approval enabled in the Finance settings, the plugin lists only
    approved operations, and its short ``is_approved=*`` filter is not
    understood. The long form (``set_filter``, ``f[]``, ``op[...]``,
    ``v[...][]``) replaces the default filter but also ignores the short
    filters, so the other filters move into it too.
    """
    query: Dict[str, Any] = {
        k: v for k, v in params.items() if k in ("limit", "offset", "project_id")
    }
    names = ["is_approved"]
    query["set_filter"] = 1
    if approved == "any":
        query["op[is_approved]"] = "*"
    else:
        query["op[is_approved]"] = "="
        query["v[is_approved][]"] = ["1" if approved else "0"]
    for key, value in filters.items():
        names.append(key)
        query[f"op[{key}]"] = "="
        query[f"v[{key}][]"] = [str(value)]
    query["f[]"] = names
    return query


@offloaded
def _list_operations_action(
    project_id: Optional[Union[str, int]] = None,
    account_id: Optional[int] = None,
    contact_id: Optional[int] = None,
    operation_type: Optional[str] = None,
    approved: Any = None,
    limit: int = _LIMIT_CAP,
    offset: int = 0,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(limit) or limit > _LIMIT_CAP:
        return {"error": f"limit must be an integer from 1 to {_LIMIT_CAP}."}
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return {"error": "offset must be a non-negative integer."}
    if approved is not None and approved not in (True, False, "any"):
        return {"error": 'approved must be true, false or "any".'}
    if isinstance(approved, int) and not isinstance(approved, bool):
        return {"error": 'approved must be true, false or "any".'}
    supplied = {
        key: value
        for key, value in (
            ("project_id", project_id),
            ("account_id", account_id),
            ("contact_id", contact_id),
            ("operation_type", operation_type),
        )
        if value is not None
    }
    error = _reject_non_scalar_filter_values(supplied)
    if error:
        return {"error": error}
    if project_id is not None and not _is_valid_project_id(project_id):
        return {
            "error": (
                "project_id must be a non-empty string identifier or "
                "positive integer."
            )
        }
    for key, value in (("account_id", account_id), ("contact_id", contact_id)):
        if value is not None and not _is_positive_int(value):
            return {"error": f"{key} must be a positive integer."}
    if operation_type is not None and operation_type not in _OPERATION_TYPES:
        return {"error": "operation_type must be 'income' or 'expense'."}
    params: Dict[str, Any] = {"limit": limit}
    if offset:
        params["offset"] = offset
    for key, value in (
        ("project_id", project_id),
        ("account_id", account_id),
        ("contact_id", contact_id),
    ):
        if value is not None:
            params[key] = value
    if operation_type is not None:
        params["operation_type"] = _OPERATION_TYPES[operation_type]
    if approved is not None:
        params = _approval_query(
            approved,
            params,
            {
                k: params[k]
                for k in ("account_id", "contact_id", "operation_type")
                if k in params
            },
        )
    try:
        envelope = as_dict(plugin_request("get", "/operations.json", params=params))
        raw = envelope.get("operations")
        raw = raw if isinstance(raw, list) else []
        operations = [_operation_to_dict(x) for x in raw[:limit]]
        note = None
        if isinstance(approved, bool):
            # With approval off in the Finance settings the plugin has no
            # approval filter, ignores it, and approves every operation.
            kept = [o for o in operations if o.get("is_approved") is approved]
            if len(kept) != len(operations):
                note = (
                    "The plugin ignored the approval filter (operation approval "
                    "is off in the Finance settings, so every operation is "
                    "approved); the rows were filtered here, and pagination "
                    "counts the unfiltered list."
                )
            operations = kept
        result: Dict[str, Any] = {
            "operations": operations,
            "pagination": _pagination_info(
                limit=_payload_int(envelope.get("limit"), minimum=1) or limit,
                offset=_payload_int(envelope.get("offset"), minimum=0) or offset,
                count=len(operations),
                total=_payload_int(envelope.get("total_count"), minimum=0),
            ),
        }
        if note:
            result["note"] = note
        return result
    except Exception as e:
        return _handle_redmine_error(
            e, "listing finance operations", {"resource_type": "operations"}
        )


@offloaded
def _get_operation_action(
    operation_id: Optional[int] = None, **_: Any
) -> Dict[str, Any]:
    if not _is_positive_int(operation_id):
        return {"error": "operation_id must be a positive integer."}
    try:
        operation = _read_operation(operation_id)
        if not operation:
            return {"error": f"Operation {operation_id} not found."}
        return _operation_to_dict(operation)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"fetching operation {operation_id}",
            {"resource_type": "operation", "resource_id": operation_id},
        )


@offloaded
def _create_operation_action(
    project_id: Optional[Union[str, int]] = None,
    account_id: Optional[int] = None,
    category_id: Optional[int] = None,
    amount: Optional[float] = None,
    operation_date: Optional[str] = None,
    income: Optional[bool] = None,
    contact_id: Optional[int] = None,
    description: Optional[str] = None,
    custom_fields: Optional[List[Dict[str, Any]]] = None,
    **_: Any,
) -> Dict[str, Any]:
    if project_id is None:
        return {"error": "project_id is required."}
    if account_id is None:
        return {"error": "account_id is required."}
    if category_id is None:
        return {"error": f"category_id is required. {_NO_CATEGORY_LIST}"}
    if amount is None:
        return {"error": "amount is required."}
    if operation_date is None:
        return {
            "error": "operation_date is required, as YYYY-MM-DD or YYYY-MM-DD HH:MM."
        }
    body: Dict[str, Any] = {
        "account_id": account_id,
        "category_id": category_id,
        "amount": amount,
        "operation_date": operation_date,
    }
    if income is not None:
        body["income"] = income
    if contact_id is not None:
        body["contact_id"] = contact_id
    if custom_fields is not None:
        body["custom_fields"] = custom_fields
    problem = _field_errors(body)
    if problem:
        return {"error": problem}
    if description is not None:
        body["description"] = description
    resolved = resolve_project(project_id, "finance")
    if isinstance(resolved, dict):
        return resolved
    try:
        payload = plugin_request(
            "post", "/operations.json", body={"project_id": resolved, "operation": body}
        )
        operation = as_dict(as_dict(payload).get("operation"))
        return _operation_to_dict(operation) if operation else {"success": True}
    except Exception as e:
        return _handle_redmine_error(
            e,
            "creating a finance operation",
            {"resource_type": "operation", "resource_id": account_id},
        )


@offloaded
def _update_operation_action(
    operation_id: Optional[int] = None,
    fields: Optional[Dict[str, Any]] = None,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(operation_id):
        return {"error": "operation_id must be a positive integer."}
    if not isinstance(fields, dict) or not fields:
        return {"error": "fields must be a non-empty dict."}
    filtered = {k: v for k, v in fields.items() if k in _OPERATION_WRITABLE_FIELDS}
    if not filtered:
        return {
            "error": (
                "No writable fields provided. Allowed fields: "
                f"{list(_OPERATION_WRITABLE_FIELDS)}"
            )
        }
    problem = _field_errors(filtered)
    if problem:
        return {"error": problem}
    try:
        plugin_request(
            "put", f"/operations/{operation_id}.json", body={"operation": filtered}
        )
        after = _read_operation(operation_id)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"updating operation {operation_id}",
            {"resource_type": "operation", "resource_id": operation_id},
        )
    applied: List[str] = []
    not_applied: List[str] = []
    unverified: List[str] = []
    for key, wanted in filtered.items():
        state = _operation_state(after, key, wanted)
        (unverified if state is None else applied if state else not_applied).append(key)
    result: Dict[str, Any] = {
        "applied": applied,
        "not_applied": not_applied,
        "operation": _operation_to_dict(after),
    }
    if unverified:
        result["unverified"] = unverified
    return result


@offloaded
def _delete_operation_action(
    operation_id: Optional[int] = None, **_: Any
) -> Dict[str, Any]:
    if not _is_positive_int(operation_id):
        return {"error": "operation_id must be a positive integer."}
    context = {"resource_type": "operation", "resource_id": operation_id}
    try:
        plugin_request("delete", f"/operations/{operation_id}.json")
    except Exception as e:
        return _handle_redmine_error(e, f"deleting operation {operation_id}", context)
    try:
        still_there = _read_operation(operation_id)
    except ResourceNotFoundError:
        return {"deleted": True, "operation_id": operation_id}
    except Exception as e:
        return _handle_redmine_error(
            e, f"confirming delete of operation {operation_id}", context
        )
    if not still_there:
        return {"deleted": True, "operation_id": operation_id}
    return {
        "error": (
            f"Operation {operation_id} still exists after the delete request; "
            "the plugin answered success without removing it."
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


@action_dispatch(
    {
        "list": ActionMode.READ,
        "get": ActionMode.READ,
        "create": ActionMode.WRITE,
        "update": ActionMode.WRITE,
        "delete": ActionMode.DELETE,
    }
)
async def _manage_finance_operation_dispatch(action: str, **kwargs: Any) -> Any:
    return {
        "list": _list_operations_action,
        "get": _get_operation_action,
        "create": _create_operation_action,
        "update": _update_operation_action,
        "delete": _delete_operation_action,
    }


@mcp.tool(tags={plugin_tag("finance")})
async def manage_finance_operation(
    action: Literal["list", "get", "create", "update", "delete"],
    operation_id: Optional[int] = None,
    project_id: Optional[Union[str, int]] = None,
    account_id: Optional[int] = None,
    category_id: Optional[int] = None,
    contact_id: Optional[int] = None,
    amount: Optional[float] = None,
    operation_date: Optional[str] = None,
    income: Optional[bool] = None,
    description: Optional[str] = None,
    operation_type: Optional[Literal["income", "expense"]] = None,
    approved: Optional[Union[bool, Literal["any"]]] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 100,
    offset: Annotated[int, Field(ge=0)] = 0,
    custom_fields: Optional[List[Dict[str, Any]]] = None,
    fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """RedmineUP Finance plugin operations tool. Combined CRUD-by-action.

    Actions: ``list``, ``get``, ``create``, ``update``, ``delete``. Requires
    ``REDMINE_FINANCE_ENABLED=true``, the RedmineUP Finance plugin and the
    ``finance`` project module on the project.

    Redmine's REST API cannot list operation categories, so ``create`` needs a
    ``category_id`` you already know: read it from an existing operation (its
    ``category.id``) or from Redmine's Finance settings. Every operation is
    income unless ``income`` is false. Every write returns what a re-read
    shows, because the plugin answers an empty success even when it did
    nothing; an operation linked to an invoice payment accepts only an
    approval change, and ``update`` reports the rest under ``not_applied``.
    A write may send a notification mail when the Finance event
    ``finance_account_updated`` is enabled in Redmine's settings.

    When operation approval is on in the Finance settings, a new operation
    starts unapproved and ``list`` shows only approved ones unless
    ``approved`` says otherwise; approve one with ``update`` and
    ``fields={"is_approved": true}`` (needs the approve_operations
    permission). An approved operation can no longer be deleted.

    Args:
        action: Which operation to run.
        operation_id: The operation to act on. Required by ``get``,
            ``update`` and ``delete``.
        project_id: ``list``: restrict to this project (identifier or id).
            ``create``: required; the project must be active and have the
            finance module.
        account_id: ``list``: only operations of this account. ``create``:
            required, an account of the same project.
        category_id: ``create``: required, an operation category id (see
            above).
        contact_id: ``list``: only operations of this contact. ``create``: the
            operation's contact.
        amount: ``create``: required, a number greater than 0.
        operation_date: ``create``: required, ``YYYY-MM-DD`` or
            ``YYYY-MM-DD HH:MM``, in the Redmine user's time zone; it reads
            back in UTC.
        income: ``create``: false books an expense; omitted means income.
        description: ``create`` only. Free text.
        operation_type: ``list`` only. ``"income"`` or ``"expense"``.
        approved: ``list`` only. ``false`` lists only unapproved operations,
            ``true`` only approved ones, ``"any"`` both. Omitted, the plugin's
            default applies: approved only while approval is on.
        limit: ``list`` only. Operations per call, 1 to 100.
        offset: ``list`` only. Operations to skip.
        custom_fields: ``create`` only (``update`` takes it in ``fields``).
            Operation custom field values as ``[{"id": 7, "value": "x"}]``; a
            multiple field takes a list as its value. The ids are those in
            the ``custom_fields`` of any operation ``get``.
        fields: ``update`` only. Allowed keys: ``amount``, ``operation_date``,
            ``description``, ``category_id``, ``income``, ``contact_id``,
            ``is_approved``, ``custom_fields``. An operation cannot be moved
            to another account. Any other key is
            dropped without an error. ``operation_date`` is shown in UTC, so
            it can read back a day off in a non-UTC time zone; that key is
            then listed under ``unverified``.

    Returns:
        ``list`` ``{"operations": [...], "pagination": {...}}`` (plus a
        ``note`` when the plugin ignored ``approved``); ``get`` and
        ``create`` one operation dict; ``update`` ``{"applied": [...],
        "not_applied": [...], "operation": {...}}`` (plus ``unverified`` for a
        key the response cannot confirm); ``delete`` ``{"deleted": true,
        "operation_id": N}`` only when the operation is gone;
        ``{"error": ...}`` otherwise.
    """
    if not _is_finance_enabled():
        return dict(_FINANCE_DISABLED_ERROR)
    return await _manage_finance_operation_dispatch(
        action,
        operation_id=operation_id,
        project_id=project_id,
        account_id=account_id,
        category_id=category_id,
        contact_id=contact_id,
        amount=amount,
        operation_date=operation_date,
        income=income,
        description=description,
        operation_type=operation_type,
        approved=approved,
        limit=limit,
        offset=offset,
        custom_fields=custom_fields,
        fields=fields,
    )
