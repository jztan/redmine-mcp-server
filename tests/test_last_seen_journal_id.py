"""Tests for optimistic journal guard on update_redmine_issue (#479)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from redmine_mcp_server.tools.issues import get_redmine_issue, update_redmine_issue


def _journal(jid, notes="", user_id=1, details=None):
    return SimpleNamespace(
        id=jid,
        notes=notes,
        user=SimpleNamespace(id=user_id, name=f"User {user_id}"),
        created_on="2026-12-01T10:00:00Z",
        private_notes=False,
        details=details or [],
    )


def _issue(journals, description="desc", issue_id=7):
    payload = {
        "id": issue_id,
        "subject": "S",
        "description": description,
        "journals": journals,
    }
    return SimpleNamespace(
        id=issue_id,
        subject="S",
        description=description,
        journals=journals,
        attachments=[],
        raw=lambda: payload,
    )


@pytest.fixture
def mock_redmine():
    with patch("redmine_mcp_server._client.redmine") as mock:
        mock.user.get.return_value = SimpleNamespace(id=1)
        yield mock


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_redmine_issue_newest_journal_id(mock_redmine):
    mock_redmine.issue.get.return_value = _issue([_journal(10, "a"), _journal(25, "b")])
    res = await get_redmine_issue(7, journal_limit=1, journal_order="desc")
    assert res["newest_journal_id"] == 25
    assert [j["id"] for j in res["journals"]] == [25]

    mock_redmine.issue.get.return_value = _issue([])
    assert (await get_redmine_issue(7))["newest_journal_id"] is None
    assert "newest_journal_id" not in await get_redmine_issue(7, include_journals=False)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_matching_last_seen_updates_and_returns_id(mock_redmine, monkeypatch):
    monkeypatch.delenv("REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID", raising=False)
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10, "old")]),
        _issue([_journal(10, "old"), _journal(11, "mine")]),
    ]
    res = await update_redmine_issue(7, {"notes": "mine"}, last_seen_journal_id=10)
    assert "error" not in res and res["journal_id"] == 11
    assert "new_journals" not in res
    mock_redmine.issue.update.assert_called_once_with(7, notes="mine")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_journal_refuses_with_wrapped_entries(mock_redmine):
    journals = [_journal(10, "seen")] + [_journal(10 + i, f"n{i}") for i in range(1, 8)]
    mock_redmine.issue.get.return_value = _issue(journals)
    res = await update_redmine_issue(7, {"notes": "dup"}, last_seen_journal_id=10)
    assert res["code"] == "STALE_JOURNAL"
    assert res["newest_journal_id"] == 17
    assert res["unseen_journal_count"] == 7
    assert [j["id"] for j in res["journals"]] == [13, 14, 15, 16, 17]
    assert "<insecure-content-" in res["journals"][-1]["notes"]
    mock_redmine.issue.update.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("bad_id", [15, 7, 999, True])
async def test_unknown_or_gap_journal_id_is_refused(mock_redmine, bad_id):
    mock_redmine.issue.get.return_value = _issue([_journal(10, "a"), _journal(20, "b")])
    res = await update_redmine_issue(7, {"notes": "x"}, last_seen_journal_id=bad_id)
    assert res["code"] == "STALE_JOURNAL" and res["newest_journal_id"] == 20
    mock_redmine.issue.update.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_empty_issue_unknown_id_and_deleted_note_retry(mock_redmine):
    mock_redmine.issue.get.return_value = _issue([])
    empty_res = await update_redmine_issue(7, {"notes": "x"}, last_seen_journal_id=42)
    assert empty_res["code"] == "STALE_JOURNAL"
    assert empty_res["newest_journal_id"] is None

    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10, "kept")]),
        _issue([_journal(10, "kept")]),
        _issue([_journal(10, "kept"), _journal(21, "mine")]),
    ]
    refused = await update_redmine_issue(7, {"notes": "mine"}, last_seen_journal_id=20)
    assert refused["code"] == "STALE_JOURNAL" and refused["newest_journal_id"] == 10
    ok = await update_redmine_issue(
        7, {"notes": "mine"}, last_seen_journal_id=refused["newest_journal_id"]
    )
    assert "error" not in ok and ok["journal_id"] == 21


@pytest.mark.unit
@pytest.mark.asyncio
async def test_require_env_switch(mock_redmine, monkeypatch):
    monkeypatch.setenv("REDMINE_MCP_REQUIRE_LAST_SEEN_JOURNAL_ID", "true")
    mock_redmine.issue.get.return_value = _issue([_journal(10, "existing")])
    refused = await update_redmine_issue(7, {"notes": "x"})
    assert refused["code"] == "STALE_JOURNAL" and refused["newest_journal_id"] == 10
    mock_redmine.issue.update.assert_not_called()

    mock_redmine.issue.get.side_effect = [_issue([]), _issue([_journal(30, "first")])]
    ok = await update_redmine_issue(7, {"notes": "first"})
    assert "error" not in ok and ok["journal_id"] == 30


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields,post,expected_ids",
    [
        ({"notes": "mine"}, [_journal(11, "theirs"), _journal(12, "mine")], [11]),
        ({"notes": "same"}, [_journal(11, "same"), _journal(12, "same")], [11, 12]),
        (
            {"status_id": 2},
            [_journal(11, "theirs"), _journal(12, details=[{"property": "attr"}])],
            [11, 12],
        ),
        ({"notes": "mine"}, [_journal(11, "theirs")], [11]),
    ],
)
async def test_post_write_reports_concurrent_journals(
    mock_redmine, fields, post, expected_ids
):
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10)]),
        _issue([_journal(10), *post]),
    ]
    res = await update_redmine_issue(7, fields, last_seen_journal_id=10)
    assert "error" not in res and res["journal_id"] == post[-1].id
    assert [j["id"] for j in res["new_journals"]] == expected_ids
    if res["new_journals"][0]["notes"]:
        assert "<insecure-content-" in res["new_journals"][0]["notes"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_description_edits_reuses_prefetched_issue(mock_redmine):
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10, "a")], description="hello world"),
        _issue([_journal(10, "a"), _journal(11)], description="hello team"),
    ]
    res = await update_redmine_issue(
        7,
        {},
        description_edits=[{"find": "world", "replace": "team"}],
        last_seen_journal_id=10,
    )
    assert "error" not in res and res["journal_id"] == 11
    assert mock_redmine.issue.get.call_count == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_noop_field_update_does_not_hide_colleague_note(mock_redmine):
    # No-op status update creates no journal for us; colleague note must surface.
    colleague = _journal(11, "colleague note", user_id=2)
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10)]),
        _issue([_journal(10), colleague]),
    ]
    res = await update_redmine_issue(7, {"status_id": 2}, last_seen_journal_id=10)
    assert "error" not in res and res["journal_id"] == 11
    assert [j["id"] for j in res["new_journals"]] == [11]
    assert "<insecure-content-" in res["new_journals"][0]["notes"]

    # Same-user note from another session must not match a note-less write.
    own_other_tab = _journal(12, "note from another tab", user_id=1)
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(11)]),
        _issue([_journal(11), own_other_tab]),
    ]
    res2 = await update_redmine_issue(7, {"status_id": 2}, last_seen_journal_id=11)
    assert [j["id"] for j in res2["new_journals"]] == [12]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_field_only_change_followed_by_colleague_note(mock_redmine):
    own = _journal(
        11,
        user_id=1,
        details=[
            {
                "property": "attr",
                "name": "status_id",
                "old_value": "1",
                "new_value": "2",
            }
        ],
    )
    colleague = _journal(12, "looks good", user_id=2)
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10)]),
        _issue([_journal(10), own, colleague]),
    ]
    res = await update_redmine_issue(7, {"status_id": 2}, last_seen_journal_id=10)
    assert "error" not in res and res["journal_id"] == 12
    assert [j["id"] for j in res["new_journals"]] == [12]
    assert "<insecure-content-" in res["new_journals"][0]["notes"]

    # Same field changed by a different user is not skipped.
    colleague_status = _journal(
        13,
        user_id=2,
        details=[
            {
                "property": "attr",
                "name": "status_id",
                "old_value": "2",
                "new_value": "3",
            }
        ],
    )
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(12)]),
        _issue([_journal(12), colleague_status]),
    ]
    res2 = await update_redmine_issue(7, {"status_id": 2}, last_seen_journal_id=12)
    assert [j["id"] for j in res2["new_journals"]] == [13]

    # Journal with extra unrelated details is not skipped either.
    extra_detail = _journal(
        14,
        user_id=1,
        details=[
            {
                "property": "attr",
                "name": "status_id",
                "old_value": "1",
                "new_value": "2",
            },
            {
                "property": "attr",
                "name": "priority_id",
                "old_value": "2",
                "new_value": "4",
            },
        ],
    )
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(13)]),
        _issue([_journal(13), extra_detail]),
    ]
    res3 = await update_redmine_issue(7, {"status_id": 2}, last_seen_journal_id=13)
    assert [j["id"] for j in res3["new_journals"]] == [14]

    # Custom field detail matches cf_<id> write; colleague note stays.
    own_cf = _journal(
        15,
        user_id=1,
        details=[{"property": "cf", "name": "7", "old_value": "A", "new_value": "B"}],
    )
    colleague2 = _journal(16, "ping", user_id=2)
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(14)]),
        _issue([_journal(14), own_cf, colleague2]),
    ]
    res4 = await update_redmine_issue(
        7, {"custom_fields": [{"id": 7, "value": "B"}]}, last_seen_journal_id=14
    )
    assert [j["id"] for j in res4["new_journals"]] == [16]


def _attr_change(name, old, new):
    return {"property": "attr", "name": name, "old_value": old, "new_value": new}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_user_same_field_other_value_is_reported(mock_redmine):
    # Two sessions under one account (#479 case 2): our write sets done_ratio
    # to 90, the other session sets it to 80 right after. Only the entry whose
    # value matches what we sent is ours.
    own = _journal(11, user_id=1, details=[_attr_change("done_ratio", "50", "90")])
    other = _journal(12, user_id=1, details=[_attr_change("done_ratio", "90", "80")])
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10)]),
        _issue([_journal(10), own, other]),
    ]
    res = await update_redmine_issue(7, {"done_ratio": 90}, last_seen_journal_id=10)
    assert "error" not in res
    assert [j["id"] for j in res["new_journals"]] == [12]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_same_user_same_custom_field_other_value_is_reported(mock_redmine):
    own = _journal(
        11,
        user_id=1,
        details=[{"property": "cf", "name": "4", "old_value": "a", "new_value": "b"}],
    )
    other = _journal(
        12,
        user_id=1,
        details=[{"property": "cf", "name": "4", "old_value": "b", "new_value": "c"}],
    )
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10)]),
        _issue([_journal(10), own, other]),
    ]
    res = await update_redmine_issue(
        7, {"custom_fields": [{"id": 4, "value": "b"}]}, last_seen_journal_id=10
    )
    assert "error" not in res
    assert [j["id"] for j in res["new_journals"]] == [12]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_identical_notes_from_the_same_user_are_both_reported(mock_redmine):
    # An identical note may land before or after ours, so neither can be
    # taken for ours: both are reported rather than one hidden.
    first = _journal(11, "done", user_id=1)
    second = _journal(12, "done", user_id=1)
    mock_redmine.issue.get.side_effect = [
        _issue([_journal(10)]),
        _issue([_journal(10), first, second]),
    ]
    res = await update_redmine_issue(7, {"notes": "done"}, last_seen_journal_id=10)
    assert "error" not in res
    assert [j["id"] for j in res["new_journals"]] == [11, 12]
