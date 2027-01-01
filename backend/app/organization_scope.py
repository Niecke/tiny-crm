"""What belongs to an organization, for the lists on its page (#691).

Subqueries for `.in_()`, never joins: a join returns an interaction once per
linked contact, which breaks both a list's total and its paging. Each is
`correlate(None)`, because the list around it may select from or join the same
table, and auto-correlation would then strip it from the subquery.
"""

from uuid import UUID

from sqlalchemy import CompoundSelect, Select, and_, or_, select, union

from app.models.contact import Contact
from app.models.deal import Deal
from app.models.interaction import interaction_contacts, interaction_organizations


def people_of(organization_id: UUID, user_id: UUID) -> Select[tuple[UUID]]:
    """Ids of the user's contacts at the organization, archived ones included: an
    archived person's open task or past call still belongs to the company."""
    return (
        select(Contact.id)
        .where(Contact.user_id == user_id, Contact.organization_id == organization_id)
        .correlate(None)
    )


def deals_of(organization_id: UUID, user_id: UUID) -> Select[tuple[UUID]]:
    """Ids of the organization's deals. A deal without an organization of its
    own belongs to its contact's, as in app/importers/letters.py."""
    return (
        select(Deal.id)
        .where(
            Deal.user_id == user_id,
            or_(
                Deal.organization_id == organization_id,
                and_(
                    Deal.organization_id.is_(None),
                    Deal.contact_id.in_(people_of(organization_id, user_id)),
                ),
            ),
        )
        .correlate(None)
    )


def logged_on(organization_id: UUID) -> Select[tuple[UUID]]:
    """Ids of the interactions linked to the organization itself. Not scoped to a
    user: the link table has no owner, so the query around it must be."""
    return (
        select(interaction_organizations.c.interaction_id)
        .where(interaction_organizations.c.organization_id == organization_id)
        .correlate(None)
    )


def interactions_of(organization_id: UUID, user_id: UUID) -> CompoundSelect[tuple[UUID]]:
    """Ids of the interactions linked to the organization or to one of its people."""
    with_people = (
        select(interaction_contacts.c.interaction_id)
        .where(interaction_contacts.c.contact_id.in_(people_of(organization_id, user_id)))
        .correlate(None)
    )
    return union(logged_on(organization_id), with_people)
