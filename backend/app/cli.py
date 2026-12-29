"""Operator commands. There is no signup route; accounts come from here.

    python -m app.cli create-user you@example.com --name "You"
    python -m app.cli create-user you@example.com --set-password   # no mail
    printf '%s\n' "$PW" | python -m app.cli create-user you@example.com --set-password
    python -m app.cli invite you@example.com                       # send again
    python -m app.cli unlock you@example.com                       # end a login lock
    python -m app.cli disable-mfa you@example.com                  # lost authenticator
    python -m app.cli ping-worker                                  # is the worker running?
    python -m app.cli google-sync                                  # Google Contacts and Gmail
    python -m app.cli import-leads you@example.com lead-gen.db     # dry run
    python -m app.cli import-leads you@example.com - --apply < lead-gen.db
    python -m app.cli redact-lead-reports you@example.com          # dry run
    python -m app.cli link-leads you@example.com                   # dry run
    python -m app.cli link-leads you@example.com --apply
    python -m app.cli retention-report                             # dry run
    python -m app.cli retention-report --as-of 2029-01-01
    python -m app.cli import-letters you@example.com briefe/*.md   # dry run
    tar -C briefe -c . | python -m app.cli import-letters you@example.com - --apply

Run from the backend directory (/app in the image), so `app` is importable.
Reads the same environment as the API: DATABASE_URL, and for mail
BREVO_API_KEY, MAIL_FROM_ADDRESS and APP_URL.

Accounts go through UserManager rather than straight into the table, so the
password rule applies and the invite is the same token the reset flow redeems.
"""

from __future__ import annotations

import asyncio
import secrets
import shutil
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from datetime import time as daytime
from pathlib import Path
from typing import Annotated

import typer
from fastapi_users.db import SQLAlchemyUserDatabase
from fastapi_users.exceptions import InvalidPasswordException, UserAlreadyExists
from procrastinate.jobs import Status
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select

# The whole model registry, not just User: SQLAlchemy configures mappers against
# all of it on first query, and a relationship naming an unimported model fails.
import app.models  # noqa: F401
from app.auth import mfa
from app.auth.throttle import clear_login, clear_reset_mail
from app.auth.users import User, UserManager
from app.config import settings
from app.db import _session_factory
from app.gmail_client import http_gmail_client
from app.gmail_sync import sync_all_mail
from app.google_client import http_client
from app.google_sync import sync_all
from app.importers.lead_database import LeadDatabaseError, import_leads, read_leads
from app.importers.letters import (
    LetterImportError,
    LetterSource,
    import_letters,
    read_files,
    read_tar,
)
from app.jobs import jobs_app, ping
from app.lead_linking import link_existing
from app.lead_privacy import redact_lead_reports
from app.leads import purge_expired
from app.logging_config import configure_logging
from app.mail import MailDeliveryError, get_mail_sender
from app.ratelimit_store import redis_only_store
from app.retention import Party, plan_erasure, refresh_marks
from app.schemas.user import UserCreate

cli = typer.Typer(no_args_is_help=True, add_completion=False, help="tinyCRM operator commands.")


def _fail(message: str) -> typer.Exit:
    typer.echo(f"Error: {message}", err=True)
    return typer.Exit(code=1)


@asynccontextmanager
async def _user_manager() -> AsyncIterator[UserManager]:
    async with _session_factory() as session:
        yield UserManager(SQLAlchemyUserDatabase(session, User), get_mail_sender())


async def _create_user(email: str, name: str | None, superuser: bool, password: str | None) -> None:
    async with _user_manager() as manager:
        if password is None and manager.mail_sender is None:
            # Checked before creating anything: an account nobody can sign in
            # to is worse than no account.
            missing = ", ".join(settings.missing_mail_settings())
            raise _fail(f"mail is not configured ({missing}); set it or use --set-password")
        try:
            user_create = UserCreate(
                email=email,
                # Invited accounts get a password nobody knows; the invite
                # link replaces it.
                password=password or secrets.token_urlsafe(32),
                name=name,
                is_superuser=superuser,
            )
        except ValidationError as exc:
            raise _fail(f"invalid input: {exc.errors()[0]['msg']}") from None
        try:
            user = await manager.create(user_create)
        except UserAlreadyExists:
            raise _fail(f"a user with the address {email} already exists") from None
        except InvalidPasswordException as exc:
            raise _fail(str(exc.reason)) from None
        typer.echo(f"Created user {user.email} ({user.id}).")

        if password is not None:
            return
        try:
            await manager.send_invite(user)
        except MailDeliveryError as exc:
            raise _fail(
                f"the account exists, but the invite was not sent: {exc}\n"
                f"Retry with: python -m app.cli invite {email}"
            ) from None
        typer.echo(f"Invite sent to {user.email}.")


