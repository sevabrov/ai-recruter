"""Message templates over the wire (`/outreach-templates`)."""

from datetime import datetime

from pydantic import Field, field_validator

from app.models.common import OutreachLanguage
from app.schemas.common import CamelModel
from app.services.leads.placeholders import unknown_placeholders


def _known_placeholders(value: str | None) -> str | None:
    """A typo in braces would be sent to people as typed — refuse it instead."""
    unknown = unknown_placeholders(value)
    if unknown:
        raise ValueError(f"Unknown placeholder: {', '.join(unknown)}")
    return value


class TemplateOut(CamelModel):
    id: str
    name: str
    language: OutreachLanguage
    subject: str | None = None
    body: str
    invite_note: str | None = None
    is_default: bool
    created_at: datetime
    updated_at: datetime


class TemplateIn(CamelModel):
    name: str = Field(min_length=1, max_length=120)
    language: OutreachLanguage
    subject: str | None = Field(default=None, max_length=300)
    body: str = Field(min_length=1, max_length=8000)
    invite_note: str | None = Field(default=None, max_length=1000)
    is_default: bool = False

    _placeholders = field_validator("subject", "body", "invite_note")(_known_placeholders)

    @field_validator("name", "body")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Must not be blank")
        return value


class TemplatePatch(CamelModel):
    """Every field optional; only what is sent changes. `null` clears a subject or note."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    language: OutreachLanguage | None = None
    subject: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, min_length=1, max_length=8000)
    invite_note: str | None = Field(default=None, max_length=1000)
    is_default: bool | None = None

    _placeholders = field_validator("subject", "body", "invite_note")(_known_placeholders)


class TemplatizeIn(CamelModel):
    """A message written to one lead, to be turned into a template for everybody."""

    #: The language the message is in — the template keeps it.
    language: OutreachLanguage
    subject: str | None = Field(default=None, max_length=300)
    body: str = Field(min_length=1, max_length=8000)
    invite_note: str | None = Field(default=None, max_length=1000)


class TemplateTextOut(CamelModel):
    """A suggested template: nothing is saved until the user saves it."""

    language: OutreachLanguage
    subject: str | None = None
    body: str
    invite_note: str | None = None
