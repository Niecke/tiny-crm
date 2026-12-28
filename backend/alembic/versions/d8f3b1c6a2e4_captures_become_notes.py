"""captures become notes

#623: the Inbox is replaced by notes, which live in the same table. Expand
only: `organization_id` is added, and the columns the Inbox alone used stay
for the previous release until a later one drops them.

A note is one text, so `raw` takes in the guessed name, the link and the note
where it did not already contain them, and the three columns are cleared. That
makes the step safe to repeat: a row with one of them set afterwards was written
by the previous release. Dismissed entries become archived notes, and their
history follows them to the new entity type.

The downgrade restores the index, the entity type and the column. The merged
text and the archived rows stay as they are.

Revision ID: d8f3b1c6a2e4
Revises: c6e2a9d4f7b1
Create Date: 2026-12-28 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8f3b1c6a2e4"
down_revision: str | Sequence[str] | None = "c6e2a9d4f7b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _search_index(columns: list[str]) -> None:
    document = " || ' ' || ".join(f"coalesce({column}, '')" for column in columns)
    op.execute("DROP INDEX IF EXISTS ix_captures_search")
    op.execute(f"CREATE INDEX ix_captures_search ON captures USING gin (({document}) gin_trgm_ops)")


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("captures", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "captures_organization_id_fkey",
        "captures",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("ix_captures_organization_id"), "captures", ["organization_id"], unique=False
    )

    # concat_ws skips NULLs, which is what each CASE yields for a part that is
    # blank or already in the text. The Inbox guessed a name by lifting the first
    # link out of the line and joining what was around it, so a name is also
    # already there when each of its words is in the line without that link.
    op.execute(
        r"""
        UPDATE captures SET
            raw = replace(
                concat_ws(
                    E'\n',
                    CASE WHEN btrim(name, E' \t\r\n') <> ''
                          AND strpos(lower(raw), lower(name)) = 0
                          AND NOT regexp_split_to_array(lower(name), '[\s–—|•·,;:/-]+')
                              <@ regexp_split_to_array(
                                  lower(regexp_replace(raw, 'https?://[^\s<>"'']+', ' ')),
                                  '[\s–—|•·,;:/-]+'
                              )
                        THEN name END,
                    raw,
                    CASE WHEN btrim(url, E' \t\r\n') <> ''
                          AND strpos(raw, url) = 0 THEN url END,
                    CASE WHEN btrim(note, E' \t\r\n') <> ''
                          AND strpos(raw, note) = 0 THEN note END
                ),
                E'\r\n',
                E'\n'
            ),
            name = NULL,
            url = NULL,
            note = NULL,
            version = version + 1
        WHERE name IS NOT NULL OR url IS NOT NULL OR note IS NOT NULL
           OR strpos(raw, E'\r\n') > 0
        """
    )
    op.execute(
        "UPDATE captures SET archived_at = coalesce(triaged_at, updated_at) "
        "WHERE status = 'dismissed' AND archived_at IS NULL"
    )
    op.execute("UPDATE audit_events SET entity_type = 'note' WHERE entity_type = 'capture'")
    _search_index(["raw"])


def downgrade() -> None:
    """Downgrade schema.

    The merged text and the archived rows stay as they are.
    """
    _search_index(["name", "raw", "url", "note"])
    op.execute("UPDATE audit_events SET entity_type = 'capture' WHERE entity_type = 'note'")
    op.drop_index(op.f("ix_captures_organization_id"), table_name="captures")
    op.drop_constraint("captures_organization_id_fkey", "captures", type_="foreignkey")
    op.drop_column("captures", "organization_id")
