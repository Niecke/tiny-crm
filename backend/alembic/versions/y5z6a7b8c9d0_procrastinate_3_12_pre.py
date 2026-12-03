"""procrastinate 3.11/3.12: pre-migrations

The transactional part of the pre-migrations procrastinate 3.11.0 and 3.12.0
bring (#444): a faster lock check in procrastinate_fetch_job_v2, the new
`lock_mode` column with the defer functions that write it
(procrastinate_defer_jobs_v2, procrastinate_defer_periodic_job_v3), and a
procrastinate_retry_job_v2 that fails a job instead of raising on a queueing
lock conflict. Applied the way v2w3x4y5z6a7_procrastinate_schema.py applies
its files.

`03.12.00_03_pre_add_todo_doing_lock_index.sql` is a pre-migration too, but
builds its index CONCURRENTLY, outside a transaction: it is the next revision,
z6a7b8c9d0e1, so that a failure there leaves this one recorded as applied.

This revision on its own is expand only: procrastinate 3.10 keeps calling
procrastinate_defer_jobs_v1 and procrastinate_defer_periodic_job_v2, which are
still here, and new jobs get `lock_mode` from its default. But they survive
only until a7b8c9d0e1f2, which drops them in the same release: see its note on
the rollout window and on rollbacks before judging whether 3.10 pods keep
working.

Revision ID: y5z6a7b8c9d0
Revises: x4y5z6a7b8c9
Create Date: 2026-12-03 10:00:00.000000

"""

from collections.abc import Sequence
from importlib import resources

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "y5z6a7b8c9d0"
down_revision: str | Sequence[str] | None = "x4y5z6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Files of the `procrastinate.sql.migrations` package, in the order they are
# applied. See v2w3x4y5z6a7 for why they are named one by one.
PROCRASTINATE_MIGRATIONS = (
    "03.11.00_01_pre_fetch_job_skip_null_lock.sql",
    "03.12.00_01_pre_add_lock_mode.sql",
    "03.12.00_02_pre_retry_job_fail_on_queueing_lock_conflict.sql",
)


def _run_scripts(names: Sequence[str]) -> None:
    """Run procrastinate's SQL files on Alembic's connection, in its transaction.

    Through the driver connection, as v2w3x4y5z6a7 explains: a file is a whole
    script, which a prepared statement cannot hold.
    """
    connection = op.get_bind().connection.dbapi_connection
    assert connection is not None
    scripts = resources.files("procrastinate.sql.migrations")
    for name in names:
        script = scripts.joinpath(name).read_text(encoding="utf-8")
        connection.run_async(lambda driver, script=script: driver.execute(script))


def upgrade() -> None:
    """Upgrade schema."""
    _run_scripts(PROCRASTINATE_MIGRATIONS)


def downgrade() -> None:
    """Downgrade schema.

    Back to the functions procrastinate 3.10 ships, so that the previous
    release can run on what is left. The `lock_mode` of every job goes with
    its column.
    """
    # 3.12's procrastinate_defer_periodic_job_v2 calls procrastinate_defer_jobs_v2,
    # and its procrastinate_fetch_job_v2 reads lock_mode: both would break once
    # those are gone. Their 3.10 bodies come from the files that created them,
    # which can be run again — the first after dropping what it creates, the
    # second drops its function itself. procrastinate_retry_job_v2 stays as 3.12
    # left it: it uses nothing this drops.
    op.execute(
        "DROP FUNCTION IF EXISTS procrastinate_defer_periodic_job_v2("
        "character varying, character varying, character varying, character varying, "
        "integer, character varying, bigint, jsonb)"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS procrastinate_defer_jobs_v1(procrastinate_job_to_defer_v1[])"
    )
    op.execute("DROP TYPE IF EXISTS procrastinate_job_to_defer_v1")
    _run_scripts(
        (
            "03.02.00_01_pre_batch_defer_jobs.sql",
            "03.03.00_01_pre_priority_lock_fetch_job.sql",
        )
    )

    op.execute(
        "DROP FUNCTION IF EXISTS procrastinate_defer_periodic_job_v3("
        "character varying, character varying, procrastinate_lock_mode, character varying, "
        "character varying, integer, character varying, bigint, jsonb)"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS procrastinate_defer_jobs_v2(procrastinate_job_to_defer_v2[])"
    )
    op.execute("DROP TYPE IF EXISTS procrastinate_job_to_defer_v2")
    op.execute("ALTER TABLE procrastinate_jobs DROP COLUMN IF EXISTS lock_mode")
    op.execute("DROP TYPE IF EXISTS procrastinate_lock_mode")
