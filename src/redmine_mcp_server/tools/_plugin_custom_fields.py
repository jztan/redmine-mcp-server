"""Custom field input checks and read-back for the Invoices, Finance and
version tools.

Both plugins take ``custom_fields`` as a list of ``{id, value}`` objects (the
shape Redmine core uses) and render them back with
``render_api_custom_values``. Their updates answer an empty success even when
a value was refused, so a write compares each value it sent with the re-read.
"""

from typing import Any, Dict, List, Optional

from .._serialization import _custom_fields_to_list
from .._validation import _is_positive_int
from .issues import _UNCHECKED, _custom_value_set, _same_custom_value


def custom_fields_problem(value: Any) -> Optional[str]:
    """An error message if ``value`` is not a list of ``{id, value}`` objects."""
    if (
        isinstance(value, list)
        and value
        and all(
            isinstance(f, dict)
            and _is_positive_int(f.get("id"))
            and "value" in f
            and set(f) <= {"id", "value"}
            for f in value
        )
    ):
        return None
    return (
        "custom_fields must be a non-empty list of {id, value} objects, e.g. "
        '[{"id": 7, "value": "2026-12-15"}]; a multiple field takes a list as '
        "its value."
    )


def custom_fields_state(after: Dict[str, Any], wanted: List[Dict[str, Any]]) -> Any:
    """Did the re-read keep every value sent? ``None`` when it cannot say.

    A field missing from the re-read is one the caller may not see or that
    does not apply to the record, so it counts as not applied.
    """
    current = {cf["id"]: cf["value"] for cf in _custom_fields_to_list(after)}
    unsure = False
    for entry in wanted:
        wanted_set = _custom_value_set(entry["value"])
        if wanted_set is _UNCHECKED:
            unsure = True
            continue
        if entry["id"] not in current:
            return False
        if not _same_custom_value(wanted_set, current[entry["id"]]):
            return False
    return None if unsure else True


def custom_fields_not_applied(after: Any, wanted: List[Dict[str, Any]]) -> List[Any]:
    """Ids of the sent custom fields the re-read does not carry as sent.

    Redmine drops an unknown id, a field that does not apply to the record and
    one the caller may not edit, and still answers success. A field missing
    from the re-read counts as not applied. A value that cannot be compared
    (a file field's upload token) is left out rather than reported.
    """
    current = {cf["id"]: cf["value"] for cf in _custom_fields_to_list(after)}
    not_applied: List[Any] = []
    for entry in wanted:
        wanted_set = _custom_value_set(entry["value"])
        if wanted_set is _UNCHECKED:
            continue
        if entry["id"] not in current or not _same_custom_value(
            wanted_set, current[entry["id"]]
        ):
            not_applied.append(entry["id"])
    return not_applied


def custom_fields_out(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The record's custom fields as ``[{id, name, value}]``."""
    return _custom_fields_to_list(record)
