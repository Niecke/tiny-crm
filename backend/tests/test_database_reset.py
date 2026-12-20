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
