# Portfolio Operations Agent

**Author: Salman Malik**

An agent for a private equity operations team. It answers questions about portfolio companies and can ask to make changes, such as putting a duplicate invoice on hold. It cannot make a change by itself: a manager has to approve each one, and the database enforces that even if the agent is wrong or tricked.

## What it does

- Checks net leverage against each company's limit
- Finds likely duplicate invoices
- Looks up monthly KPIs and invoices
- Asks to create a task or hold an invoice, then waits for a manager

All data is made up by `portops/seed.py`. A leverage breach, two duplicate invoices and one invoice memo with a prompt injection are planted in it.

## How it works

```mermaid
flowchart LR
    User --> API --> Model[call_model]
    Model --> Reads[run_reads] --> Ask[ask_approval]
    Ask -- "change requested" --> Wait((Waits for manager)) --> Writes[run_writes]
    Ask -- "nothing to approve" --> Writes
    Writes --> Model
    Reads <--> MCP[MCP server]
    Writes <--> MCP
    MCP <--> DB[(Postgres)]
```

LangGraph saves the state to Postgres after each step. A request can wait for hours and carry on after a restart.

### Why a bad model decision cannot change data

1. The graph stops before any change and creates an approval with the exact tool and arguments.
2. A manager who did not make the request decides. The manager sees the original question next to the change, so a change nobody asked for stands out.
3. The MCP server does not trust the agent. It loads the approval itself and checks the user, the tool, the arguments and the expiry.
4. The approval is used up in the same transaction as the change. A retry returns the saved result and does not repeat the change.
5. The agent and the MCP server have separate database logins. The agent's login cannot change invoices. The MCP server's login cannot approve anything.

| File | Job |
|---|---|
| `portops/graph.py` | The LangGraph graph |
| `portops/mcp_server.py` | Tools, company access and approval checks |
| `portops/tools.py` | MCP client, retries, hides runtime arguments from the model |
| `portops/policy.py` | Which role may use which tool |
| `portops/service.py` | Start, decide, resume, retry |
| `portops/sql/schema.sql` | Tables and database permissions |
| `evals/` | Scenarios for the real model, graded by code |

## Run it

With Docker, put your key in `.env` (copy `.env.example`), then:

```bash
docker compose run --rm --build seed     # creates the data, prints the demo tokens
docker compose up --build
```

Without Docker you need Python 3.12 or newer, and Postgres on port 5432 with user and password `postgres`:

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env                                # add your ANTHROPIC_API_KEY
python -m portops.seed
python -m portops.mcp_server                        # terminal 1
uvicorn portops.api:app                             # terminal 2
```

Try it:

```bash
curl localhost:8000/requests -H "Authorization: Bearer demo-analyst" \
  -H "Content-Type: application/json" \
  -d '{"question": "Put the later of the two duplicate Kestrel IT invoices at Brightwell on hold."}'

curl localhost:8000/approvals -H "Authorization: Bearer demo-manager"

curl localhost:8000/approvals/APPROVAL_ID -H "Authorization: Bearer demo-manager" \
  -H "Content-Type: application/json" -d '{"approve": true}'
```

`GET /requests/{id}/audit` shows every step. The interactive API page is at http://localhost:8000/docs.

## Tests and evals

```bash
pytest -q && ruff check .
```

The tests need Postgres and no API key. They use a scripted model, so they can make it behave badly on purpose: call a tool it was not given, pick another user's id, obey the planted memo, or fail halfway through. The MCP server is also tested directly, as if the agent had been bypassed.

The scenarios in `evals/scenarios.yaml` test the real model. They check which tools it calls, which changes it asks for and which facts it reports:

```bash
python -m evals.run --repeat 3      # needs an API key, costs money, resets the database
```

**No model results are published yet.** The tests show the safeguards work. They do not show how often the model picks the right tool.

## Design decisions

**Why is the approval checked in the MCP server and not only in the graph?** Other agents can connect to the same server. If the check were only in this graph, any other client could skip it.

**Why read the decision from the database after resuming?** The resume call only wakes the graph up. If it carried the decision, a bug in the caller could approve a change.

**Why can the model not see `user_id`?** A model that can fill in the user can be talked into being someone else. The runtime adds it after the model has answered.

**Why one approval per change?** A manager may want to hold the invoice but not create the task.

## Known limits

- The MCP server trusts the `user_id` it is given, so it must only be reachable by the agent. In Docker Compose it has no public port. On a shared network it needs its own authentication.
- Managers can see and decide every request. Limiting them to their own companies would be the next step.
- Demo tokens and passwords are in the repository. Replace them, and use single sign-on, before real use.
- The request is held open while the model works. Under real load this should move to a queue.

## Licence

MIT
