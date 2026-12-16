# Author: Salman Malik
from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="OPS_", extra="ignore")

    anthropic_api_key: SecretStr = Field(SecretStr(""), validation_alias="ANTHROPIC_API_KEY")
    model: str = "claude-sonnet-5-5"

    admin_url: str = "postgresql://postgres:postgres@localhost:5432/portops"
    api_url: str = "postgresql://portops_api:api_dev@localhost:5432/portops"
    tools_url: str = "postgresql://portops_tools:tools_dev@localhost:5432/portops"

    mcp_url: str = "http://localhost:9000/mcp"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 9000
    mcp_allowed_hosts: list[str] = ["localhost:9000", "127.0.0.1:9000"]

    max_model_calls: int = 12
    max_cost_usd: float = 0.50
    tool_attempts: int = 3


# USD per million tokens: input, output, cache write (5 min), cache read.
# Copied from the Anthropic pricing page on 16 December 2026.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
}


@lru_cache
def get_settings() -> Settings:
    return Settings()
