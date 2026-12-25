"""RedmineUP Helpdesk plugin tool (REDMINE_HELPDESK_ENABLED gated).

``update_redmine_issue``'s ``notes`` creates a plain journal. A Helpdesk
ticket's customer never sees it: the reply email goes out only through the
plugin's own ``POST /helpdesk/email_note`` endpoint, which is what the web
UI's "Send Note" checkbox calls.

The plugin documents the endpoint as XML only, but the JSON variant answers
with the same fields (confirmed on Helpdesk 4.2.9 / Redmine 6.1.2 in #301),
so this uses JSON like every other call the server makes.
"""

import datetime
import json
import re
from typing import Any, Dict, List, Literal, Optional

from redminelib.exceptions import (
    ForbiddenError,
    JSONDecodeError,
    ResourceNotFoundError,
    ValidationError,
)

from .._client import _get_redmine_client
from .._decorators import ActionMode, action_dispatch
from .._env import (
    _is_helpdesk_enabled,
    _is_helpdesk_tickets_enabled,
    _is_read_only_mode,
)
from .._errors import (
    _READ_ONLY_ERROR,
    _handle_redmine_error,
    _scrub_error_message,
)
from .._offload import offloaded
from .._serialization import _REDMINE_API_PAGE_CAP, wrap_insecure_content
from .._validation import _is_positive_int
from .._plugin_visibility import plugin_tag
from ..server import mcp

_HELPDESK_DISABLED_ERROR = {
    "error": (
        "Helpdesk support is disabled. "
        "Set REDMINE_HELPDESK_ENABLED=true to enable it. "
        "Requires the RedmineUP Helpdesk plugin."
    )
}

# What Helpdesk says, in a 422, for an issue with no customer attached: 4.2.9
# says customer, 4.4 says contact (#423).
_NO_CUSTOMER_MARKERS = ("relate to customer", "relate to contact")


def _send_email_note_api(payload: Dict[str, Any]) -> Any:
    """POST a reply to the Helpdesk ``email_note`` endpoint.

    Raises on any HTTP error (caller is responsible for catching).
    """
    # Lazy lookup so tests patching `_client.REDMINE_URL` are honored.
    from .. import _client

    client = _get_redmine_client()
    url = f"{_client.REDMINE_URL}/helpdesk/email_note.json"
    return client.engine.request(
        "post",
        url,
        headers={"Content-Type": "application/json"},
        data=json.dumps({"message": payload}),
    )


