from datetime import date, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import Column, Date, ForeignKey, Table, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.archive import Record
from app.db import Base
from app.models.contact import Contact
from app.models.document import Document
from app.models.task import Task

if TYPE_CHECKING:
    # deal.py names "Project" as a string for Deal.projects; importing it here
    # at runtime would be a cycle. app/models/__init__.py registers both.
    from app.models.deal import Deal

project_contacts = Table(
    "project_contacts",
    Base.metadata,
    Column("project_id", ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
    Column("contact_id", ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True),
)

project_tasks = Table(
    "project_tasks",
    Base.metadata,
    Column("project_id", ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
    Column("task_id", ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
)

project_documents = Table(
    "project_documents",
    Base.metadata,
    Column("project_id", ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
    Column("document_id", ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True),
)


class Project(Record, Base):
    __tablename__ = "projects"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str]
    description: Mapped[str | None]
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    # The deal that paid for this work (#119). SET NULL, like Deal.contact_id:
    # deleting the deal must never delete the record of the work delivered.
    # NULL for internal work and for projects that predate deals.
    deal_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("deals.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    contacts: Mapped[list[Contact]] = relationship(secondary=project_contacts, lazy="selectin")
    tasks: Mapped[list[Task]] = relationship(
        secondary=project_tasks, back_populates="projects", lazy="selectin"
    )
    # back_populates because documents can now be attached from their own side
    # too — without it SQLAlchemy would treat the two as independent mappings
    # of the same table and let them overwrite each other.
    documents: Mapped[list[Document]] = relationship(
        secondary=project_documents, back_populates="projects", lazy="selectin"
    )
    deal: Mapped["Deal | None"] = relationship(back_populates="projects")

    # What ProjectRead calls the links; app/proposals.py reads them off the row.
    @property
    def contact_ids(self) -> list[UUID]:
        return [c.id for c in self.contacts]

    @property
    def task_ids(self) -> list[UUID]:
        return [t.id for t in self.tasks]

    @property
    def document_ids(self) -> list[UUID]:
        return [d.id for d in self.documents]
