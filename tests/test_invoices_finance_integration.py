"""Live checks for the Invoices and Finance tools against a RedmineUP sandbox (#498).

Skipped unless both flags are true and /invoices.json answers. Run against
the 8082 sandbox (8080 and 8081 cannot host these plugins):

    REDMINE_URL=http://localhost:8082 REDMINE_INVOICES_ENABLED=true \\
        REDMINE_FINANCE_ENABLED=true \\
        python -m pytest tests/test_invoices_finance_integration.py \\
        -m integration -q

Every test removes the records it creates. The sandbox needs a project with
the invoices and finance modules, a contact in it, and one operation category.
"""

import os
import sys
from unittest.mock import patch

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from redmine_mcp_server._client import (  # noqa: E402
    REDMINE_API_KEY,
    REDMINE_PASSWORD,
    REDMINE_URL,
    REDMINE_USERNAME,
)
from redmine_mcp_server.tools.finance import (  # noqa: E402
    manage_finance_account,
    manage_finance_operation,
)
from redmine_mcp_server.tools.invoices import (  # noqa: E402
    manage_invoice,
    manage_invoice_payment,
)

PROJECT = os.environ.get("REDMINE_TEST_INVOICE_PROJECT", "testing-project1")
CONTACT = int(os.environ.get("REDMINE_TEST_INVOICE_CONTACT", "374"))
CATEGORY = int(os.environ.get("REDMINE_TEST_OPERATION_CATEGORY", "1"))
FLAGS = {
    "REDMINE_INVOICES_ENABLED": "true",
    "REDMINE_FINANCE_ENABLED": "true",
    "REDMINE_MCP_READ_ONLY": "false",
    "REDMINE_MCP_DISABLE_DELETE": "false",
}


def _probe(path):
    if not REDMINE_URL:
        return 0
    kwargs = {"timeout": 10}
    if REDMINE_API_KEY:
        kwargs["headers"] = {"X-Redmine-API-Key": REDMINE_API_KEY}
    elif REDMINE_USERNAME:
        kwargs["auth"] = (REDMINE_USERNAME, REDMINE_PASSWORD or "")
    try:
        return requests.get(f"{REDMINE_URL}{path}", **kwargs).status_code
    except requests.RequestException:
        return 0


pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not (
            os.environ.get("REDMINE_INVOICES_ENABLED", "").lower() == "true"
            and os.environ.get("REDMINE_FINANCE_ENABLED", "").lower() == "true"
        ),
        reason="REDMINE_INVOICES_ENABLED and REDMINE_FINANCE_ENABLED are not true",
    ),
]


@pytest.fixture(scope="module", autouse=True)
def plugins_available():
    if _probe("/invoices.json?limit=1") != 200 or _probe("/accounts.json") != 200:
        pytest.skip("Invoices and Finance plugins not reachable on this Redmine")


async def inv(**kwargs):
    with patch.dict(os.environ, FLAGS):
        return await manage_invoice(**kwargs)


async def pay(**kwargs):
    with patch.dict(os.environ, FLAGS):
        return await manage_invoice_payment(**kwargs)


async def acct(**kwargs):
    with patch.dict(os.environ, FLAGS):
        return await manage_finance_account(**kwargs)


async def op(**kwargs):
    with patch.dict(os.environ, FLAGS):
        return await manage_finance_operation(**kwargs)


@pytest.fixture
async def invoice():
    created = await inv(
        action="create",
        project_id=PROJECT,
        contact_id=CONTACT,
        number="IT-498",
        invoice_date="2026-12-12",
        currency="USD",
        lines=[{"description": "line", "quantity": 2, "price": 50}],
    )
    assert "error" not in created, created
    yield created["id"]
    await inv(action="delete", invoice_id=created["id"])


@pytest.fixture
async def account():
    created = await acct(
        action="create", project_id=PROJECT, name="IT-498 account", currency="USD"
    )
    assert "error" not in created, created
    yield created["id"]
    await acct(action="delete", account_id=created["id"])


