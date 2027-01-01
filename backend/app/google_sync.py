"""Two-way sync between a user's CRM contacts and their Google Contacts (#232).

One function, `sync_user`, used by the "Sync now" button (POST /google/sync),
the CronJob (`python -m app.cli google-sync`) and the dry run alike.

**What goes where.** Every live CRM contact is pushed to Google and gets the
sync label there (GOOGLE_SYNC_LABEL, `tinyCRM`). Only Google contacts carrying
that label are read back; the rest of the phone's address book is never
imported. The mapping is app/google_mapping.py.

**One run**, under a per-user advisory lock, so the CronJob and the button
never overlap (a second caller gets SyncBusy, a 409):

1. Trade the refresh token for an access token. `invalid_grant` stops the run
   and shows on the account page: only a reconnect fixes it.
2. Pull: what changed since the last sync token, or every contact when there
   is no token, it expired, or there are unlinked CRM contacts to place —
   those are matched against the whole address book before anything is
   created, so a number already on the phone is linked, not duplicated.
3. A linked contact deleted in Google or stripped of the label is unlinked and
   tagged `google-deleted` in the CRM, never deleted. While it carries the tag
   it is not pushed; once the tag is removed it is matched or created anew.
   A Google contact that gets the label back is matched (email, then phone)
   to its tagged CRM contact and relinked, and the tag comes off.
4. Three-way merge per linked pair against the link's snapshot. A field
   changed on one side goes to the other; changed on both, the newer side
   wins and the conflict is counted and logged — contact id and field name,
   never a value.
5. Unlinked contacts: matched by email, then by normalised phone number.
   Unique matches are linked (and labelled in Google), ambiguous ones are left
   alone and reported, the rest are created on the other side.
6. Push the updates (with the etag; a contact that changed meanwhile is read
   again and retried once) and delete in Google what was erased in the CRM.
7. Store the new sync token.

**The first run** needs consent: until the owner has confirmed a dry run
(`matching_confirmed_at`), only dry runs are allowed. A dry run does steps 1–5
in memory and writes nothing, in either place.

**Failure is loud.** The reason goes to `last_error` (shown on the account
page) and the exception propagates, so the CronJob's run fails. Work already
done in Google is kept in the database, so a retry does not create it twice;
the sync token is only stored after a complete run.
"""

from __future__ import annotations

import logging
import secrets
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi_users.jwt import decode_jwt, generate_jwt
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.archive import live
from app.audit import record_update, snapshot
from app.auth.users import User
from app.config import settings
from app.db import try_one_at_a_time
from app.google_client import (
    BATCH_LIMIT,
    GMAIL_SCOPE,
    GMAIL_SEND_SCOPE,
    EtagMismatch,
    GoogleAuthError,
    GoogleError,
    PeopleClient,
    SyncTokenExpired,
)
from app.google_mapping import (
    Fields,
    Person,
    apply_fields_to_person,
    contact_to_fields,
    in_group,
    is_deleted,
    merge,
    new_person,
    normalise_phone,
    person_to_fields,
    person_update_time,
    update_body,
)
from app.models.contact import Contact
from app.models.google import GoogleAccount, GoogleContactLink, GooglePendingDelete
from app.models.google_mail import GoogleMailSync
from app.models.organization import Organization
from app.schemas.google import (
    SyncAmbiguous,
    SyncContactRef,
    SyncGoogleRef,
    SyncMatch,
    SyncReport,
)

logger = logging.getLogger(__name__)

# The tag a CRM contact gets when its Google contact is deleted or unlabelled.
DELETED_TAG = "google-deleted"

# Set in a link's snapshot when a Google change was passed over because the
# CRM contact is archived: the pair is read from Google again once restored.
REREAD = "reread"

STATE_AUDIENCE = ["tinycrm:google-connect"]
# Long enough to pick an account and read the consent screen.
STATE_LIFETIME = timedelta(minutes=10)


class SyncBusy(Exception):
    """Another sync of this user's contacts is running."""


class NotConnected(Exception):
    """The user has no Google account connected."""


class NotConfirmed(Exception):
    """A real sync before the owner confirmed a dry run."""


# --- The refresh token at rest ------------------------------------------------


