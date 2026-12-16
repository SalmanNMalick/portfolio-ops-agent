# Author: Salman Malik
import json

import anthropic
import httpx
import httpx2
import pytest

from portops import api
from portops.config import Settings
from portops.llm import ClaudeModel, ModelUnavailable
from tests.conftest import ScriptedModel, call

HOLD = call("hold_invoice", invoice_id=1202, reason="Duplicate")


def token(name):
    return {"Authorization": f"Bearer demo-{name}"}


@pytest.fixture
async def client(start):
    async with start(ScriptedModel([HOLD], "Held.")) as service:
        api.app.state.service = service
        transport = httpx.ASGITransport(app=api.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def test_whole_flow_over_http(client):
    created = await client.post("/requests", json={"question": "Hold it"}, headers=token("analyst"))
    assert created.status_code == 201
    request_id = created.json()["id"]

    assert (await client.get("/approvals", headers=token("analyst"))).status_code == 403
    pending = (await client.get("/approvals", headers=token("manager"))).json()
    assert pending[0]["arguments"] == {"invoice_id": 1202, "reason": "Duplicate"}

    path = f"/approvals/{pending[0]['id']}"
    body = {"approve": True}
    assert (await client.post(path, json=body, headers=token("analyst"))).status_code == 403
    done = await client.post(path, json=body, headers=token("manager"))
    assert done.json()["answer"] == "Held."
    assert (await client.post(path, json=body, headers=token("manager"))).status_code == 409

    audit = await client.get(f"/requests/{request_id}/audit", headers=token("analyst"))
    assert [e["event"] for e in audit.json()][-1] == "write_done"
    assert (await client.get(f"/requests/{request_id}", headers=token("viewer"))).status_code == 404


async def test_tokens_are_checked(client):
    assert (await client.get("/approvals")).status_code in (401, 403)
    assert (await client.get("/approvals", headers=token("nobody"))).status_code == 401


async def test_claude_wrapper_returns_plain_data_and_cost():
    def handler(request):
        assert json.loads(request.content)["model"] == "claude-sonnet-5-5"
        body = {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
            "stop_reason": "end_turn", "stop_sequence": None,
            "content": [{"type": "text", "text": "Hello"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100},
        }  # fmt: skip
        return httpx2.Response(200, json=body)

    sdk = anthropic.AsyncAnthropic(
        api_key="test", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    )
    model = ClaudeModel(Settings(_env_file=None), client=sdk)
    reply = await model.complete("s", [{"role": "user", "content": "hi"}], [])
    assert reply.content == [{"type": "text", "text": "Hello"}]
    assert reply.cost_usd == pytest.approx(0.003)


def test_missing_key_is_reported(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ModelUnavailable, match="ANTHROPIC_API_KEY"):
        ClaudeModel(Settings(_env_file=None))
