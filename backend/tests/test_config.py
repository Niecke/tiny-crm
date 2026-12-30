"""Unit tests for the production-defaults guard.

Settings are built with `_env_file=None` and the relevant variables cleared, so
these assert on the code's own defaults rather than on whatever the developer
happens to have in backend/.env.
"""

from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from pydantic_settings import SettingsError

from app.config import DEFAULT_S3_ACCESS_KEY, Settings

_ENV_VARS = [
    "JWT_SECRET",
    "CORS_ORIGINS",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "ENVIRONMENT",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_REDIRECT_URI",
    "GOOGLE_TOKEN_ENCRYPTION_KEY",
    "APP_URL",
    "RESEARCH_ENCRYPTION_KEY",
    "RESEARCH_ALLOW_PRIVATE_HOSTS",
]


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_shipped_defaults_are_all_reported(clean_env: None) -> None:
    problems = Settings(_env_file=None).insecure_defaults()

    assert len(problems) == 4
    joined = " ".join(problems)
    assert "JWT_SECRET" in joined
    assert "CORS_ORIGINS" in joined
    assert "S3_ACCESS_KEY" in joined
    assert "S3_SECRET_KEY" in joined


def test_a_properly_configured_instance_has_nothing_to_report(clean_env: None) -> None:
    settings = Settings(
        _env_file=None,
        jwt_secret="9f2c" * 16,
        cors_origins=["https://crm.example.com"],
        s3_access_key="real-access-key",
        s3_secret_key="real-secret-key",
    )

    assert settings.insecure_defaults() == []


def test_each_default_is_reported_on_its_own(clean_env: None) -> None:
    settings = Settings(
        _env_file=None,
        jwt_secret="9f2c" * 16,
        cors_origins=["https://crm.example.com"],
        s3_access_key=DEFAULT_S3_ACCESS_KEY,
        s3_secret_key="real-secret-key",
    )

    problems = settings.insecure_defaults()

    assert len(problems) == 1
    assert "S3_ACCESS_KEY" in problems[0]


def test_a_wildcard_among_real_origins_still_counts(clean_env: None) -> None:
    settings = Settings(
        _env_file=None,
        jwt_secret="9f2c" * 16,
        cors_origins=["https://crm.example.com", "*"],
        s3_access_key="real-access-key",
        s3_secret_key="real-secret-key",
    )

    assert any("CORS_ORIGINS" in problem for problem in settings.insecure_defaults())


def _secure(**values: str) -> Settings:
    return Settings.model_validate(
        {
            "jwt_secret": "9f2c" * 16,
            "cors_origins": ["https://crm.example.com"],
            "s3_access_key": "real-access-key",
            "s3_secret_key": "real-secret-key",
            **values,
        }
    )


def test_google_sync_names_every_missing_setting(clean_env: None) -> None:
    assert _secure().missing_google_settings() == [
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "GOOGLE_REDIRECT_URI",
        "GOOGLE_TOKEN_ENCRYPTION_KEY",
        "APP_URL",
    ]

    configured = _secure(
        google_client_id="id",
        google_client_secret="secret",
        google_redirect_uri="https://crm.example.com/api/google/callback",
        google_token_encryption_key=Fernet.generate_key().decode(),
        app_url="https://crm.example.com",
    )
    assert configured.missing_google_settings() == []
    assert configured.insecure_defaults() == []


def test_an_encryption_key_that_is_no_fernet_key_is_reported(clean_env: None) -> None:
    problems = _secure(google_token_encryption_key="not-a-fernet-key").insecure_defaults()

    assert len(problems) == 1
    assert "GOOGLE_TOKEN_ENCRYPTION_KEY" in problems[0]


_SENDER = {
    "firma": "Example GmbH",
    "inhaber": "Erika Mustermann",
    "adresse_zeile1": "Musterstraße 1",
    "adresse_zeile2": "1010 Wien",
    "ort_kurz": "1010 Wien",
    "email": "office@example.com",
    "web": "example.com",
    "gisa": "0",
    "fn": "FN 0 a",
    "gericht": "Handelsgericht Wien",
    "tagline": "Beratung",
    "rolle": "Geschäftsführung",
    "termin_url": "https://example.com/termin",
}


