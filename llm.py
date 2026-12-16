# Author: Salman Malik
"""One call to Claude in, plain dictionaries and the cost out."""

from dataclasses import dataclass
from typing import Any, Protocol

import anthropic

from portops.config import PRICES, Settings


class ModelUnavailable(RuntimeError):
    pass


@dataclass
class Reply:
    content: list[dict[str, Any]]
    stop_reason: str
    cost_usd: float


class ChatModel(Protocol):
    async def complete(self, system: str, messages: list[dict], tools: list[dict]) -> Reply: ...


class ClaudeModel:
    def __init__(self, settings: Settings, client: anthropic.AsyncAnthropic | None = None):
        key = settings.anthropic_api_key.get_secret_value()
        if client is None and not key:
            raise ModelUnavailable("No API key. Set ANTHROPIC_API_KEY in the environment or .env.")
        if settings.model not in PRICES:
            raise ValueError(f"Add a price for {settings.model} in config.py.")
        self.name = settings.model
        self.client = client or anthropic.AsyncAnthropic(api_key=key, timeout=120, max_retries=4)

    async def complete(self, system: str, messages: list[dict], tools: list[dict]) -> Reply:
        try:
            response = await self.client.messages.create(
                model=self.name,
                max_tokens=4000,
                system=system,
                messages=messages,
                tools=tools,
                cache_control={"type": "ephemeral"},
            )
        except anthropic.APIError as exc:
            raise ModelUnavailable(f"Model call failed: {type(exc).__name__}") from exc

        usage = response.usage
        price_in, price_out, price_write, price_read = PRICES[self.name]
        cost = (
            usage.input_tokens * price_in
            + usage.output_tokens * price_out
            + (usage.cache_creation_input_tokens or 0) * price_write
            + (usage.cache_read_input_tokens or 0) * price_read
        ) / 1_000_000
        # Plain dicts, because the conversation is saved in Postgres between steps.
        content = [block.model_dump(mode="json", exclude_none=True) for block in response.content]
        return Reply(content, response.stop_reason or "end_turn", cost)
