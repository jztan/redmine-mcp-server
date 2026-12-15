"""RedmineUP Invoices plugin tools (REDMINE_INVOICES_ENABLED gated).

``manage_invoice`` covers invoices; ``manage_invoice_payment`` covers their
payments. The plugin is not a python-redmine resource, so every call goes
through :func:`.._plugin_rest.plugin_request`.

The plugin answers updates and deletes with an empty ``200`` even when it did
nothing, so every write re-reads the record and reports what it found.
"""

import re
from datetime import date
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import Field
from redminelib.exceptions import ResourceNotFoundError

from .._decorators import ActionMode, action_dispatch
from .._env import _is_invoices_enabled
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

_INVOICES_DISABLED_ERROR = {
    "error": (
        "Invoices support is disabled. "
        "Set REDMINE_INVOICES_ENABLED=true to enable it. "
        "Requires the RedmineUP Invoices plugin."
    )
}

# The plugin's status ids (Invoice::ESTIMATE_INVOICE and friends). No REST
# endpoint lists them.
_INVOICE_STATUS_IDS = {
    "estimate": 0,
    "draft": 1,
    "sent": 2,
    "paid": 3,
    "canceled": 4,
}
# InvoiceQuery's list_status operators: open (not paid or canceled), closed
# (paid or canceled), any. The plugin's default filter is open-only.
_INVOICE_STATUS_OPERATORS = frozenset({"o", "c", "*"})

_INVOICE_WRITABLE_FIELDS = (
    "number",
    "subject",
    "invoice_date",
    "currency",
    "description",
    "discount",
    "due_date",
    "status_id",
    "contact_id",
    "order_number",
    "custom_fields",
    "lines_attributes",
)
_LINE_KEYS = frozenset(
    {"id", "description", "quantity", "price", "units", "tax", "position", "_destroy"}
)
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _date_problem(value: Any, name: str) -> Optional[str]:
    """An error message if ``value`` is not a real ``YYYY-MM-DD`` date."""
    if not isinstance(value, str) or not _DATE_PATTERN.match(value):
        return f"{name} must be YYYY-MM-DD."
    try:
        date.fromisoformat(value)
    except ValueError:
        return f"{name} is not a real date."
    return None


_LIMIT_CAP = 100
_OPEN_ONLY_NOTE = (
    "Only open invoices are listed (not Paid or Canceled), the plugin's "
    'default. Pass status_id="*" for every status, or "c" for Paid and '
    "Canceled only."
)


def _status_value(
    value: Any, *, allow_operators: bool
) -> Union[int, str, Dict[str, Any]]:
    """Normalize a status to its numeric id (or a list operator), or an error."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return {"error": "status_id must be a status name or id, not a list."}
    if isinstance(value, int):
        name = str(value)
    else:
        name = value.strip().lower()
    if allow_operators and name in _INVOICE_STATUS_OPERATORS:
        return name
    if name in _INVOICE_STATUS_IDS:
        return _INVOICE_STATUS_IDS[name]
    if name.isdigit() and int(name) in _INVOICE_STATUS_IDS.values():
        return int(name)
    allowed = ", ".join(f"{n} ({i})" for n, i in _INVOICE_STATUS_IDS.items())
    extra = " or o (open), c (paid and canceled), * (any)" if allow_operators else ""
    return {"error": f"status_id must be one of {allowed}{extra}."}


def _invoice_ref(invoice: Any) -> Optional[Dict[str, Any]]:
    """A payment's invoice: the plugin sends ``{id, number}``, not a name."""
    if not isinstance(invoice, dict) or invoice.get("id") is None:
        return None
    return {"id": invoice.get("id"), "number": invoice.get("number")}


def _payment_to_dict(payment: Any) -> Dict[str, Any]:
    """Serialize one invoice payment; ``description`` is free text, wrapped."""
    if not isinstance(payment, dict):
        return {}
    return {
        "id": payment.get("id"),
        "amount": payment.get("amount"),
        "payment_date": _safe_isoformat(payment.get("payment_date")),
        "description": wrap_insecure_content(payment.get("description") or ""),
        "invoice": _invoice_ref(payment.get("invoice")),
        "author": _named_ref(payment.get("author")) or None,
        "contact": _named_ref(payment.get("contact")) or None,
        "created_on": _safe_isoformat(payment.get("created_on")),
        "updated_on": _safe_isoformat(payment.get("updated_on")),
    }


