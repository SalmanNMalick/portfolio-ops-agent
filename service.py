# Author: Salman Malik
"""Start requests, record decisions, and resume the graph when every decision is in."""

import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from mcp import Client
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from portops.config import Settings
from portops.graph import build_graph
from portops.llm import ChatModel
from portops.policy import can_decide
from portops.seed import hash_token
from portops.tools import Toolbox

log = logging.getLogger("portops")


class NotFound(LookupError):
    pass


class NotAllowed(PermissionError):
    pass


class Conflict(RuntimeError):
    pass


class Service:
    def __init__(self, pool: AsyncConnectionPool, graph: Any):
        self.pool = pool
        self.graph = graph

    async def _rows(self, query: str, values: tuple = ()) -> list[dict[str, Any]]:
        async with self.pool.connection() as db:
            return await (await db.execute(query, values)).fetchall()

    async def user_for_token(self, token: str) -> dict[str, Any] | None:
        rows = await self._rows(
            "SELECT id, name, role FROM users WHERE token_hash = %s", (hash_token(token),)
        )
        return rows[0] if rows else None

    async def start(self, user: dict[str, Any], question: str) -> dict[str, Any]:
        request_id = str(uuid.uuid4())
        async with self.pool.connection() as db:
            await db.execute(
                "INSERT INTO requests (id, user_id, question, status) VALUES (%s, %s, %s, %s)",
                (request_id, user["id"], question, "running"),
            )
        state = {
            "request_id": request_id,
            "user_id": user["id"],
            "role": user["role"],
            "messages": [{"role": "user", "content": [{"type": "text", "text": question}]}],
        }
        return await self._advance(request_id, state)

    async def _resume(self, request_id: str) -> dict[str, Any]:
        """Continue from the last checkpoint. Only one caller can claim a request."""
        async with self.pool.connection() as db:
            claimed = await db.execute(
                "UPDATE requests SET status = 'running', updated_at = now() WHERE id = %s AND "
                "(status IN ('waiting', 'failed') OR "
                " (status = 'running' AND updated_at < now() - interval '15 minutes'))",
                (request_id,),
            )
        if claimed.rowcount == 0:
            raise Conflict("The request is already running or finished.")
        config = {"configurable": {"thread_id": request_id}}
        state = await self.graph.aget_state(config)
        paused = any(task.interrupts for task in state.tasks)
        return await self._advance(request_id, Command(resume=True) if paused else None)

    async def retry(self, request_id: str) -> dict[str, Any]:
        """Pick up a request that failed or was cut off by a restart."""
        request = await self.get(request_id)
        if any(a["status"] == "pending" for a in request["approvals"]):
            raise Conflict("The request is waiting for a manager.")
        return await self._resume(request_id)

    async def _advance(self, request_id: str, graph_input: Any) -> dict[str, Any]:
        config = {"configurable": {"thread_id": request_id}, "recursion_limit": 100}
        try:
            state = await self.graph.ainvoke(graph_input, config)
        except Exception:
            log.exception("request=%s failed", request_id)
            await self._save(request_id, "failed", "The request failed. See the server log.", None)
            raise
        waiting = bool((await self.graph.aget_state(config)).next)
        status = "waiting" if waiting else state["status"]
        await self._save(request_id, status, state.get("answer", ""), state.get("cost_usd", 0))
        return await self.get(request_id)

    async def _save(self, request_id: str, status: str, answer: str, cost: float | None) -> None:
        async with self.pool.connection() as db:
            await db.execute(
                "UPDATE requests SET status = %s, answer = %s, "
                "cost_usd = COALESCE(%s, cost_usd), updated_at = now() WHERE id = %s",
                (status, answer, cost, request_id),
            )

    async def get(self, request_id: str) -> dict[str, Any]:
        rows = await self._rows("SELECT * FROM requests WHERE id = %s", (request_id,))
        if not rows:
            raise NotFound("No request with that id.")
        approvals = await self._rows(
            "SELECT id, tool, arguments, status, decided_by, reason, used_at FROM approvals "
            "WHERE request_id = %s ORDER BY expires_at, id",
            (request_id,),
        )
        return rows[0] | {"approvals": approvals}

    async def pending(self) -> list[dict[str, Any]]:
        """What a manager needs to decide: the exact change and the request it came from."""
        return await self._rows(
            "SELECT a.id, a.tool, a.arguments, a.requested_by, r.question, "
            "a.expires_at, a.expires_at < now() AS expired "
            "FROM approvals a JOIN requests r ON r.id = a.request_id "
            "WHERE a.status = 'pending' ORDER BY a.expires_at"
        )

    async def decide(
        self, user: dict[str, Any], approval_id: str, approve: bool, reason: str
    ) -> dict[str, Any]:
        status = "approved" if approve else "rejected"
        async with self.pool.connection() as db:
            found = await (
                await db.execute("SELECT * FROM approvals WHERE id = %s", (approval_id,))
            ).fetchone()
            if not found:
                raise NotFound("No approval with that id.")
            if not can_decide(user["role"], user["id"], found["requested_by"]):
                raise NotAllowed("A manager other than the requester has to decide this.")

            request_id = found["request_id"]
            # Two managers can decide at the same moment. This lock makes them take turns, so
            # only the last one sees that nothing is left to decide.
            await db.execute("SELECT 1 FROM requests WHERE id = %s FOR UPDATE", (request_id,))
            changed = await db.execute(
                "UPDATE approvals SET status = %s, decided_by = %s, reason = %s "
                "WHERE id = %s AND status = 'pending' AND (expires_at > now() OR %s = 'rejected')",
                (status, user["id"], reason, approval_id, status),
            )
            if changed.rowcount == 0:
                raise Conflict("Already decided, or expired. An expired change can be rejected.")
            await db.execute(
                "INSERT INTO audit_log (request_id, user_id, event, detail) "
                "VALUES (%s, %s, %s, %s)",
                (request_id, user["id"], status, Jsonb({"approval": str(approval_id)})),
            )
            left = await (
                await db.execute(
                    "SELECT count(*) AS n FROM approvals "
                    "WHERE request_id = %s AND status = 'pending'",
                    (request_id,),
                )
            ).fetchone()

        if left["n"]:
            return await self.get(str(request_id))
        return await self._resume(str(request_id))

    async def audit(self, request_id: str) -> list[dict[str, Any]]:
        return await self._rows(
            "SELECT at, user_id, event, detail FROM audit_log WHERE request_id = %s ORDER BY id",
            (request_id,),
        )


@asynccontextmanager
async def open_service(
    settings: Settings, model: ChatModel, connect: Callable[[], Client] | None = None
) -> AsyncIterator[Service]:
    toolbox = Toolbox(connect or (lambda: Client(settings.mcp_url)), settings.tool_attempts)
    options = {"autocommit": False, "row_factory": dict_row}
    saver_options = {
        "autocommit": True,
        "row_factory": dict_row,
        "prepare_threshold": 0,
        "options": "-c search_path=agent",
    }
    async with (
        AsyncConnectionPool(settings.api_url, kwargs=options, open=False) as pool,
        AsyncConnectionPool(settings.api_url, kwargs=saver_options, open=False) as saver_pool,
    ):
        checkpointer = AsyncPostgresSaver(saver_pool)
        await checkpointer.setup()
        yield Service(pool, build_graph(model, toolbox, pool, settings, checkpointer))
