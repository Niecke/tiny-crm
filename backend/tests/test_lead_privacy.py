"""Names of people stay out of lead reports (#537, GDPR.md)."""

import time
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import cli
from app.lead_privacy import redact_person_names
from app.models.lead import LeadCandidate
from tests.conftest import Account


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Geschäftsführer: Max Muster betreibt die Firma.",
            "Geschäftsführer: [name removed] betreibt",
        ),
        ("Herr Dr. Max Muster ruft zurück", "[name removed] ruft zurück"),
        ("Max Muster, Geschäftsführer, ist da", "[name removed], Geschäftsführer, ist da"),
        ("CEO is John Smith.", "CEO is [name removed]."),
        ("Inhaberin Erika Muster und Hans Huber", "Inhaberin [name removed]"),
        (
            "Geschäftsführer: Max Muster und Erika Muster-Huber",
            "Geschäftsführer: [name removed]",
        ),
        ("Inhaber Mag. Hans Meier-Schmidt", "Inhaber [name removed]"),
        ("Frau Meier ruft an", "[name removed] ruft an"),
        ("Herr Müller-Lüdenscheidt ruft an", "[name removed] ruft an"),
        ("Frau Dr. Meier ruft an", "[name removed] ruft an"),
        ("see https://www.linkedin.com/in/max-muster-1", "see [personal link removed]"),
        ("write max.muster@firma.at", "write [e-mail removed]"),
        # "Mag" can be read as a title or as a name.
        ("Dr Mag Muster", "[name removed]"),
        ("CEO Mag Muster", "CEO [name removed]"),
        # More titles than the pattern takes: the name still goes.
        ("Prof. Dr. Mag. DI Ing. Max Muster, CEO", "[name removed], CEO"),
    ],
)
def test_names_anchored_by_a_title_or_role_are_removed(text: str, expected: str) -> None:
    cleaned, places = redact_person_names(text)

    assert expected in cleaned
    assert places >= 1


@pytest.mark.parametrize(
    "text",
    [
        "Neue Website für Kunden; Cloud Audit passt.",
        "Mailbox info@firma.at is the company's.",
        "Kontakt: Wir sind per Telefon erreichbar.",
        "Foo GmbH, Wien, 12 employees",
    ],
)
def test_company_facts_are_left_alone(text: str) -> None:
    assert redact_person_names(text) == (text, 0)


def test_an_overlong_address_does_not_stay_readable() -> None:
    cleaned, places = redact_person_names("a" * 70 + "@firma.at")

    assert "[e-mail removed]" in cleaned
    assert "@" not in cleaned
    assert places == 1


@pytest.mark.parametrize(
    ("unit", "size"),
    [
        ("+", 100_000),
        ("a", 100_000),
        ("CEO(", 100_000),
        ("Aa-", 20_000),
        ("Aa Aa, ", 20_000),
        ("Mag Max Muster, ", 5_000),
        ("Dr Dr Dr, ", 5_000),
        # The slowest shape, kept small enough to hold the limit on a loaded runner.
        ("Mag Mag Mag Mag Mag Mag Mag Mag, ", 20_000),
        # "und" can end a name: it must not read as a list separator as well.
        ("Aaund ", 2_000),
        ("Magund  ", 2_000),
    ],
)
def test_crafted_text_is_redacted_quickly(unit: str, size: int) -> None:
    # #582: inputs on which the patterns backtrack if a repetition is left ambiguous.
    text = (unit * size)[:size]

    started = time.perf_counter()
    redact_person_names(text)
    assert time.perf_counter() - started < 1.0


def test_redacting_twice_changes_nothing_more() -> None:
    once, _ = redact_person_names("Geschäftsführer Max Muster")

    assert redact_person_names(once) == (once, 0)


async def test_the_command_dry_run_writes_nothing_and_apply_cleans(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "_session_factory", session_factory)
    async with session_factory() as session:
        for owner, name in ((alice, "Foo GmbH"), (bob, "Other GmbH")):
            session.add(
                LeadCandidate(
                    user_id=owner.id,
                    company_name=name,
                    source="WKO",
                    collected_on=date(2026, 12, 1),
                    entry_angle="Fine facts\nGeschäftsführer: Max Muster",
                )
            )
        session.add(
            LeadCandidate(
                user_id=alice.id,
                company_name="Clean GmbH",
                source="WKO",
                collected_on=date(2026, 12, 1),
                entry_angle="only facts",
            )
        )
        await session.commit()

    await cli._redact_lead_reports(alice.email, apply=False)
    dry = capsys.readouterr().out
    assert "Would clean 1 place(s) in 1 report(s)" in dry and "Foo GmbH" in dry
    assert "Dry run" in dry

    async def reports() -> dict[str, str | None]:
        async with session_factory() as session:
            rows = await session.scalars(select(LeadCandidate))
            return {r.company_name: r.entry_angle for r in rows}

    assert "Muster" in (await reports())["Foo GmbH"]  # type: ignore[operator]

    await cli._redact_lead_reports(alice.email, apply=True)

    after = await reports()
    assert after["Foo GmbH"] == "Fine facts\nGeschäftsführer: [name removed]"
    # Only the named account's candidates are touched.
    assert "Muster" in after["Other GmbH"]  # type: ignore[operator]
    assert after["Clean GmbH"] == "only facts"
