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
from collections.abc import Awaitable
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from app.core.errors import ProviderError
from app.core.logging import get_logger
from app.models.common import OutreachChannel, OutreachLanguage, OutreachTone, Platform
from app.models.lead import Lead, LeadPlatform, OutreachMessage, OutreachRecipient
from app.models.template import OutreachTemplate
from app.services.leads import placeholders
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

    @property
    def paid(self) -> bool:
        """Whether drafting calls a paid model (and is charged for)."""
        return self._writer is not self._templates

    async def draft(
        self,
        lead: Lead,
        *,
        channel: OutreachChannel,
        tone: OutreachTone,
        language: OutreachLanguage,
        translate: DraftText | None = None,
        template: OutreachTemplate | None = None,
    ) -> OutreachMessage:
        """
        A new draft; with `template`, the team's template filled in for this
        lead; with `translate`, the user's current text in `language`.

        A template is filled in its own language and then translated when another
        is asked for. Without a model nothing can be translated, so the draft
        stays in the template's language — the message says which — rather than
        be swapped for a built-in text the team never wrote.
        """
        request = self._request(lead, channel=channel, tone=tone, language=language)
        writer = self._writer

        if template is not None and (translate is None or writer is self._templates):
            own = replace(request, language=template.language)
            writer, text = await self._fill(own, template)
            request = own
            if language != template.language and writer is not self._templates:
                wanted = replace(own, language=language)
                translated = await self._try(writer.translate(wanted, text), lead=lead)
                if translated is not None:
                    request, text = wanted, translated
        else:
            try:
                text = await (
                    writer.translate(request, translate) if translate else writer.write(request)
                )
            except ProviderError as error:
                self._failed(writer, error, lead)
                writer = self._templates
                text = self._templates.compose(request)

        if template is not None:
            text = self._complete_from_builtin(request, text)

        linkedin = channel is OutreachChannel.LINKEDIN_DM
        return OutreachMessage(
            id=f"msg_{uuid.uuid4().hex[:10]}",
            lead_id=lead.id,
            channel=channel,
            tone=tone,
            language=request.language.value,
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
            template_id=template.id if template else None,
            created_at=datetime.now(UTC),
        )

    async def templatize(
        self, lead: Lead, text: DraftText, *, language: OutreachLanguage
    ) -> DraftText:
        """
        A message written to `lead`, with their name, place, company and the
        sentence about them made placeholders — a template to check and save.
        """
        request = self._request(
            lead, channel=OutreachChannel.INSTAGRAM_DM, tone=OutreachTone.WARM, language=language
        )
        result = await self._try(self._writer.templatize(request, text), lead=lead)
        if result is None:
            result = await self._templates.templatize(request, text)

        def clean(value: str | None) -> str | None:
            return placeholders.normalize(tidy(value)) or None

        return DraftText(
            body=clean(result.body) or "",
            subject=clean(result.subject),
            invite_note=clean(result.invite_note),
        )

    # ------------------------------------------------------------- internals
    @staticmethod
    def _request(
        lead: Lead,
        *,
        channel: OutreachChannel,
        tone: OutreachTone,
        language: OutreachLanguage,
    ) -> DraftRequest:
        linkedin = channel is OutreachChannel.LINKEDIN_DM
        return DraftRequest(
            lead=lead,
            channel=channel,
            tone=tone,
            language=language,
            max_length=MAX_LENGTH.get(channel),
            invite_note_max_length=INVITE_NOTE_MAX_LENGTH if linkedin else None,
        )

    async def _fill(
        self, request: DraftRequest, template: OutreachTemplate
    ) -> tuple[OutreachWriter, DraftText]:
        words = DraftText(
            body=template.body, subject=template.subject, invite_note=template.invite_note
        )
        filled = await self._try(self._writer.fill(request, words), lead=request.lead)
        if filled is not None:
            # Whatever the model left in braces is filled plainly, never sent.
            return self._writer, self._templates.fill_plainly(request, filled)
        return self._templates, self._templates.fill_plainly(request, words)

    def _complete_from_builtin(self, request: DraftRequest, text: DraftText) -> DraftText:
        """A template without an email subject or a LinkedIn note borrows the built-in one."""
        needs_subject = request.channel is OutreachChannel.EMAIL and not text.subject
        needs_note = bool(request.invite_note_max_length) and not text.invite_note
        if not (needs_subject or needs_note):
            return text
        builtin = self._templates.compose(request)
        return replace(
            text,
            subject=text.subject or builtin.subject,
            invite_note=text.invite_note or builtin.invite_note,
        )

    async def _try[T](self, work: Awaitable[T], *, lead: Lead | None = None) -> T | None:
        try:
            return await work
        except ProviderError as error:
            self._failed(self._writer, error, lead)
            return None

    @staticmethod
    def _failed(writer: OutreachWriter, error: ProviderError, lead: Lead | None) -> None:
        log.warning(
            "outreach_writer_failed",
            extra={
                "writer": writer.name,
                "error": str(error),
                "lead_id": lead.id if lead else None,
            },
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