async def _invite(email: str) -> None:
    async with _user_manager() as manager:
        user = await manager.user_db.get_by_email(email)
        if user is None:
            raise _fail(f"no user with the address {email}")
        if not user.is_active:
            raise _fail(f"{email} is deactivated")
        try:
            await manager.send_invite(user)
        except MailDeliveryError as exc:
            raise _fail(f"invite not sent: {exc}") from None
        typer.echo(f"Invite sent to {user.email}.")


async def _unlock(email: str) -> None:
    # The locks live in Redis. Clearing this process's own memory would report
    # success and unlock nothing, so there is no fallback here.
    if not settings.redis_url:
        raise _fail("REDIS_URL is not set, so there is nothing this command can reach to unlock")
    try:
        async with redis_only_store(settings.redis_url):
            login = await clear_login(email)
            reset_mail = await clear_reset_mail(email)
    except (RedisError, OSError, ValueError) as exc:
        raise _fail(f"could not reach Redis, nothing was unlocked: {exc}") from None
    if login or reset_mail:
        typer.echo(f"Cleared the login backoff and reset-mail cooldown of {email}.")
    else:
        typer.echo(f"Nothing to clear for {email}.")


async def _disable_mfa(email: str) -> None:
    async with _user_manager() as manager:
        user = await manager.user_db.get_by_email(email)
        if user is None:
            raise _fail(f"no user with the address {email}")
        if await mfa.disable(manager.db, user.id):
            typer.echo(f"Two-factor sign-in turned off for {user.email}.")
        else:
            typer.echo(f"{user.email} has no two-factor sign-in to turn off.")


async def _import_leads(email: str, path: Path, apply: bool) -> None:
    # The file is read before the database is touched: a bad file writes nothing.
    try:
        leads = read_leads(path)
    except LeadDatabaseError as exc:
        raise _fail(str(exc)) from None
    async with _user_manager() as manager:
        user = await manager.user_db.get_by_email(email)
        if user is None:
            raise _fail(f"no user with the address {email}")
        report = await import_leads(manager.db, user.id, leads, apply=apply)
    for line in report.lines(apply=apply):
        typer.echo(line)


async def _import_letters(email: str, source: LetterSource, apply: bool) -> None:
    async with _user_manager() as manager:
        user = await manager.user_db.get_by_email(email)
        if user is None:
            raise _fail(f"no user with the address {email}")
        report = await import_letters(manager.db, user.id, source, apply=apply)
    for line in report.lines(apply=apply):
        typer.echo(line)


async def _redact_lead_reports(email: str, apply: bool) -> None:
    async with _user_manager() as manager:
        user = await manager.user_db.get_by_email(email)
        if user is None:
            raise _fail(f"no user with the address {email}")
        report = await redact_lead_reports(manager.db, user.id, apply=apply)
    for line in report.lines(apply=apply):
        typer.echo(line)


async def _link_leads(email: str, apply: bool) -> None:
    async with _user_manager() as manager:
        user = await manager.user_db.get_by_email(email)
        if user is None:
            raise _fail(f"no user with the address {email}")
        report = await link_existing(manager.db, user.id, apply=apply)
    for line in report.lines(apply=apply):
        typer.echo(line)


def _listed(label: str, parties: list[Party]) -> str:
    ids = ", ".join(f"{kind} {party_id}" for kind, party_id in parties)
    return f"  {label}: {len(parties)}" + (f" ({ids})" if ids else "")


async def _retention_report(now: datetime) -> list[str]:
    """What the nightly run at `now` would do. Run against the database in one
    transaction that is rolled back: nothing is written, no file is touched."""
    lines: list[str] = []
    async with _session_factory() as session:
        user_ids = sorted(user.id for user in await session.scalars(select(User)))
        changes = {u: await refresh_marks(session, u, now) for u in user_ids}
        plans = {
            u: await plan_erasure(session, u, c.added + c.marked + c.approved)
            for u, c in changes.items()
        }
        purged = await purge_expired(session, now)
        await session.rollback()
    for user_id in user_ids:
        change = changes[user_id]
        lines.append(f"User {user_id}")
        lines.append(_listed("would mark", change.added))
        lines.append(_listed("would unmark", change.removed))
        lines.append(_listed("already marked", change.marked))
        lines.append(_listed("approved", change.approved))
        for (kind, party_id), plan in plans[user_id].items():
            lines.append(f"  approving {kind} {party_id} would delete or mask:")
            for record, ids in plan.ids().items():
                if ids:
                    verb = "mask" if record == "deals" else "delete"
                    listed = ", ".join(str(i) for i in ids)
                    lines.append(f"    {verb} {len(ids)} {record}: {listed}")
        for record, per_user in (
            ("lead candidate(s)", purged.candidate_ids),
            ("decided lead proposal(s)", purged.proposal_ids),
            ("expired block(s)", purged.block_ids),
        ):
            ids = per_user.get(user_id, [])
            listed = f" ({', '.join(str(i) for i in ids)})" if ids else ""
            lines.append(f"  nightly job would delete {len(ids)} {record}{listed}")
    return lines


