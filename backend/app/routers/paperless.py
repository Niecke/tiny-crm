"""Whether the hand-over to Paperless-ngx is set up (#481). The hand-over itself
is POST /documents/{id}/paperless, with the other routes of a document."""

from fastapi import APIRouter, Depends

from app.auth import current_active_user
from app.auth.users import User
from app.config import settings
from app.schemas.paperless import PaperlessStatus

router = APIRouter(prefix="/paperless", tags=["paperless"])


@router.get("/status", response_model=PaperlessStatus)
async def paperless_status(user: User = Depends(current_active_user)) -> PaperlessStatus:
    return PaperlessStatus(configured=not settings.missing_paperless_settings())
