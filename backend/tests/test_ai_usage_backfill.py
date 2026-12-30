"""The copy of the mail evaluations' costs into `ai_usage` (c2f6a9d4e7b3, #701).

The monthly cap reads the copied rows, so the migration runs here against rows of
the release before it, in a database of its own.
"""

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import ADMIN_URL, _run_on_admin, _with_database

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
async def database_url() -> AsyncIterator[str]:
    name = f"backfill_{uuid.uuid4().hex}"
    await _run_on_admin(f'CREATE DATABASE "{name}"')
    try:
        yield _with_database(ADMIN_URL, name)
    finally:
        await _run_on_admin(f'DROP DATABASE "{name}" WITH (FORCE)')


def _upgrade(url: str, revision: str) -> None:
    # A process of its own: alembic/env.py sets up logging and an event loop.
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", revision],
        cwd=BACKEND,
        env={
            **os.environ,
            "DATABASE_URL": url,
            "MAIL_AI_BASE_URL": "https://ai.example.org/v1",
            "MAIL_AI_MODEL": "configured-model",
        },
        check=True,
        capture_output=True,
    )


async def test_what_mail_evaluations_cost_is_copied(database_url: str) -> None:
    _upgrade(database_url, "b4e8d2a6c1f9")
    user, charged = uuid.uuid4(), datetime(2026, 11, 30, 12, tzinfo=UTC)
    created = datetime(2026, 10, 31, 12, tzinfo=UTC)
    # id, status, unusable answers, model, input and output tokens, charged at
    evaluations = {
        "done": ("done", 1, "own-model", 100, 10, charged),
        "failed": ("failed", 3, None, 200, 20, None),
        "unsent": ("pending", 0, None, 0, 0, None),
    }
    ids = {key: uuid.uuid4() for key in evaluations}
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    'INSERT INTO "user" (id, email, hashed_password, is_active, is_superuser,'
                    " is_verified) VALUES (:id, 'a@example.com', 'x', true, false, true)"
                ),
                {"id": user},
            )
            for key, (status, unusable, model, tokens_in, tokens_out, at) in evaluations.items():
                mail = uuid.uuid4()
                await conn.execute(
                    text(
                        "INSERT INTO inbound_mails (id, user_id, message_key)"
                        " VALUES (:id, :user, :key)"
                    ),
                    {"id": mail, "user": user, "key": key},
                )
                await conn.execute(
                    text(
                        "INSERT INTO mail_evaluations (id, user_id, inbound_mail_id, status,"
                        " unusable_answers, model, input_tokens, output_tokens, cost_eur,"
                        " charged_at, created_at) VALUES (:id, :user, :mail, :status,"
                        " :unusable, :model, :tokens_in, :tokens_out, 0.25, :at, :created)"
                    ),
                    {
                        "id": ids[key],
                        "user": user,
                        "mail": mail,
                        "status": status,
                        "unusable": unusable,
                        "model": model,
                        "tokens_in": tokens_in,
                        "tokens_out": tokens_out,
                        "at": at,
                        "created": created,
                    },
                )

        _upgrade(database_url, "c2f6a9d4e7b3")

        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT id, user_id, created_at, feature, provider, model, input_tokens,"
                    " output_tokens, cost_eur, status FROM ai_usage"
                )
            )
            copied = {row.id: tuple(row)[1:] for row in rows}
    finally:
        await engine.dispose()

    rest = ("mail_evaluation", "ai.example.org")
    assert copied == {
        ids["done"]: (user, charged, *rest, "own-model", 100, 10, Decimal("0.25"), "ok"),
        ids["failed"]: (
            user,
            created,
            *rest,
            "configured-model",
            200,
            20,
            Decimal("0.25"),
            "error",
        ),
    }
