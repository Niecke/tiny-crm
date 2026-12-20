"""The scratch database is built once; these tests prove it is also kept clean."""

from __future__ import annotations

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import Base
from tests.conftest import (
    Account,
    empty_tables,
    schema_difference,
    schema_snapshot,
)


async def test_empty_tables_leaves_no_rows(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        users = await session.scalar(select(func.count()).select_from(Base.metadata.tables["user"]))
        assert users and users >= 1

    async with session_factory.kw["bind"].begin() as conn:
        await empty_tables(conn)

    async with session_factory() as session:
        for table in Base.metadata.sorted_tables:
            count = await session.scalar(select(func.count()).select_from(table))
            assert count == 0, table.name


async def test_schema_difference_is_empty_for_an_unchanged_schema(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory.kw["bind"].connect() as conn:
        first = await schema_snapshot(conn)
        second = await schema_snapshot(conn)
    assert first
    assert schema_difference(first, second) == []


async def test_schema_difference_reports_an_added_table(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    engine = session_factory.kw["bind"]
    async with engine.connect() as conn:
        before = await schema_snapshot(conn)
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE reset_probe (id integer)"))
    try:
        async with engine.connect() as conn:
            after = await schema_snapshot(conn)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE reset_probe"))
    difference = schema_difference(before, after)
    assert "+ relations: reset_probe r" in difference
    assert all(line.startswith("+ ") for line in difference)


async def _difference_after(
    session_factory: async_sessionmaker[AsyncSession], change: list[str], undo: list[str]
) -> list[str]:
    engine = session_factory.kw["bind"]
    async with engine.connect() as conn:
        before = await schema_snapshot(conn)
    async with engine.begin() as conn:
        for statement in change:
            await conn.execute(text(statement))
    try:
        async with engine.connect() as conn:
            after = await schema_snapshot(conn)
    finally:
        async with engine.begin() as conn:
            for statement in undo:
                await conn.execute(text(statement))
    return schema_difference(before, after)


async def test_schema_difference_reports_a_changed_column_default(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory.kw["bind"].begin() as conn:
        await conn.execute(text("CREATE TABLE reset_probe (flag boolean DEFAULT false)"))
    try:
        difference = await _difference_after(
            session_factory,
            ["ALTER TABLE reset_probe ALTER COLUMN flag SET DEFAULT true"],
            ["ALTER TABLE reset_probe ALTER COLUMN flag SET DEFAULT false"],
        )
    finally:
        async with session_factory.kw["bind"].begin() as conn:
            await conn.execute(text("DROP TABLE reset_probe"))
    assert "+ defaults: reset_probe.flag true" in difference
    assert "- defaults: reset_probe.flag false" in difference


async def test_schema_difference_reports_a_replaced_index(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory.kw["bind"].begin() as conn:
        await conn.execute(text("CREATE TABLE reset_probe (a integer, b integer)"))
        await conn.execute(text("CREATE INDEX reset_probe_ix ON reset_probe (a)"))
    try:
        difference = await _difference_after(
            session_factory,
            ["DROP INDEX reset_probe_ix", "CREATE INDEX reset_probe_ix ON reset_probe (b)"],
            ["DROP INDEX reset_probe_ix", "CREATE INDEX reset_probe_ix ON reset_probe (a)"],
        )
    finally:
        async with session_factory.kw["bind"].begin() as conn:
            await conn.execute(text("DROP TABLE reset_probe"))
    assert any(line.startswith("+ indexes:") and "(b)" in line for line in difference)
    assert any(line.startswith("- indexes:") and "(a)" in line for line in difference)