async def test_update_without_discount_keeps_the_discount(invoice):
    first = await inv(action="update", invoice_id=invoice, fields={"discount": 10})
    assert first["invoice"]["discount"] == 10
    second = await inv(
        action="update", invoice_id=invoice, fields={"subject": "renamed"}
    )
    assert second["invoice"]["discount"] == 10
    assert float(second["invoice"]["amount"]) == 90


async def test_unknown_project_refuses_and_files_nothing():
    before = (await inv(action="list", status_id="*"))["pagination"]["total"]
    result = await inv(
        action="create",
        project_id="no-such-project-498",
        contact_id=CONTACT,
        number="IT-BAD",
        invoice_date="2026-12-12",
    )
    assert "error" in result
    after = (await inv(action="list", status_id="*"))["pagination"]["total"]
    assert after == before


async def test_delete_is_confirmed_by_a_404():
    created = await inv(
        action="create",
        project_id=PROJECT,
        contact_id=CONTACT,
        number="IT-DEL",
        invoice_date="2026-12-12",
    )
    gone = await inv(action="delete", invoice_id=created["id"])
    assert gone == {"deleted": True, "invoice_id": created["id"]}
    assert (await inv(action="get", invoice_id=created["id"]))["code"] == "NOT_FOUND"


async def test_payment_flips_status_and_delete_restores_sent(invoice):
    paid = await pay(
        action="create", invoice_id=invoice, amount=100, payment_date="2026-12-12"
    )
    assert paid["invoice"]["status"]["name"] == "Paid"
    deleted = await pay(action="delete", invoice_id=invoice, payment_id=paid["id"])
    assert deleted["deleted"] is True
    assert deleted["invoice"]["status"]["name"] == "Sent"


async def test_payment_delete_with_the_wrong_invoice_is_refused(invoice):
    paid = await pay(
        action="create", invoice_id=invoice, amount=10, payment_date="2026-12-12"
    )
    other = await inv(
        action="create",
        project_id=PROJECT,
        contact_id=CONTACT,
        number="IT-OTHER",
        invoice_date="2026-12-12",
    )
    try:
        refused = await pay(
            action="delete", invoice_id=other["id"], payment_id=paid["id"]
        )
        assert "not a payment of invoice" in refused["error"]
        still = await pay(action="get", payment_id=paid["id"])
        assert still["id"] == paid["id"]
    finally:
        await pay(action="delete", invoice_id=invoice, payment_id=paid["id"])
        await inv(action="delete", invoice_id=other["id"])


async def test_account_with_an_operation_is_not_deleted(account):
    created = await op(
        action="create",
        project_id=PROJECT,
        account_id=account,
        category_id=CATEGORY,
        amount=25,
        operation_date="2026-12-12",
    )
    assert "error" not in created, created
    refused = await acct(action="delete", account_id=account)
    assert "still exists" in refused["error"]
    assert (await op(action="delete", operation_id=created["id"]))["deleted"] is True
    assert (await acct(action="delete", account_id=account))["deleted"] is True
    # The fixture teardown deletes again and gets a not-found, which it ignores.


async def test_operation_create_update_filter_delete(account):
    income = await op(
        action="create",
        project_id=PROJECT,
        account_id=account,
        category_id=CATEGORY,
        amount=25,
        operation_date="2026-12-12",
    )
    expense = await op(
        action="create",
        project_id=PROJECT,
        account_id=account,
        category_id=CATEGORY,
        amount=5,
        operation_date="2026-12-12",
        income=False,
    )
    try:
        assert income["is_income"] is True and expense["is_income"] is False
        updated = await op(
            action="update", operation_id=income["id"], fields={"amount": 30}
        )
        assert updated["applied"] == ["amount"] and updated["not_applied"] == []
        expenses = await op(action="list", account_id=account, operation_type="expense")
        assert [o["id"] for o in expenses["operations"]] == [expense["id"]]
    finally:
        await op(action="delete", operation_id=income["id"])
        await op(action="delete", operation_id=expense["id"])


async def test_operation_create_with_an_unknown_category_is_a_validation_error(account):
    result = await op(
        action="create",
        project_id=PROJECT,
        account_id=account,
        category_id=99999,
        amount=5,
        operation_date="2026-12-12",
    )
    assert result["code"] == "VALIDATION_FAILED"
    assert (await op(action="list", account_id=account))["operations"] == []
