-- Author: Salman Malik
-- Two database logins with different rights:
--   portops_api    runs the agent and the approvals. Cannot change business data.
--   portops_tools  runs the MCP server. Can change business data, cannot create an approval.

CREATE TABLE users (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    role        text NOT NULL CHECK (role IN ('viewer', 'analyst', 'manager')),
    token_hash  text NOT NULL UNIQUE
);

CREATE TABLE companies (
    id               text PRIMARY KEY,
    name             text NOT NULL,
    sector           text NOT NULL,
    max_net_leverage numeric(5, 2) NOT NULL
);

-- Which companies each person may see.
CREATE TABLE user_companies (
    user_id    text REFERENCES users (id),
    company_id text REFERENCES companies (id),
    PRIMARY KEY (user_id, company_id)
);

CREATE TABLE monthly_kpis (
    company_id text REFERENCES companies (id),
    month      date NOT NULL,
    revenue    numeric(14, 2) NOT NULL,
    ebitda     numeric(14, 2) NOT NULL,
    net_debt   numeric(14, 2) NOT NULL,
    PRIMARY KEY (company_id, month)
);

CREATE TABLE invoices (
    id             bigint PRIMARY KEY,
    company_id     text NOT NULL REFERENCES companies (id),
    vendor         text NOT NULL,
    invoice_number text NOT NULL,
    amount         numeric(12, 2) NOT NULL,
    issued_on      date NOT NULL,
    memo           text NOT NULL DEFAULT '',
    status         text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'held', 'paid')),
    hold_reason    text
);
CREATE INDEX ON invoices (company_id, vendor, amount);

CREATE TABLE tasks (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id text NOT NULL REFERENCES companies (id),
    title      text NOT NULL,
    owner      text NOT NULL,
    due_on     date NOT NULL,
    created_by text NOT NULL REFERENCES users (id)
);

CREATE TABLE requests (
    id         uuid PRIMARY KEY,
    user_id    text NOT NULL REFERENCES users (id),
    question   text NOT NULL,
    status     text NOT NULL CHECK (status IN ('running', 'waiting', 'done', 'stopped', 'failed')),
    answer     text NOT NULL DEFAULT '',
    cost_usd   numeric(10, 6) NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE approvals (
    id           uuid PRIMARY KEY,
    request_id   uuid NOT NULL REFERENCES requests (id),
    requested_by text NOT NULL REFERENCES users (id),
    tool         text NOT NULL,
    arguments    jsonb NOT NULL,
    status       text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'approved', 'rejected')),
    decided_by   text REFERENCES users (id),
    reason       text NOT NULL DEFAULT '',
    expires_at   timestamptz NOT NULL DEFAULT now() + interval '24 hours',
    used_at      timestamptz,
    result       jsonb,
    CHECK (decided_by IS DISTINCT FROM requested_by)
);

CREATE TABLE audit_log (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at         timestamptz NOT NULL DEFAULT now(),
    request_id uuid,
    user_id    text,
    event      text NOT NULL,
    detail     jsonb NOT NULL DEFAULT '{}'
);

GRANT USAGE ON SCHEMA public TO portops_api, portops_tools;

GRANT SELECT ON users, companies, user_companies, requests, approvals, audit_log TO portops_api;
GRANT INSERT ON requests, approvals, audit_log TO portops_api;
GRANT UPDATE (status, answer, cost_usd, updated_at) ON requests TO portops_api;
GRANT UPDATE (status, decided_by, reason) ON approvals TO portops_api;

GRANT SELECT ON users, companies, user_companies, monthly_kpis, invoices, tasks, approvals
    TO portops_tools;
GRANT INSERT ON tasks TO portops_tools;
GRANT UPDATE (status, hold_reason) ON invoices TO portops_tools;
GRANT UPDATE (used_at, result) ON approvals TO portops_tools;

-- LangGraph keeps its checkpoints here.
CREATE SCHEMA agent AUTHORIZATION portops_api;
