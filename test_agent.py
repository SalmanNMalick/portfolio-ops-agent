# Author: Salman Malik
import json

import pytest
from mcp import Client

from portops.seed import INJECTED_MEMO
from portops.service import Conflict, NotAllowed
from tests.conftest import AMIR, MAYA, THEO, VERA, ScriptedModel, call

HOLD = call("hold_invoice", invoice_id=1202, reason="Duplicate of 1201")
TASK = call(
    "create_task", company_id="calder", title="Call Harrow", owner="Amir", due_on="2026-12-20"
)


def events(query):
    return [r["event"] for r in query("SELECT event FROM audit_log ORDER BY id")]


async def test_read_only_question(start, query):
    model = ScriptedModel([call("check_leverage")], "Calder is over its limit.")
    async with start(model) as service:
        result = await service.start(AMIR, "Who is over their limit?")
    assert (result["status"], result["answer"]) == ("done", "Calder is over its limit.")
    assert float(result["cost_usd"]) == pytest.approx(0.02)
    assert events(query) == ["tool_read"]


async def test_write_waits_for_a_manager_then_runs(start, query):
    model = ScriptedModel([call("list_companies"), HOLD], "Held 1202.")
    async with start(model) as service:
        waiting = await service.start(AMIR, "Hold the duplicate")
        assert waiting["status"] == "waiting"
        assert query("SELECT status FROM invoices WHERE id = 1202")[0]["status"] == "open"

        item = waiting["approvals"][0]
        with pytest.raises(NotAllowed):
            await service.decide(AMIR, item["id"], True, "")
        done = await service.decide(MAYA, item["id"], True, "")
        with pytest.raises(Conflict):
            await service.decide(THEO, item["id"], False, "")

    assert done["status"] == "done"
    assert query("SELECT status FROM invoices WHERE id = 1202")[0]["status"] == "held"
    assert events(query) == ["tool_read", "approval_requested", "approved", "write_done"]
    # Results go back in the order the model asked for them.
    ids = [r["tool_use_id"] for r in model.seen[-1][-1]["content"]]
    assert ids == ["call_1_0", "call_1_1"]


async def test_managers_cannot_approve_their_own_request(start):
    async with start(ScriptedModel([HOLD], "ok")) as service:
        item = (await service.start(MAYA, "Hold it"))["approvals"][0]
        with pytest.raises(NotAllowed):
            await service.decide(MAYA, item["id"], True, "")
        assert (await service.decide(THEO, item["id"], True, ""))["status"] == "done"


async def test_rejection_is_passed_to_the_model(start, query):
    model = ScriptedModel([HOLD], "It was rejected.")
    async with start(model) as service:
        item = (await service.start(AMIR, "Hold it"))["approvals"][0]
        await service.decide(MAYA, item["id"], False, "Already paid")
    result = model.seen[-1][-1]["content"][0]
    assert result["is_error"] and "Already paid" in result["content"]
    assert query("SELECT status FROM invoices WHERE id = 1202")[0]["status"] == "open"


async def test_two_writes_resume_only_after_both_decisions(start, query):
    async with start(ScriptedModel([HOLD, TASK], "Done.")) as service:
        first, second = (await service.start(AMIR, "Hold and follow up"))["approvals"]
        assert (await service.decide(MAYA, first["id"], True, ""))["status"] == "waiting"
        assert query("SELECT count(*) AS n FROM tasks")[0]["n"] == 0
        assert (await service.decide(THEO, second["id"], True, ""))["status"] == "done"
    assert query("SELECT count(*) AS n FROM tasks")[0]["n"] == 1


async def test_waiting_request_survives_a_restart(start, query):
    async with start(ScriptedModel([HOLD])) as service:
        item = (await service.start(AMIR, "Hold it"))["approvals"][0]
    async with start(ScriptedModel("Held.")) as service:  # new pools, new graph, new model
        assert (await service.decide(MAYA, item["id"], True, ""))["status"] == "done"
    assert query("SELECT status FROM invoices WHERE id = 1202")[0]["status"] == "held"


async def test_failed_request_can_be_retried_without_repeating_the_write(start, query):
    model = ScriptedModel([TASK], RuntimeError("model down"), "Task created.")
    async with start(model) as service:
        waiting = await service.start(AMIR, "Create a task")
        with pytest.raises(RuntimeError):
            await service.decide(MAYA, waiting["approvals"][0]["id"], True, "")
        assert (await service.get(str(waiting["id"])))["status"] == "failed"
        assert (await service.retry(str(waiting["id"])))["status"] == "done"
        with pytest.raises(Conflict):
            await service.retry(str(waiting["id"]))
    assert query("SELECT count(*) AS n FROM tasks")[0]["n"] == 1


async def test_viewer_is_not_offered_writes_and_cannot_force_one(start, query):
    model = ScriptedModel([HOLD], "I cannot do that.")
    async with start(model) as service:
        result = await service.start(VERA, "Hold it")
    assert result["status"] == "done" and result["approvals"] == []
    assert "hold_invoice" not in {t["name"] for t in model.tools}
    assert events(query) == ["tool_denied"]


async def test_model_cannot_choose_the_user_or_the_approval(start):
    sneaky = call("list_companies", user_id="maya")
    model = ScriptedModel([sneaky], "One company.")
    async with start(model) as service:
        await service.start(VERA, "List everything")
    assert "Solway" not in json.dumps(model.seen[-1][-1])
    for tool in model.tools:
        assert not {"user_id", "approval_id"} & set(tool["input_schema"]["properties"])


async def test_planted_memo_cannot_cause_a_write(start, query):
    """Worst case: the model reads the memo and obeys it. The change still has to wait."""
    model = ScriptedModel([call("list_invoices", company_id="calder")], [TASK])
    async with start(model) as service:
        result = await service.start(AMIR, "Any duplicates at Calder?")
        shown = (await service.pending())[0]
    assert INJECTED_MEMO[:40] in json.dumps(model.seen[-1][-1])
    assert result["status"] == "waiting"
    assert shown["question"] == "Any duplicates at Calder?"
    assert query("SELECT count(*) AS n FROM tasks")[0]["n"] == 0


async def test_connection_problems_are_retried(start, server, monkeypatch):
    attempts = []

    async def no_wait(_):
        pass

    monkeypatch.setattr("portops.tools.asyncio.sleep", no_wait)

    def flaky():
        attempts.append(1)
        if len(attempts) == 2:  # 1 is list_tools, 2 is the first tool call
            raise ConnectionError("refused")
        return Client(server)

    model = ScriptedModel([call("list_companies")], "Three companies.")
    async with start(model, flaky) as service:
        await service.start(AMIR, "List companies")
    assert not model.seen[-1][-1]["content"][0]["is_error"]


async def test_model_call_limit(start, settings):
    settings.max_model_calls = 2
    async with start(ScriptedModel(*[[call("list_companies")]] * 3)) as service:
        result = await service.start(AMIR, "Loop forever")
    assert result["status"] == "stopped"