@mcp.tool(tags={plugin_tag("helpdesk")})
@offloaded
def send_helpdesk_email_reply(
    issue_id: int,
    content: str,
    status_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Email a reply to the customer of a Helpdesk ticket.

    Unlike ``update_redmine_issue(notes=...)``, which only adds an internal
    journal, this sends ``content`` as an outgoing email to the ticket's
    requester and records it on the ticket. The email cannot be recalled
    once sent, so confirm the wording before calling.

    Works only on a Helpdesk ticket, meaning an issue with a customer
    attached. Helpdesk 4.5 requires ``send_response`` on the project and an
    issue the caller can see. Older versions check no project role or
    permission (per a reading of the 4.2.9 controller in #301), so any
    authenticated Redmine user can send through them.

    Requires the RedmineUP Helpdesk plugin and
    ``REDMINE_HELPDESK_ENABLED=true``. This is a write operation and is
    blocked when ``REDMINE_MCP_READ_ONLY=true``.

    Args:
        issue_id: The Helpdesk ticket (issue) to reply on.
        content: The email body (required, non-blank).
        status_id: Optional status to set on the ticket once the reply is
            sent, e.g. to move it to "Waiting for customer".

    Returns:
        A success dict with ``journal_id`` of the recorded reply,
        ``to_address`` (the recipient), ``message_date`` and ``customer``
        (``{id, name}``, with ``id`` null on Helpdesk 4.5 when the caller
        cannot see the contact), or an error dict on failure.
    """
    if _is_read_only_mode():
        return dict(_READ_ONLY_ERROR)

    if not _is_helpdesk_enabled():
        return dict(_HELPDESK_DISABLED_ERROR)

    if not _is_positive_int(issue_id):
        return {"error": "issue_id must be a positive integer."}

    if not isinstance(content, str) or not content.strip():
        return {"error": "content is required and cannot be blank."}

    if status_id is not None and not _is_positive_int(status_id):
        return {"error": "status_id must be a positive integer."}

    payload: Dict[str, Any] = {"issue_id": issue_id, "content": content}
    if status_id is not None:
        payload["status_id"] = status_id

    try:
        response = _send_email_note_api(payload)
    except ResourceNotFoundError:
        # Helpdesk 4.5 answers 404 for an unknown or invisible issue (#425),
        # older versions 422. A missing endpoint is a 404 too, so the issue
        # lookup is what tells them apart.
        try:
            _fetch_visible_issue(issue_id)
        except _Refusal as refusal:
            return {"error": refusal.message}
        except Exception as lookup_error:
            return _handle_redmine_error(
                lookup_error,
                f"reading issue {issue_id}",
                {"resource_type": "issue", "resource_id": issue_id},
            )
        return {
            "error": (
                "Redmine has no /helpdesk/email_note endpoint. Check that the "
                "RedmineUP Helpdesk plugin is installed and enabled."
            )
        }
    except Exception as e:
        # An issue with no Helpdesk customer answers 422 like an unknown one
        # does (#301), and only the plugin's wording tells them apart. If that
        # wording changes, the plugin's own message still goes through below.
        if isinstance(e, ValidationError) and any(
            marker in str(e) for marker in _NO_CUSTOMER_MARKERS
        ):
            return {
                "error": (
                    f"Issue {issue_id} is not a Helpdesk ticket: it has no "
                    "customer to email. Use update_redmine_issue to add an "
                    "internal note instead. Helpdesk said: "
                    f"{_scrub_error_message(str(e))}"
                )
            }
        return _handle_redmine_error(
            e,
            f"sending Helpdesk email reply on issue {issue_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )

    message = response.get("message") if isinstance(response, dict) else None
    message = message if isinstance(message, dict) else {}
    # Helpdesk 4.3 names the customer ``contact``; 4.2 called it ``customer``
    # (#384). The result keeps ``customer`` for either.
    customer = message.get("contact")
    if not isinstance(customer, dict):
        customer = message.get("customer")
    return {
        "success": True,
        "issue_id": issue_id,
        "journal_id": message.get("journal_id"),
        "to_address": message.get("to_address"),
        "message_date": message.get("message_date"),
        "customer": (
            {
                "id": customer.get("id"),
                "name": wrap_insecure_content(customer.get("name")),
            }
            if isinstance(customer, dict)
            else None
        ),
        "status_id": status_id,
    }


_HELPDESK_TICKETS_DISABLED_ERROR = {
    "error": (
        "Helpdesk ticket support is disabled. "
        "Set REDMINE_HELPDESK_TICKETS_ENABLED=true to enable it. "
        "Requires the RedmineUP Helpdesk and CRM plugins."
    )
}

# Returned as sent: ids, dates, flags and the plugin's own metrics.
_TICKET_PLAIN_FIELDS = (
    "source",
    "is_incoming",
    "ticket_date",
    "reaction_time",
    "first_response_time",
    "resolve_time",
    "last_agent_response_at",
    "vote",
)
# Customer-controlled: the message body, the vote comment, and the address
# and message-id fields the plugin copies from inbound email headers
# (mail_handler_patch.rb), where an attacker chooses the text.
_TICKET_WRAPPED_FIELDS = (
    "from_address",
    "to_address",
    "cc_address",
    "message_id",
    "content",
    "vote_comment",
)


_NO_TICKETS_ENDPOINT = (
    "Redmine has no /helpdesk_tickets endpoint. Check that the RedmineUP "
    "Helpdesk plugin is installed and enabled."
)


class _Refusal(Exception):
    """A check failed before anything was written; ``message`` is for the caller."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _api_get(
    path: str, params: Optional[Dict[str, Any]] = None, client: Any = None
) -> Any:
    # Lazy lookup so tests patching `_client.REDMINE_URL` are honored.
    from .. import _client

    if client is None:
        client = _get_redmine_client()
    return client.engine.request(
        "get", f"{_client.REDMINE_URL}{path}", params=params or {}
    )


def _fetch_visible_issue(issue_id: int) -> Dict[str, Any]:
    """Read the issue first: the plugin's own lookup ignores issue visibility.

    HelpdeskTicketsController#find_issue is an unscoped ``Issue.find`` and
    ``authorize`` checks only the project permission, so without this a
    caller could read a private issue's description through the ticket.
    """
    try:
        payload = _api_get(f"/issues/{issue_id}.json")
    except ResourceNotFoundError:
        raise _Refusal(f"Issue {issue_id} not found or not visible to you.")
    except ForbiddenError:
        raise _Refusal(f"Reading issue {issue_id} needs view_issues on its project.")
    issue = payload.get("issue") if isinstance(payload, dict) else None
    if not isinstance(issue, dict):
        raise _Refusal(f"Issue {issue_id} not found or not visible to you.")
    return issue


def _fetch_ticket(issue_id: int) -> Dict[str, Any]:
    """Read the Helpdesk ticket, refusing an issue that is not one.

    Called only after :func:`_fetch_visible_issue`, so a 404 here means the
    endpoint is missing, not the issue. A plain issue answers 200 with an
    unsaved, made-up ticket that has no ``contact``; a real ticket always
    has one (the plugin validates its presence).
    """
    try:
        payload = _api_get(f"/helpdesk_tickets/{issue_id}.json")
    except ResourceNotFoundError:
        raise _Refusal(_NO_TICKETS_ENDPOINT)
    except ForbiddenError:
        raise _Refusal(
            f"Reading Helpdesk ticket {issue_id} needs view_helpdesk_tickets "
            "and the Helpdesk module enabled on the issue's project."
        )
    ticket = payload.get("helpdesk_ticket") if isinstance(payload, dict) else None
    if not isinstance(ticket, dict) or not isinstance(ticket.get("contact"), dict):
        raise _Refusal(f"Issue {issue_id} is not a Helpdesk ticket.")
    return ticket


def _contact_ref(contact: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(contact, dict):
        return None
    return {
        "id": contact.get("id"),
        "name": wrap_insecure_content(contact.get("name")),
    }


def _ticket_plain_fields(ticket: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {"contact": _contact_ref(ticket.get("contact"))}
    for key in _TICKET_PLAIN_FIELDS:
        result[key] = ticket.get(key)
    # Helpdesk 4.4 renamed this to ``last_contact_response_at`` (#423). The
    # result keeps the old name for either.
    result["last_customer_response_at"] = ticket.get(
        "last_contact_response_at", ticket.get("last_customer_response_at")
    )
    return result


def _ticket_to_dict(issue_id: int, ticket: Dict[str, Any]) -> Dict[str, Any]:
    result = {"issue_id": issue_id, **_ticket_plain_fields(ticket)}
    for key in _TICKET_WRAPPED_FIELDS:
        result[key] = wrap_insecure_content(ticket.get(key))
    return result


_TICKET_NOT_PERMITTED = {
    "error": (
        "Not permitted: needs view_helpdesk_tickets and the Helpdesk module "
        "enabled on this issue's project."
    )
}


def _ticket_summary(ticket: Dict[str, Any]) -> Dict[str, Any]:
    """What an issue list carries per ticket.

    The message body repeats the issue description, and the addresses belong to
    a read of one ticket. The plugin sends "" for a metric or date it does not
    have; here that is ``None``.
    """
    plain = _ticket_plain_fields(ticket)
    del plain["is_incoming"]
    return {key: None if value == "" else value for key, value in plain.items()}


def _may_read_tickets_like(client: Any, issue_id: int, is_ticket: bool) -> bool:
    """Whether the caller may read tickets in the project of this issue.

    The plugin checks the permission before it looks for the ticket, so a plain
    issue will do: a 404 there means allowed, but not a ticket. For a known
    ticket a 404 says nothing about the permission, so it counts as denied.
    """
    try:
        _api_get(f"/helpdesk_tickets/{issue_id}.json", client=client)
    except ForbiddenError:
        return False
    except ResourceNotFoundError:
        return not is_ticket
    return True


def _fetch_ticket_batch(client: Any, batch: List[int]) -> Dict[int, Dict[str, Any]]:
    """The tickets among these issues, keyed by issue id."""
    try:
        payload = _api_get(
            "/helpdesk_tickets.json",
            {
                "issue_id": ",".join(str(i) for i in batch),
                "limit": _REDMINE_API_PAGE_CAP,
            },
            client=client,
        )
    except ResourceNotFoundError:
        raise _Refusal(_NO_TICKETS_ENDPOINT)
    except ForbiddenError:
        raise _Refusal(
            "include_helpdesk_ticket needs view_helpdesk_tickets, and the "
            "Helpdesk module enabled, on at least one project."
        )
    rows = payload.get("helpdesk_tickets") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise _Refusal("Redmine sent no Helpdesk ticket list.")
    total = payload.get("total_count")
    # Without a total, a full page may have been cut short.
    full_page = len(rows) >= _REDMINE_API_PAGE_CAP
    if total > len(rows) if isinstance(total, int) else full_page:
        raise _Refusal(
            f"Redmine sent only {len(rows)} Helpdesk tickets, so the result "
            "may be incomplete. Retry with a smaller limit."
        )
    tickets: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        issue_id = row.get("id") if isinstance(row, dict) else None
        # Skipping such a row would report a ticket as a plain issue.
        if issue_id not in batch:
            raise _Refusal(
                "Redmine sent a Helpdesk ticket that was not asked for, so ticket "
                "data cannot be matched to issues on this version."
            )
        # Nothing in the plugin's schema stops an issue having two tickets.
        tickets.setdefault(issue_id, row)
    return tickets


def add_helpdesk_tickets(
    client: Any, issues: List[Any], rows: List[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Set ``helpdesk_ticket`` on each row of an issue list.

    ``issues`` must come from an issue read made as the caller, and ``rows`` are
    the same issues serialized, in the same order. Only those ids are asked for.
    Some Helpdesk versions leave out tickets the caller may not read and others
    send them, so one issue per project is read on its own to learn whether the
    caller may read tickets there. If not, every issue of the project gets an
    ``error``. Elsewhere an issue that is not a ticket gets ``None``.

    Returns an error dict when the ticket data cannot be read, else ``None``.
    """
    ids = [issue.id for issue in issues]
    tickets: Dict[int, Dict[str, Any]] = {}
    try:
        for start in range(0, len(ids), _REDMINE_API_PAGE_CAP):
            batch = ids[start : start + _REDMINE_API_PAGE_CAP]
            tickets.update(_fetch_ticket_batch(client, batch))
    except _Refusal as refusal:
        return {"error": refusal.message}

    sample_by_project: Dict[int, int] = {}
    for issue in issues:
        if issue.id in tickets or issue.project.id not in sample_by_project:
            sample_by_project[issue.project.id] = issue.id
    denied = {
        project_id
        for project_id, issue_id in sample_by_project.items()
        if not _may_read_tickets_like(client, issue_id, issue_id in tickets)
    }
    for issue, row in zip(issues, rows):
        if issue.project.id in denied:
            row["helpdesk_ticket"] = dict(_TICKET_NOT_PERMITTED)
        elif issue.id not in tickets:
            row["helpdesk_ticket"] = None
        else:
            row["helpdesk_ticket"] = _ticket_summary(tickets[issue.id])
    return None


@offloaded
def _get_ticket_action(issue_id: Any, **_: Any) -> Dict[str, Any]:
    if not _is_positive_int(issue_id):
        return {"error": "issue_id must be a positive integer."}
    try:
        _fetch_visible_issue(issue_id)
        ticket = _fetch_ticket(issue_id)
    except _Refusal as refusal:
        return {"error": refusal.message}
    except Exception as e:
        return _handle_redmine_error(
            e,
            f"reading Helpdesk ticket {issue_id}",
            {"resource_type": "issue", "resource_id": issue_id},
        )
    return _ticket_to_dict(issue_id, ticket)


# The CRM contact search is a substring match over several fields, and its
# total_count ignores the search term, so paging stops on a short page, not
# on total_count. Five pages keeps a vague address from walking the whole
# contact list.
_CONTACT_SEARCH_PAGE = 100
_CONTACT_SEARCH_MAX_PAGES = 5


def _find_contact_id_by_email(project_id: Any, email: str) -> int:
    """The id of the one contact in ``project_id`` with this exact email."""
    wanted = email.strip().lower()
    matches = []
    for page in range(_CONTACT_SEARCH_MAX_PAGES):
        try:
            payload = _api_get(
                f"/projects/{project_id}/contacts.json",
                {
                    "search": email.strip(),
                    "limit": _CONTACT_SEARCH_PAGE,
                    "offset": page * _CONTACT_SEARCH_PAGE,
                },
            )
        except ForbiddenError:
            raise _Refusal(
                "Looking up contacts needs view_contacts and the Contacts "
                "module enabled on the issue's project."
            )
        contacts = payload.get("contacts") if isinstance(payload, dict) else None
        contacts = contacts if isinstance(contacts, list) else []
        for contact in contacts:
            if not isinstance(contact, dict):
                continue
            addresses = {
                str(entry.get("address", "")).strip().lower()
                for entry in contact.get("emails") or []
                if isinstance(entry, dict)
            }
            if wanted in addresses and contact.get("id") not in matches:
                matches.append(contact.get("id"))
        if len(contacts) < _CONTACT_SEARCH_PAGE:
            break
    else:
        raise _Refusal(
            f"More than {_CONTACT_SEARCH_PAGE * _CONTACT_SEARCH_MAX_PAGES} "
            f"contacts match '{email.strip()}'. Pass contact_id instead."
        )
    if not matches:
        raise _Refusal(
            f"No contact in the project has the email "
            f"'{email.strip()}'. Create it with manage_contact(action=\"create\") "
            "or link an existing one with "
            'manage_contact(action="assign_to_project"), then retry.'
        )
    if len(matches) > 1:
        ids = ", ".join(str(m) for m in matches)
        raise _Refusal(
            f"Several contacts in the project have the email "
            f"'{email.strip()}' (ids {ids}). Pass contact_id to choose one."
        )
    return matches[0]


def _check_contact(contact_id: int, project_id: Any) -> Dict[str, Any]:
    """Refuse a contact the plugin would accept but should not get.

    The plugin assigns any contact id it can find, including one linked only
    to another project (which the web UI would not offer) and one with no
    email (whose nil from_address later breaks default_to_address).
    """
    try:
        payload = _api_get(f"/contacts/{contact_id}.json")
    except ResourceNotFoundError:
        raise _Refusal(f"Contact {contact_id} not found.")
    except ForbiddenError:
        raise _Refusal(
            f"Contact {contact_id} is not visible to you (it may be private, "
            "or the Contacts module is off on its projects)."
        )
    contact = payload.get("contact") if isinstance(payload, dict) else None
    if not isinstance(contact, dict):
        raise _Refusal(f"Contact {contact_id} not found.")
    # The CRM omits ``projects`` entirely for a contact with none.
    linked = {p.get("id") for p in contact.get("projects") or [] if isinstance(p, dict)}
    if project_id not in linked:
        raise _Refusal(
            f"Contact {contact_id} is not linked to the project "
            f"(id {project_id}). Link it with "
            f'manage_contact(action="assign_to_project", contact_id={contact_id}, '
            f"project_id={project_id}), then retry."
        )
    if not any(
        isinstance(e, dict) and e.get("address") for e in contact.get("emails") or []
    ):
        raise _Refusal(
            f"Contact {contact_id} has no email address, so Helpdesk could not "
            'reply to it. Add one with manage_contact(action="update") first.'
        )
    return contact


def _put_ticket_contact(issue_id: int, contact_id: int) -> Any:
    """Point the ticket at ``contact_id``.

    Always the numeric id as a string: an email would let the plugin create
    a contact, and the ``helpdesk_ticket`` root key is required (without it
    the controller raises a 500).
    """
    from .. import _client

    client = _get_redmine_client()
    return client.engine.request(
        "put",
        f"{_client.REDMINE_URL}/helpdesk_tickets/{issue_id}.json",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"helpdesk_ticket": {"from_address": str(contact_id)}}),
    )


@offloaded
def _set_contact_action(
    issue_id: Any,
    contact_id: Any = None,
    email: Any = None,
    **_: Any,
) -> Dict[str, Any]:
    if not _is_positive_int(issue_id):
        return {"error": "issue_id must be a positive integer."}
    if (contact_id is None) == (email is None):
        return {"error": "set_contact needs exactly one of contact_id or email."}
    if contact_id is not None and not _is_positive_int(contact_id):
        return {"error": "contact_id must be a positive integer."}
    if email is not None and (not isinstance(email, str) or not email.strip()):
        return {"error": "email must be a non-blank string."}

    context = f"changing the contact of Helpdesk ticket {issue_id}"
    resource = {"resource_type": "issue", "resource_id": issue_id}
    try:
        issue = _fetch_visible_issue(issue_id)
        project_id = (issue.get("project") or {}).get("id")
        ticket = _fetch_ticket(issue_id)
        previous = _contact_ref(ticket.get("contact"))
        target = (
            contact_id
            if contact_id is not None
            else _find_contact_id_by_email(project_id, email)
        )
        _check_contact(target, project_id)
    except _Refusal as refusal:
        return {"error": refusal.message}
    except Exception as e:
        return _handle_redmine_error(e, context, resource)

    try:
        response = _put_ticket_contact(issue_id, target)
    except JSONDecodeError:
        # A 200 whose body is not JSON: the write went through.
        response = None
    except ForbiddenError:
        return {
            "error": (
                f"Changing Helpdesk ticket {issue_id} needs edit_helpdesk_tickets "
                "and the Helpdesk module enabled on the issue's project."
            )
        }
    except ValidationError as e:
        # The plugin renders @issue.errors, which is empty for a ticket
        # save failure, so python-redmine raises ValidationError("").
        if not str(e).strip():
            return {
                "error": (
                    "Helpdesk rejected the change without giving a reason. "
                    "Nothing was changed."
                )
            }
        return _handle_redmine_error(e, context, resource)
    except Exception as e:
        return _handle_redmine_error(e, context, resource)

    updated = response.get("helpdesk_ticket") if isinstance(response, dict) else None
    if not isinstance(updated, dict):
        try:
            updated = _fetch_ticket(issue_id)
        except Exception:
            # The PUT succeeded, so reporting an error here would claim a
            # change that happened had failed, and lose previous_contact,
            # the only record of the old contact.
            return {
                "issue_id": issue_id,
                "contact": {"id": target, "name": None},
                "previous_contact": previous,
                "warning": (
                    "The contact was changed, but the updated ticket could "
                    "not be re-read. Call action='get' to see it."
                ),
            }
    result = _ticket_to_dict(issue_id, updated)
    result["previous_contact"] = previous
    return result


# The plugin's own names for HelpdeskTicket sources (find_ticket_source).
_TICKET_SOURCES = ("email", "web", "phone", "twitter", "conversation")
_OPTIONAL_ISSUE_INTS = ("tracker_id", "priority_id", "assigned_to_id")


def _validate_create(args: Dict[str, Any]) -> Optional[str]:
    """The first problem with ``create``'s arguments, or None."""
    if args.get("issue_id") is not None:
        return "create does not take issue_id: Helpdesk assigns the new issue's id."
    if not _is_positive_int(args.get("project_id")):
        return "project_id must be a positive integer."
    subject = args.get("subject")
    if not isinstance(subject, str) or not subject.strip():
        return "subject is required and cannot be blank."
    description = args.get("description")
    if description is not None and not isinstance(description, str):
        return "description must be a string."
    contact_id, email = args.get("contact_id"), args.get("email")
    if (contact_id is None) == (email is None):
        return "create needs exactly one of contact_id or email."
    if contact_id is not None and not _is_positive_int(contact_id):
        return "contact_id must be a positive integer."
    if email is not None and (not isinstance(email, str) or not email.strip()):
        return "email must be a non-blank string."
    for name in _OPTIONAL_ISSUE_INTS:
        value = args.get(name)
        if value is not None and not _is_positive_int(value):
            return f"{name} must be a positive integer."
    custom_fields = args.get("custom_fields")
    if custom_fields is not None and not (
        isinstance(custom_fields, list)
        and all(
            isinstance(f, dict) and _is_positive_int(f.get("id")) and "value" in f
            for f in custom_fields
        )
    ):
        return "custom_fields must be a list of {id, value} objects."
    source = args.get("source")
    if source is not None and source not in _TICKET_SOURCES:
        return f"source must be one of: {', '.join(_TICKET_SOURCES)}."
    cc_address = args.get("cc_address")
    if cc_address is not None and not isinstance(cc_address, str):
        return "cc_address must be a string."
    ticket_date = args.get("ticket_date")
    if ticket_date is not None:
        # fromisoformat also takes the basic form 20261001; the plugin
        # documents only YYYY-MM-DD.
        try:
            ok = len(ticket_date) == 10
            datetime.date.fromisoformat(ticket_date)
        except (TypeError, ValueError):
            ok = False
        if not ok:
            return "ticket_date must be YYYY-MM-DD."
    return None


def _fetch_visible_project(project_id: int) -> Dict[str, Any]:
    try:
        payload = _api_get(f"/projects/{project_id}.json")
    except ResourceNotFoundError:
        raise _Refusal(f"Project {project_id} not found or not visible to you.")
    except ForbiddenError:
        raise _Refusal(f"Reading project {project_id} is forbidden.")
    project = payload.get("project") if isinstance(payload, dict) else None
    if not isinstance(project, dict):
        raise _Refusal(f"Project {project_id} not found or not visible to you.")
    return project


def _post_ticket(body: Dict[str, Any]) -> Any:
    from .. import _client

    client = _get_redmine_client()
    return client.engine.request(
        "post",
        f"{_client.REDMINE_URL}/helpdesk_tickets.json",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"helpdesk_ticket": body}),
    )


def _ticket_body(validated: Dict[str, Any], address: str) -> Dict[str, Any]:
    """The POST body. Only checked values go in, and never ``send_as``.

    ``address`` is always an email of the contact this tool has checked.
    """
    issue: Dict[str, Any] = {
        "project_id": validated["project_id"],
        "subject": validated["subject"],
    }
    for key in ("description", *_OPTIONAL_ISSUE_INTS, "custom_fields"):
        if validated.get(key) is not None:
            issue[key] = validated[key]
    body: Dict[str, Any] = {"issue": issue, "contact": {"email": address}}
    for key in ("source", "cc_address", "ticket_date"):
        if validated.get(key) is not None:
            body[key] = validated[key]
    return body


def _create_ticket(validated: Dict[str, Any]) -> Dict[str, Any]:
    project_id = validated["project_id"]
    email = validated.get("email")
    context = f"creating a Helpdesk ticket in project {project_id}"
    resource = {"resource_type": "project", "resource_id": project_id}
    try:
        _fetch_visible_project(project_id)
        target = validated.get("contact_id") or _find_contact_id_by_email(
            project_id, email
        )
        contact = _check_contact(target, project_id)
    except _Refusal as refusal:
        return {"error": refusal.message}
    except Exception as e:
        return _handle_redmine_error(e, context, resource)

    if email is not None:
        address = email.strip()
    else:
        address = next(
            str(e["address"]).strip()
            for e in contact.get("emails") or []
            if isinstance(e, dict) and str(e.get("address") or "").strip()
        )

    unreadable = {
        "project_id": project_id,
        "warning": (
            "Helpdesk created the ticket, but its response could not be read. "
            "Find it with list_redmine_issues before creating it again."
        ),
    }
    try:
        response = _post_ticket(_ticket_body(validated, address))
    except JSONDecodeError:
        return unreadable
    except ForbiddenError:
        return {
            "error": (
                f"Creating Helpdesk tickets in project {project_id} needs "
                "edit_helpdesk_tickets and the Helpdesk module enabled on it. "
                "Nothing was created."
            )
        }
    except ResourceNotFoundError:
        return {
            "error": (
                "Helpdesk answered 404: either Redmine has no /helpdesk_tickets "
                "endpoint (check that the RedmineUP Helpdesk plugin is installed "
                f"and enabled) or project {project_id} is not found. "
                "Nothing was created."
            )
        }
    except ValidationError as e:
        return _create_validation_error(e, context, resource)
    except Exception as e:
        return _handle_redmine_error(e, context, resource)

    ticket = response.get("helpdesk_ticket") if isinstance(response, dict) else None
    if not isinstance(ticket, dict) or not _is_positive_int(ticket.get("id")):
        return unreadable
    issue_id = ticket["id"]
    attached = (ticket.get("contact") or {}).get("id")
    if attached != target:
        return _repoint_created(issue_id, project_id, target, attached)
    result = _ticket_to_dict(issue_id, ticket)
    result["project_id"] = project_id
    return result


# The controller's ``rescue Exception`` renders "<message> (<backtrace.first>)".
# The frame can be any file (a .rb, an .rsb template, <internal:kernel>,
# (eval)) and can hold parentheses of its own ("in 'block (2 levels) in x'").
_PLUGIN_BACKTRACE = re.compile(r"\s*\((?:[^()]|\([^()]*\))*:\d+:in .*\)\s*$")


def _create_validation_error(
    e: ValidationError, context: str, resource: Dict[str, Any]
) -> Dict[str, Any]:
    text = str(e)
    scrubbed = _PLUGIN_BACKTRACE.sub("", text)
    if scrubbed != text:
        # An exception, not a validation failure, and it may have been raised
        # after the issue was saved.
        return {
            "error": (
                "Helpdesk failed with an internal error: "
                f"{_scrub_error_message(scrubbed)}. The ticket may have been "
                "created anyway: check with list_redmine_issues before retrying."
            )
        }
    result = _handle_redmine_error(e, context, resource)
    result["error"] = f"{result['error']} Nothing was created."
    return result


def _repoint_created(
    issue_id: int, project_id: int, target: int, attached: Any
) -> Dict[str, Any]:
    """Move a new ticket back to the checked contact.

    The other contact is reported by id only.
    """
    try:
        response = _put_ticket_contact(issue_id, target)
        ticket = response.get("helpdesk_ticket") if isinstance(response, dict) else None
        if not isinstance(ticket, dict):
            ticket = _fetch_ticket(issue_id)
    except Exception:
        return {
            "issue_id": issue_id,
            "project_id": project_id,
            "warning": (
                f"Ticket {issue_id} was created, but Helpdesk attached contact "
                f"{attached} instead of {target}, and moving it back failed. "
                f'Fix it with manage_helpdesk_ticket(action="set_contact", '
                f"issue_id={issue_id}, contact_id={target})."
            ),
        }
    result = _ticket_to_dict(issue_id, ticket)
    result["project_id"] = project_id
    result["warning"] = (
        f"Helpdesk attached contact {attached} instead of {target}; the ticket "
        f"was moved back to {target}."
    )
    return result


@offloaded
def _create_ticket_action(**kwargs: Any) -> Dict[str, Any]:
    problem = _validate_create(kwargs)
    if problem:
        return {"error": problem}
    return _create_ticket(kwargs)


@action_dispatch(
    {
        "get": ActionMode.READ,
        "set_contact": ActionMode.WRITE,
        "create": ActionMode.WRITE,
    }
)
async def _manage_helpdesk_ticket_dispatch(action: str, **kwargs: Any) -> Any:
    return {
        "get": _get_ticket_action,
        "set_contact": _set_contact_action,
        "create": _create_ticket_action,
    }


@mcp.tool(tags={plugin_tag("helpdesk_tickets")})
async def manage_helpdesk_ticket(
    action: Literal["get", "set_contact", "create"],
    issue_id: Optional[int] = None,
    contact_id: Optional[int] = None,
    email: Optional[str] = None,
    project_id: Optional[int] = None,
    subject: Optional[str] = None,
    description: Optional[str] = None,
    tracker_id: Optional[int] = None,
    priority_id: Optional[int] = None,
    assigned_to_id: Optional[int] = None,
    custom_fields: Optional[List[Dict[str, Any]]] = None,
    source: Optional[
        Literal["email", "web", "phone", "twitter", "conversation"]
    ] = None,
    cc_address: Optional[str] = None,
    ticket_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Read, create, or change the customer contact of a RedmineUP Helpdesk ticket.

    Actions: ``get`` (read-only), ``set_contact`` and ``create``.

    ``get`` returns the Helpdesk data ``get_redmine_issue`` does not carry:
    the ticket's ``contact`` (``{id, name}``), ``from_address`` (where
    replies go), ``to_address``, ``cc_address``, ``message_id``, ``source``,
    ``is_incoming``, ``ticket_date``, the response-time metrics, ``vote``,
    ``vote_comment`` and ``content`` (the customer's original message).
    Customer-controlled text is wrapped in boundary tags.

    ``set_contact`` moves the ticket to another existing contact, given
    either ``contact_id`` or ``email`` (exactly one). The contact must
    already exist, be linked to the issue's project and have an email
    address; the tool never creates a contact and never turns a plain issue
    into a ticket. Replies then go to the contact's primary email. Redmine
    keeps no history of the change, so the result's ``previous_contact`` is
    the only record of who it was.

    ``create`` opens a new Helpdesk ticket (an issue with a customer) in
    ``project_id`` for an existing contact, given either ``contact_id`` or
    ``email`` (exactly one). The same contact rule as ``set_contact``
    applies: the contact must already be linked to the project and have an
    email address; the tool never creates a contact. It never emails the
    customer. It is not idempotent: calling it
    again opens a second ticket.

    Args:
        action: ``get``, ``set_contact`` or ``create``.
        issue_id: ``get``/``set_contact``: the Helpdesk ticket's issue id.
            Not accepted by ``create``.
        contact_id: ``set_contact``/``create``: the contact to assign.
        email: ``set_contact``/``create``: an email address of the contact
            to assign, matched exactly (case-insensitive) within the project.
        project_id: ``create``: the numeric id of the project to open the
            ticket in.
        subject: ``create``: the ticket's subject (required).
        description: ``create``: the ticket's description.
        tracker_id: ``create``: the tracker; Redmine's default if omitted.
        priority_id: ``create``: the priority.
        assigned_to_id: ``create``: the assignee. Helpdesk may replace it
            with the contact's own assignee when its settings say so.
        custom_fields: ``create``: custom field values as
            ``[{"id": 2, "value": "QA"}]``. Required custom fields must be set.
        source: ``create``: how the request came in; ``web`` if omitted.
        cc_address: ``create``: addresses to copy on later replies.
        ticket_date: ``create``: the request date, ``YYYY-MM-DD``; today if
            omitted.

    Returns:
        The ticket as described above (``set_contact`` adds
        ``previous_contact``, ``create`` adds ``project_id``), or
        ``{"error": ...}``.
    """
    if not _is_helpdesk_tickets_enabled():
        return dict(_HELPDESK_TICKETS_DISABLED_ERROR)
    return await _manage_helpdesk_ticket_dispatch(
        action,
        issue_id=issue_id,
        contact_id=contact_id,
        email=email,
        project_id=project_id,
        subject=subject,
        description=description,
        tracker_id=tracker_id,
        priority_id=priority_id,
        assigned_to_id=assigned_to_id,
        custom_fields=custom_fields,
        source=source,
        cc_address=cc_address,
        ticket_date=ticket_date,
    )