async def _print_retention_report(now: datetime) -> None:
    for line in await _retention_report(now):
        typer.echo(line)


async def _ping_worker(queues: list[str], timeout: float) -> None:
    async with jobs_app.open_async():
        started = time.monotonic()
        waiting = {
            queue: await ping.configure(queue=queue).defer_async()
            for queue in dict.fromkeys(queues)
        }
        while waiting:
            for queue, job_id in list(waiting.items()):
                status = await jobs_app.job_manager.get_job_status_async(job_id)
                if status is Status.SUCCEEDED:
                    del waiting[queue]
                    typer.echo(f"{queue}: answered after {time.monotonic() - started:.1f}s.")
                elif status not in (Status.TODO, Status.DOING):
                    raise _fail(f"{queue}: the ping job ended as {status.value}")
            if waiting and time.monotonic() - started > timeout:
                # The jobs stay queued and run when a worker comes up; they
                # do nothing, so there is no reason to cancel them.
                raise _fail(
                    f"no worker took a job from {', '.join(waiting)} within {timeout:g}s — "
                    "is `python -m app.worker` running, and does WORKER_POOLS list the queue?"
                )
            await asyncio.sleep(0.2)


async def _google_sync() -> None:
    client = http_client()
    if client is None:
        missing = ", ".join(settings.missing_google_settings())
        raise _fail(f"Google Contacts sync is not configured ({missing})")
    gmail = http_gmail_client()
    try:
        synced, failed = await sync_all(_session_factory, client)
        typer.echo(f"Google Contacts: {synced} account(s) synced, {failed} failed.")
        # Whatever the contacts did: one failing does not hold up the other.
        read, unread = await sync_all_mail(_session_factory, client, gmail)
        typer.echo(f"Gmail: {read} account(s) read, {unread} failed.")
    finally:
        await gmail.aclose()
        await client.aclose()
    if failed or unread:
        # The reasons are in the log above and on each account page.
        raise typer.Exit(code=1)


@cli.command("create-user")
def create_user(
    email: str,
    name: Annotated[
        str | None, typer.Option(help="Display name, used in the mail greeting.")
    ] = None,
    superuser: Annotated[bool, typer.Option(help="Mark the account as superuser.")] = False,
    set_password: Annotated[
        bool,
        typer.Option(
            "--set-password",
            help="Set the password instead of mailing an invite: prompted for on a "
            "terminal, read as one line from stdin otherwise. For a first account "
            "before mail is set up, local development and ci/smoke.sh.",
        ),
    ] = False,
) -> None:
    """Create an account and mail it a link to choose its password."""
    password: str | None = None
    if set_password:
        if sys.stdin.isatty():
            password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
        else:
            # Never an argument: argv shows up in `ps` and in shell history.
            password = sys.stdin.readline().rstrip("\r\n")
    asyncio.run(_create_user(email, name, superuser, password))


@cli.command()
def invite(email: str) -> None:
    """Mail an existing account a fresh set-your-password link.

    For an invite that expired or never arrived. Links sent earlier stay valid
    until they expire or one of them is used.
    """
    asyncio.run(_invite(email))


@cli.command()
def unlock(email: str) -> None:
    """End the failed-login backoff and the reset-mail cooldown of an address.

    For an operator locked out of their own account by someone guessing at it.
    The address need not have an account: failures are counted per address.
    """
    asyncio.run(_unlock(email))


@cli.command("disable-mfa")
def disable_mfa(email: str) -> None:
    """Turn off two-factor sign-in for an account, dropping its recovery codes.

    For someone who lost both the authenticator and the recovery codes. Their
    password still applies; they can set MFA up again from the account page.
    """
    asyncio.run(_disable_mfa(email))


@cli.command("import-leads")
def import_leads_command(
    email: str,
    path: Annotated[
        str, typer.Argument(help="The lead-gen SQLite file, or - to read it from stdin.")
    ],
    apply: Annotated[
        bool, typer.Option("--apply", help="Write. Without it: a dry run that only reports.")
    ] = False,
) -> None:
    """Import the lead-gen database into this account's lead candidates.

    Run it twice: without --apply to read the report, then with. Safe to repeat:
    companies are found again by Firmenbuch number or name, only their status
    goes up, and do-not-contact companies also land on the block list. Take a
    snapshot of a live file first (sqlite3 db "VACUUM INTO 'snapshot.db'").
    """
    if path != "-":
        asyncio.run(_import_leads(email, Path(path), apply))
        return
    # The admin pod has stdin but not the operator's files.
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / "lead-gen.db"
        with copy.open("wb") as out:
            shutil.copyfileobj(sys.stdin.buffer, out)
        asyncio.run(_import_leads(email, copy, apply))


