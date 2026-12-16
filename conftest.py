# Author: Salman Malik
"""Tests run against a real Postgres, because the permissions live there.

Set TEST_ADMIN_URL if yours is not at the default address. The database in that URL is dropped
and created again.
"""

import os
from urllib.parse import urlparse

import psycopg
import pytest
from mcp import Client
from psycopg.rows import dict_row

from portops.config import Settings
from portops.llm import Reply
from portops.mcp_server import build_server
from portops.seed import create_database, fill
from portops.service import open_service

ADMIN = os.getenv("TEST_ADMIN_URL", "postgresql://postgres:postgres@localhost:5432/portops_test")


def call(name, **arguments):
    return (name, arguments)


class ScriptedModel:
    """Each turn is a list of tool calls, or a string for the final answer."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.seen: list[list[dict]] = []
        self.tools: list[dict] = []

    async def complete(self, system, messages, tools):
        self.seen.append(messages)
        self.tools = tools
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        if isinstance(turn, str):
            return Reply([{"type": "text", "text": turn}], "end_turn", 0.01)
        content = [
            {"type": "tool_use", "id": f"call_{len(self.seen)}_{i}", "name": n, "input": a}
            for i, (n, a) in enumerate(turn)
        ]
        return Reply(content, "tool_use", 0.01)


@pytest.fixture
def settings():
    address = urlparse(ADMIN)
    where = f"{address.hostname}:{address.port or 5432}{address.path}"
    settings = Settings(
        _env_file=None,
        admin_url=ADMIN,
        api_url=f"postgresql://portops_api:api_dev@{where}",
        tools_url=f"postgresql://portops_tools:tools_dev@{where}",
    )
    create_database(settings)
    fill(settings)
    return settings


@pytest.fixture
def query(settings):
    def run(sql, *values, url=settings.admin_url):
        with psycopg.connect(url, row_factory=dict_row) as db:
            cursor = db.execute(sql, values)
            return cursor.fetchall() if cursor.description else cursor.rowcount

    return run


@pytest.fixture
def server(settings):
    return build_server(settings)


@pytest.fixture
def start(settings, server):
    def make(model, connect=None):
        return open_service(settings, model, connect or (lambda: Client(server)))

    return make


AMIR = {"id": "amir", "name": "Amir Rao", "role": "analyst"}
VERA = {"id": "vera", "name": "Vera Lind", "role": "viewer"}
MAYA = {"id": "maya", "name": "Maya Cole", "role": "manager"}
THEO = {"id": "theo", "name": "Theo Grant", "role": "manager"}
