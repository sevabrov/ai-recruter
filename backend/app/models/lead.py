"""
Lead domain model (spec §25, §16).

Field names are shared with the API schemas one-for-one, so the mapping between
this layer and `schemas/lead.py` stays a rename-free `model_validate`. In Phase 3
these classes become SQLAlchemy models with the same columns.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from app.models.common import (
    GeoLocation,
    LeadStatus,
    OutreachChannel,
    OutreachTone,
    Platform,
)
from app.models.source import LeadSource


class LeadPlatform(BaseModel):
    platform: Platform
    handle: str | None = None
    url: str
    followers: int | None = None


class LeadSignal(BaseModel):
    """
    Never a bare boolean (spec §16): a signal carries how sure we are, the quote
    that convinced us and where that quote came from.
    """

    #: The requirement this answers: a built-in signal ("mlm", "location") or a
    #: requirement written for the search ("r1"). Plain text, so searches with
    #: requirements of their own and the leads recorded before both read.
    type: str
    #: The requirement's name as the client wrote it; empty for a built-in signal.
    label: str | None = None
    detected: bool
    confidence: float = Field(ge=0, le=1)
    evidence: str | None = None
    source_url: str | None = None
    source_platform: Platform | None = None


class ScoreComponent(BaseModel):
    """One row of the explainable breakdown (spec §38): `+18 of 20 Recruiting`."""

    type: str
    label: str | None = None
    awarded: int
    max: int


class LeadContacts(BaseModel):
    email: str | None = None
    website: str | None = None
    phone: str | None = None


class LeadNote(BaseModel):
    id: str
    body: str
    author: str
    created_at: datetime


class SentOutreach(BaseModel):
    """
    A message the user says they sent (spec §1, item 11).

    Sending happens in the user's own Instagram, Facebook or LinkedIn, so the app
    cannot see it go out: this is the user's record of it, written when they
    confirm. It keeps the words as sent — edited, not as drafted — and where to,
    so a second message to the same person can be seen coming.
    """

    id: str
    channel: OutreachChannel
    tone: OutreachTone
    language: str
    subject: str | None = None
    body: str
    #: Who it went to on that channel: a handle, a profile address or an email.
    recipient: str | None = None
    #: The template the message was written from, if any.
    template_id: str | None = None
    sent_at: datetime


class LeadSighting(BaseModel):
    """
    Another time this person was found: the lead the same person became in a
    search (usually another one). Read from the store, never written.
    """

    lead_id: str
    search_id: str
    search_name: str
    found_at: datetime
    score: int


class Lead(BaseModel):
    id: str
    # Ownership lives on the entity but never leaves the API layer (spec §55).
    user_id: str
    search_id: str
    search_name: str

    name: str
    headline: str
    company: str | None = None
    location: GeoLocation | None = None
    languages: list[str] = Field(default_factory=list)

    score: int
    score_breakdown: list[ScoreComponent] = Field(default_factory=list)

    platforms: list[LeadPlatform] = Field(default_factory=list)
    summary: str
    signals: list[LeadSignal] = Field(default_factory=list)
    sources: list[LeadSource] = Field(default_factory=list)
    contacts: LeadContacts = Field(default_factory=LeadContacts)

    status: LeadStatus = LeadStatus.NEW
    saved: bool = False
    archived: bool = False
    notes: list[LeadNote] = Field(default_factory=list)
    #: Oldest first, like notes. Appended through the repository, never rewritten.
    outreach: list[SentOutreach] = Field(default_factory=list)

    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime | None = None

    #: Canonical URLs this person was merged from (spec §45).
    merged_urls: list[str] = Field(default_factory=list)

    #: The person behind this lead, shared by every lead the same person became in
    #: any of the user's searches. Set by the store when the lead is saved: one
    #: search's deduplication cannot see the others, the store can.
    person_id: str | None = None
    #: What identifies the person — profile addresses, handles, email, website —
    #: as `deduplicator.merge_keys` writes them. The store links leads on these.
    identity_keys: list[str] = Field(default_factory=list)
    #: The other leads of the same person, oldest first. Filled on read only.
    seen_in: list[LeadSighting] = Field(default_factory=list)

    def detected_signals(self) -> set[str]:
        return {signal.type for signal in self.signals if signal.detected}


class OutreachRecipient(BaseModel):
    """
    Where a message on a channel goes, and how to get there in one click.

    `chat_url` opens a conversation with the person in the user's own logged-in
    browser (`ig.me/m/…`, `m.me/…`); when a channel has no such address — LinkedIn
    without the member's internal id, a Facebook profile known only by number — it
    is None and `profile_url` is where the user presses "Message" themselves.
    """

    #: The handle without "@", the LinkedIn slug, or the email address.
    address: str
    profile_url: str | None = None
    chat_url: str | None = None


class OutreachMessage(BaseModel):
    id: str
    lead_id: str
    channel: OutreachChannel
    tone: OutreachTone
    language: str
    subject: str | None = None
    body: str
    #: None when the lead has no profile or address on this channel.
    recipient: OutreachRecipient | None = None
    #: The longest message the channel takes; None for email.
    max_length: int | None = None
    #: LinkedIn only: the short note for a connection request, for when the person
    #: is not a first-degree connection and a message cannot be sent at all.
    invite_note: str | None = None
    invite_note_max_length: int | None = None
    #: Who wrote the words: "openai" or "template" — never dressed up as the other.
    writer: str = "template"
    #: The team's template the draft was filled from, if any.
    template_id: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
