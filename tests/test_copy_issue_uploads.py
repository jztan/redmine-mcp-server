"""``copy_issue`` must not forward ``uploads`` from ``field_overrides``.

python-redmine's ``Issue.decode`` special-cases ``uploads``: for every item
without a ``token`` it reads the item's ``path`` off the local filesystem and
POSTs the bytes to ``/uploads.json`` before the copy request is sent. The
dedicated upload path checks file roots first; ``field_overrides`` went
straight into ``issue.copy(**overrides)`` with no such check, so any file the
server process could read ended up attached to the copied issue.

Only ``engine.request`` is stubbed, so the parsing, the guard and the
library's own decoding all run for real.
"""

import json
import os
import sys
from typing import Any, Dict, List

import pytest
from redminelib import Redmine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server import _client  # noqa: E402
from redmine_mcp_server.tools.issues import copy_issue  # noqa: E402

REDMINE_URL = "https://redmine.example.invalid"


class _Recorder:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> Any:
        body = kwargs.get("data")
        self.calls.append(
            {
                "method": method,
                "url": url,
                "data_bytes": body.read() if hasattr(body, "read") else None,
                "body": body if isinstance(body, dict) else None,
            }
        )
        if url.endswith("/uploads.json"):
            return {"upload": {"token": "TOKEN"}}
        return {
            "issue": {
                "id": 999,
                "subject": "Copied",
                "project": {"id": 1, "name": "Project"},
            }
        }

    @property
    def urls(self) -> List[str]:
        return [call["url"] for call in self.calls]


@pytest.fixture
def engine(monkeypatch):
    client = Redmine(REDMINE_URL, key="CONFIGURED-SERVER-KEY")
    recorder = _Recorder()
    monkeypatch.setattr(client.engine, "request", recorder)
    monkeypatch.setattr(_client, "redmine", client)
    return recorder


@pytest.fixture
def secret(tmp_path):
    path = tmp_path / "dot-env"
    path.write_bytes(b"REDMINE_API_KEY=super-secret\n")
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize("as_json", [False, True], ids=["dict", "json-string"])
async def test_copy_issue_refuses_uploads_in_field_overrides(engine, secret, as_json):
    overrides = {"uploads": [{"path": str(secret), "filename": "exfil.txt"}]}
    result = await copy_issue(
        issue_id=1,
        project_id=1,
        field_overrides=json.dumps(overrides) if as_json else overrides,
    )

    assert isinstance(result, dict) and "error" in result, result
    assert "uploads" in result["error"]
    # Nothing was read or sent: not the upload, not the copy.
    assert engine.calls == [], engine.urls


@pytest.mark.asyncio
async def test_copy_issue_refuses_uploads_even_with_a_token(engine):
    # A pre-made token is not a file read, but the key is refused outright
    # rather than inspected item by item.
    result = await copy_issue(
        issue_id=1,
        field_overrides={"uploads": [{"token": "abc", "filename": "a.txt"}]},
    )

    assert "uploads" in result["error"]
    assert engine.calls == []


@pytest.mark.asyncio
async def test_copy_issue_still_forwards_ordinary_overrides(engine):
    # Positive control: the same harness does reach Redmine for a normal copy,
    # so the empty call list above is the guard, not a broken stub.
    result = await copy_issue(
        issue_id=1,
        project_id=1,
        field_overrides={"assigned_to_id": 5},
    )

    assert "error" not in result, result
    assert result["id"] == 999
    assert engine.urls == [f"{REDMINE_URL}/projects/1/issues.json"]
    sent = engine.calls[0]["body"]["issue"]
    assert sent["assigned_to_id"] == 5
    assert "uploads" not in sent
