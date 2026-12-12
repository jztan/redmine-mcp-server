"""Shared REST helpers for the RedmineUP Invoices and Finance tools.

Neither plugin is a python-redmine resource, so both tools call
``client.engine.request`` directly, as ``manage_order`` and ``manage_product``
do. Both plugins also answer writes with an empty ``200``, which
python-redmine returns as ``True``, so callers must not assume a dict.
"""

import json
from typing import Any, Dict, Optional, Union

from ._client import _get_redmine_client
from ._errors import _handle_redmine_error
from ._validation import _is_valid_project_id


def plugin_request(
    method: str,
    path: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    body: Optional[Dict[str, Any]] = None,
) -> Any:
    """Call ``path`` on the configured Redmine and return the decoded payload.

    ``body`` is sent as JSON. The result is a dict for a read or a create, and
    ``True`` (or ``None``) for an update or delete, whose responses are empty.
    """
    from . import _client

    kwargs: Dict[str, Any] = {}
    if params is not None:
        kwargs["params"] = params
    if body is not None:
        kwargs["headers"] = {"Content-Type": "application/json"}
        kwargs["data"] = json.dumps(body)
    client = _get_redmine_client()
    return client.engine.request(method, f"{_client.REDMINE_URL}{path}", **kwargs)


def as_dict(payload: Any) -> Dict[str, Any]:
    """Return ``payload`` if it is a dict, else an empty dict."""
    return payload if isinstance(payload, dict) else {}


def resolve_project(project_id: Any, module: str) -> Union[Dict[str, Any], int]:
    """Resolve ``project_id`` to a numeric id, or return an error dict.

    The Invoices plugin searches only active projects with its module enabled
    and, given anything else, files the record in the first such project
    without an error. A closed or archived project, an unknown one, or one
    without the module is therefore refused here, before any write. ``module``
    is the Redmine module name: ``contacts_invoices`` or ``finance``.
    """
    if not _is_valid_project_id(project_id):
        return {
            "error": (
                "project_id must be a non-empty string identifier or "
                "positive integer."
            )
        }
    context = {"resource_type": "project", "resource_id": project_id}
    try:
        payload = plugin_request(
            "get",
            f"/projects/{project_id}.json",
            params={"include": "enabled_modules"},
        )
    except Exception as e:
        return _handle_redmine_error(e, f"resolving project {project_id}", context)
    project = as_dict(as_dict(payload).get("project"))
    if not project or not isinstance(project.get("id"), int):
        return {"error": f"Project {project_id} not found."}
    if project.get("status") != 1:
        return {"error": f"Project {project_id} is not active (closed or archived)."}
    modules = {
        m.get("name")
        for m in project.get("enabled_modules") or []
        if isinstance(m, dict)
    }
    if module not in modules:
        return {
            "error": (
                f"Project {project_id} does not have the {module} module enabled."
            )
        }
    return project["id"]
