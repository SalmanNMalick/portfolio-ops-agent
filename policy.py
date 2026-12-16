# Author: Salman Malik
"""Who may use which tool. Anything not listed here is refused."""

READ_TOOLS = frozenset(
    {"list_companies", "get_kpis", "check_leverage", "list_invoices", "find_duplicate_invoices"}
)
WRITE_TOOLS = frozenset({"create_task", "hold_invoice"})

ALLOWED = {
    "viewer": READ_TOOLS,
    "analyst": READ_TOOLS | WRITE_TOOLS,
    "manager": READ_TOOLS | WRITE_TOOLS,
}

# Filled in by the runtime. The model never sees these and cannot set them.
HIDDEN_ARGUMENTS = frozenset({"user_id", "approval_id"})


def is_allowed(role: str, tool: str) -> bool:
    return tool in ALLOWED.get(role, frozenset())


def can_decide(role: str, user_id: str, requested_by: str) -> bool:
    """Only managers decide, and never on their own request."""
    return role == "manager" and user_id != requested_by
