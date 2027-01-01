from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AgentProposal(Base):
    """A change an agent wants made, waiting for the operator to say yes (#321).

    An agent never writes to the CRM. It stages a create, update or archive
    here, and the change reaches the real table only when the operator approves
    it in the Approvals page — through the same code the session routes run, in
    the same transaction that marks this row approved.

    Plain `Base`, not `Record`: a proposal is a queue entry, not a record a
    person edits. It is never archived and never versioned; once decided it is
    simply history.
    """

    __tablename__ = "agent_proposals"
    __table_args__ = (
        # The inbox and the nav badge both ask "this user's proposals in this
        # status, oldest first".
        Index("ix_agent_proposals_user_status", "user_id", "status", "created_at"),
        # A reserved id names one future record, so it is handed out once; also
        # how a later proposal's reference to it is looked up.
        Index(
            "ix_agent_proposals_entity_id",
            "entity_id",
            unique=True,
            postgresql_where=text("entity_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    # Which token submitted it, for provenance. SET NULL: revoking only sets
    # `revoked_at`, so the name stays readable, and nothing deletes a token but
    # the account itself.
    api_token_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("api_tokens.id", ondelete="SET NULL")
    )

    # Who proposed it: "agent" through the agent API, "research" (#322) or
    # "mail-ai" (#549); the last two have no token.
    source: Mapped[str] = mapped_column(String, default="agent", server_default="agent")
    # The research run that staged it, so the record page can count what is
    # still waiting. No foreign key; NULL for an agent's proposal.
    research_run_id: Mapped[UUID | None]
    # The filed mail a "mail-ai" proposal was made from. CASCADE: the reason
    # quotes the mail, so the proposal goes with it.
    interaction_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("interactions.id", ondelete="CASCADE"), index=True
    )

    # What an agent may propose changes to, and what it may propose doing.
    # Strings in the column, enforced by the Literals EntityType and
    # ProposalAction in app/schemas/proposal.py — the same trade as
    # Watch.kind and AuditEvent.action.
    entity_type: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    # ProposalStatus in the schema. `pending` is the only state anything can
    # still happen to; the other two are endings. `invalid` is an ending too: a proposal that
    # depended on one that was rejected.
    status: Mapped[str] = mapped_column(String, default="pending", server_default="pending")

    # The record an update or archive is about; for a create, the record that
    # approval made. No foreign key: it points at the table of entity_type,
    # like AuditEvent.entity_id.
    target_id: Mapped[UUID | None]

    # For a create: the id the record will get when approved, handed to the agent
    # at submission so later proposals can refer to it (#539). No foreign key,
    # for the same reason as `target_id`. NULL for updates, archives, and creates
    # submitted before reserved ids existed.
    entity_id: Mapped[UUID | None]
    # The proposals this one builds on: those whose `entity_id` its payload
    # refers to. Proposal ids, not record ids.
    depends_on: Mapped[list[UUID]] = mapped_column(
        ARRAY(PgUUID(as_uuid=True)), default=list, server_default="{}"
    )

    # Exactly what the agent sent (normalised), never rewritten: it is the
    # provenance. What the reviewer actually applied after editing, if they
    # did, goes in `applied_payload`.
    proposed_payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    applied_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    # Which page each value of a research proposal is on (#707):
    # {field: {"url": …, "verified": bool}}. `verified` is False for a
    # classification the page is only cited for. NULL for every other proposal.
    field_sources: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))

    # The agent's own account of why — "Extracted from conference notes".
    reason: Mapped[str] = mapped_column(Text)
    rejection_reason: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
