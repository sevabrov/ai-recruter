"""Lead API schemas (spec §19, §16, §57)."""

from datetime import datetime

from pydantic import Field

from app.models.common import (
    LeadStatus,
    OutreachChannel,
    OutreachLanguage,
    OutreachTone,
    Platform,
)
from app.schemas.common import CamelModel
from app.schemas.search import GeoLocationSchema


class LeadPlatformSchema(CamelModel):
    platform: Platform
    handle: str | None = None
    url: str
    followers: int | None = None


class LeadSignalSchema(CamelModel):
    """Evidence travels with the signal (spec §16) so the UI can show the quote."""

    #: A built-in signal or a requirement of the search's own.
    type: str
    #: The requirement's name as the client wrote it; absent for a built-in signal.
    label: str | None = None
    detected: bool
    confidence: float
    evidence: str | None = None
    source_url: str | None = None
    source_platform: Platform | None = None


class LeadSourceSchema(CamelModel):
    id: str
    platform: Platform
    url: str
    title: str
    snippet: str
    discovered_at: datetime
    #: "page", or "post" for something the person published themselves.
    kind: str = "page"
    published_at: datetime | None = None


class ScoreComponentSchema(CamelModel):
    type: str
    label: str | None = None
    awarded: int
    max: int


class LeadContactsSchema(CamelModel):
    email: str | None = None
    website: str | None = None
    phone: str | None = None


class LeadNoteSchema(CamelModel):
    id: str
    body: str
    author: str
    created_at: datetime


class SentOutreachSchema(CamelModel):
    id: str
    channel: OutreachChannel
    tone: OutreachTone
    language: str
    subject: str | None = None
    body: str
    recipient: str | None = None
    template_id: str | None = None
    sent_at: datetime


class LeadSightingSchema(CamelModel):
    """Another lead the same person became, in this or another search."""

    lead_id: str
    search_id: str
    search_name: str
    found_at: datetime
    score: int


class LeadOut(CamelModel):
    """
    `user_id` and the internal merge trail are deliberately absent: the browser
    gets what it renders and nothing more.
    """

    id: str
    search_id: str
    search_name: str

    name: str
    headline: str
    company: str | None = None
    location: GeoLocationSchema | None = None
    languages: list[str]

    score: int
    score_breakdown: list[ScoreComponentSchema]

    platforms: list[LeadPlatformSchema]
    summary: str
    signals: list[LeadSignalSchema]
    sources: list[LeadSourceSchema]
    contacts: LeadContactsSchema

    status: LeadStatus
    saved: bool
    archived: bool
    notes: list[LeadNoteSchema]
    outreach: list[SentOutreachSchema] = Field(default_factory=list)

    created_at: datetime
    updated_at: datetime | None = None

    #: The person, shared by every lead they became across searches.
    person_id: str | None = None
    #: Their other leads, oldest first: where else, and when, they were found.
    seen_in: list[LeadSightingSchema] = Field(default_factory=list)


class UpdateLeadIn(CamelModel):
    """`PATCH /leads/:id` — every field optional, only what is sent changes."""

    status: LeadStatus | None = None
    saved: bool | None = None
    archived: bool | None = None


class AddNoteIn(CamelModel):
    body: str = Field(min_length=1, max_length=4000)


class OutreachTextIn(CamelModel):
    """The text the user has in the dialog now, edits included."""

    subject: str | None = Field(default=None, max_length=300)
    body: str = Field(min_length=1, max_length=8000)
    invite_note: str | None = Field(default=None, max_length=1000)


class OutreachIn(CamelModel):
    channel: OutreachChannel
    tone: OutreachTone
    #: One of the interface's languages: the draft is written in it.
    language: OutreachLanguage
    #: Present on a language switch: translate this text instead of writing anew.
    translate: OutreachTextIn | None = None
    #: Fill in this team template instead of writing a message from scratch.
    template_id: str | None = Field(default=None, max_length=64)


class OutreachRecipientSchema(CamelModel):
    address: str
    profile_url: str | None = None
    chat_url: str | None = None


class OutreachOut(CamelModel):
    id: str
    lead_id: str
    channel: OutreachChannel
    tone: OutreachTone
    language: str
    subject: str | None = None
    body: str
    recipient: OutreachRecipientSchema | None = None
    max_length: int | None = None
    invite_note: str | None = None
    invite_note_max_length: int | None = None
    writer: str
    template_id: str | None = None
    created_at: datetime


class SentOutreachIn(CamelModel):
    """
    `POST /leads/:id/outreach/sent` — the message as the user actually sent it,
    which may differ from the draft: they can edit it before pasting.
    """

    channel: OutreachChannel
    tone: OutreachTone
    language: str = Field(min_length=2, max_length=40)
    subject: str | None = Field(default=None, max_length=300)
    body: str = Field(min_length=1, max_length=8000)
    recipient: str | None = Field(default=None, max_length=500)
    template_id: str | None = Field(default=None, max_length=64)


class LeadFacetsOut(CamelModel):
    """Filter options derived from the data actually present."""

    countries: list[str]
    platforms: list[Platform]
