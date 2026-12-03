"""procrastinate 3.12: post-migrations

The post-migrations of procrastinate 3.12.0 (#444): they drop
procrastinate_defer_jobs_v1, procrastinate_job_to_defer_v1 and
procrastinate_defer_periodic_job_v2, which lock_mode superseded, and the
(id, lock) index that procrastinate_jobs_todo_doing_lock_idx_v1 replaced.

**Not expand-only, by the owner's decision on #444.** procrastinate 3.10 defers
every job through the functions dropped here. The migration runs before the new
pods start, so while the previous release's pods are still up, each job they
defer fails — a password-reset mail requested in that window is not sent. It
ships in the same release as the pre-migrations anyway, instead of one release
later as v2w3x4y5z6a7 suggests.

The window does not always close by itself. If the release is rolled back after
this revision ran (Flux rolls back a failed upgrade after three retries, see
deploy/README.md), the 3.10 image runs on this schema for good: every
`defer_async` fails, password-reset mails included, and the worker's periodic
deferrer never schedules `retry_stalled_jobs` or `remove_old_jobs`. Migrations
do not roll back with the image, so after such a rollback someone has to run
`alembic downgrade z6a7b8c9d0e1` (this revision's downgrade brings the 3.10
functions back), or ship a forward fix.

`03.12.00_51` drops its index CONCURRENTLY, which cannot run in a transaction:
it runs in an autocommit_block() after `03.12.00_50` has been committed. Both
files use IF EXISTS, so running this revision again after a failure is safe.

Revision ID: a7b8c9d0e1f2
Revises: z6a7b8c9d0e1
Create Date: 2026-12-03 10:00:02.000000

"""

from collections.abc import Sequence
from importlib import resources

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7b8c9d0e1f2"
down_revision: str | Sequence[str] | None = "z6a7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Files of the `procrastinate.sql.migrations` package, in the order they are
# applied. See v2w3x4y5z6a7 for why they are named one by one.
PROCRASTINATE_MIGRATIONS = (
    "03.12.00_50_post_add_lock_mode.sql",
    "03.12.00_51_post_drop_id_lock_index.sql",
)

# The files above that hold a CONCURRENTLY statement.
OUTSIDE_TRANSACTION = frozenset({"03.12.00_51_post_drop_id_lock_index.sql"})


def _run_script(name: str) -> None:
    """Run one of procrastinate's SQL files through the driver connection, as
    v2w3x4y5z6a7 explains."""
    connection = op.get_bind().connection.dbapi_connection
    assert connection is not None
    script = (
        resources.files("procrastinate.sql.migrations").joinpath(name).read_text(encoding="utf-8")
    )
    connection.run_async(lambda driver: driver.execute(script))


def upgrade() -> None:
    """Upgrade schema."""
    for name in PROCRASTINATE_MIGRATIONS:
        if name in OUTSIDE_TRANSACTION:
            with op.get_context().autocommit_block():
                _run_script(name)
        else:
            _run_script(name)


def downgrade() -> None:
    """Downgrade schema.

    Brings back what procrastinate 3.10 calls, from the file that first created
    it, and the (id, lock) index as 03.00.00_50_post_cancel_notification.sql
    defined it. The index is built CONCURRENTLY, outside the transaction, so
    that it does not block writes to procrastinate_jobs while it builds.
    """
    _run_script("03.02.00_01_pre_batch_defer_jobs.sql")
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS procrastinate_jobs_id_lock_idx_v1 "
            "ON procrastinate_jobs (id, lock) "
            "WHERE status = ANY (ARRAY['todo'::procrastinate_job_status, "
            "'doing'::procrastinate_job_status])"
        )
