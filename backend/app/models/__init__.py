"""Every mapped model, imported so the SQLAlchemy registry is complete.

Importing one model is not enough to use it. `Interaction.projects` names
`"Project"` as a string (a runtime import would be a cycle), and SQLAlchemy
resolves that name against the registry the first time any mapper is
configured — so a process that has imported `Interaction` but not `Project`
fails on its first query with "expression 'Project' failed to locate a name",
not at import time.

The API never hit this because `app/main.py` pulls in every router, and each
router imports its own model. Anything else that opens a session — a script
run from a CronJob, a one-off in a shell — has to import this package
instead, and gets the whole registry from one import.

*Adding a model file? Add it here*, and every entry point picks it up.
"""

# Attaches Deal.has_next_step, which needs Task and Interaction and so cannot
# live in deal.py. Imported for that side effect; see the module.
from app.audit import AuditEvent
from app.auth.api_tokens import ApiToken
from app.auth.calendar_feed import CalendarFeed
from app.models import next_step  # noqa: F401
from app.models.ai_usage import AiUsage
from app.models.business_card import BusinessCardScanRow
from app.models.card_limits import CardLimits
from app.models.contact import Contact
from app.models.deal import Deal, DealStageEvent
from app.models.document import Document
from app.models.filed_mail import InboundMail, MailInbox
from app.models.google import GoogleAccount, GoogleContactLink, GooglePendingDelete
from app.models.google_mail import GoogleMailBackfill, GoogleMailSync
from app.models.integration import IntegrationOutcome, WorkerPoolReport
from app.models.interaction import Interaction
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter import Letter
from app.models.letter_sender import CompanySettings, UserLetterSender
from app.models.mail_evaluation import MailEvaluation
from app.models.note import Note
from app.models.organization import Organization
from app.models.paperless import PaperlessHandover
from app.models.profile import Profile
from app.models.project import Project
from app.models.proposal import AgentProposal
from app.models.research import ResearchRun, ResearchSettings
from app.models.retention import RetentionMark

# Registers the search indexes on the tables above; see the module.
from app.models.search import SEARCHABLES
from app.models.sequence import SequenceEnrollment, SequenceEnrollmentStep, SequenceTemplate
from app.models.stage_probability import StageProbability
from app.models.task import Task
from app.models.watch import Watch, WatchCheck

__all__ = [
    "AgentProposal",
    "AiUsage",
    "ApiToken",
    "AuditEvent",
    "BusinessCardScanRow",
    "CalendarFeed",
    "CardLimits",
    "CompanySettings",
    "Contact",
    "Deal",
    "DealStageEvent",
    "Document",
    "GoogleAccount",
    "GoogleContactLink",
    "GoogleMailBackfill",
    "GoogleMailSync",
    "GooglePendingDelete",
    "InboundMail",
    "IntegrationOutcome",
    "Interaction",
    "LeadBlock",
    "LeadCandidate",
    "Letter",
    "MailEvaluation",
    "MailInbox",
    "Note",
    "Organization",
    "PaperlessHandover",
    "Profile",
    "Project",
    "ResearchRun",
    "ResearchSettings",
    "RetentionMark",
    "SEARCHABLES",
    "SequenceEnrollment",
    "SequenceEnrollmentStep",
    "SequenceTemplate",
    "StageProbability",
    "Task",
    "UserLetterSender",
    "Watch",
    "WatchCheck",
    "WorkerPoolReport",
]
