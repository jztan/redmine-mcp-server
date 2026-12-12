"""Unit tests for the shared REST helpers of the Invoices and Finance tools."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest
from redminelib.exceptions import ResourceNotFoundError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server import _plugin_rest  # noqa: E402
from redmine_mcp_server._plugin_rest import (  # noqa: E402
    as_dict,
    plugin_request,
    resolve_project,
)

_URL = "http://redmine.test"


@pytest.fixture
def engine():
    client = MagicMock()
    with (
        patch.object(_plugin_rest, "_get_redmine_client", return_value=client),
        patch("redmine_mcp_server._client.REDMINE_URL", _URL),
    ):
        yield client.engine


def _project(status=1, modules=("contacts_invoices",), pid=7):
    return {
        "project": {
            "id": pid,
            "status": status,
            "enabled_modules": [{"id": i, "name": m} for i, m in enumerate(modules)],
        }
    }


def test_plugin_request_sends_json_body_with_content_type(engine):
    engine.request.return_value = {"invoice": {"id": 1}}
    payload = plugin_request("post", "/invoices.json", body={"invoice": {"a": 1}})
    assert payload == {"invoice": {"id": 1}}
    args, kwargs = engine.request.call_args
    assert args == ("post", f"{_URL}/invoices.json")
    assert kwargs["headers"] == {"Content-Type": "application/json"}
    assert json.loads(kwargs["data"]) == {"invoice": {"a": 1}}


def test_plugin_request_passes_params_and_returns_true_untouched(engine):
    engine.request.return_value = True
    assert plugin_request("delete", "/invoices/3.json", params={"x": 1}) is True
    assert engine.request.call_args.kwargs["params"] == {"x": 1}
    assert "data" not in engine.request.call_args.kwargs


def test_as_dict_only_passes_dicts():
    assert as_dict({"a": 1}) == {"a": 1}
    assert as_dict(True) == {}
    assert as_dict(None) == {}


def test_resolve_project_refuses_path_injection_without_a_request(engine):
    result = resolve_project("a/b", "contacts_invoices")
    assert "error" in result
    engine.request.assert_not_called()


def test_resolve_project_reports_unknown_project(engine):
    engine.request.side_effect = ResourceNotFoundError()
    result = resolve_project("nope", "contacts_invoices")
    assert isinstance(result, dict) and "error" in result


def test_resolve_project_refuses_closed_project(engine):
    engine.request.return_value = _project(status=5)
    result = resolve_project(7, "contacts_invoices")
    assert "error" in result and "not active" in result["error"]


def test_resolve_project_refuses_project_without_the_module(engine):
    engine.request.return_value = _project(modules=("issue_tracking",))
    result = resolve_project(7, "contacts_invoices")
    assert "error" in result and "contacts_invoices" in result["error"]


def test_resolve_project_returns_numeric_id_for_active_project(engine):
    engine.request.return_value = _project(pid=7)
    assert resolve_project("my-project", "contacts_invoices") == 7
    url = engine.request.call_args.args[1]
    assert url == f"{_URL}/projects/my-project.json"
    assert engine.request.call_args.kwargs["params"] == {"include": "enabled_modules"}


def test_resolve_project_matches_the_finance_module_only_when_listed(engine):
    engine.request.return_value = _project(modules=("contacts_invoices",))
    assert "error" in resolve_project(7, "finance")
    engine.request.return_value = _project(modules=("finance",))
    assert resolve_project(7, "finance") == 7
