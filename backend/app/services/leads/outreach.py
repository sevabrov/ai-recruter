"""
Outreach drafting (spec §1, item 11).

The words come from an `OutreachWriter` (`outreach_writer.py`): the model when a
key is configured, localized templates otherwise — and the templates again
whenever the model fails, so opening the dialog always produces a draft. A draft
is written in one of the interface's languages, and switching language
translates the text the user has rather than writing a new one.

A draft also says where it goes. None of the three networks lets an app start a
conversation on a person's behalf (Instagram and Messenger only answer people who
wrote first; LinkedIn's messaging API is partner-only), so the message is sent by
the user, from their own account, in their own browser. What this module can do
is make that one click: the address that opens the conversation, and a text that
fits the channel's limits before it is pasted there.
"""

import re
import uuid
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from app.core.errors import ProviderError
from app.core.logging import get_logger
from app.models.common import OutreachChannel, OutreachLanguage, OutreachTone, Platform
from app.models.lead import Lead, LeadPlatform, OutreachMessage, OutreachRecipient
from app.services.leads.outreach_writer import (
    DraftRequest,
    DraftText,
    OutreachWriter,
    TemplateOutreachWriter,
    shorten,
    tidy,
)

log = get_logger(__name__)

#: The network each direct-message channel belongs to.
CHANNEL_PLATFORM: dict[OutreachChannel, Platform] = {
    OutreachChannel.INSTAGRAM_DM: Platform.INSTAGRAM,
    OutreachChannel.FACEBOOK_DM: Platform.FACEBOOK,
    OutreachChannel.LINKEDIN_DM: Platform.LINKEDIN,
}

#: The longest text each channel accepts in one message. Instagram's is the
#: tightest; LinkedIn takes far more than anyone should send a stranger.
MAX_LENGTH: dict[OutreachChannel, int] = {
    OutreachChannel.INSTAGRAM_DM: 1000,
    OutreachChannel.FACEBOOK_DM: 2000,
    OutreachChannel.LINKEDIN_DM: 8000,
}

#: A LinkedIn connection request's note: 200 characters on a free account (300 on
#: Premium). The free limit, so the note fits whichever account pastes it.
INVITE_NOTE_MAX_LENGTH = 200

#: First path segments on facebook.com that are not a person's username.
FACEBOOK_NOT_A_USERNAME = {"profile.php", "people", "pages", "pg", "groups", "share"}

USERNAME_SHAPE = re.compile(r"^[\w.\-]{1,100}$")


class OutreachService:
    def __init__(self, writer: OutreachWriter | None = None) -> None:
        self._templates = TemplateOutreachWriter()
        self._writer: OutreachWriter = writer or self._templates

    @property
    def writer_name(self) -> str:
        return self._writer.name

    async def draft(
        self,
        lead: Lead,
        *,
        channel: OutreachChannel,
        tone: OutreachTone,
        language: OutreachLanguage,
        translate: DraftText | None = None,
    ) -> OutreachMessage:
        """
        A new draft, or — with `translate` — the user's current text in `language`.
        """
        linkedin = channel is OutreachChannel.LINKEDIN_DM
        request = DraftRequest(
            lead=lead,
            channel=channel,
            tone=tone,
            language=language,
            max_length=MAX_LENGTH.get(channel),
            invite_note_max_length=INVITE_NOTE_MAX_LENGTH if linkedin else None,
        )
        writer = self._writer
        try:
            text = await (
                writer.translate(request, translate) if translate else writer.write(request)
            )
        except ProviderError as error:
            log.warning(
                "outreach_writer_failed",
                extra={"writer": writer.name, "error": str(error), "lead_id": lead.id},
            )
            writer = self._templates
            text = self._templates.compose(request)

        return OutreachMessage(
            id=f"msg_{uuid.uuid4().hex[:10]}",
            lead_id=lead.id,
            channel=channel,
            tone=tone,
            language=language.value,
            subject=text.subject if channel is OutreachChannel.EMAIL else None,
            body=shorten(tidy(text.body), request.max_length),
            recipient=recipient(lead, channel),
            max_length=request.max_length,
            invite_note=(
                shorten(tidy(text.invite_note), INVITE_NOTE_MAX_LENGTH)
                if linkedin and text.invite_note
                else None
            ),
            invite_note_max_length=request.invite_note_max_length,
            writer=writer.name,
            created_at=datetime.now(UTC),
        )


def recipient(lead: Lead, channel: OutreachChannel) -> OutreachRecipient | None:
    """Where a message on this channel goes, or None if the lead is not there."""
    if channel is OutreachChannel.EMAIL:
        email = lead.contacts.email
        return OutreachRecipient(address=email) if email else None

    platform = CHANNEL_PLATFORM[channel]
    profile = next((entry for entry in lead.platforms if entry.platform is platform), None)
    if profile is None:
        return None

    username = _username(profile)
    address = username or (profile.handle or "").lstrip("@") or profile.url
    chat_url = None
    if username and platform is Platform.INSTAGRAM:
        chat_url = f"https://ig.me/m/{username}"
    elif username and platform is Platform.FACEBOOK:
        chat_url = f"https://m.me/{username}"
    # LinkedIn's compose address needs the member's internal id, which a public
    # page does not show: the profile is where the "Message" button is.
    return OutreachRecipient(address=address, profile_url=profile.url, chat_url=chat_url)


def _username(profile: LeadPlatform) -> str | None:
    """
    The account name the profile address spells out, or None.

    Read from the address rather than the stored handle: the address is what the
    platform itself serves, while a handle may be a display form ("@anna") or, on
    Facebook, a page title.
    """
    parts = urlsplit(profile.url)
    segments = [unquote(segment) for segment in parts.path.split("/") if segment]
    if not segments:
        return None

    if profile.platform is Platform.LINKEDIN:
        candidate = segments[1] if len(segments) > 1 and segments[0] == "in" else None
    elif profile.platform is Platform.FACEBOOK:
        # `profile.php?id=…` and `people/Name/123` name nobody m.me can open.
        first = segments[0]
        candidate = None if first.casefold() in FACEBOOK_NOT_A_USERNAME else first
    else:
        candidate = segments[0].lstrip("@")

    if candidate and USERNAME_SHAPE.match(candidate) and not candidate.isdigit():
        return candidate
    return None
