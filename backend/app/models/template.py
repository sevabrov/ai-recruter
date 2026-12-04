"""
A message template the team wrote once and sends to many people.

The words are the team's; only the placeholders change from person to person —
`{name}`, `{city}`, `{country}`, `{company}` from the lead's profile, and
`{about}`, one sentence about what stands out on it. Templates are shared by the
author's own: private to the account that wrote it (spec §55).
"""

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from app.models.common import OutreachLanguage


class OutreachTemplate(BaseModel):
    id: str
    #: The account that wrote it; nobody else sees, fills in or changes it.
    user_id: str
    name: str
    #: The language the template is written in; a draft from it starts in it.
    language: OutreachLanguage
    #: Email only. Empty: the built-in subject line is used.
    subject: str | None = None
    body: str
    #: LinkedIn only: the connection-request note. Empty: the built-in one.
    invite_note: str | None = None
    #: Picked in the dialog when it opens, instead of a fresh AI draft.
    is_default: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
