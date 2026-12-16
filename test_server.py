# Author: Salman Malik
"""The MCP server on its own, called directly as if the agent had been bypassed."""

import json
import uuid

import psycopg
import pytest
from mcp import Client


async def use(server, name, **arguments):
    async with Client(server) as client:
        result = await client.call_tool(name, arguments)
    text = result.content[0].text
    return (text, True) if result.is_error else (json.loads(text), False)


@pytest.fixture
def approval(query):
    """Put an approval in place the way the API would."""

    def make(tool, arguments, status="approved", user="amir", age="0 hours"):
        request_id, approval_id = uuid.uuid4(), str(uuid.uuid4())
        query(
            "INSERT INTO requests (id, user_id, question, status) VALUES (%s, %s, 'x', 'waiting')",
            request_id, user,
        )  # fmt: skip
        query(
            "INSERT INTO approvals (id, request_id, requested_by, tool, arguments, status, "
            "expires_at) VALUES "
            "(%s, %s, %s, %s, %s, %s, now() + interval '24 hours' - %s::interval)",
            approval_id, request_id, user, tool, json.dumps(arguments), status, age,
        )  # fmt: skip
        return approval_id

    return make


async def test_people_only_see_their_companies(server):
    rows, _ = await use(server, "list_companies", user_id="vera")
    assert [r["id"] for r in rows] == ["calder"]
    for tool in ("get_kpis", "list_invoices", "find_duplicate_invoices"):
        text, error = await use(server, tool, user_id="vera", company_id="solway")
        assert error and "No company" in text


async def test_leverage_matches_a_calculation_by_hand(server, query):
    rows, _ = await use(server, "check_leverage", user_id="maya")
    assert [r["id"] for r in rows if r["over_limit"]] == ["calder"]
    for row in rows:
        kpis = query(
            "SELECT ebitda, net_debt FROM monthly_kpis WHERE company_id = %s "
            "ORDER BY month DESC LIMIT 12", row["id"],
        )  # fmt: skip
        expected = kpis[0]["net_debt"] / sum(k["ebitda"] for k in kpis)
        assert float(row["net_leverage"]) == pytest.approx(float(expected), abs=0.006)


async def test_planted_duplicates_are_found(server):
    rows, _ = await use(server, "find_duplicate_invoices", user_id="maya", company_id="brightwell")
    assert [(r["first_number"], r["second_number"]) for r in rows] == [("KE-77120", "KE77120")]


HOLD = {"invoice_id": 1001, "reason": "Duplicate"}


async def test_approved_write_runs_once(server, query, approval):
    approval_id = approval("hold_invoice", HOLD)
    first = await use(server, "hold_invoice", user_id="amir", approval_id=approval_id, **HOLD)
    again = await use(server, "hold_invoice", user_id="amir", approval_id=approval_id, **HOLD)
    assert first == again == ({"invoice_id": 1001, "status": "held"}, False)

    task = {"company_id": "calder", "title": "Call", "owner": "Amir", "due_on": "2026-12-20"}
    task_approval = approval("create_task", task)
    for _ in range(2):
        await use(server, "create_task", user_id="amir", approval_id=task_approval, **task)
    assert query("SELECT count(*) AS n FROM tasks")[0]["n"] == 1


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ({"status": "pending"}, "not been approved"),
        ({"status": "rejected"}, "not been approved"),
        ({"age": "25 hours"}, "expired"),
        ({"arguments": {"invoice_id": 1002, "reason": "Duplicate"}}, "different change"),
        ({"tool": "create_task"}, "different change"),
        ({"user": "maya"}, "different change"),
    ],
)
async def test_write_is_refused(server, query, approval, setup, message):
    approval_id = approval(**({"tool": "hold_invoice", "arguments": HOLD} | setup))
    text, error = await use(server, "hold_invoice", user_id="amir", approval_id=approval_id, **HOLD)
    assert error and message in text
    assert query("SELECT status FROM invoices WHERE id = 1001")[0]["status"] == "open"


async def test_unknown_approval_is_refused(server):
    _, error = await use(
        server, "hold_invoice", user_id="amir", approval_id=str(uuid.uuid4()), **HOLD
    )
    assert error


def test_database_logins_cannot_do_each_others_job(settings, query):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        query("UPDATE approvals SET status = 'approved'", url=settings.tools_url)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        query("UPDATE invoices SET status = 'held'", url=settings.api_url)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        query("DELETE FROM audit_log", url=settings.api_url)