@cli.command("import-letters")
def import_letters_command(
    email: str,
    paths: Annotated[
        list[str],
        typer.Argument(
            help="Letter files (Markdown), or a single - to read a tar archive from stdin."
        ),
    ],
    apply: Annotated[
        bool, typer.Option("--apply", help="Write. Without it: a dry run that only reports.")
    ] = False,
) -> None:
    """Import letters that were already sent as read-only letters on their deals.

    Every file counts as sent, so pass only letters that went out. A letter goes
    to the deal of the organization named in it; one without a single matching
    organization or without a deal is listed and left out. No organization, deal
    or interaction is created or changed. Run without --apply first and read the
    report; repeating the import inserts nothing twice.
    """
    try:
        source = (
            read_tar(sys.stdin.buffer) if paths == ["-"] else read_files([Path(p) for p in paths])
        )
    except LetterImportError as exc:
        raise _fail(str(exc)) from None
    asyncio.run(_import_letters(email, source, apply))


@cli.command("redact-lead-reports")
def redact_lead_reports_command(
    email: str,
    apply: Annotated[
        bool, typer.Option("--apply", help="Write. Without it: a dry run that only reports.")
    ] = False,
) -> None:
    """Strip names of people from this account's stored lead reports.

    A lead candidate is a company; its report must not name the people behind
    it until a letter has informed them (GDPR.md). The import already does this
    for new rows. Run without --apply first and read what would change: the
    filter keys on titles and roles, so it is not exhaustive.
    """
    asyncio.run(_redact_lead_reports(email, apply))


@cli.command("link-leads")
def link_leads_command(
    email: str,
    apply: Annotated[
        bool, typer.Option("--apply", help="Write. Without it: a dry run that only reports.")
    ] = False,
) -> None:
    """Link lead candidates to the organizations they already are.

    A candidate is linked when exactly one live organization matches it by
    Firmenbuch number, name or domain. Ambiguous and refused ones are listed
    with their reason and left alone, and so is every candidate whose
    organization another candidate is linked to. A linked `checked` candidate
    whose organization was written to becomes `contacted`. Run without --apply
    first and read the "by domain" lines: a shared domain can match wrongly.
    There is no unlink.
    """
    asyncio.run(_link_leads(email, apply))


@cli.command("retention-report")
def retention_report_command(
    as_of: Annotated[
        datetime | None,
        typer.Option(formats=["%Y-%m-%d"], help="Report for this day instead of now."),
    ] = None,
) -> None:
    """List what the next nightly run would mark for deletion, what approving
    would remove, and what the run would delete itself. Ids and counts only.

    A dry run: it writes nothing. Deletions are approved in the app.
    """
    # The time of day the nightly job runs.
    now = datetime.combine(as_of.date(), daytime(3, 37), UTC) if as_of else datetime.now(UTC)
    asyncio.run(_print_retention_report(now))


@cli.command("ping-worker")
def ping_worker(
    queue: Annotated[
        list[str] | None,
        typer.Option(help="Queue to ping; repeat for several. Default: every queue in a pool."),
    ] = None,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for the answers.")] = 30,
) -> None:
    """Check that the background worker is taking jobs.

    Queues a job that does nothing on each queue and waits for it to be done:
    proof of the queue's schema, of a running worker and of a pool serving that
    queue. An answer well under five seconds also means the worker heard about
    the job (LISTEN/NOTIFY) instead of finding it on its next poll.

    The queues come from this process's WORKER_POOLS, which is the worker's
    only if both read the same environment — name them with --queue otherwise.
    """
    queues = queue or [name for pool in settings.worker_pools for name in pool.queues]
    asyncio.run(_ping_worker(queues, timeout))


@cli.command("google-sync")
def google_sync() -> None:
    """Sync contacts, then read mail, for every account that turned them on.

    What the CronJob runs: the contacts of every connected Google account whose
    first dry run was confirmed, and the Gmail of everyone who turned mail
    reading on. Exits non-zero when any account failed, so a broken sync shows
    up as a failed Job instead of as contacts quietly drifting apart; the reason
    is in the log and on the owner's account page.
    """
    asyncio.run(_google_sync())


if __name__ == "__main__":
    configure_logging()
    cli()
