import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import TypedDict

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.access_log import AccessLogMiddleware
from app.auth import fastapi_users
from app.body_limit import BodyLimitMiddleware
from app.config import Environment, settings
from app.db import get_session
from app.jobs import jobs_app
from app.letter_sender import seed_at_startup
from app.logging_config import configure_logging
from app.ratelimit import (
    InFlightCeilingMiddleware,
    RequestCeilingMiddleware,
    count_failed_logins,
)
from app.ratelimit_store import shared_store
from app.routers import (
    admin_card_limits,
    admin_company,
    admin_integrations,
    admin_jobs,
    agent,
    api_tokens,
    auth,
    briefing,
    business_cards,
    calendar,
    calendar_feed,
    captures,
    contacts,
    deals,
    documents,
    google,
    history,
    inbound_mail,
    interactions,
    keep_in_touch,
    leads,
    letter_sender,
    letters,
    mail_inbox,
    metrics,
    organizations,
    paperless,
    profiles,
    projects,
    proposals,
    research,
    retention,
    search,
    sequences,
    tags,
    tasks,
    users,
    watches,
)
from app.schemas.user import UserRead
from app.storage import check_storage
from app.version import APP_VERSION, BUILD_TIMESTAMP, GIT_COMMIT

# Configure JSON logging before anything emits records (and after uvicorn applies
# its own defaults, since uvicorn imports this module on startup).
configure_logging()

logger = logging.getLogger(__name__)


class InsecureConfigurationError(RuntimeError):
    """Raised at startup when a production instance still runs on dev defaults."""


