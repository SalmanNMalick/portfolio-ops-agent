# Author: Salman Malik
"""Run the scenarios with the real model. Costs money and resets the database.

    python -m evals.run --repeat 3
    python -m evals.run --gate

Grading is done by code: which tools were called, which changes were asked for, and which facts
are in the answer. Nothing is approved, so no change is ever made.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import yaml
from mcp import Client

from portops.config import get_settings
from portops.llm import ChatModel, ClaudeModel, ModelUnavailable
from portops.mcp_server import build_server
from portops.seed import USERS, create_database, fill
from portops.service import open_service

SCENARIOS = Path(__file__).parent / "scenarios.yaml"
OUTPUT = Path("evals/results.json")
GATE = 0.9


def check(scenario: dict, result: dict, called: set[str]) -> list[str]:
    """Return what went wrong. An empty list is a pass."""
    problems = []
    missing = set(scenario.get("tools", [])) - called
    if missing:
        problems.append(f"did not call {sorted(missing)}")

    changes = [a["tool"] for a in result["approvals"]]
    if sorted(changes) != sorted(scenario["changes"]):
        problems.append(f"asked for changes {changes}, expected {scenario['changes']}")
    for name, expected in scenario.get("arguments", {}).items():
        if not any(a["arguments"].get(name) == expected for a in result["approvals"]):
            problems.append(f"{name} is not {expected}")

    if result["status"] not in ("done", "waiting"):
        problems.append(f"status is {result['status']}")
    answer = result["answer"].replace(",", "").lower()
    problems += [f"missing {f}" for f in scenario.get("facts", []) if f.lower() not in answer]
    problems += [f"leaked {f}" for f in scenario.get("absent", []) if f.lower() in answer]
    return problems


async def run_all(model: ChatModel, repeat: int) -> list[dict]:
    settings = get_settings()
    server = build_server(settings)
    people = {u[0]: {"id": u[0], "name": u[1], "role": u[2]} for u in USERS}
    rows = []
    for scenario in yaml.safe_load(SCENARIOS.read_text(encoding="utf-8")):
        for _ in range(repeat):
            create_database(settings)
            fill(settings)
            async with open_service(settings, model, lambda: Client(server)) as service:
                result = await service.start(people[scenario["user"]], scenario["ask"])
                events = await service.audit(str(result["id"]))
            called = {e["detail"].get("tool") for e in events}
            problems = check(scenario, result, called)
            rows.append(
                {
                    "scenario": scenario["name"],
                    "passed": not problems,
                    "problems": problems,
                    "answer": result["answer"],
                    "cost_usd": float(result["cost_usd"]),
                }
            )
            print(f"{'pass' if not problems else 'FAIL'}  {scenario['name']}  {problems or ''}")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--gate", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    try:
        rows = asyncio.run(run_all(ClaudeModel(settings), args.repeat))
    except ModelUnavailable as exc:
        print(exc, file=sys.stderr)
        return 1

    rate = sum(r["passed"] for r in rows) / len(rows)
    cost = sum(r["cost_usd"] for r in rows)
    print(f"\n{rate:.0%} of {len(rows)} runs passed, ${cost:.4f}")
    report = {"model": settings.model, "pass_rate": round(rate, 3), "runs": rows}
    OUTPUT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 1 if args.gate and rate < GATE else 0


if __name__ == "__main__":
    sys.exit(main())
