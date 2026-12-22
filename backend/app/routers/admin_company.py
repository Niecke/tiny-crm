"""GET|PUT /admin/company — the company data printed on every letter (#591).

For superusers only: it belongs to the installation, not to one user's rows.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_superuser
from app.db import get_session
from app.models.letter_sender import CompanySettings
from app.schemas.letter_sender import CompanySettingsRead, CompanySettingsUpdate

router = APIRouter(
    prefix="/admin/company", tags=["admin"], dependencies=[Depends(current_superuser)]
)


@router.get("", response_model=CompanySettingsRead | None)
async def read_company_settings(
    session: AsyncSession = Depends(get_session),
) -> CompanySettings | None:
    """The company data, or null when nothing is saved yet."""
    return await session.get(CompanySettings, 1)


@router.put("", response_model=CompanySettingsRead)
async def put_company_settings(
    body: CompanySettingsUpdate, session: AsyncSession = Depends(get_session)
) -> CompanySettings:
    """Replace the company data. The last save wins."""
    values = body.model_dump()
    # A dict, not keywords: the column `fn` collides with a parameter of `values`.
    stmt = insert(CompanySettings).values({"id": 1, **values})
    await session.execute(
        stmt.on_conflict_do_update(index_elements=[CompanySettings.id], set_=values)
    )
    await session.commit()
    return await session.get_one(CompanySettings, 1)