def _fernet() -> Fernet:
    # Read per call rather than at import: the tests set the key afterwards.
    key = settings.google_token_encryption_key
    assert key, "missing_google_settings() checks GOOGLE_TOKEN_ENCRYPTION_KEY"
    return Fernet(key.encode())


def seal(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def unseal(sealed: str) -> str | None:
    """The plain token; None if it was sealed under another key."""
    try:
        return _fernet().decrypt(sealed.encode()).decode()
    except InvalidToken:
        return None


# --- The OAuth state ------------------------------------------------------------


def new_nonce() -> str:
    """Ties a consent screen to the browser that asked for it (a cookie)."""
    return secrets.token_urlsafe(32)


def issue_state(user: User, nonce: str, *, mail: bool = False, send: bool = False) -> str:
    """The `state` for the consent screen: a short-lived JWT naming the user.

    The callback is reached by a plain browser redirect, without the bearer
    token, so this is what says whose account the grant belongs to. Its own
    audience, like the MFA challenge, so no other token passes for it. The
    nonce must match the cookie GET /google/connect set in the same browser,
    so a consent URL sent to someone else attaches nothing to the sender.
    `mail` records that mail reading was asked for, and `send` that sending
    was, so the callback knows.
    """
    return generate_jwt(
        {
            "sub": str(user.id),
            "nonce": nonce,
            "mail": mail,
            "send": send,
            "aud": STATE_AUDIENCE,
        },
        settings.jwt_secret,
        int(STATE_LIFETIME.total_seconds()),
    )


def read_state(state: str, nonce: str | None) -> tuple[UUID, bool, bool] | None:
    """Whose grant this is and whether mail reading and sending were asked for;
    None if the state is bad or another browser's."""
    try:
        claims = decode_jwt(state, settings.jwt_secret, STATE_AUDIENCE)
        user_id = UUID(claims["sub"])
        expected = claims["nonce"]
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        return None
    if not nonce or not isinstance(expected, str):
        return None
    if not secrets.compare_digest(expected.encode(), nonce.encode()):
        return None
    return user_id, claims.get("mail") is True, claims.get("send") is True


# --- Connect and disconnect -----------------------------------------------------

ConnectOutcome = Literal["connected", "mail_denied", "send_denied", "other_account"]


async def queue_google_deletes(
    session: AsyncSession, user_id: UUID, contact_ids: list[UUID]
) -> None:
    """These contacts are about to be erased: their links go with them, and the
    Google contacts on the next sync. The caller commits."""
    links = await session.scalars(
        select(GoogleContactLink).where(
            GoogleContactLink.user_id == user_id, GoogleContactLink.contact_id.in_(contact_ids)
        )
    )
    for link in links:
        session.add(
            GooglePendingDelete(
                user_id=user_id,
                account_email=link.account_email,
                resource_name=link.resource_name,
            )
        )


async def connect(
    session: AsyncSession,
    user_id: UUID,
    client: PeopleClient,
    code: str,
    *,
    mail: bool = False,
    send: bool = False,
) -> ConnectOutcome:
    """Store the grant from the consent screen and find or create the label.

    Reconnecting the account the links were made with keeps them, so nothing
    is duplicated. Another Google account starts from scratch: its contacts
    are not the ones linked, and its first sync needs a dry run of its own.

    With `mail` asked for and granted, mail reading is on afterwards; a grant
    without it turns reading off. "mail_denied" if it was asked for and not
    granted.

    With `send` asked for and granted, sending is on afterwards; a grant
    without it turns sending off, and one that merely still carries it changes
    nothing. "send_denied" if it was asked for and not granted.

    Asking for `mail` or `send` never changes which account is connected: a
    grant for another one stores nothing ("other_account"). It is not revoked
    either, as that would end the same Google account's grant for another
    tinyCRM user.
    """
    granted = await client.exchange_code(code)
    if mail or send:
        current = await session.scalar(
            select(GoogleAccount.email).where(GoogleAccount.user_id == user_id)
        )
        if current is not None and current != granted.email:
            return "other_account"
    label = await client.find_or_create_group(granted.access_token, settings.google_sync_label)

    for model in (GoogleContactLink, GooglePendingDelete):
        await session.execute(
            delete(model).where(model.user_id == user_id, model.account_email != granted.email)
        )
    account = await session.scalar(select(GoogleAccount).where(GoogleAccount.user_id == user_id))
    if account is not None and account.email != granted.email:
        await session.delete(account)
        await session.flush()
        account = None
    if account is None:
        account = GoogleAccount(user_id=user_id, email=granted.email)
        session.add(account)
    account.refresh_token_sealed = seal(granted.refresh_token)
    account.label_resource_name = label
    account.last_error = None
    account.last_failed_at = None
    granted_send = GMAIL_SEND_SCOPE in granted.scopes
    if not granted_send:
        account.mail_sending = False
    elif send:
        account.mail_sending = True
    await session.flush()

    granted_mail = GMAIL_SCOPE in granted.scopes
    reading = await session.get(GoogleMailSync, user_id)
    if not granted_mail:
        if reading is not None:
            await session.delete(reading)
    elif mail:
        if reading is None:
            session.add(GoogleMailSync(user_id=user_id, account_id=account.id))
        else:
            reading.last_error = None
            reading.last_failed_at = None
    await session.commit()
    if mail and not granted_mail:
        return "mail_denied"
    return "send_denied" if send and not granted_send else "connected"


async def disconnect(session: AsyncSession, user_id: UUID, client: PeopleClient | None) -> bool:
    """Revoke the grant and forget it. False if nothing was connected.

    The links stay, for a reconnect to the same account. A revoke Google
    refuses does not keep the account connected here: the token is gone from
    this side either way, and the Google account page can revoke it too.
    """
    account = await session.scalar(select(GoogleAccount).where(GoogleAccount.user_id == user_id))
    if account is None:
        return False
    token = unseal(account.refresh_token_sealed)
    if token is not None and client is not None:
        try:
            await client.revoke(token)
        except GoogleError as exc:
            logger.warning("Google refused to revoke the token of user %s: %s", user_id, exc)
    await session.delete(account)
    await session.commit()
    return True


# --- Matching -----------------------------------------------------------------


MatchedOn = Literal["email", "phone"]
Pair = tuple[Contact, Person, MatchedOn]


@dataclass
class Matching:
    pairs: list[Pair] = field(default_factory=list)
    ambiguous: list[tuple[Contact, list[Person]]] = field(default_factory=list)
    crm_only: list[Contact] = field(default_factory=list)
    google_only: list[Person] = field(default_factory=list)


def _emails(values: Iterable[str | None]) -> set[str]:
    return {v.strip().lower() for v in values if v and v.strip()}


def _phones(values: Iterable[str | None]) -> set[str]:
    return {p for p in (normalise_phone(v) for v in values) if p}


def _person_emails(person: Person) -> set[str]:
    return _emails(e.get("value") for e in person.get("emailAddresses") or [])


def _person_phones(person: Person) -> set[str]:
    return _phones(p.get("value") for p in person.get("phoneNumbers") or [])


def match(contacts: list[Contact], people: list[Person]) -> Matching:
    """Pair unlinked CRM contacts with unlinked Google contacts.

    By any shared email address first; a contact with no email match is tried
    by normalised phone number. A contact with several candidates, or whose
    one candidate another contact claims as well, is ambiguous: neither side
    of it is linked or created.
    """
    by_email: dict[str, list[Person]] = defaultdict(list)
    by_phone: dict[str, list[Person]] = defaultdict(list)
    for person in people:
        for email in _person_emails(person):
            by_email[email].append(person)
        for phone in _person_phones(person):
            by_phone[phone].append(person)

    def candidates(keys: set[str], index: dict[str, list[Person]]) -> dict[str, Person]:
        found: dict[str, Person] = {}
        for key in keys:
            for person in index.get(key, []):
                found[person["resourceName"]] = person
        return found

    result = Matching()
    claims: dict[str, list[tuple[Contact, MatchedOn]]] = defaultdict(list)
    tied_up: set[str] = set()
    for contact in contacts:
        found = candidates(_emails([contact.email, contact.email_secondary]), by_email)
        on: MatchedOn = "email"
        if not found:
            found = candidates(_phones([contact.phone, contact.phone_secondary]), by_phone)
            on = "phone"
        if not found:
            result.crm_only.append(contact)
        elif len(found) > 1:
            result.ambiguous.append((contact, list(found.values())))
            tied_up.update(found)
        else:
            [resource_name] = found
            claims[resource_name].append((contact, on))

    people_by_name = {person["resourceName"]: person for person in people}
    for resource_name, claimants in claims.items():
        person = people_by_name[resource_name]
        tied_up.add(resource_name)
        if len(claimants) == 1:
            contact, on = claimants[0]
            result.pairs.append((contact, person, on))
        else:
            result.ambiguous.extend((contact, [person]) for contact, _ in claimants)
    result.google_only = [p for p in people if p["resourceName"] not in tied_up]
    return result


# --- One run --------------------------------------------------------------------


def _contact_ref(contact: Contact) -> SyncContactRef:
    return SyncContactRef(id=contact.id, name=contact.name)


def _google_ref(person: Person) -> SyncGoogleRef:
    return SyncGoogleRef(
        resource_name=person["resourceName"], name=person_to_fields(person)["name"]
    )


def _name_for(fields: Fields) -> str:
    """A CRM contact needs a name; a phone contact may be just a number."""
    return fields["name"] or fields["email"] or fields["phone"] or "Unnamed Google contact"


@dataclass
class _PendingPush:
    link: GoogleContactLink
    contact: Contact
    to_google: Fields
    person: Person


class _Run:
    """The state of one sync. `dry_run` gates every write, in both places."""

    def __init__(
        self,
        session: AsyncSession,
        user: User,
        account: GoogleAccount,
        client: PeopleClient,
        access: str,
        dry_run: bool,
    ) -> None:
        self.session = session
        self.user = user
        self.account = account
        self.client = client
        self.access = access
        self.dry_run = dry_run
        self.report = SyncReport(dry_run=dry_run)
        self.organizations: dict[str, Organization] = {}
        self.pushes: list[_PendingPush] = []

    @property
    def label(self) -> str:
        return self.account.label_resource_name

    async def run(self) -> None:
        contacts = list(
            await self.session.scalars(select(Contact).where(Contact.user_id == self.user.id))
        )
        by_id = {contact.id: contact for contact in contacts}
        links = {
            link.contact_id: link
            for link in await self.session.scalars(
                select(GoogleContactLink).where(GoogleContactLink.user_id == self.user.id)
            )
        }
        organizations = await self.session.scalars(
            select(Organization)
            .where(Organization.user_id == self.user.id, live(Organization))
            .order_by(Organization.created_at.desc())
        )
        # Oldest last, so it wins where two share a name.
        self.organizations = {org.name.strip().lower(): org for org in organizations}

        unlinked = [
            c
            for c in contacts
            if c.id not in links and c.archived_at is None and DELETED_TAG not in c.tags
        ]
        # Unlinked by Google, and live: a labelled Google contact that matches
        # one is relinked rather than imported a second time.
        tagged = [
            c
            for c in contacts
            if c.id not in links and c.archived_at is None and DELETED_TAG in c.tags
        ]
        people, full, next_sync_token = await self._pull(need_full=bool(unlinked))
        linked_names = {link.resource_name for link in links.values()}
        pending = list(
            await self.session.scalars(
                select(GooglePendingDelete).where(GooglePendingDelete.user_id == self.user.id)
            )
        )
        # Erased in the CRM and about to be deleted in Google: the pull may
        # still hold them, unlinked, but they are no new contact to import.
        deleting = {row.resource_name for row in pending}

        await self._process_deletes(pending)
        await self._merge_linked(links, by_id, people, full)

        candidates = [
            person
            for name, person in people.items()
            if name not in linked_names and name not in deleting and not is_deleted(person)
        ]
        await self._place_unlinked(match(unlinked, candidates), tagged)
        await self._push()

        if not self.dry_run:
            self.account.conflict_count += self.report.conflicts
            self.account.sync_token = next_sync_token

    async def _pull(self, need_full: bool) -> tuple[dict[str, Person], bool, str | None]:
        full = need_full or self.account.sync_token is None
        if not full:
            try:
                pulled = await self.client.list_connections(self.access, self.account.sync_token)
            except SyncTokenExpired:
                logger.info("Google sync token of user %s expired; reading in full", self.user.id)
                full = True
        if full:
            pulled = await self.client.list_connections(self.access, None)
        return {p["resourceName"]: p for p in pulled.people}, full, pulled.next_sync_token

    async def _process_deletes(self, pending: list[GooglePendingDelete]) -> None:
        self.report.deleted_in_google = len(pending)
        if self.dry_run:
            return
        for row in pending:
            await self.client.delete_contact(self.access, row.resource_name)
            await self.session.delete(row)
        await self.session.flush()

    async def _merge_linked(
        self,
        links: dict[UUID, GoogleContactLink],
        contacts: dict[UUID, Contact],
        people: dict[str, Person],
        full: bool,
    ) -> None:
        # An incremental pull only holds what changed in Google. A pair whose
        # CRM side changed needs the Google side read too: an update replaces
        # whole lists, so it has to start from what Google holds now.
        missing = [
            link.resource_name
            for contact_id, link in links.items()
            if link.resource_name not in people
            and not full
            and contacts[contact_id].archived_at is None
            and (
                contact_to_fields(contacts[contact_id]) != (link.snapshot or {}).get("crm")
                or (link.snapshot or {}).get(REREAD)
            )
        ]
        if missing:
            fetched = await self.client.get_people(self.access, missing)
            people = {**people, **{p["resourceName"]: p for p in fetched}}
            # What batchGet did not return is gone, as a full pull would show.
            gone = set(missing) - {p["resourceName"] for p in fetched}
        else:
            gone = set()

        for contact_id, link in links.items():
            contact = contacts[contact_id]
            person = people.get(link.resource_name)
            if person is None and not full and link.resource_name not in gone:
                continue  # unchanged on both sides
            if person is None or is_deleted(person) or not in_group(person, self.label):
                await self._unlink(link, contact)
                continue
            if contact.archived_at is not None:
                # Read-only until restored (app/archive.py); merged afterwards.
                # The sync token moves past this change, so mark the pair to
                # be read again from Google once the contact is live.
                if not self.dry_run and not (link.snapshot or {}).get(REREAD):
                    link.snapshot = {**(link.snapshot or {}), REREAD: True}
                continue
            self._merge_pair(link, contact, person, link.snapshot or None)

    async def _unlink(self, link: GoogleContactLink, contact: Contact) -> None:
        self.report.unlinked += 1
        if self.dry_run:
            return
        await self.session.delete(link)
        if DELETED_TAG in contact.tags:
            return
        if contact.archived_at is None:
            before = snapshot(contact)
            contact.tags = [*contact.tags, DELETED_TAG]
            record_update(self.session, self.user, contact, before)
        else:
            # Archived records are read-only to people, not to this
            # bookkeeping: without the tag, restoring it would push it to
            # Google again. No history entry, as for a record nobody edited.
            contact.tags = [*contact.tags, DELETED_TAG]

    def _merge_pair(
        self,
        link: GoogleContactLink,
        contact: Contact,
        person: Person,
        base: dict[str, Any] | None,
    ) -> None:
        google = person_to_fields(person)
        result = merge(
            base, contact_to_fields(contact), google, contact.updated_at, person_update_time(person)
        )
        for name in result.conflicts:
            logger.info(
                "Google sync conflict on contact %s, field %s: the newer side won",
                contact.id,
                name,
            )
        self.report.conflicts += len(result.conflicts)
        if result.to_crm:
            self.report.updated_in_crm += 1
            if not self.dry_run:
                self._apply_to_contact(contact, result.to_crm)
        if result.to_google:
            self.report.updated_in_google += 1
            self.pushes.append(_PendingPush(link, contact, result.to_google, person))
        elif not self.dry_run:
            self._settle(link, contact, person)

    def _apply_to_contact(self, contact: Contact, fields: Fields) -> None:
        before = snapshot(contact)
        self._set_fields(contact, fields)
        record_update(self.session, self.user, contact, before)

    def _set_fields(self, contact: Contact, fields: Fields) -> None:
        for name, value in fields.items():
            if name == "organization":
                if value is None:
                    contact.organization = None
                elif (organization := self.organizations.get(value.strip().lower())) is not None:
                    contact.organization = organization
                else:
                    # No company is created from a phone entry: it would be a
                    # record nobody filed. The contact keeps its own.
                    logger.info(
                        "Organization from Google matches none on file; contact %s keeps its own",
                        contact.id,
                    )
            elif name == "name":
                if value:
                    contact.name = value
            elif name == "birthday":
                contact.birthday = date.fromisoformat(value) if value else None
            else:
                setattr(contact, name, value)

    def _settle(self, link: GoogleContactLink, contact: Contact, person: Person) -> None:
        """Record both sides as they now stand: the base of the next merge."""
        state = {"crm": contact_to_fields(contact), "google": person_to_fields(person)}
        if link.snapshot != state or link.etag != person.get("etag"):
            link.snapshot = state
            link.etag = person.get("etag")
            link.synced_at = datetime.now(UTC)

    async def _place_unlinked(self, matching: Matching, tagged: list[Contact]) -> None:
        labelled = [p for p in matching.google_only if in_group(p, self.label)]
        # A Google contact labelled again after it was unlabelled (or deleted
        # and restored) finds its old CRM contact, which loses the tag.
        relabelled = match(tagged, labelled).pairs
        relinked = {p["resourceName"] for _, p, _ in relabelled}
        labelled = [p for p in labelled if p["resourceName"] not in relinked]

        self._report_preview(matching, relabelled, labelled)
        if self.dry_run:
            for contact, person, _ in [*matching.pairs, *relabelled]:
                self._merge_pair(_dry_link(contact, person), contact, person, None)
            return

        # Created in Google first, so the CRM never links to a contact that
        # does not exist. The label is set on creation and again explicitly.
        created = await self._create_in_google(matching.crm_only)
        pairs = await self._label_in_google(created, matching.pairs)
        self._link_pairs(pairs, relabelled)
        await self._create_in_crm(labelled)

    def _report_preview(
        self, matching: Matching, relabelled: list[Pair], labelled: list[Person]
    ) -> None:
        report = self.report
        report.matches = [
            SyncMatch(contact=_contact_ref(c), google=_google_ref(p), matched_on=on)
            for c, p, on in [*matching.pairs, *relabelled]
        ]
        report.ambiguous = [
            SyncAmbiguous(contact=_contact_ref(c), candidates=[_google_ref(p) for p in people])
            for c, people in matching.ambiguous
        ]
        report.create_in_google = [_contact_ref(c) for c in matching.crm_only]
        report.create_in_crm = [_google_ref(p) for p in labelled]

    async def _create_in_google(self, contacts: list[Contact]) -> list[str]:
        """Create these contacts in Google and return their resource names.

        Each batch is linked and committed as soon as Google answers: what
        Google holds is never forgotten, whatever fails after it.
        """
        created: list[Person] = []
        for chunk in _chunks(contacts, BATCH_LIMIT):
            bodies = [
                {
                    **new_person(contact_to_fields(c)),
                    "memberships": [
                        {"contactGroupMembership": {"contactGroupResourceName": self.label}}
                    ],
                }
                for c in chunk
            ]
            made = await self.client.create_contacts(self.access, bodies)
            if len(made) != len(chunk):
                raise GoogleError(
                    f"Google created {len(made)} of {len(chunk)} contacts in one batch; "
                    "the next sync matches what it holds"
                )
            for contact, person in zip(chunk, made, strict=True):
                link = self._new_link(contact, person["resourceName"])
                self._settle(link, contact, person)
            created.extend(made)
            await self._checkpoint()
        return [p["resourceName"] for p in created]

    async def _label_in_google(self, created: list[str], pairs: list[Pair]) -> list[Pair]:
        """Put the label on what was created and matched; return the pairs to link."""
        unlabelled = [p["resourceName"] for _, p, _ in pairs if not in_group(p, self.label)]
        if created or unlabelled:
            await self.client.add_to_group(self.access, self.label, created + unlabelled)
        if unlabelled:
            # Joining the label gave them new etags; an update needs those.
            fresh = {
                p["resourceName"]: p for p in await self.client.get_people(self.access, unlabelled)
            }
            pairs = [(c, fresh.get(p["resourceName"], p), on) for c, p, on in pairs]
        return pairs

    def _link_pairs(self, pairs: list[Pair], relabelled: list[Pair]) -> None:
        for contact, person, _ in pairs:
            link = self._new_link(contact, person["resourceName"])
            self._merge_pair(link, contact, person, None)

        for contact, person, _ in relabelled:
            before = snapshot(contact)
            contact.tags = [t for t in contact.tags if t != DELETED_TAG]
            record_update(self.session, self.user, contact, before)
            link = self._new_link(contact, person["resourceName"])
            self._merge_pair(link, contact, person, None)

    async def _create_in_crm(self, people: list[Person]) -> None:
        for person in people:
            fields = person_to_fields(person)
            # A new record, so no history entry: like any other create.
            contact = Contact(id=uuid4(), user_id=self.user.id, name=_name_for(fields), tags=[])
            self._set_fields(contact, {k: v for k, v in fields.items() if k != "name"})
            self.session.add(contact)
            await self.session.flush()
            link = self._new_link(contact, person["resourceName"])
            self._settle(link, contact, person)
        await self.session.flush()

    async def _checkpoint(self) -> None:
        """Commit what is done so far, then take the sync's lock again.

        The lock is the transaction's, so the commit lets it go for a moment.
        Should another sync have taken it meanwhile, this one stops: the
        other carries on from what was just committed.
        """
        await self.session.commit()
        if not await try_one_at_a_time(self.session, lock_key(self.user.id)):
            raise GoogleError(
                "Another sync of these contacts started meanwhile — it carries on from here"
            )

    def _new_link(self, contact: Contact, resource_name: str) -> GoogleContactLink:
        # An empty snapshot until the pair has been settled: a run that fails
        # before then merges the pair afresh next time.
        link = GoogleContactLink(
            contact_id=contact.id,
            user_id=self.user.id,
            account_email=self.account.email,
            resource_name=resource_name,
            snapshot={},
        )
        self.session.add(link)
        return link

    async def _push(self) -> None:
        if self.dry_run or not self.pushes:
            return
        bodies = [update_body(apply_fields_to_person(p.person, p.to_google)) for p in self.pushes]
        try:
            updated = await self.client.update_contacts(self.access, bodies)
        except EtagMismatch:
            # One of them changed in Google since it was read. Go one by one,
            # each read afresh on a mismatch and retried once.
            updated = [await self._push_one(push) for push in self.pushes]
        by_name = {person["resourceName"]: person for person in updated}
        for push in self.pushes:
            person = by_name.get(push.link.resource_name)
            if person is not None:
                self._settle(push.link, push.contact, person)
        await self.session.flush()

    async def _push_one(self, push: _PendingPush) -> Person:
        body = update_body(apply_fields_to_person(push.person, push.to_google))
        try:
            return await self.client.update_contact(self.access, body)
        except EtagMismatch:
            fresh = await self.client.get_people(self.access, [push.link.resource_name])
            if not fresh:
                # Deleted in Google meanwhile; the next pull unlinks it.
                raise GoogleError(
                    "A contact was deleted in Google during the sync — the next sync picks it up"
                ) from None
            body = update_body(apply_fields_to_person(fresh[0], push.to_google))
            return await self.client.update_contact(self.access, body)


def _dry_link(contact: Contact, person: Person) -> GoogleContactLink:
    """A link that is never added to the session, for merging in a dry run."""
    return GoogleContactLink(contact_id=contact.id, resource_name=person["resourceName"])


def lock_key(user_id: UUID) -> str:
    return f"google-sync:{user_id}"


def _chunks(items: list[Contact], size: int) -> list[list[Contact]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def describe(exc: BaseException) -> str:
    """What `last_error` and the logs say about a failure.

    A GoogleError's text is written to be shown. Anything else could carry
    contact data in its message — a database error quotes the row — so only
    its type is named.
    """
    if isinstance(exc, GoogleError):
        return str(exc)
    return f"The sync failed unexpectedly ({type(exc).__name__})"


async def sync_user(
    session: AsyncSession, user_id: UUID, client: PeopleClient, *, dry_run: bool
) -> SyncReport:
    """Sync one user's contacts with their Google account; see the module."""
    if not await try_one_at_a_time(session, lock_key(user_id)):
        raise SyncBusy
    account = await session.scalar(select(GoogleAccount).where(GoogleAccount.user_id == user_id))
    if account is None:
        raise NotConnected
    if not dry_run and account.matching_confirmed_at is None:
        raise NotConfirmed
    user = await session.get(User, user_id)
    assert user is not None, "google_accounts.user_id cascades with the user"
    account_id = account.id

    try:
        refresh_token = unseal(account.refresh_token_sealed)
        if refresh_token is None:
            raise GoogleAuthError(
                "The stored Google authorization cannot be read (was "
                "GOOGLE_TOKEN_ENCRYPTION_KEY changed?) — reconnect Google"
            )
        access = await client.refresh(refresh_token)
        run = _Run(session, user, account, client, access, dry_run)
        await run.run()
    except Exception as exc:
        # What reached Google stays recorded, so a retry does not repeat it.
        # A dry run wrote nothing worth keeping, and anything else that went
        # wrong leaves the transaction in no state to trust.
        if dry_run or not isinstance(exc, GoogleError):
            await session.rollback()
        else:
            await session.flush()
        failed = await session.get(GoogleAccount, account_id)
        if failed is not None:
            failed.last_error = describe(exc)
            failed.last_failed_at = datetime.now(UTC)
        await session.commit()
        logger.warning("Google sync of user %s failed: %s", user_id, describe(exc))
        raise

    if dry_run:
        await session.rollback()
        # An account that has not confirmed matching has no other sync that
        # would clear an earlier failure. A confirmed one keeps it: a dry run
        # writes nothing, so it does not show that writing works again.
        await session.execute(
            update(GoogleAccount)
            .where(
                GoogleAccount.id == account_id,
                GoogleAccount.matching_confirmed_at.is_(None),
                GoogleAccount.last_error.is_not(None),
            )
            .values(last_error=None, last_failed_at=None)
        )
        await session.commit()
    else:
        account.last_synced_at = datetime.now(UTC)
        account.last_error = None
        account.last_failed_at = None
        await session.commit()
    logger.info(
        "Google sync of user %s%s: %d matched, %d ambiguous, %d created in Google, "
        "%d created in the CRM, %d updated in Google, %d updated in the CRM, %d unlinked, "
        "%d deleted in Google, %d conflicts",
        user_id,
        " (dry run)" if dry_run else "",
        len(run.report.matches),
        len(run.report.ambiguous),
        len(run.report.create_in_google),
        len(run.report.create_in_crm),
        run.report.updated_in_google,
        run.report.updated_in_crm,
        run.report.unlinked,
        run.report.deleted_in_google,
        run.report.conflicts,
    )
    return run.report


async def confirm_matching(session: AsyncSession, user_id: UUID) -> GoogleAccount | None:
    """The owner has seen the dry run: real syncs may write from now on."""
    account = await session.scalar(select(GoogleAccount).where(GoogleAccount.user_id == user_id))
    if account is None:
        return None
    if account.matching_confirmed_at is None:
        account.matching_confirmed_at = datetime.now(UTC)
        await session.commit()
    return account


async def sync_all(
    session_factory: async_sessionmaker[AsyncSession], client: PeopleClient
) -> tuple[int, int]:
    """Sync every confirmed account, each in its own transaction.

    Returns how many were synced and how many failed. One user's failure does
    not stop the others; a run already in progress (the button) is skipped.
    """
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(GoogleAccount.user_id).where(
                    GoogleAccount.matching_confirmed_at.is_not(None)
                )
            )
        ).all()
        unconfirmed = await session.scalar(
            select(func.count()).where(GoogleAccount.matching_confirmed_at.is_(None))
        )
    if unconfirmed:
        logger.info("%d Google account(s) wait for a confirmed dry run; skipped", unconfirmed)
    synced = failed = 0
    for (user_id,) in rows:
        async with session_factory() as session:
            try:
                await sync_user(session, user_id, client, dry_run=False)
            except SyncBusy:
                logger.info("Google sync of user %s is already running; skipped", user_id)
            except Exception:
                failed += 1
            else:
                synced += 1
    return synced, failed
