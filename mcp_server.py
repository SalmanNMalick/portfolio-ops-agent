# Author: Salman Malik
"""MCP server with the portfolio tools.

    python -m portops.mcp_server

Reads are limited to the companies the user is linked to. Writes do not trust the caller: the
server looks up the approval itself, checks that the tool and arguments are the approved ones,
and uses the approval up in the same transaction as the change.
"""

import json
from datetime import date
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from portops.config import Settings, get_settings


def to_json(value: Any) -> str:
    return json.dumps(value, default=str)


def build_server(settings: Settings) -> MCPServer:
    server = MCPServer("portfolio-ops")

    async def connect() -> AsyncConnection:
        return await AsyncConnection.connect(settings.tools_url, row_factory=dict_row)

    async def check_access(db: AsyncConnection, user_id: str, company_id: str) -> None:
        row = await (
            await db.execute(
                "SELECT 1 FROM user_companies WHERE user_id = %s AND company_id = %s",
                (user_id, company_id),
            )
        ).fetchone()
        if not row:
            # Same message whether the company is missing or not allowed.
            raise ToolError(f"No company '{company_id}' that you can access.")

    async def use_approval(
        db: AsyncConnection, approval_id: str, user_id: str, tool: str, arguments: dict[str, Any]
    ) -> dict | None:
        """Lock and check the approval. Returns the saved result if it was already used."""
        row = await (
            await db.execute(
                "SELECT *, expires_at < now() AS expired FROM approvals WHERE id = %s FOR UPDATE",
                (approval_id,),
            )
        ).fetchone()
        if not row or row["status"] != "approved":
            raise ToolError("This change has not been approved.")
        approved_change = (row["requested_by"], row["tool"], row["arguments"])
        if approved_change != (user_id, tool, arguments):
            raise ToolError("The approval is for a different change.")
        if row["used_at"]:
            return row["result"]
        if row["expired"]:
            raise ToolError("The approval has expired.")
        return None

    async def finish(db: AsyncConnection, approval_id: str, result: dict[str, Any]) -> str:
        await db.execute(
            "UPDATE approvals SET used_at = now(), result = %s WHERE id = %s",
            (to_json(result), approval_id),
        )
        return to_json(result)

    @server.tool()
    async def list_companies(user_id: str) -> str:
        """List the portfolio companies you can see, with their ids and leverage limits."""
        async with await connect() as db:
            rows = await db.execute(
                "SELECT c.* FROM companies c JOIN user_companies u ON u.company_id = c.id "
                "WHERE u.user_id = %s ORDER BY c.name",
                (user_id,),
            )
            return to_json(await rows.fetchall())

    @server.tool()
    async def get_kpis(user_id: str, company_id: str, months: int = 6) -> str:
        """Monthly revenue, EBITDA and net debt for one company, newest first. Up to 18 months."""
        async with await connect() as db:
            await check_access(db, user_id, company_id)
            rows = await db.execute(
                "SELECT month, revenue, ebitda, round(ebitda / revenue * 100, 1) AS margin_pct, "
                "net_debt FROM monthly_kpis WHERE company_id = %s ORDER BY month DESC LIMIT %s",
                (company_id, max(1, min(months, 18))),
            )
            return to_json(await rows.fetchall())

    @server.tool()
    async def check_leverage(user_id: str) -> str:
        """Net debt divided by the last 12 months of EBITDA, against each company's limit."""
        async with await connect() as db:
            rows = await db.execute(
                """
                WITH ranked AS (
                    SELECT k.*, row_number() OVER (PARTITION BY k.company_id ORDER BY month DESC) n
                    FROM monthly_kpis k JOIN user_companies u USING (company_id)
                    WHERE u.user_id = %s
                )
                SELECT c.id, c.name, sum(ebitda) AS ebitda_12m,
                       max(net_debt) FILTER (WHERE n = 1) AS net_debt,
                       round(max(net_debt) FILTER (WHERE n = 1) / sum(ebitda), 2) AS net_leverage,
                       c.max_net_leverage AS limit,
                       max(net_debt) FILTER (WHERE n = 1) / sum(ebitda) > c.max_net_leverage
                           AS over_limit
                FROM ranked JOIN companies c ON c.id = company_id
                WHERE n <= 12 GROUP BY c.id ORDER BY c.name
                """,
                (user_id,),
            )
            return to_json(await rows.fetchall())

    @server.tool()
    async def list_invoices(
        user_id: str, company_id: str, vendor: str = "", status: str = "", limit: int = 20
    ) -> str:
        """List invoices for one company, newest first. Status is open, held or paid."""
        async with await connect() as db:
            await check_access(db, user_id, company_id)
            rows = await db.execute(
                "SELECT * FROM invoices WHERE company_id = %(company)s "
                "AND (%(vendor)s = '' OR lower(vendor) = lower(%(vendor)s)) "
                "AND (%(status)s = '' OR status = %(status)s) "
                "ORDER BY issued_on DESC, id LIMIT %(limit)s",
                {
                    "company": company_id,
                    "vendor": vendor,
                    "status": status,
                    "limit": max(1, min(limit, 50)),
                },
            )
            return to_json(await rows.fetchall())

    @server.tool()
    async def find_duplicate_invoices(user_id: str, company_id: str) -> str:
        """Pairs of unpaid invoices with the same vendor and amount, issued within 14 days."""
        async with await connect() as db:
            await check_access(db, user_id, company_id)
            rows = await db.execute(
                """
                SELECT a.vendor, a.amount, a.id AS first_id, a.invoice_number AS first_number,
                       b.id AS second_id, b.invoice_number AS second_number,
                       a.issued_on AS first_date, b.issued_on AS second_date
                FROM invoices a JOIN invoices b
                  ON b.company_id = a.company_id AND b.vendor = a.vendor AND b.amount = a.amount
                 AND (b.issued_on, b.id) > (a.issued_on, a.id)
                 AND b.issued_on - a.issued_on <= 14
                WHERE a.company_id = %s AND a.status = 'open' AND b.status = 'open'
                ORDER BY a.amount DESC
                """,
                (company_id,),
            )
            return to_json(await rows.fetchall())

    @server.tool()
    async def create_task(
        user_id: str, approval_id: str, company_id: str, title: str, owner: str, due_on: str
    ) -> str:
        """Create a follow-up task for a company. due_on is YYYY-MM-DD. Needs approval."""
        arguments = {"company_id": company_id, "title": title, "owner": owner, "due_on": due_on}
        async with await connect() as db:
            await check_access(db, user_id, company_id)
            saved = await use_approval(db, approval_id, user_id, "create_task", arguments)
            if saved is not None:
                return to_json(saved)
            try:
                due = date.fromisoformat(due_on)
            except ValueError as exc:
                raise ToolError("due_on must be a real date in YYYY-MM-DD form.") from exc
            row = await (
                await db.execute(
                    "INSERT INTO tasks (company_id, title, owner, due_on, created_by) "
                    "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                    (company_id, title, owner, due, user_id),
                )
            ).fetchone()
            return await finish(db, approval_id, {"task_id": row["id"], "status": "created"})

    @server.tool()
    async def hold_invoice(user_id: str, approval_id: str, invoice_id: int, reason: str) -> str:
        """Put an open invoice on hold so it is not paid. Needs approval."""
        arguments = {"invoice_id": invoice_id, "reason": reason}
        async with await connect() as db:
            invoice = await (
                await db.execute("SELECT company_id FROM invoices WHERE id = %s", (invoice_id,))
            ).fetchone()
            if not invoice:
                raise ToolError(f"No invoice {invoice_id}.")
            await check_access(db, user_id, invoice["company_id"])
            saved = await use_approval(db, approval_id, user_id, "hold_invoice", arguments)
            if saved is not None:
                return to_json(saved)
            changed = await db.execute(
                "UPDATE invoices SET status = 'held', hold_reason = %s "
                "WHERE id = %s AND status = 'open'",
                (reason, invoice_id),
            )
            if changed.rowcount == 0:
                raise ToolError(f"Invoice {invoice_id} is not open.")
            return await finish(db, approval_id, {"invoice_id": invoice_id, "status": "held"})

    return server


def main() -> None:
    settings = get_settings()
    build_server(settings).run(
        "streamable-http",
        host=settings.mcp_host,
        port=settings.mcp_port,
        stateless_http=True,
        transport_security=TransportSecuritySettings(allowed_hosts=settings.mcp_allowed_hosts),
    )


if __name__ == "__main__":
    main()
