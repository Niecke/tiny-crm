"""The indexes behind the list filters and orderings (T31, #139).

The schema here is built from the models; `alembic check` proves the migration
creates the same indexes.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def _indexes(session_factory: async_sessionmaker[AsyncSession]) -> dict[str, str]:
    async with session_factory() as session:
        rows = await session.execute(
            text(
                "SELECT indexname, indexdef FROM pg_indexes "
                "WHERE tablename IN ('contacts', 'tasks')"
            )
        )
        return {name: definition for name, definition in rows.tuples()}


async def test_contact_filter_columns_are_indexed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    indexes = await _indexes(session_factory)

    for name in (
        "ix_contacts_source",
        "ix_contacts_country",
        "ix_contacts_works_with_freelancers",
    ):
        assert name in indexes


async def test_tasks_are_indexed_by_contact_then_due_date(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    indexes = await _indexes(session_factory)

    assert "(contact_id, due_date)" in indexes["ix_tasks_contact_due"]
