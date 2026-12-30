"""A research provider that answers what a test tells it to (#322)."""

from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx2 import AsyncClient

from app import research_client
from app.ai_usage import AiCall
from app.config import settings
from app.research_client import Page, ResearchError, SearchResult
from tests.conftest import Account

SOURCE = "https://acme.example/imprint"
# What the page at SOURCE says, unless a test puts another one there.
PAGE_TEXT = """ACME GmbH, IT services
Ring 1, 1010 Vienna
Phone +43 1 234, direct +43 1 234567
office@acme.example, www.acme.example
CTO, CEO
Ada Boss, No Title, Three, Four, Five, Sixth Is Too Many, Known Person"""


class FakeResearch:
    def __init__(self) -> None:
        self.answer: dict[str, Any] = {"fields": [], "people": []}
        self.results = [SearchResult(SOURCE, "Imprint", "ACME GmbH, Vienna")]
        # The web: what is at each URL. Anything else cannot be read.
        self.pages = {SOURCE: Page(SOURCE, "Imprint", PAGE_TEXT)}
        self.fetched: list[str] = []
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

    async def fetch_page(self, url: str) -> Page:
        self.fetched.append(url)
        if url not in self.pages:
            raise ResearchError("The web page answered HTTP 404", about_one_run=True)
        return self.pages[url]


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
