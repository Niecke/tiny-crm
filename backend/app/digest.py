"""The Monday outreach digest (#550): how the outreach is going, by mail.

Rendered from `outreach_metrics` (app/metrics.py), the same function `/numbers`
reads, so the mail and the page cannot disagree. A figure that cannot be
computed is left out of the mail rather than shown as zero, as on the page.
Sent by the worker (app/jobs/briefing.py).
"""

from __future__ import annotations

import math
from datetime import timedelta

from app.auth.users import User
from app.briefing import account_notifications_url
from app.keep_in_touch import DueContact
from app.mail import Mail, render_mail
from app.schemas.metrics import MoneyByCurrency, OutreachMetrics, Rate


def format_rate(rate: Rate) -> str:
    """ "25% · 3 of 12", or "– · 0 of 0": both counts are always there, and
    nothing to divide by is not a rate of zero."""
    shown = "–" if rate.rate is None else f"{math.floor(rate.rate * 100 + 0.5)}%"
    return f"{shown} · {rate.advanced} of {rate.out_of}"


def format_offers(offers: list[MoneyByCurrency]) -> str:
    """Open offers per currency, never added across currencies."""
    if not offers:
        return "none"
    parts = []
    for offer in offers:
        text = f"{offer.count} ({offer.value:,.2f} {offer.currency}"
        if offer.open_ended:
            text += f", {offer.open_ended} without an amount"
        parts.append(text + ")")
    return " · ".join(parts)


# Names listed in the mail; the rest is "…and n more", with the link to the list.
MAX_DUE_LISTED = 10


def weekly_digest_mail(
    user: User, outreach: OutreachMetrics, app_url: str, due: list[DueContact] | None = None
) -> Mail:
    """`due` is the first of the contacts counted in `outreach.keep_in_touch_due`,
    longest quiet first; at most MAX_DUE_LISTED are named."""
    listed = (due or [])[:MAX_DUE_LISTED]
    week = outreach.last_week
    last_day = week.end - timedelta(days=1)
    figures = [
        ("Letters sent", week.letters_sent, outreach.last_90_days.letters_sent),
        ("Inbound", week.inbound, outreach.last_90_days.inbound),
        ("Conversations", week.conversations, outreach.last_90_days.conversations),
        (
            "Deals moved forward",
            week.deals_moved_forward,
            outreach.last_90_days.deals_moved_forward,
        ),
        (
            "Sequences stopped by a reply",
            week.sequences_replied,
            outreach.last_90_days.sequences_replied,
        ),
    ]
    rates = outreach.rates
    base = app_url.rstrip("/")
    return render_mail(
        "weekly_digest",
        user.email,
        user.name,
        {
            "name": user.name,
            "heading": (
                f"Outreach, {week.start.day} {week.start:%b} to {last_day.day} {last_day:%b}"
            ),
            "figures": [{"label": label, "week": a, "quarter": b} for label, a, b in figures],
            "sources": [
                {
                    "label": s.source.replace("_", " ") if s.source else "not recorded",
                    "count": s.count,
                }
                for s in week.new_conversations_by_source
            ],
            "offers": format_offers(outreach.open_offers),
            "overdue_tasks": outreach.overdue_tasks,
            "keep_in_touch_due": outreach.keep_in_touch_due,
            "keep_in_touch": [
                {
                    "name": d.contact.name,
                    "organization": d.contact.organization_name,
                    "days": d.days_quiet,
                    "reactivate": "interval" not in d.reasons,
                }
                for d in listed
            ],
            "keep_in_touch_more": max(0, outreach.keep_in_touch_due - len(listed)),
            "partnerships": outreach.partnerships,
            "keep_in_touch_url": f"{base}/keep-in-touch",
            "sequence_steps_due": outreach.sequence_steps_due,
            "rates": [
                {"label": label, "text": format_rate(rate)}
                for label, rate in (
                    ("Letter to reply", rates.letter_to_reply),
                    ("Reply to meeting", rates.reply_to_meeting),
                    ("Meeting to offer", rates.meeting_to_offer),
                    ("Offer to won", rates.offer_to_won),
                )
            ],
            "rates_days": (rates.end - rates.start).days,
            "numbers_url": f"{base}/numbers#outreach",
            "settings_url": account_notifications_url(app_url),
        },
    )
