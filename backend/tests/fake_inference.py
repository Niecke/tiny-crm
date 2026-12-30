"""An AI provider that answers what a test tells it to (#549)."""

import json
from typing import Any

import pytest

from app import inference_client
from app.ai_usage import AiCall
from app.config import settings
from app.inference_client import Answer, Usage


def action(type: str, quote: str, **values: str) -> dict[str, str]:
    """One action of an answer; what is not given is empty, as the schema has it."""
    empty = dict.fromkeys(
        (
            "title",
            "due_date",
            "contact",
            "deal",
            "stage",
            "expected_close_date",
            "fixed_value",
            "currency",
        ),
        "",
    )
    return {**empty, "type": type, "quote": quote, "reason": "Because", **values}


class FakeInference:
    def __init__(self) -> None:
        self.actions: list[dict[str, Any]] = []
        # Sent instead of `actions` when set.
        self.data: dict[str, Any] | None = None
        self.error: Exception | None = None
        self.usage = Usage(1000, 100)
        self.prompts: list[list[dict[str, str]]] = []
        # Run while the "model" is thinking, to change things mid-run.
        self.meanwhile: Any = None

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], call: AiCall
    ) -> Answer:
        call.started()
        self.prompts.append(messages)
        if self.meanwhile is not None:
            await self.meanwhile()
        if self.error is not None:
            raise self.error
        data = self.data if self.data is not None else {"actions": self.actions}
        return Answer(json.loads(json.dumps(data)), self.usage)


@pytest.fixture
def mail_ai_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "mail_ai_enabled", True)
    monkeypatch.setattr(settings, "mail_ai_api_key", "sk-secret-mail-ai")


@pytest.fixture
def inference(mail_ai_on: None, monkeypatch: pytest.MonkeyPatch) -> FakeInference:
    fake = FakeInference()
    monkeypatch.setattr(inference_client, "build_client", lambda: fake)
    return fake
