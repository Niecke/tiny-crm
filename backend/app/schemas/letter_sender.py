"""The company settings and a user's letter sender (#591).

The `Update` models replace everything and carry the limits. The `Read` models
have none, so a value seeded from LETTER_SENDER can always be read.
"""

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.letter_pdf import has_text, parse_markdown
from app.schemas.letter import Line, Link, OptionalLine

NOTICE_MAX = 2_000


def _not_blank(value: str) -> str:
    if not value:
        raise ValueError("must not be blank")
    return value


def _http_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        raise ValueError("must start with http:// or https://")
    return value


def _notice(value: str | None) -> str | None:
    value = value.strip() if value else None
    if not value:
        return None
    # An over-nested text is refused here (`LetterTooComplex` is a ValueError)
    # instead of breaking every PDF later.
    nodes = parse_markdown(value)
    # `---` alone draws nothing, and would replace the default with no notice.
    if not has_text(nodes):
        raise ValueError("has no text to print")
    return value


def _autolinkable(value: str | None) -> str | None:
    # The default notice prints the link as `<url>`, which allows none of these.
    if value and any(c.isspace() or c in "<>" for c in value):
        raise ValueError("must not contain spaces, < or >")
    return value


RequiredLine = Annotated[Line, AfterValidator(_not_blank)]
RequiredUrl = Annotated[RequiredLine, AfterValidator(_http_url)]
NoticeUrl = Annotated[Link, AfterValidator(_autolinkable)]
Notice = Annotated[Annotated[str, Field(max_length=NOTICE_MAX)] | None, AfterValidator(_notice)]


class CompanySettingsUpdate(BaseModel):
    firma: RequiredLine
    firmeninhaber: OptionalLine = None
    adresse_zeile1: RequiredLine
    adresse_zeile2: RequiredLine
    ort_kurz: RequiredLine
    web: RequiredLine
    gisa: RequiredLine
    fn: RequiredLine
    gericht: RequiredLine
    tagline: RequiredLine
    datenschutz_url: NoticeUrl = None
    datenschutz_hinweis: Notice = None
    datenschutz_hinweis_en: Notice = None


class CompanySettingsRead(BaseModel):
    firma: str
    firmeninhaber: str | None
    adresse_zeile1: str
    adresse_zeile2: str
    ort_kurz: str
    web: str
    gisa: str
    fn: str
    gericht: str
    tagline: str
    datenschutz_url: str | None
    datenschutz_hinweis: str | None
    datenschutz_hinweis_en: str | None

    model_config = ConfigDict(from_attributes=True)


class UserLetterSenderUpdate(BaseModel):
    inhaber: RequiredLine
    rolle: RequiredLine
    # Plain text, as e-mail addresses are elsewhere in the app.
    email: RequiredLine
    termin_url: RequiredUrl


class UserLetterSenderRead(BaseModel):
    inhaber: str
    rolle: str
    email: str
    termin_url: str

    model_config = ConfigDict(from_attributes=True)