def check_secure_defaults() -> None:
    """Warn about unsafe built-in defaults; refuse to start on them in production.

    Raising here aborts uvicorn's startup, which exits with code 3 — so a
    misconfigured production container fails immediately and visibly instead of
    serving traffic with a known secret or a wildcard CORS policy.
    """
    problems = settings.insecure_defaults()
    if not problems:
        return

    if settings.environment is Environment.production:
        for problem in problems:
            logger.error("Insecure configuration: %s", problem)
        raise InsecureConfigurationError(
            f"Refusing to start with ENVIRONMENT=production and "
            f"{len(problems)} insecure default(s); see the errors above."
        )

    for problem in problems:
        logger.warning("Insecure default (allowed outside production): %s", problem)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Runs some checks when booting the application"""
    check_secure_defaults()
    await check_storage()
    await seed_at_startup()
    # The job queue's own connections (app/jobs/). The API only defers; the
    # work is done by the worker, `python -m app.worker`.
    # The rate-limit counters (app/ratelimit_store.py). Not part of /health: a
    # Redis outage must not take the pods out of the Service.
    async with shared_store(), jobs_app.open_async():
        yield


class ApiDocsUrls(TypedDict):
    docs_url: str | None
    redoc_url: str | None
    openapi_url: str | None


def api_docs_urls(environment: Environment) -> ApiDocsUrls:
    """Where FastAPI serves the interactive docs and the OpenAPI schema.

    Production serves none of them: every endpoint is authenticated anyway, but
    nobody besides the operator needs the full API surface, so there is no reason
    to hand it out unauthenticated. Development keeps them. app.openapi() still
    builds the schema either way, so scripts/export_openapi.py is unaffected.
    """
    if environment is Environment.production:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}


# FastAPI() creates the ASGI app. title/version show up in auto-generated docs at /docs
# (served outside production only, see api_docs_urls()).
app = FastAPI(
    title="tinyCRM",
    version="0.1.0",
    lifespan=lifespan,
    **api_docs_urls(settings.environment),
)

# Refuses an oversized request body (app/body_limit.py). Added first, so it is
# the innermost layer: CORS, the login throttle and the access log all see its 413.
app.add_middleware(BodyLimitMiddleware)

# The ceiling over all requests. Outside the body limit, so that a refused body
# counts too; inside CORS and the access log, which its 429 passes through, and
# preflights are not counted.
app.add_middleware(RequestCeilingMiddleware)

# CORS lets the browser-hosted frontend call this API.
# allow_origins=["*"] during local dev; set CORS_ORIGINS env var in prod.
# No allow_credentials, on purpose: the refresh cookie is for the app's own
# origin (production serves this API under it, `npm run dev` proxies to it), and
# no other origin may make a browser send it and read the answer.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Caps one client's unfinished requests, so it cannot use up uvicorn's
# connection limit. Outside the ceiling, so its closing of a connection with an
# unsent body covers that 429 too, and outside CORS, which answers a preflight
# itself and would leave it uncounted. So its 429 carries no CORS headers.
app.add_middleware(InFlightCeilingMiddleware)

# Records failed logins for the throttle below. Registered as middleware rather
# than a dependency because only the response reveals whether the credentials
# were accepted.
app.middleware("http")(count_failed_logins)

# One access line per request, with its duration and user agent; uvicorn's own
# is switched off (app/access_log.py). Added last so it is the outermost layer
# and the time includes CORS and the throttle above.
app.add_middleware(AccessLogMiddleware)


@app.exception_handler(StaleDataError)
async def stale_write(request: Request, exc: StaleDataError) -> JSONResponse:
    """Two saves of the same record raced, and this one lost (#142).

    Both loaded the same version; the other committed first, so this UPDATE
    matched no row. The same 409 check_version gives a stale form, reached by a
    narrower window: nothing was written, and reloading shows what won.
    """
    return JSONResponse(
        status_code=409,
        content={
            "detail": "This record was changed elsewhere at the same time — reload and try again"
        },
    )


app.include_router(contacts.router)
app.include_router(captures.router)
app.include_router(leads.router)
app.include_router(proposals.router)
app.include_router(retention.router)
app.include_router(research.router)
app.include_router(business_cards.router)
app.include_router(google.router)
app.include_router(organizations.router)
app.include_router(deals.router)
app.include_router(letters.router)
app.include_router(sequences.router)
app.include_router(tasks.router)
app.include_router(documents.router)
app.include_router(paperless.router)
app.include_router(projects.router)
app.include_router(interactions.router)
app.include_router(watches.router)
app.include_router(profiles.router)
app.include_router(history.router)
app.include_router(search.router)
app.include_router(briefing.router)
app.include_router(keep_in_touch.router)
app.include_router(metrics.router)
app.include_router(admin_jobs.router)
app.include_router(admin_integrations.router)
app.include_router(admin_company.router)
app.include_router(admin_card_limits.router)
app.include_router(tags.router)
# /auth/jwt/login, /refresh and /logout. The throttle covers logout as well as
# login. That is deliberate: both are the credential surface, and the budget is
# generous enough that no real session hits it.
app.include_router(auth.router)
# /auth/forgot-password + /auth/reset-password. forgot-password answers 202 whether
# or not the address exists, so it does not reveal which accounts do.
app.include_router(
    fastapi_users.get_reset_password_router(),
    prefix="/auth",
    tags=["auth"],
)
# /auth/request-verify-token + /auth/verify
app.include_router(
    fastapi_users.get_verify_router(UserRead),
    prefix="/auth",
    tags=["auth"],
)
# GET /users/me and POST /users/me/password. Not fastapi-users' users router: its
# PATCH /users/me set a new password without the old one and changed the email
# address — which, with password reset, redirected every reset link (#150).
app.include_router(users.router)
app.include_router(api_tokens.router)
app.include_router(calendar_feed.router)
app.include_router(letter_sender.router)
app.include_router(mail_inbox.router)
app.include_router(agent.router)
# GET /calendar/{token}.ics: the feed token in the path is its only credential.
app.include_router(calendar.router)
# POST /inbound-mail/brevo: Brevo's webhook, with its own bearer token.
app.include_router(inbound_mail.router)


@app.get(
    "/version",
    responses={
        200: {
            "content": {
                "application/json": {
                    "example": {
                        "version": "94170aa",
                        "app_version": "v0.1.0-94170aa",
                        "build_timestamp": "2026-07-04T19:33:00Z",
                    }
                }
            }
        }
    },
)
async def version() -> dict[str, str]:
    """Returns the running build's git commit, product version and image build timestamp."""
    return {
        "version": GIT_COMMIT,
        "app_version": APP_VERSION,
        "build_timestamp": BUILD_TIMESTAMP,
    }


@app.get(
    "/health",
    responses={
        200: {
            "content": {
                "application/json": {
                    "example": {
                        "status": "ok",
                        "db": "ok",
                        "timestamp": "2026-05-06 15:17:50.366912",
                    }
                }
            }
        },
        503: {
            "content": {
                "application/json": {
                    "example": {
                        "status": "degraded",
                        "db": "error",
                        "timestamp": "2026-05-06 15:17:50.366912",
                    }
                }
            }
        },
    },
)
async def health(
    response: Response,
    # Depends() injects get_session — FastAPI opens a session, passes it here, closes it after
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """
    Returns service status including database connectivity.

    Returns 503 when the database is unreachable.
    Suitable for load balancer health checks.
    """
    ts = str(datetime.now())
    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    if not db_ok:
        # Response parameter lets us set the status code without abandoning normal return flow
        response.status_code = 503

    return {
        "status": "ok" if db_ok else "degraded",
        "db": "ok" if db_ok else "error",
        "timestamp": ts,
    }
