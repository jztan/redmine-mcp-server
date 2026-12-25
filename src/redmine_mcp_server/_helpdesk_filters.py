"""What ``list_redmine_issues`` takes from the RedmineUP Helpdesk plugin.

The plugin adds filters to ``IssueQuery``, but only for a caller who holds
``view_helpdesk_tickets`` where the query runs, with the Helpdesk module on. For
anyone else Redmine drops the filter and answers 200 with the collection
unnarrowed, so accepting the key is not enough: ``list_redmine_issues`` also
checks, per call, that the filter took effect. :data:`HELPDESK_NO_MATCH_VALUES`
is what it checks with.

Value forms were verified on Helpdesk 4.2.9 with Redmine 6.1. Helpdesk 4.3.1
renamed two of the filters; see :data:`HELPDESK_FILTER_OTHER_NAME`.
"""

import re
from typing import Any, Dict, List, Optional
from uuid import uuid4

from ._env import _is_helpdesk_tickets_enabled
from ._extension_registry import extension_issue_query_filters

_IDS = r"[0-9]{1,9}(?:\|[0-9]{1,9})*"
# Minutes; the plugin multiplies by 60 before comparing.
_MINUTES = r"[0-9]{1,7}"
_TIME_PATTERN = re.compile(
    rf"(?:=|>=|<=)?{_MINUTES}|><{_MINUTES}\|{_MINUTES}|!?\*", re.ASCII
)
_TIME_FORMS = 'whole minutes: "60", ">=60", "<=60", "><30|90", "*" (set) or "!*"'

_CONTACT_FORMS = (
    re.compile(rf"[=!]?{_IDS}|!?\*"),
    'contact ids: "12", "12|15", "!12", "*" (any ticket) or "!*"',
)

# The forms the plugin answers correctly. Others that Redmine offers for the
# same filter type fail inside the plugin or match on part of the value.
_NUMERIC_FILTERS = {
    "helpdesk_contact": _CONTACT_FORMS,
    "customer": _CONTACT_FORMS,
    "ticket_source": (
        re.compile(rf"[=!]?{_IDS}"),
        'source numbers (0 email, 1 web, 2 phone): "0", "0|1" or "!0"',
    ),
    "vote": (
        re.compile(r"[=!]?[0-2](?:\|[0-2])*|!?\*"),
        'votes (0 not good, 1 just OK, 2 awesome): "2", "1|2", "!0", "*" or "!*"',
    ),
    "ticket_reaction_time": (_TIME_PATTERN, _TIME_FORMS),
    "ticket_first_response_time": (_TIME_PATTERN, _TIME_FORMS),
    "ticket_resolve_time": (_TIME_PATTERN, _TIME_FORMS),
}

_COMPANY_FILTERS = frozenset({"contact_company", "customer_company"})
_COMPANY_FORMS = (
    'one company name: "Acme" (exact), "~Acme" (contains), "!~Acme" (does not '
    'contain), "*" (any) or "!*" (none)'
)

# The same filter before and from Helpdesk 4.3.1. A server registers one name of
# each pair, so either is accepted and the one it applies is sent.
HELPDESK_FILTER_OTHER_NAME: Dict[str, str] = {
    "helpdesk_contact": "customer",
    "customer": "helpdesk_contact",
    "contact_company": "customer_company",
    "customer_company": "contact_company",
}

# ``subproject_id`` for "this project only". Redmine checks the permission on the
# project asked for, so in a subproject a filter would match tickets the caller
# may not read.
HELPDESK_MAIN_PROJECT_ONLY = "!*"

_NO_SUCH_COMPANY = f"~{uuid4().hex}"

# One value per filter that no ticket has. Sent in place of the caller's own,
# it returns nothing when Redmine applies the filter. The company is random, so
# that no real name can contain it.
HELPDESK_NO_MATCH_VALUES: Dict[str, str] = {
    "helpdesk_contact": "0",
    "customer": "0",
    "contact_company": _NO_SUCH_COMPANY,
    "customer_company": _NO_SUCH_COMPANY,
    "ticket_source": "999999",
    "vote": "999999",
    "ticket_reaction_time": "-9999999",
    "ticket_first_response_time": "-9999999",
    "ticket_resolve_time": "-9999999",
}
HELPDESK_ISSUE_QUERY_FILTER_NAMES = frozenset(HELPDESK_NO_MATCH_VALUES)


def helpdesk_filters_in(filters: Dict[str, Any]) -> List[str]:
    """The Helpdesk plugin filters named in ``filters``, sorted.

    Empty while the flag is off. A filter an extension registered under one of
    these names is its own.
    """
    if not _is_helpdesk_tickets_enabled():
        return []
    return sorted(
        (HELPDESK_ISSUE_QUERY_FILTER_NAMES & filters.keys())
        - frozenset(extension_issue_query_filters())
    )


def wants_helpdesk_ticket(include_helpdesk_ticket: Any, fields: Any) -> bool:
    """Whether a ``list_redmine_issues`` call asks for ticket data."""
    return bool(include_helpdesk_ticket) or (
        isinstance(fields, (list, tuple)) and "helpdesk_ticket" in fields
    )


def _company_value_ok(value: str) -> bool:
    if value in ("*", "!*"):
        return True
    contains = re.match(r"!?~", value)
    if contains:
        name = value[contains.end() :]
    else:
        # A leading operator character would be read as an operator.
        if value[:1] in ("!", "^", "$", "*", "<", ">"):
            return False
        name = value[1:] if value.startswith("=") else value
        if "'" in name:
            return False
    return bool(name.strip()) and not any(
        char in "|\\" or not char.isprintable() for char in name
    )


def reject_helpdesk_filter_values(filters: Dict[str, Any]) -> Optional[str]:
    """Return an error message for an unsupported value.

    ``filters`` holds Helpdesk filters only; see :func:`helpdesk_filters_in`.
    """
    for name in filters:
        other = HELPDESK_FILTER_OTHER_NAME.get(name)
        if other in filters:
            return f"filters['{name}'] and filters['{other}'] are the same filter."
    for name, raw in filters.items():
        value = str(raw)
        if name in _COMPANY_FILTERS:
            if not _company_value_ok(value):
                return (
                    f"filters['{name}'] takes {_COMPANY_FORMS}. A name with an "
                    "apostrophe needs the ~ form; | and \\ are not supported."
                )
            continue
        pattern, forms = _NUMERIC_FILTERS[name]
        if not pattern.fullmatch(value):
            return f"filters['{name}'] takes {forms}."
    return None
