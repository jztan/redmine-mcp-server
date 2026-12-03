"""Refuse update payloads that delete, under ``REDMINE_MCP_DISABLE_DELETE``.

``action_dispatch`` and the three delete tools refuse the calls that are
deletes by name. Redmine also deletes through ordinary writes, though:

- ``deleted_attachment_ids`` on an issue update destroys those attachments.
- ``_destroy`` inside a nested ``*_attributes`` payload destroys the nested
  record (checklist items, a contact's address, and whatever a plugin adds).

Both pass through tools whose fields are open-ended (``update_redmine_issue``
forwards any standard key, and extensions forward their own), so this is
checked once, on every call's arguments, rather than tool by tool.

Only argument keys are inspected, never text. A JSON string is parsed only
for the parameters that accept an object as a string (``fields``,
``extra_fields``, ``field_overrides``), so a description that quotes such
JSON is not mistaken for a request.

Read-only mode is left to the tools: with both flags on, the caller sees
``READ_ONLY``, the same answer every other write gets.
"""

import json
import logging
from typing import Any, List

from fastmcp.server.middleware import Middleware

from ._env import _is_delete_disabled, _is_read_only_mode
from ._errors import _DELETE_DISABLED_ERROR
from ._tool_error_middleware import build_error_tool_result

logger = logging.getLogger(__name__)

_JSON_STRING_PARAMS = frozenset({"fields", "extra_fields", "field_overrides"})
_NOT_SET = (False, 0, "0", "false", "False", "", None)


def _walk(value: Any, path: str, found: List[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{path}.{key}" if path else str(key)
            if key == "_destroy" and item not in _NOT_SET:
                found.append(here)
            elif key == "deleted_attachment_ids" and item:
                found.append(here)
            else:
                _walk(item, here, found)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk(item, f"{path}[{index}]", found)


def destructive_keys(arguments: Any) -> List[str]:
    """Paths of the argument keys that would make Redmine delete a record."""
    found: List[str] = []
    if not isinstance(arguments, dict):
        return found
    for name, value in arguments.items():
        if name in _JSON_STRING_PARAMS and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue  # the tool reports the malformed payload itself
        _walk(value, str(name), found)
    return found


class DeleteGuardMiddleware(Middleware):
    """Refuse a tool call whose arguments ask Redmine to delete something."""

    async def on_call_tool(self, context, call_next):
        if _is_delete_disabled() and not _is_read_only_mode():
            found = destructive_keys(context.message.arguments)
            if found:
                logger.info(
                    "Refusing %r: no-delete mode and the arguments delete (%s).",
                    context.message.name,
                    ", ".join(found),
                )
                return await build_error_tool_result(
                    context,
                    {
                        **_DELETE_DISABLED_ERROR,
                        "hint": (
                            "These arguments would make Redmine delete a record: "
                            + ", ".join(found)
                            + ". Leave them out to make the rest of the change."
                        ),
                    },
                )
        return await call_next(context)
