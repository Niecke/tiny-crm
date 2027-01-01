from decimal import Decimal
from enum import StrEnum

from cryptography.fernet import Fernet
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Placeholder values shipped in the defaults so a fresh checkout runs against
# the local compose stack. check_secure_defaults() warns about every one that
# survives into a running instance, and refuses to start in production.
DEFAULT_JWT_SECRET = "CHANGE_ME_IN_PROD"
DEFAULT_S3_ACCESS_KEY = "minioadmin"
DEFAULT_S3_SECRET_KEY = "minioadmin"


class Environment(StrEnum):
    development = "development"
    production = "production"


class WorkerPool(BaseModel):
    """One group of job slots in the worker: these queues, this many at once.

    A pool's slots are its own — a queue backed up in one pool never takes a
    slot from another. That is how mail keeps moving while a long job runs.
    """

    name: str
    queues: list[str] = Field(min_length=1)
    concurrency: int = Field(default=1, ge=1)


class ModelPrice(BaseModel):
    """What one model costs, in EUR per million tokens (app/ai_usage.py)."""

    # A misspelled `cached_input` must not pass as "no cached price".
    model_config = ConfigDict(extra="forbid")

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)
    # None: cached input costs what other input does.
    cached_input: Decimal | None = Field(default=None, ge=0)


