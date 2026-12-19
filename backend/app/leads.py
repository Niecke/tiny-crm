"""Lead candidates: the block list and the name normalisation behind it.

The lead-database import (`app.importers.lead_database`) is the first write
path: it calls `is_blocked` before inserting a `LeadCandidate` and writes the
`LeadBlock` of every do-not-contact company. Agent proposals (#3) must do the
same; the database does not enforce it, because the key is computed in Python.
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
    "gesellschaft mit beschränkter haftung",
    "flexible kapitalgesellschaft",
    "gesellschaft m b h",
    "gesellschaft mbh",
    "ges m b h",
    "gesmbh",
    "gmbh co kg",
    "gmbh co og",
    "gmbh",
    "e u",
    "og",
    "kg",
    "ag",
    "se",
    "eu",
    "flexco",
    "m b h",
    "mbh",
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


_FN = re.compile(r"(?:fn\s*:?\s*)?(\d{1,7})\s*[-_/]?\s*([a-z])", re.IGNORECASE)


def normalize_fn(raw: str | None) -> str | None:
    """A Firmenbuch number as digits plus check letter: "FN 299732 h" -> "299732h".

    Anything that is not one (empty, free text) gives None, so it never becomes
    a dedup key.
    """
    if raw is None:
        return None
    match = _FN.fullmatch(raw.strip())
    if match is None:
        return None
    return f"{match.group(1)}{match.group(2).lower()}"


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