def _line_to_dict(line: Any) -> Dict[str, Any]:
    if not isinstance(line, dict):
        return {}
    return {
        "id": line.get("id"),
        "position": line.get("position"),
        "description": wrap_insecure_content(line.get("description") or ""),
        "quantity": line.get("quantity"),
        "price": line.get("price"),
        "units": line.get("units"),
        "tax": line.get("tax"),
        "tax_amount": line.get("tax_amount"),
        "total": line.get("total"),
    }


def _invoice_to_dict(invoice: Any, summary: bool = False) -> Dict[str, Any]:
    """Serialize an Invoices plugin API response into a stable dict.

    The plugin's ``balance`` is the amount PAID so far (the sum of payments,
    capped at the amount), not what is still owed, so it is returned as
    ``balance_paid``. ``description`` and the line and payment descriptions are
    free text and are wrapped in boundary tags; ``number`` and ``subject`` are
    label-shaped and returned verbatim.
    """
    if not isinstance(invoice, dict):
        return {}
    result: Dict[str, Any] = {
        "id": invoice.get("id"),
        "number": invoice.get("number"),
        "subject": invoice.get("subject", ""),
        "invoice_date": _safe_isoformat(invoice.get("invoice_date")),
        "due_date": _safe_isoformat(invoice.get("due_date")),
        "paid_date": _safe_isoformat(invoice.get("paid_date")),
        "currency": invoice.get("currency"),
        "discount": invoice.get("discount"),
        "discount_type": invoice.get("discount_type"),
        "amount": invoice.get("amount"),
        "balance_paid": invoice.get("balance"),
        "order_number": invoice.get("order_number"),
        "description": wrap_insecure_content(invoice.get("description") or ""),
        "status": _named_ref(invoice.get("status")) or None,
        "project": _named_ref(invoice.get("project")) or None,
        "contact": _named_ref(invoice.get("contact")) or None,
        "author": _named_ref(invoice.get("author")) or None,
        "assigned_to": _named_ref(invoice.get("assigned_to")) or None,
        "created_on": _safe_isoformat(invoice.get("created_on")),
        "updated_on": _safe_isoformat(invoice.get("updated_on")),
        "custom_fields": custom_fields_out(invoice),
    }
    if summary:
        # The plugin's list view omits these; leaving them out is the honest
        # answer, where an empty list would say "no lines, no payments".
        for key in ("discount", "discount_type", "description"):
            result.pop(key, None)
        return result
    lines = invoice.get("lines")
    result["lines"] = (
        [_line_to_dict(x) for x in lines] if isinstance(lines, list) else []
    )
    payments = invoice.get("payments")
    result["payments"] = (
        [_payment_to_dict(x) for x in payments] if isinstance(payments, list) else []
    )
    return result


def _validated_lines(lines: Any) -> Union[List[Dict[str, Any]], Dict[str, Any]]:
    """The ``lines_attributes`` list, or an error dict for a bad ``lines``."""
    if not isinstance(lines, list) or not all(isinstance(x, dict) for x in lines):
        return {"error": "lines must be a list of objects."}
    for line in lines:
        unknown = sorted(set(line) - _LINE_KEYS)
        if unknown:
            return {
                "error": (
                    f"Unknown line key(s) {', '.join(unknown)}. "
                    f"Allowed: {', '.join(sorted(_LINE_KEYS))}."
                )
            }
    return [dict(x) for x in lines]


def _read_invoice(invoice_id: int) -> Dict[str, Any]:
    return as_dict(
        as_dict(plugin_request("get", f"/invoices/{invoice_id}.json")).get("invoice")
    )


