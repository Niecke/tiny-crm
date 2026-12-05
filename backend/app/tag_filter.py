"""The `?tag=` filter on every list whose records carry tags (#15).

Tags are picked from `GET /tags`, never typed, so matching is exact: the same
string that list returned. Several tags narrow rather than widen — a record has
to carry all of them — the way every other filter on a list combines.
"""

from sqlalchemy import ColumnElement
from sqlalchemy.orm import InstrumentedAttribute


def has_tags(
    column: InstrumentedAttribute[list[str]], tags: list[str] | None
) -> ColumnElement[bool] | None:
    """Records whose `tags` contain every one of `tags`; None when nothing is asked.

    Postgres `@>` (array contains). Blank entries are dropped and repeats folded,
    so `?tag=` on its own filters nothing rather than matching nothing.
    """
    wanted = sorted({t for t in tags or [] if t.strip()})
    if not wanted:
        return None
    return column.contains(wanted)
