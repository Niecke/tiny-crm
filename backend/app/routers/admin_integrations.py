"""GET /admin/integrations — what is set up, what is missing, what fails (#605).

For superusers: it is about the installation, not one user's rows. The work is
in app/integration_overview.py.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_superuser
from app.auth.throttle import claim_send_now
from app.auth.users import User
from app.db import get_session
from app.integration_overview import CHECKS, api_missing, overview, run_check
from app.schemas.integrations import IntegrationRead, IntegrationTestResult

router = APIRouter(
    prefix="/admin/integrations", tags=["admin"], dependencies=[Depends(current_superuser)]
)


@router.get("", response_model=list[IntegrationRead])
async def get_integrations(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_superuser),
) -> list[IntegrationRead]:
    """Every integration with its state. Names of settings, never values; no
    call to the outside."""
    return await overview(session, user)


@router.post("/{key}/test", response_model=IntegrationTestResult)
async def test_integration(
    key: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_superuser),
) -> IntegrationTestResult:
    """Try `mail`, `paperless`, `cards` or `object_store` now, without sending
    or storing anything. At most one test of each a minute."""
    if key not in CHECKS:
        raise HTTPException(status_code=404, detail="There is no test for this integration")
    if api_missing(key):
        raise HTTPException(status_code=409, detail="NOT_SET_UP")
    wait = await claim_send_now(f"integration-test-{key}", user.id)
    if wait is not None:
        raise HTTPException(
            status_code=429, detail="TEST_TOO_SOON", headers={"Retry-After": str(wait)}
        )
    # Ends the read transaction: the database connection must not be held
    # through the slow call below.
    await session.commit()
    error = await run_check(key)
    return IntegrationTestResult(ok=error is None, error=error)
