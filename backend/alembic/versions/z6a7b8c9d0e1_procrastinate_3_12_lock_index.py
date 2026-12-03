"""procrastinate 3.12: index on lock, built concurrently

The last pre-migration of procrastinate 3.12.0 (#444): an index on
`procrastinate_jobs.lock` for the lock check of procrastinate_fetch_job_v2. It is
built CONCURRENTLY so that deferring jobs is not blocked while it builds, and
CONCURRENTLY cannot run in a transaction: Alembic's autocommit_block() commits
what came before (y5z6a7b8c9d0 and its version stamp) and runs the file on its own.

A revision of its own so that a failed build does not undo a recorded
y5z6a7b8c9d0. A failed build leaves an invalid index behind, and the next
attempt then fails on its name. The fix, as procrastinate's file says:
    DROP INDEX CONCURRENTLY procrastinate_jobs_todo_doing_lock_idx_v1;
then run `alembic upgrade head` again.

Expand only: an extra index.

Revision ID: z6a7b8c9d0e1
Revises: y5z6a7b8c9d0
Create Date: 2026-12-03 10:00:01.000000

"""

from collections.abc import Sequence
from importlib import resources

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "z6a7b8c9d0e1"
down_revision: str | Sequence[str] | None = "y5z6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Files of the `procrastinate.sql.migrations` package, in the order they are
# applied. See v2w3x4y5z6a7 for why they are named one by one.
PROCRASTINATE_MIGRATIONS = ("03.12.00_03_pre_add_todo_doing_lock_index.sql",)


def upgrade() -> None:
    """Upgrade schema."""
    scripts = resources.files("procrastinate.sql.migrations")
    with op.get_context().autocommit_block():
        # Through the driver connection, as v2w3x4y5z6a7 explains. Outside a
        # transaction, asyncpg runs it as one statement on its own.
        connection = op.get_bind().connection.dbapi_connection
        assert connection is not None
        for name in PROCRASTINATE_MIGRATIONS:
            script = scripts.joinpath(name).read_text(encoding="utf-8")
            connection.run_async(lambda driver, script=script: driver.execute(script))


def downgrade() -> None:
    """Downgrade schema."""
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS procrastinate_jobs_todo_doing_lock_idx_v1")