class LetterSender(BaseModel):
    """The sender of a letter (app/letter_pdf.py): the letterhead, the return
    line, the footer and the signature. The names are the `absender` keys of
    the letter template. Built from the company settings and the letter owner's
    data (app/letter_sender.py), and the format of the deprecated LETTER_SENDER
    seed. Real values never belong in this public repository."""

    firma: str
    # The company's owner, named in the footer; `inhaber` is who signs. A company
    # setting: the seed takes it from `inhaber`.
    firmeninhaber: str | None = None
    inhaber: str
    adresse_zeile1: str
    adresse_zeile2: str
    ort_kurz: str
    email: str
    web: str
    gisa: str
    fn: str
    gericht: str
    tagline: str
    rolle: str
    termin_url: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Production tightens the development defaults below from warnings into a
    # hard startup failure. Set ENVIRONMENT=production on the deployed instance.
    environment: Environment = Environment.development

    database_url: str = "postgresql+asyncpg://crm:crm@localhost:5432/crm"
    # SQLAlchemy statement logging. Off by default: echo prints every statement
    # together with its bound parameters, i.e. contact and document data.
    db_echo: bool = False
    # Locked down to the real domain in prod via env var
    cors_origins: list[str] = ["*"]
    # Must be overridden in prod with a long random secret
    jwt_secret: str = DEFAULT_JWT_SECRET
    # A login is a session (app/auth/sessions.py): a short-lived access token
    # the clients renew with a refresh token. The access token is what a leak
    # exposes, so it lives minutes. The refresh token's lifetime is idle time —
    # every refresh extends it — so the Android PWA stays signed in as long as
    # it is opened at least once in that window.
    access_token_lifetime_seconds: int = 60 * 15
    refresh_token_lifetime_seconds: int = 60 * 60 * 24 * 90

    # Login throttling, counted per client address over a sliding window.
    # Only failed logins count, so a legitimate mistype costs almost nothing.
    login_max_failures: int = 10
    login_failure_window_seconds: int = 300
    # Per-account backoff on top of it (app/auth/throttle.py).
    # After the free failures, each further one locks the account for 2, 4, 8, …
    # seconds up to the cap; a quiet decay window starts the count afresh.
    login_backoff_free_failures: int = 3
    login_backoff_max_seconds: int = 60 * 15
    login_backoff_decay_seconds: int = 60 * 60 * 24
    # At most one password-reset mail per account in this long.
    password_reset_cooldown_seconds: int = 60 * 5

    # Where all rate-limit counters live, shared by the backend's pods
    # (app/ratelimit_store.py). Unset = each process counts in its own memory,
    # as it also does while Redis is unreachable.
    redis_url: str | None = None
    # Flood protection over every request (app/ratelimit.py): per signed-in
    # user, and per address for everything without a valid token.
    rate_limit_user_per_minute: int = 300
    rate_limit_ip_per_minute: int = 120
    # Unfinished requests without a valid token, per address and pod (#628).
    # Keep it well below uvicorn's --limit-concurrency (Dockerfile).
    rate_limit_ip_in_flight: int = 20
    rate_limit_user_in_flight: int = 40
    # Expensive endpoints, per user and window: document uploads (stored and
    # rendered), new notes and mails sent through Gmail.
    rate_limit_uploads: int = 30
    rate_limit_notes: int = 60
    rate_limit_mail_sends: int = 30
    rate_limit_window_seconds: int = 60 * 10

    # Git commit of the running build, injected at image build time via the
    # GIT_COMMIT build arg (git isn't available inside the build container).
    git_commit: str = "unknown"
    # The product version of the running build, from the APP_VERSION build arg:
    # "v0.1.0" for a release, "v0.1.0-abc1234" for any other build (ci.yml).
    app_version: str = "dev"

    # S3-compatible storage — set S3_ENDPOINT_URL for MinIO/Hetzner; leave unset for AWS
    s3_endpoint_url: str | None = None
    s3_access_key: str = DEFAULT_S3_ACCESS_KEY
    s3_secret_key: str = DEFAULT_S3_SECRET_KEY
    s3_bucket: str = "tinycrm-documents"
    s3_region: str = "us-east-1"

    # Morning briefing to Slack (app/briefing.py), for the accounts that chose
    # Slack or both. Sent by the worker (app/jobs/briefing.py) and by hand by
    # scripts/send_briefing.py. Unset means there is nowhere to send it: the
    # job fails and says which variable to set, rather than silently doing
    # nothing.
    slack_webhook_url: str | None = None
    # Whether the worker sends the weekday briefing and the Monday digest on
    # schedule (#550). Off by default, so a worker started on a laptop against a
    # copy of the data never mails anyone; the chart turns it on with
    # `briefing.enabled`. The "Send now" buttons work either way.
    scheduled_briefings_enabled: bool = False
    # When, as cron expressions in BRIEFING_TIMEZONE. An invalid one stops the
    # API and the worker at startup (validated below), which is louder than a
    # briefing that never comes.
    briefing_schedule: str = "0 7 * * 1-5"
    weekly_digest_schedule: str = "0 7 * * 1"
    # A briefing or digest more than this long after its slot is dropped: a
    # morning briefing read at lunchtime answers a question nobody is asking.
    # Above the retry schedule's total (app/jobs/mail.py).
    briefing_max_age_seconds: int = 60 * 60
    # At most one "Send now" per account and kind in this long.
    send_now_cooldown_seconds: int = 60
    # What "today" means in the briefing. Task due dates are filed as 23:59
    # local time, which is the previous day in UTC for half the year, so the
    # day boundary has to be the operator's, not the server's.
    briefing_timezone: str = "Europe/Berlin"
    # Public origin of the frontend, for the "Open tinyCRM" link in the
    # message. Optional: without it the briefing simply has no link.
    app_url: str | None = None

    # Transactional mail through Brevo's API (app/mail.py): the invite a new
    # account gets and the password-reset link. Both links point at APP_URL, so
    # sending needs all three. Unset means no mail: a reset request is logged
    # and dropped, and the CLI refuses to invite. The API needs them to know
    # whether to queue a reset mail, the worker to send it.
    brevo_api_key: str | None = None
    # Must be a sender Brevo has verified, on a domain with its SPF/DKIM records.
    mail_from_address: str | None = None
    mail_from_name: str = "tinyCRM"
    # How long an invite or reset link stays usable. Either one is single-use
    # regardless: the token is bound to the password hash it was issued for.
    password_token_lifetime_seconds: int = 60 * 60 * 12

    # The background worker (app/worker.py, `python -m app.worker`): the pools
    # it runs, as JSON in WORKER_POOLS. Mail has a pool nothing else can
    # occupy. All pools share one process; running one Deployment per pool
    # later is this variable set differently on each, not a code change.
    worker_pools: list[WorkerPool] = [
        WorkerPool(name="mail", queues=["mail"], concurrency=2),
        WorkerPool(name="default", queues=["default"], concurrency=1),
        WorkerPool(name="cards", queues=["cards"], concurrency=2),
        WorkerPool(name="research", queues=["research"], concurrency=1),
    ]
    # On SIGTERM the worker takes no new jobs and gives the running ones this
    # long to finish before aborting them. Keep it below the pod's
    # terminationGracePeriodSeconds, or the kill comes first and the jobs are
    # left for the stalled-job sweep instead of being recorded as aborted.
    worker_shutdown_grace_seconds: int = 80
    # A queued mail older than this is dropped instead of sent: a reset link
    # arriving an hour after the click answers a question nobody is asking any
    # more. Above the retry schedule's total (app/jobs/mail.py), so a mail is
    # only ever dropped for a worker that was down, not for one that retried.
    mail_max_age_seconds: int = 60 * 30

    # Business card scanning (app/business_cards.py): the photos are read by
    # Claude through the Anthropic API. Unset means no scanning — the scan
    # endpoint answers 503 and says which variable to set.
    anthropic_api_key: str | None = None
    business_card_model: str = "claude-opus-5-5"

    # Deprecated (#591): the letter sender as one JSON object with the keys of
    # `LetterSender`. Only fills the empty company_settings and
    # user_letter_senders tables when the API starts (app/letter_sender.py);
    # the data is edited in the app under Account. To be removed in a later
    # release.
    letter_sender: LetterSender | None = None

    # Two-way sync with Google Contacts (app/google_sync.py). The OAuth client
    # comes from a Google Cloud project with the People API enabled and its
    # consent screen *published*: in "Testing" status Google lets refresh
    # tokens lapse after seven days. Unset means no sync — the /google routes
    # answer 503 and name what is missing.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    # Where Google sends the browser back to: the API's /google/callback, as
    # registered on the OAuth client, e.g. https://crm.example.com/api/google/callback.
    google_redirect_uri: str | None = None
    # A Fernet key (`python -c "from cryptography.fernet import Fernet;
    # print(Fernet.generate_key().decode())"`). The refresh tokens are sealed
    # with it, so a database dump alone does not open anyone's address book.
    # Its own key rather than one derived from JWT_SECRET: rotating the
    # signing key must not disconnect every Google account.
    google_token_encryption_key: str | None = None
    # The Google contact group that marks what is synced. Every contact pushed
    # from the CRM gets it; only contacts carrying it are read back.
    google_sync_label: str = "tinyCRM"

    # AI research (app/research.py, #322). The users bring their own LLM and
    # search keys; this Fernet key seals them in the database. Unset means no
    # research: saving settings and starting a run answer 503 and name it. Its
    # own key, like the Google one above.
    research_encryption_key: str | None = None
    # A user's LLM URL is called by this server. By default it must be https and
    # resolve to public addresses only; on, a local Ollama or vLLM (and plain
    # http) is allowed. It does not apply to the web pages research reads: those
    # are always https on a public address.
    research_allow_private_hosts: bool = False
    # AI evaluation of filed mails (app/mail_ai.py, #549). Off unless switched
    # on and given a key; only the worker needs the key, the API only shows that
    # it is on. The provider is any OpenAI-compatible endpoint; the default is
    # Hetzner's Inference API.
    mail_ai_enabled: bool = False
    mail_ai_api_key: str | None = None
    mail_ai_base_url: str = "https://inference.hetzner.com/v1"
    mail_ai_model: str = "Aleph-Alpha/Bienenelfe-1"
    # Left out of the request when empty.
    mail_ai_reasoning_effort: str | None = "low"
    # EUR per million tokens, excl. VAT, of the model above; change them with it.
    mail_ai_input_price_eur: Decimal = Field(default=Decimal("0.07"), ge=0)
    mail_ai_output_price_eur: Decimal = Field(default=Decimal("0.28"), ge=0)
    # No request starts once this calendar month's recorded cost has reached it.
    mail_ai_monthly_cap_eur: Decimal = Field(default=Decimal("5"), ge=0)

    # What each AI model costs, for the usage record (app/ai_usage.py): a JSON
    # object of model name to {"input", "output", "cached_input"} in EUR per
    # million tokens. A model that is not in it is recorded without a cost.
    # Empty by default: providers bill in USD, and the rate is the operator's.
    ai_prices_eur: dict[str, ModelPrice] = {}

    # Handing documents over to Paperless-ngx (app/paperless_client.py, the
    # worker job app/jobs/paperless.py). The API URL is where the worker reaches
    # Paperless (the cluster-internal Service), the public URL is where a
    # browser does (VPN only): it builds the "In Paperless" link and is sent as
    # the Host header, the only host Paperless accepts. Any of the three unset
    # means no handover: the POST answers 503 and names what is missing.
    paperless_api_url: str | None = None
    paperless_api_token: str | None = None
    paperless_public_url: str | None = None
    # The tag every handed-over document gets in Paperless.
    paperless_tag: str = "tinycrm"

    @model_validator(mode="after")
    def _check_briefing_schedule(self) -> "Settings":
        """A bad schedule or timezone fails at startup with its own name, in the
        API as well as the worker: both import the job module, which reads these
        when it declares the periodic tasks."""
        from zoneinfo import ZoneInfo

        from croniter import croniter  # type: ignore[import-untyped]

        try:
            ZoneInfo(self.briefing_timezone)
        except Exception as exc:
            raise ValueError(
                f"BRIEFING_TIMEZONE {self.briefing_timezone!r} is not a timezone"
            ) from exc
        for name, value in (
            ("BRIEFING_SCHEDULE", self.briefing_schedule),
            ("WEEKLY_DIGEST_SCHEDULE", self.weekly_digest_schedule),
        ):
            if not croniter.is_valid(value):
                raise ValueError(f"{name} {value!r} is not a cron expression")
        return self

    def missing_mail_settings(self) -> list[str]:
        """Env vars that must be set before any mail can go out."""
        required = {
            "BREVO_API_KEY": self.brevo_api_key,
            "MAIL_FROM_ADDRESS": self.mail_from_address,
            "APP_URL": self.app_url,
        }
        return [name for name, value in required.items() if not value]

    def missing_google_settings(self) -> list[str]:
        """Env vars that must be set before Google Contacts can be connected.

        APP_URL is among them: the OAuth callback sends the browser back to
        the account page there.
        """
        required = {
            "GOOGLE_CLIENT_ID": self.google_client_id,
            "GOOGLE_CLIENT_SECRET": self.google_client_secret,
            "GOOGLE_REDIRECT_URI": self.google_redirect_uri,
            "GOOGLE_TOKEN_ENCRYPTION_KEY": self.google_token_encryption_key,
            "APP_URL": self.app_url,
        }
        return [name for name, value in required.items() if not value]

    def research_configured(self) -> bool:
        """Whether user keys for AI research can be sealed."""
        key = self.research_encryption_key
        return key is not None and _is_fernet_key(key)

    def missing_paperless_settings(self) -> list[str]:
        """Env vars that must be set before a document can go to Paperless."""
        required = {
            "PAPERLESS_API_URL": self.paperless_api_url,
            "PAPERLESS_API_TOKEN": self.paperless_api_token,
            "PAPERLESS_PUBLIC_URL": self.paperless_public_url,
        }
        return [name for name, value in required.items() if not value]

    def missing_research_settings(self) -> list[str]:
        """Env vars that must be set before AI research works; a key that is not
        a Fernet key counts as not set."""
        return [] if self.research_configured() else ["RESEARCH_ENCRYPTION_KEY"]

    def missing_mail_ai_settings(self) -> list[str]:
        """Env vars that must be set before a mail is sent to the AI provider."""
        missing = [] if self.mail_ai_enabled else ["MAIL_AI_ENABLED"]
        return missing if self.mail_ai_api_key else [*missing, "MAIL_AI_API_KEY"]

    def missing_card_settings(self) -> list[str]:
        """Env vars that must be set before a business card can be read."""
        return [] if self.anthropic_api_key else ["ANTHROPIC_API_KEY"]

    def missing_slack_settings(self) -> list[str]:
        """Env vars that must be set before anything can be posted to Slack."""
        return [] if self.slack_webhook_url else ["SLACK_WEBHOOK_URL"]

    def missing_briefing_settings(self) -> list[str]:
        """Env vars that must be set before the worker sends the briefing and the
        digest on schedule. Sending them also needs mail."""
        return [] if self.scheduled_briefings_enabled else ["SCHEDULED_BRIEFINGS_ENABLED"]

    def insecure_defaults(self) -> list[str]:
        """Env vars still sitting on a built-in default that is unsafe to deploy.

        Each entry names the variable and says what to set it to, so the startup
        log is enough to fix the deployment without reading this file.
        """
        problems: list[str] = []
        if self.jwt_secret == DEFAULT_JWT_SECRET:
            problems.append(
                "JWT_SECRET is the built-in placeholder — anyone who knows it can mint "
                "valid tokens for this instance. Generate one with `openssl rand -hex 32`."
            )
        if "*" in self.cors_origins:
            problems.append(
                "CORS_ORIGINS allows any origin ('*') — set it to the frontend's real "
                'origin, e.g. CORS_ORIGINS=["https://crm.example.com"].'
            )
        if self.s3_access_key == DEFAULT_S3_ACCESS_KEY:
            problems.append("S3_ACCESS_KEY is the MinIO demo credential 'minioadmin'.")
        if self.s3_secret_key == DEFAULT_S3_SECRET_KEY:
            problems.append("S3_SECRET_KEY is the MinIO demo credential 'minioadmin'.")
        if self.google_token_encryption_key and not _is_fernet_key(
            self.google_token_encryption_key
        ):
            problems.append(
                "GOOGLE_TOKEN_ENCRYPTION_KEY is not a Fernet key — Google refresh tokens "
                'could not be sealed. Generate one with `python -c "from cryptography.fernet '
                'import Fernet; print(Fernet.generate_key().decode())"`.'
            )
        if self.research_encryption_key and not _is_fernet_key(self.research_encryption_key):
            problems.append(
                "RESEARCH_ENCRYPTION_KEY is not a Fernet key — AI research stays off. "
                'Generate one with `python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"`.'
            )
        return problems


def _is_fernet_key(key: str) -> bool:
    try:
        Fernet(key.encode())
    except (ValueError, TypeError):
        return False
    return True


settings = Settings()