def test_the_letter_sender_is_read_as_json(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    monkeypatch.setenv("LETTER_SENDER", json.dumps(_SENDER))

    sender = Settings(_env_file=None).letter_sender
    assert sender is not None
    assert sender.firma == "Example GmbH"


def test_without_a_letter_sender_there_is_none(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LETTER_SENDER", raising=False)
    assert Settings(_env_file=None).letter_sender is None


@pytest.mark.parametrize("value", ["not json", '{"firma": "x"}', "[]"])
def test_a_malformed_letter_sender_stops_the_start(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("LETTER_SENDER", value)
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_a_research_key_that_is_no_fernet_key_is_reported(clean_env: None) -> None:
    broken = _secure(research_encryption_key="not-a-fernet-key")
    assert not broken.research_configured()
    (problem,) = broken.insecure_defaults()
    assert "RESEARCH_ENCRYPTION_KEY" in problem

    good = _secure(research_encryption_key=Fernet.generate_key().decode())
    assert good.research_configured()
    assert good.insecure_defaults() == []
    assert not _secure().research_configured()


def test_the_settings_each_optional_integration_lacks() -> None:
    bare = Settings(
        _env_file=None,
        research_encryption_key="not-a-fernet-key",
        anthropic_api_key=None,
        slack_webhook_url=None,
        scheduled_briefings_enabled=False,
        mail_ai_enabled=False,
        mail_ai_api_key="",
    )
    assert bare.missing_research_settings() == ["RESEARCH_ENCRYPTION_KEY"]
    assert bare.missing_card_settings() == ["ANTHROPIC_API_KEY"]
    assert bare.missing_slack_settings() == ["SLACK_WEBHOOK_URL"]
    assert bare.missing_briefing_settings() == ["SCHEDULED_BRIEFINGS_ENABLED"]
    assert bare.missing_mail_ai_settings() == ["MAIL_AI_ENABLED", "MAIL_AI_API_KEY"]

    full = Settings(
        _env_file=None,
        research_encryption_key=Fernet.generate_key().decode(),
        anthropic_api_key="key",
        slack_webhook_url="https://hooks.example",
        scheduled_briefings_enabled=True,
        mail_ai_enabled=True,
        mail_ai_api_key="key",
    )
    assert full.missing_research_settings() == []
    assert full.missing_card_settings() == []
    assert full.missing_slack_settings() == []
    assert full.missing_briefing_settings() == []
    assert full.missing_mail_ai_settings() == []


@pytest.mark.parametrize(
    "name", ["MAIL_AI_INPUT_PRICE_EUR", "MAIL_AI_OUTPUT_PRICE_EUR", "MAIL_AI_MONTHLY_CAP_EUR"]
)
def test_a_negative_price_or_cap_stops_the_start(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "-1")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_ai_prices_are_read_as_json(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings(_env_file=None).ai_prices_eur == {}
    monkeypatch.setenv(
        "AI_PRICES_EUR",
        '{"a": {"input": 3.5, "output": "17.5"}, "b": {"input": 1, "output": 2, '
        '"cached_input": 0.1}}',
    )

    prices = Settings(_env_file=None).ai_prices_eur

    assert (prices["a"].input, prices["a"].output) == (Decimal("3.5"), Decimal("17.5"))
    assert (prices["a"].cached_input, prices["b"].cached_input) == (None, Decimal("0.1"))


@pytest.mark.parametrize(
    "value",
    [
        "not json",
        '{"a": {"input": 1}}',
        '{"a": {"input": -1, "output": 1}}',
        '{"a": {"input": 1, "output": 1, "cached_input": -1}}',
        '{"a": {"input": 1, "output": 1, "cachedInput": 0.1}}',
    ],
)
def test_a_bad_ai_price_stops_the_start(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("AI_PRICES_EUR", value)
    with pytest.raises((ValueError, SettingsError)):
        Settings(_env_file=None)