@offloaded
def _list_invoices_action(
    project_id: Optional[Union[str, int]] = None,
    contact_id: Optional[int] = None,
    status_id: Optional[Union[int, str]] = None,
    search: Optional[str] = None,
    limit: int = _LIMIT_CAP,
    offset: int = 0,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(limit) or limit > _LIMIT_CAP:
        return {"error": f"limit must be an integer from 1 to {_LIMIT_CAP}."}
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return {"error": "offset must be a non-negative integer."}
    supplied = {
        key: value
        for key, value in (
            ("project_id", project_id),
            ("contact_id", contact_id),
            ("status_id", status_id),
            ("search", search),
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
    if contact_id is not None and not _is_positive_int(contact_id):
        return {"error": "contact_id must be a positive integer."}
    params: Dict[str, Any] = {"limit": limit}
    if offset:
        params["offset"] = offset
    if project_id is not None:
        params["project_id"] = project_id
    if contact_id is not None:
        params["contact_id"] = contact_id
    if status_id is not None:
        status = _status_value(status_id, allow_operators=True)
        if isinstance(status, dict):
            return status
        params["status_id"] = status
    if search is not None:
        params["search"] = search
    try:
        envelope = as_dict(plugin_request("get", "/invoices.json", params=params))
        raw = envelope.get("invoices")
        raw = raw if isinstance(raw, list) else []
        invoices = [_invoice_to_dict(x, summary=True) for x in raw[:limit]]
        result: Dict[str, Any] = {
            "invoices": invoices,
            "pagination": _pagination_info(
                limit=_payload_int(envelope.get("limit"), minimum=1) or limit,
                offset=_payload_int(envelope.get("offset"), minimum=0) or offset,
                count=len(invoices),
                total=_payload_int(envelope.get("total_count"), minimum=0),
            ),
        }
        if status_id is None:
            result["note"] = _OPEN_ONLY_NOTE
        return result
    except Exception as e:
        return _handle_redmine_error(
            e, "listing invoices", {"resource_type": "invoices"}
        )


@offloaded
def _get_invoice_action(invoice_id: Optional[int] = None, **_: Any) -> Dict[str, Any]:
    if not _is_positive_int(invoice_id):
        return {"error": "invoice_id must be a positive integer."}
    try:
        invoice = _read_invoice(invoice_id)
        if not invoice:
            return {"error": f"Invoice {invoice_id} not found."}
        return _invoice_to_dict(invoice)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"fetching invoice {invoice_id}",
            {"resource_type": "invoice", "resource_id": invoice_id},
        )


@offloaded
def _create_invoice_action(
    project_id: Optional[Union[str, int]] = None,
    number: Optional[str] = None,
    invoice_date: Optional[str] = None,
    status_id: Optional[Union[int, str]] = None,
    contact_id: Optional[int] = None,
    currency: Optional[str] = None,
    description: Optional[str] = None,
    due_date: Optional[str] = None,
    lines: Optional[List[Dict[str, Any]]] = None,
    custom_fields: Optional[List[Dict[str, Any]]] = None,
    **_: Any,
) -> Dict[str, Any]:
    if project_id is None:
        return {
            "error": (
                "project_id is required: the plugin files an invoice with no "
                "project in the first invoice project."
            )
        }
    if not isinstance(number, str) or not number.strip():
        return {"error": "number is required."}
    if not isinstance(invoice_date, str) or not _DATE_PATTERN.match(invoice_date):
        return {"error": "invoice_date is required, as YYYY-MM-DD."}
    try:
        date.fromisoformat(invoice_date)
    except ValueError:
        return {"error": "invoice_date is not a real date."}
    status = _status_value(
        "draft" if status_id is None else status_id, allow_operators=False
    )
    if isinstance(status, dict):
        return status
    if contact_id is not None and not _is_positive_int(contact_id):
        return {"error": "contact_id must be a positive integer."}
    if due_date is not None:
        problem = _date_problem(due_date, "due_date")
        if problem:
            return {"error": problem}
    body: Dict[str, Any] = {
        "number": number,
        "invoice_date": invoice_date,
        "status_id": status,
    }
    if contact_id is not None:
        body["contact_id"] = contact_id
    if currency is not None:
        body["currency"] = currency
    if description is not None:
        body["description"] = description
    if due_date is not None:
        body["due_date"] = due_date
    if lines is not None:
        checked = _validated_lines(lines)
        if isinstance(checked, dict):
            return checked
        body["lines_attributes"] = checked
    if custom_fields is not None:
        problem = custom_fields_problem(custom_fields)
        if problem:
            return {"error": problem}
        body["custom_fields"] = custom_fields
    resolved = resolve_project(project_id, "contacts_invoices")
    if isinstance(resolved, dict):
        return resolved
    body["project_id"] = resolved
    try:
        payload = plugin_request("post", "/invoices.json", body={"invoice": body})
        invoice = as_dict(as_dict(payload).get("invoice"))
        return _invoice_to_dict(invoice) if invoice else {"success": True}
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"creating invoice '{number}'",
            {"resource_type": "invoice", "resource_id": number},
        )


@offloaded
def _update_invoice_action(
    invoice_id: Optional[int] = None,
    fields: Optional[Dict[str, Any]] = None,
    lines: Optional[List[Dict[str, Any]]] = None,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(invoice_id):
        return {"error": "invoice_id must be a positive integer."}
    if not isinstance(fields, dict) or not fields:
        if lines is None:
            return {"error": "fields must be a non-empty dict."}
        fields = {}
    if "project_id" in fields:
        return {
            "error": (
                "project_id cannot be changed: it is not an updatable field of "
                "an invoice through this tool."
            )
        }
    filtered = {k: v for k, v in fields.items() if k in _INVOICE_WRITABLE_FIELDS}
    if lines is not None:
        filtered["lines_attributes"] = lines
    if not filtered:
        return {
            "error": (
                "No writable fields provided. Allowed fields: "
                f"{list(_INVOICE_WRITABLE_FIELDS)}"
            )
        }
    if "lines_attributes" in filtered:
        checked = _validated_lines(filtered["lines_attributes"])
        if isinstance(checked, dict):
            return checked
        filtered["lines_attributes"] = checked
    for date_key in ("invoice_date", "due_date"):
        if date_key in filtered:
            problem = _date_problem(filtered[date_key], date_key)
            if problem:
                return {"error": problem}
    if "status_id" in filtered:
        status = _status_value(filtered["status_id"], allow_operators=False)
        if isinstance(status, dict):
            return status
        filtered["status_id"] = status
    if "contact_id" in filtered and not _is_positive_int(filtered["contact_id"]):
        return {"error": "contact_id must be a positive integer."}
    if "custom_fields" in filtered:
        problem = custom_fields_problem(filtered["custom_fields"])
        if problem:
            return {"error": problem}
    context = {"resource_type": "invoice", "resource_id": invoice_id}
    try:
        before = _read_invoice(invoice_id)
        if not before:
            return {"error": f"Invoice {invoice_id} not found."}
        body = dict(filtered)
        if "discount" not in body:
            # The plugin's update does ``discount.to_f`` on the request, so an
            # omitted discount is written as 0. Resend the current one.
            body["discount"] = before.get("discount") or 0.0
        plugin_request("put", f"/invoices/{invoice_id}.json", body={"invoice": body})
        after = _read_invoice(invoice_id)
    except Exception as e:
        return _handle_redmine_error(e, f"updating invoice {invoice_id}", context)
    applied: List[str] = []
    not_applied: List[str] = []
    unverified: List[str] = []
    for key, wanted in filtered.items():
        state = _invoice_field_state(before, after, key, wanted)
        (unverified if state is None else applied if state else not_applied).append(key)
    result: Dict[str, Any] = {
        "updated_fields": applied,
        "not_applied": not_applied,
        "invoice": _invoice_to_dict(after),
    }
    if unverified:
        result["unverified"] = unverified
    return result


_INVOICE_TEXT_FIELDS = ("number", "subject", "currency", "order_number")
_INVOICE_REFS = {"status_id": "status", "contact_id": "contact"}


def _same_amount(seen: Any, wanted: Any) -> bool:
    try:
        return float(seen) == float(wanted)
    except (TypeError, ValueError):
        return False


def _invoice_field_state(
    before: Dict[str, Any], after: Dict[str, Any], key: str, wanted: Any
) -> Optional[bool]:
    """Did the re-read show ``wanted`` for ``key``? ``None`` when it cannot say.

    The plugin answers an update with an empty success even when it dropped a
    field (a key its version does not have, such as ``subject`` before 4.4, or
    one the user may not change), so ``updated_fields`` lists only what the
    re-read confirms.
    """
    if key in _INVOICE_TEXT_FIELDS:
        return str(after.get(key) or "") == str(wanted or "")
    if key == "description":
        return (after.get("description") or "") == (wanted or "")
    if key in ("invoice_date", "due_date"):
        return str(after.get(key) or "")[:10] == str(wanted or "")
    if key == "discount":
        return _same_amount(after.get("discount"), wanted)
    if key in _INVOICE_REFS:
        ref = after.get(_INVOICE_REFS[key])
        if not isinstance(ref, dict):
            return None if key == "contact_id" else False
        return ref.get("id") == wanted
    if key == "custom_fields":
        return custom_fields_state(after, wanted)
    if key == "lines_attributes":
        return _lines_state(before, after, wanted)
    return None


def _lines_state(
    before: Dict[str, Any], after: Dict[str, Any], lines: List[Dict[str, Any]]
) -> Optional[bool]:
    """Did the line changes land: removals gone, edits present, adds counted?"""
    before_ids = {x.get("id") for x in before.get("lines") or [] if isinstance(x, dict)}
    after_lines = {
        x.get("id"): x for x in after.get("lines") or [] if isinstance(x, dict)
    }
    added = 0
    for line in lines:
        line_id = line.get("id")
        if line_id is None:
            added += 1
            continue
        if line.get("_destroy") in (True, 1, "1", "true"):
            if line_id in after_lines:
                return False
            continue
        if line_id not in after_lines:
            return False
        for field in ("quantity", "price", "tax"):
            if field in line and not _same_amount(
                after_lines[line_id].get(field), line[field]
            ):
                return False
        if "description" in line and (
            after_lines[line_id].get("description") or ""
        ) != (line["description"] or ""):
            return False
    new_ids = set(after_lines) - before_ids
    return len(new_ids) == added


@offloaded
def _delete_invoice_action(
    invoice_id: Optional[int] = None, **_: Any
) -> Dict[str, Any]:
    if not _is_positive_int(invoice_id):
        return {"error": "invoice_id must be a positive integer."}
    context = {"resource_type": "invoice", "resource_id": invoice_id}
    try:
        plugin_request("delete", f"/invoices/{invoice_id}.json")
    except Exception as e:
        return _handle_redmine_error(e, f"deleting invoice {invoice_id}", context)
    try:
        still_there = _read_invoice(invoice_id)
    except ResourceNotFoundError:
        return {"deleted": True, "invoice_id": invoice_id}
    except Exception as e:
        return _handle_redmine_error(e, f"confirming delete of {invoice_id}", context)
    if not still_there:
        return {"deleted": True, "invoice_id": invoice_id}
    return {
        "error": (
            f"Invoice {invoice_id} still exists after the delete request; "
            "the plugin answered success without removing it."
        )
    }


# --- payments ---------------------------------------------------------------


def _invoice_state(invoice: Dict[str, Any]) -> Dict[str, Any]:
    """The part of an invoice a payment changes: its status and amount paid."""
    return {
        "id": invoice.get("id"),
        "number": invoice.get("number"),
        "status": _named_ref(invoice.get("status")) or None,
        "balance_paid": invoice.get("balance"),
    }


def _payment_ids(invoice: Dict[str, Any]) -> List[Any]:
    payments = invoice.get("payments")
    return (
        [p.get("id") for p in payments if isinstance(p, dict)]
        if isinstance(payments, list)
        else []
    )


@offloaded
def _list_payments_action(
    invoice_id: Optional[int] = None,
    limit: int = _LIMIT_CAP,
    offset: int = 0,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(limit) or limit > _LIMIT_CAP:
        return {"error": f"limit must be an integer from 1 to {_LIMIT_CAP}."}
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        return {"error": "offset must be a non-negative integer."}
    if invoice_id is not None and not _is_positive_int(invoice_id):
        return {"error": "invoice_id must be a positive integer."}
    params: Dict[str, Any] = {"limit": limit}
    if offset:
        params["offset"] = offset
    if invoice_id is not None:
        params["invoice_id"] = invoice_id
    try:
        envelope = as_dict(
            plugin_request("get", "/invoice_payments.json", params=params)
        )
        raw = envelope.get("invoice_payments")
        raw = raw if isinstance(raw, list) else []
        payments = [_payment_to_dict(x) for x in raw[:limit]]
        return {
            "payments": payments,
            "pagination": _pagination_info(
                limit=_payload_int(envelope.get("limit"), minimum=1) or limit,
                offset=_payload_int(envelope.get("offset"), minimum=0) or offset,
                count=len(payments),
                total=_payload_int(envelope.get("total_count"), minimum=0),
            ),
        }
    except Exception as e:
        return _handle_redmine_error(
            e, "listing invoice payments", {"resource_type": "invoice_payments"}
        )


@offloaded
def _get_payment_action(payment_id: Optional[int] = None, **_: Any) -> Dict[str, Any]:
    if not _is_positive_int(payment_id):
        return {"error": "payment_id must be a positive integer."}
    try:
        payload = as_dict(plugin_request("get", f"/invoice_payments/{payment_id}.json"))
        payment = as_dict(payload.get("payment") or payload.get("invoice_payment"))
        if not payment:
            return {"error": f"Invoice payment {payment_id} not found."}
        return _payment_to_dict(payment)
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"fetching invoice payment {payment_id}",
            {"resource_type": "invoice_payment", "resource_id": payment_id},
        )


@offloaded
def _create_payment_action(
    invoice_id: Optional[int] = None,
    amount: Optional[float] = None,
    payment_date: Optional[str] = None,
    description: Optional[str] = None,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(invoice_id):
        return {"error": "invoice_id must be a positive integer."}
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount <= 0:
        return {"error": "amount must be a number greater than 0."}
    if payment_date is None:
        return {"error": "payment_date is required, as YYYY-MM-DD."}
    if not isinstance(payment_date, str) or not _DATE_PATTERN.match(payment_date):
        return {"error": "payment_date must be YYYY-MM-DD."}
    try:
        date.fromisoformat(payment_date)
    except ValueError:
        return {"error": "payment_date is not a real date."}
    body: Dict[str, Any] = {"amount": amount, "payment_date": payment_date}
    if description is not None:
        body["description"] = description
    try:
        payload = plugin_request(
            "post",
            f"/invoices/{invoice_id}/invoice_payments.json",
            body={"invoice_payment": body},
        )
        payment = as_dict(
            as_dict(payload).get("payment") or as_dict(payload).get("invoice_payment")
        )
        result = _payment_to_dict(payment) if payment else {"success": True}
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"adding a payment to invoice {invoice_id}",
            {"resource_type": "invoice", "resource_id": invoice_id},
        )
    # The payment exists from here on. The plugin recomputes the invoice's
    # status from its payments; if reading that back fails, say so instead of
    # reporting a failure that would make the caller book the money twice.
    try:
        result["invoice"] = _invoice_state(_read_invoice(invoice_id))
    except Exception:
        result["invoice"] = None
        result["note"] = (
            "The payment was added, but the invoice could not be re-read to "
            "show its new status; check it with manage_invoice get."
        )
    return result


@offloaded
def _delete_payment_action(
    invoice_id: Optional[int] = None, payment_id: Optional[int] = None, **_: Any
) -> Dict[str, Any]:
    if not _is_positive_int(invoice_id):
        return {"error": "invoice_id must be a positive integer."}
    if not _is_positive_int(payment_id):
        return {"error": "payment_id must be a positive integer."}
    context = {"resource_type": "invoice_payment", "resource_id": payment_id}
    try:
        # The plugin ignores the invoice id in the URL and deletes by payment
        # id, so confirm the payment really belongs to this invoice first.
        before = _read_invoice(invoice_id)
        if payment_id not in _payment_ids(before):
            return {
                "error": (
                    f"Payment {payment_id} is not a payment of invoice "
                    f"{invoice_id}; nothing was deleted."
                )
            }
        plugin_request(
            "delete", f"/invoices/{invoice_id}/invoice_payments/{payment_id}.json"
        )
        after = _read_invoice(invoice_id)
    except Exception as e:
        return _handle_redmine_error(
            e, f"deleting payment {payment_id} of invoice {invoice_id}", context
        )
    if payment_id in _payment_ids(after):
        return {
            "error": (
                f"Payment {payment_id} still exists after the delete request; the "
                "plugin refused silently. Deleting needs edit_invoice_payments "
                "and, when the payment is linked to a Finance operation, "
                "delete_operations, on the invoice's project."
            )
        }
    return {
        "deleted": True,
        "payment_id": payment_id,
        "invoice": _invoice_state(after),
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
async def _manage_invoice_dispatch(action: str, **kwargs: Any) -> Any:
    return {
        "list": _list_invoices_action,
        "get": _get_invoice_action,
        "create": _create_invoice_action,
        "update": _update_invoice_action,
        "delete": _delete_invoice_action,
    }


@mcp.tool(tags={plugin_tag("invoices")})
async def manage_invoice(
    action: Literal["list", "get", "create", "update", "delete"],
    invoice_id: Optional[int] = None,
    project_id: Optional[Union[str, int]] = None,
    contact_id: Optional[int] = None,
    status_id: Optional[Union[int, str]] = None,
    search: Optional[str] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 100,
    offset: Annotated[int, Field(ge=0)] = 0,
    number: Optional[str] = None,
    invoice_date: Optional[str] = None,
    currency: Optional[str] = None,
    description: Optional[str] = None,
    due_date: Optional[str] = None,
    lines: Optional[List[Dict[str, Any]]] = None,
    custom_fields: Optional[List[Dict[str, Any]]] = None,
    fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """RedmineUP Invoices plugin tool. Combined CRUD-by-action.

    Actions: ``list``, ``get``, ``create``, ``update``, ``delete``. Requires
    ``REDMINE_INVOICES_ENABLED=true``, the RedmineUP Invoices plugin and the
    ``contacts_invoices`` project module on the project.

    Statuses are fixed by the plugin and no endpoint lists them: ``estimate``
    (0), ``draft`` (1), ``sent`` (2), ``paid`` (3), ``canceled`` (4); names or
    ids are accepted. Payments change the status on their own: a payment that
    covers the amount sets Paid, and removing it leaves Sent. ``balance_paid``
    in a result is the amount PAID so far, not the amount still owed.

    One flat signature serves every action, so most parameters apply to some
    actions and are ignored by the rest. ``create`` reads the flat parameters;
    ``update`` reads ``fields`` (and ``lines``) and ignores the flat ones.
    Every write returns what a re-read of the invoice shows, because the
    plugin answers an empty success even when it refused or did nothing.

    Args:
        action: Which operation to run.
        invoice_id: The invoice to act on. Required by ``get``, ``update``
            and ``delete``.
        project_id: ``list``: restrict to this project (identifier or id).
            ``create``: required, the project to file the invoice under; it
            must be active and have the invoices module, otherwise the plugin
            would silently file it in another project.
        contact_id: ``list``: only invoices for this contact. ``create``: the
            invoice's contact, as a positive integer contact id.
        status_id: ``list``: **without it, only OPEN invoices are listed (not
            Paid or Canceled); pass ``"*"`` to see every invoice.** Accepts a
            status name or id, or ``"o"`` (open), ``"c"`` (paid and canceled),
            ``"*"`` (every status). ``create``: a status name or id, default
            ``draft``.
        search: ``list`` only. Text to search for.
        limit: ``list`` only. Invoices per call, 1 to 100.
        offset: ``list`` only. Invoices to skip.
        number: ``create`` only, required. The invoice number; it must be
            unique.
        invoice_date: ``create`` only, required. ``YYYY-MM-DD``.
        currency: ``create`` only. Currency code such as ``"USD"``.
        description: ``create`` only. Free text.
        due_date: ``create`` only. ``YYYY-MM-DD``; ``update`` sets it through
            ``fields``.
        lines: ``create``, ``update``. Invoice lines, each with any of
            ``description``, ``quantity``, ``price``, ``units``, ``tax``,
            ``position``. A line without ``id`` is ADDED (so sending the same
            lines twice duplicates them); ``{"id": N, ...}`` edits line N and
            ``{"id": N, "_destroy": true}`` removes it.
        custom_fields: ``create`` only (``update`` takes it in ``fields``).
            Invoice custom field values as ``[{"id": 7, "value": "x"}]``; a
            multiple field takes a list as its value. Required invoice custom
            fields must be set here or the create fails. The ids are those in
            the ``custom_fields`` of any invoice ``get``.
        fields: ``update`` only. Allowed keys: ``number``, ``subject``,
            ``invoice_date``, ``due_date``, ``currency``, ``description``,
            ``discount``, ``status_id``, ``contact_id``, ``order_number``,
            ``custom_fields``. ``project_id`` is refused. The plugin resets
            the discount to 0 when an update omits it, so this tool resends
            the current discount unless ``fields`` sets one.

    Returns:
        ``list`` ``{"invoices": [...], "pagination": {...}}``, plus a ``note``
        when the open-only default applied (list items carry no lines,
        payments, discount or description: use ``get`` for those); ``get``
        and ``create`` one invoice dict; ``update`` ``{"updated_fields":
        [...], "not_applied": [...], "invoice": {...}}``, where
        ``updated_fields`` holds only the keys the re-read confirms and
        ``not_applied`` the ones the plugin dropped without an error (plus
        ``unverified`` for a key the re-read cannot confirm); ``delete``
        ``{"deleted": true, "invoice_id": N}`` only when the invoice is gone;
        ``{"error": ...}`` otherwise. Deleting an invoice also removes its
        payments without callbacks, which can leave a linked Finance operation
        orphaned.
    """
    if not _is_invoices_enabled():
        return dict(_INVOICES_DISABLED_ERROR)
    return await _manage_invoice_dispatch(
        action,
        invoice_id=invoice_id,
        project_id=project_id,
        contact_id=contact_id,
        status_id=status_id,
        search=search,
        limit=limit,
        offset=offset,
        number=number,
        invoice_date=invoice_date,
        currency=currency,
        description=description,
        due_date=due_date,
        lines=lines,
        custom_fields=custom_fields,
        fields=fields,
    )


@action_dispatch(
    {
        "list": ActionMode.READ,
        "get": ActionMode.READ,
        "create": ActionMode.WRITE,
        "delete": ActionMode.DELETE,
    }
)
async def _manage_invoice_payment_dispatch(action: str, **kwargs: Any) -> Any:
    return {
        "list": _list_payments_action,
        "get": _get_payment_action,
        "create": _create_payment_action,
        "delete": _delete_payment_action,
    }


@mcp.tool(tags={plugin_tag("invoices")})
async def manage_invoice_payment(
    action: Literal["list", "get", "create", "delete"],
    invoice_id: Optional[int] = None,
    payment_id: Optional[int] = None,
    amount: Optional[float] = None,
    payment_date: Optional[str] = None,
    description: Optional[str] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 100,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> Dict[str, Any]:
    """RedmineUP Invoices plugin payments tool.

    Actions: ``list``, ``get``, ``create``, ``delete``. The plugin has no
    update (its PUT route does not exist), so there is no ``update`` action.
    Requires ``REDMINE_INVOICES_ENABLED=true`` and the RedmineUP Invoices
    plugin. An invoice's payments are also returned inside ``manage_invoice``
    ``get``.

    A payment changes the invoice's status by itself: one that covers the
    amount sets it to Paid, and deleting it leaves it Sent (not Draft).
    ``create`` and ``delete`` therefore return the invoice's new ``status``
    and ``balance_paid`` (the amount paid, not the amount owed). The plugin
    answers an empty success even when it refused a delete, so ``delete``
    checks the payment is really gone before it says so.

    Args:
        action: Which operation to run.
        invoice_id: ``list``: only this invoice's payments. ``create`` and
            ``delete``: the invoice, required.
        payment_id: The payment to act on. Required by ``get`` and ``delete``;
            ``delete`` refuses a payment that is not on ``invoice_id``.
        amount: ``create`` only, required. A number greater than 0.
        payment_date: ``create`` only, required. ``YYYY-MM-DD``.
        description: ``create`` only. Free text.
        limit: ``list`` only. Payments per call, 1 to 100.
        offset: ``list`` only. Payments to skip.

    Returns:
        ``list`` ``{"payments": [...], "pagination": {...}}``; ``get`` one
        payment dict; ``create`` the payment dict plus ``invoice``;
        ``delete`` ``{"deleted": true, "payment_id": N, "invoice": {...}}``;
        ``{"error": ...}`` on failure.
    """
    if not _is_invoices_enabled():
        return dict(_INVOICES_DISABLED_ERROR)
    return await _manage_invoice_payment_dispatch(
        action,
        invoice_id=invoice_id,
        payment_id=payment_id,
        amount=amount,
        payment_date=payment_date,
        description=description,
        limit=limit,
        offset=offset,
    )
