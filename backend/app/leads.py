"""Lead candidates: the block list and the name normalisation behind it.

Nothing here is wired into a create path yet. The import (#2 in the research
doc) and agent proposals (#3) must call `is_blocked` before they insert a
`LeadCandidate`; the database does not enforce it, because the key is computed
in Python.
"""

import re
import unicodedata
from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import LeadBlock

# Legal forms, longest first, matched as whole trailing words once punctuation
# has been reduced to single spaces ("e.U." -> "e u", "GmbH & Co KG" ->
# "gmbh co kg").
_LEGAL_FORMS = (
    "gmbh co kg",
    "gmbh co og",
    "gmbh",
    "e u",
    "og",
    "kg",
    "ag",
    "se",
    "eu",
)
_SUFFIX = re.compile(r"(?: (?:" + "|".join(_LEGAL_FORMS) + r"))+$")


def company_key(name: str) -> str:
    """The comparison key of a company name.

    Case, whitespace, punctuation and a trailing legal form do not count:
    "Foo GmbH", "foo  gmbh" and "FOO" share a key.
    """
    text = unicodedata.normalize("NFKC", name).casefold().replace("&", " ")
    text = re.sub(r"[^\w]+", " ", text).replace("_", " ")
    text = " ".join(text.split())
    stripped = _SUFFIX.sub("", text)
    # A name that is nothing but a legal form keeps it rather than becoming "".
    return stripped or text


async def is_blocked(session: AsyncSession, user_id: UUID, name: str) -> bool:
    """Whether `name`, in any spelling, is on this user's block list."""
    return bool(
        await session.scalar(
            select(
                exists().where(
                    LeadBlock.user_id == user_id, LeadBlock.name_key == company_key(name)
                )
            )
        )
    )
