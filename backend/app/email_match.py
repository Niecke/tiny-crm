"""When a stored address and a given one are the same: one rule for the
duplicate check (app/routers/contacts.py) and mail filing (app/inbound_mail.py).
"""

from sqlalchemy import ColumnElement, SQLColumnExpression, func


def normalize_email(email: str) -> str:
    return email.strip().lower()


def same_email(column: SQLColumnExpression[str | None], email: str) -> ColumnElement[bool]:
    """`column` holds `email` (already normalized), ignoring case and surrounding spaces."""
    return func.lower(func.trim(column)) == email
