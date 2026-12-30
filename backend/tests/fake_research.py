"""A research provider that answers what a test tells it to (#322)."""

from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx2 import AsyncClient

from app import research_client
from app.ai_usage import AiCall
from app.config import settings
from app.research_client import SearchResult
from tests.conftest import Account

SOURCE = "https://acme.example/imprint"


class FakeResearch:
    def __init__(self) -> None:
        self.answer: dict[str, Any] = {"fields": [], "people": []}
        self.results = [SearchResult(SOURCE, "Imprint", "ACME GmbH, Vienna")]
        self.llm_error: Exception | None = None
        self.search_error: Exception | None = None
        self.prompts: list[list[dict[str, str]]] = []
        self.queries: list[str] = []
        # The arguments of every client built: url, model, key, search key.
        self.built: list[tuple[str, str, str | None, str | None]] = []
        # Run while the "model" is thinking, to change things mid-run.
        self.meanwhile: Any = None

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], call: AiCall
    ) -> dict[str, Any]:
        call.started()
        self.prompts.append(messages)
        if self.meanwhile is not None:
            await self.meanwhile()
        if self.llm_error is not None:
            raise self.llm_error
        call.report(1000, 100)
        return self.answer

    async def search(self, query: str) -> list[SearchResult]:
        self.queries.append(query)
        if self.search_error is not None:
            raise self.search_error
        return self.results


@pytest.fixture
def research_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "research_encryption_key", key)
    # No test resolves names: the URL check has its own tests.
    monkeypatch.setattr(settings, "research_allow_private_hosts", True)
    return key


@pytest.fixture
def fake_research(research_key: str, monkeypatch: pytest.MonkeyPatch) -> FakeResearch:
    fake = FakeResearch()

    def build(
        base_url: str,
        model: str,
        api_key: str | None,
        search_api_key: str | None,
        **_: Any,
    ) -> FakeResearch:
        fake.built.append((base_url, model, api_key, search_api_key))
        return fake

    monkeypatch.setattr(research_client, "build_client", build)
    return fake


SETTINGS = {
    "api_base_url": "https://llm.example.com/v1",
    "model_name": "test-model",
    "api_key": "sk-secret-llm",
    "search_provider": "tavily",
    "search_api_key": "tvly-secret-search",
}


async def set_up(client: AsyncClient, account: Account, **changes: Any) -> None:
    response = await client.put(
        "/research/settings", json={**SETTINGS, **changes}, headers=account.headers
    )
    assert response.status_code == 200, response.text
