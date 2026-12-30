#!/usr/bin/env python3
"""Measure how well a model turns mails into suggestions (#549).

Usage:
    python scripts/eval_mail_ai.py golden.jsonl \\
        --model Aleph-Alpha/Bienenelfe-1:0.07:0.28 \\
        --model zai-org/GLM-5.3-Flash:0.10:0.40

`--model` is NAME:INPUT_PRICE:OUTPUT_PRICE (EUR per million tokens) and may be
repeated; without it the configured model is measured. Reads MAIL_AI_API_KEY,
MAIL_AI_BASE_URL and MAIL_AI_REASONING_EFFORT from the environment (or
backend/.env). Needs no database. Every mail in the file is sent to the
provider and costs money.

One mail per line:

    {"subject": "...", "text": "...", "direction": "inbound", "date": "2026-12-29",
     "context": {"contacts": [{"ref": "C1", "name": "..."}],
                 "organizations": [], "deals": [], "tasks": []},
     "expected": [{"type": "task", "contact": "C1"}]}

An expected action is met by an accepted one of the same type that agrees in
every other field the expected one names (contact, deal, stage,
expected_close_date, fixed_value, due_date).

Prints figures only, never mail text. Real mails do not belong in this public
repository: keep them in a file named mail-ai-golden*.jsonl, which git ignores.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

# Run directly (`python scripts/eval_mail_ai.py`) and Python puts this script's
# directory on sys.path, not the backend root -- so `app` wouldn't import.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ai_usage import AiCall
from app.config import settings  # noqa: E402
from app.inference_client import (  # noqa: E402
    HttpInferenceClient,
    InferenceClient,
    ProviderError,
    UnusableAnswer,
    Usage,
)
from app.mail_ai import (  # noqa: E402
    Accepted,
    ContactInfo,
    Context,
    DealInfo,
    Mail,
    OrganizationInfo,
    TaskInfo,
    accepted_actions,
    answer_schema,
    messages_for,
    new_text,
    parse_answer,
)

TYPES = ("task", "deal_update", "do_not_contact", "needs_human")


@dataclass(frozen=True)
class Model:
    name: str
    input_price: Decimal
    output_price: Decimal


@dataclass
class Score:
    mails: int = 0
    unusable: int = 0
    failed: int = 0
    dropped: int = 0
    cost: Decimal = Decimal(0)
    seconds: float = 0
    # Per action type: met, suggested, expected.
    counts: dict[str, list[int]] = field(default_factory=lambda: {t: [0, 0, 0] for t in TYPES})


def parse_model(value: str) -> Model:
    try:
        name, input_price, output_price = value.rsplit(":", 2)
        return Model(name, Decimal(input_price), Decimal(output_price))
    except (ValueError, InvalidOperation):
        raise argparse.ArgumentTypeError("expected NAME:INPUT_PRICE:OUTPUT_PRICE") from None


def context_of(data: dict[str, Any]) -> Context:
    def dated(row: dict[str, Any], name: str) -> dict[str, Any]:
        return {**row, name: date.fromisoformat(row[name])} if row.get(name) else row

    deals = [dated(d, "expected_close_date") for d in data.get("deals", [])]
    context = Context(
        contacts=[ContactInfo(**c) for c in data.get("contacts", [])],
        organizations=[OrganizationInfo(**o) for o in data.get("organizations", [])],
        deals=[
            DealInfo(**{**d, "value": Decimal(d["value"]) if d.get("value") else None})
            for d in deals
        ],
        tasks=[TaskInfo(**dated(t, "due_date")) for t in data.get("tasks", [])],
    )
    for task in context.tasks:
        title = " ".join(task.title.split()).casefold()
        context.task_titles |= {(ref, title) for ref in (task.contact, task.deal) if ref}
    return context


def _values(item: Accepted) -> dict[str, str]:
    return {
        "type": item.type,
        "contact": item.contact,
        "deal": item.deal,
        "due_date": item.due_date.isoformat() if item.due_date else "",
        **item.changes,
    }


def _matches(expected: dict[str, Any], got: dict[str, str]) -> bool:
    for name, value in expected.items():
        other = got.get(name, "")
        if name == "fixed_value" and other:
            if Decimal(str(value)) != Decimal(other):
                return False
        elif str(value) != other:
            return False
    return True


def score_mail(score: Score, expected: list[dict[str, Any]], accepted: list[Accepted]) -> None:
    left = [_values(item) for item in accepted]
    for item in left:
        score.counts[item["type"]][1] += 1
    for wanted in expected:
        score.counts[wanted["type"]][2] += 1
        found = next((i for i, got in enumerate(left) if _matches(wanted, got)), None)
        if found is not None:
            score.counts[wanted["type"]][0] += 1
            del left[found]


async def evaluate(rows: list[dict[str, Any]], model: Model, client: InferenceClient) -> Score:
    score = Score()

    def paid(usage: Usage) -> None:
        score.cost += (
            usage.input_tokens * model.input_price + usage.output_tokens * model.output_price
        ) / 1_000_000

    for row in rows:
        context = context_of(row.get("context", {}))
        mail = Mail(
            subject=row.get("subject", ""),
            text=new_text(row["text"]),
            direction=row.get("direction", "inbound"),
            date=date.fromisoformat(row["date"]),
            timezone=settings.briefing_timezone,
        )
        score.mails += 1
        expected = row.get("expected", [])
        accepted: list[Accepted] = []
        started = time.monotonic()
        try:
            # Nothing records it: the script has no database.
            answer = await client.complete_json(
                messages_for(mail, context), answer_schema(), AiCall(model.name)
            )
        except ProviderError as exc:
            score.failed += 1
            print(f"mail {score.mails}: {exc}", file=sys.stderr)
        except UnusableAnswer as exc:
            score.unusable += 1
            paid(exc.usage)
        else:
            paid(answer.usage)
            actions = parse_answer(answer.data)
            if actions is None:
                score.unusable += 1
            else:
                accepted = accepted_actions(actions, mail, context)
                score.dropped += len(actions) - len(accepted)
        score.seconds += time.monotonic() - started
        score_mail(score, expected, accepted)
    return score


def report(model: Model, score: Score) -> str:
    def share(part: int, whole: int) -> str:
        return f"{part / whole:.0%}" if whole else "-"

    lines = [f"Model {model.name}"]
    for name, (met, suggested, expected) in score.counts.items():
        lines.append(
            f"  {name:<15} precision {share(met, suggested):>4} ({met}/{suggested})  "
            f"recall {share(met, expected):>4} ({met}/{expected})"
        )
    latency = score.seconds / score.mails if score.mails else 0
    lines.append(
        f"  mails {score.mails}, unusable answers {score.unusable}, failed requests "
        f"{score.failed}, dropped actions {score.dropped}"
    )
    lines.append(f"  cost EUR {score.cost:.6f}, mean latency {latency:.1f} s")
    return "\n".join(lines)


def _client(model: Model) -> InferenceClient:
    if not settings.mail_ai_api_key:
        raise SystemExit("MAIL_AI_API_KEY is not set")
    return HttpInferenceClient(
        settings.mail_ai_base_url,
        model.name,
        settings.mail_ai_api_key,
        settings.mail_ai_reasoning_effort,
    )


def main(
    argv: Sequence[str] | None = None,
    client_for: Callable[[Model], InferenceClient] = _client,
) -> int:
    parser = argparse.ArgumentParser(description="Measure mail evaluation on a JSONL file.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--model", action="append", type=parse_model, dest="models")
    args = parser.parse_args(argv)
    models = args.models or [
        Model(
            settings.mail_ai_model,
            settings.mail_ai_input_price_eur,
            settings.mail_ai_output_price_eur,
        )
    ]
    rows = [
        json.loads(line)
        for line in args.file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for model in models:
        print(report(model, asyncio.run(evaluate(rows, model, client_for(model)))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
