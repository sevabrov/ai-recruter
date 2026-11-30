"""
Outreach: a draft that knows where it goes, and the record of it going out.

The app does not send anything — none of the networks lets it start a
conversation on a person's behalf — so what is tested is the one-click path: the
address that opens the chat, a text that fits the channel, and the lead becoming
*contacted* once the user says the message went out.
"""

import asyncio

import pytest

from app.models.common import OutreachChannel, OutreachLanguage, OutreachTone, Platform
from app.models.lead import Lead, LeadPlatform, LeadSignal
from app.services.extraction.language import detect_codes
from app.services.leads.outreach import INVITE_NOTE_MAX_LENGTH, OutreachService, recipient
from app.services.leads.outreach_writer import DraftText


def lead_on(client, platform: str) -> dict:
    leads = client.get("/leads", params={"platform": platform, "page_size": 100}).json()["items"]
    assert leads, f"the test workspace has no lead on {platform}"
    return leads[0]


def profile(lead: dict, platform: str) -> dict:
    return next(entry for entry in lead["platforms"] if entry["platform"] == platform)


def draft(
    client, lead: dict, channel: str, tone: str = "warm", language: str = "en", **extra
) -> dict:
    response = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"channel": channel, "tone": tone, "language": language, **extra},
    )
    assert response.status_code == 200
    return response.json()


# --------------------------------------------------------------------- drafts


def test_an_instagram_draft_opens_the_conversation_with_that_account(client):
    lead = lead_on(client, "instagram")
    handle = profile(lead, "instagram")["url"].rstrip("/").rsplit("/", 1)[-1]

    message = draft(client, lead, "instagram_dm")

    assert message["recipient"]["chatUrl"] == f"https://ig.me/m/{handle}"
    assert message["recipient"]["address"] == handle
    assert len(message["body"]) <= message["maxLength"] == 1000
    assert message.get("inviteNote") is None


def test_a_facebook_draft_opens_messenger(client):
    lead = lead_on(client, "facebook")
    username = profile(lead, "facebook")["url"].rstrip("/").rsplit("/", 1)[-1]

    message = draft(client, lead, "facebook_dm")

    assert message["recipient"]["chatUrl"] == f"https://m.me/{username}"
    assert message["maxLength"] == 2000


def test_a_linkedin_draft_points_at_the_profile_and_brings_a_short_invite_note(client):
    lead = lead_on(client, "linkedin")

    message = draft(client, lead, "linkedin_dm", tone="formal")

    assert message["recipient"]["profileUrl"] == profile(lead, "linkedin")["url"]
    assert message["recipient"].get("chatUrl") is None  # no public compose address
    assert message["inviteNote"].startswith("Dear ")
    assert len(message["inviteNote"]) <= message["inviteNoteMaxLength"] == 200


def test_a_channel_the_lead_is_not_on_has_no_recipient(client):
    leads = client.get("/leads", params={"page_size": 100}).json()["items"]
    lead = next(
        entry for entry in leads if all(p["platform"] != "facebook" for p in entry["platforms"])
    )

    message = draft(client, lead, "facebook_dm")

    assert message.get("recipient") is None
    assert message["body"]  # the text is still written: it can be copied anyway


# ------------------------------------------------------------- languages


def test_only_the_interface_languages_can_be_asked_for(client):
    lead = lead_on(client, "instagram")

    response = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"channel": "instagram_dm", "tone": "warm", "language": "Spanish"},
    )

    assert response.status_code == 422


@pytest.mark.parametrize("language", ["uk", "en", "ru"])
def test_a_draft_is_written_in_the_language_asked_for(client, language):
    lead = lead_on(client, "instagram")

    message = draft(client, lead, "instagram_dm", language=language)

    assert message["language"] == language
    assert message["writer"] == "template"  # no key in the test settings
    assert detect_codes(message["body"])[0] == language


def test_a_warm_draft_has_emojis_and_no_holes(client):
    lead = lead_on(client, "instagram")

    message = draft(client, lead, "instagram_dm", language="uk")

    assert any(emoji in message["body"] for emoji in ("👋", "✨", "🙂"))
    assert "\n\n\n" not in message["body"]
    assert "  " not in message["body"]


def test_a_formal_draft_has_no_emojis(client):
    lead = lead_on(client, "instagram")

    message = draft(client, lead, "instagram_dm", tone="formal", language="uk")

    assert not any(emoji in message["body"] for emoji in ("👋", "✨", "🙂", "☕"))


def test_evidence_in_another_language_is_not_pasted_into_the_draft():
    spanish = "Me encanta el maquillaje y busco gente para mi equipo de belleza en Madrid"
    lead = person(
        signals=[LeadSignal(type="beauty", detected=True, confidence=0.9, evidence=spanish)],
    )

    message = asyncio.run(
        OutreachService().draft(
            lead,
            channel=OutreachChannel.INSTAGRAM_DM,
            tone=OutreachTone.WARM,
            language=OutreachLanguage.UK,
        )
    )

    assert "maquillaje" not in message.body
    assert "б'юті" in message.body


def test_switching_language_keeps_the_draft_in_the_new_language(client):
    lead = lead_on(client, "linkedin")
    english = draft(client, lead, "linkedin_dm", tone="formal", language="en")

    russian = draft(
        client,
        lead,
        "linkedin_dm",
        tone="formal",
        language="ru",
        translate={"body": english["body"], "inviteNote": english["inviteNote"]},
    )

    assert russian["language"] == "ru"
    assert detect_codes(russian["body"])[0] == "ru"
    assert russian["inviteNote"].startswith("Добрый день")


def test_the_service_falls_back_to_templates_when_the_model_fails():
    from app.core.errors import ProviderUnavailableError

    class Broken:
        name = "openai"

        async def write(self, request):
            raise ProviderUnavailableError("down", provider="openai")

        async def translate(self, request, text: DraftText):
            raise ProviderUnavailableError("down", provider="openai")

    message = asyncio.run(
        OutreachService(Broken()).draft(
            person(),
            channel=OutreachChannel.INSTAGRAM_DM,
            tone=OutreachTone.WARM,
            language=OutreachLanguage.RU,
        )
    )

    assert message.writer == "template"
    assert message.body.startswith("Привет, Ana!")


# ------------------------------------------------------------- the record


def test_a_sent_message_is_kept_and_the_lead_becomes_contacted(client):
    lead = lead_on(client, "instagram")
    message = draft(client, lead, "instagram_dm")
    edited = message["body"] + "\n\nP.S. Loved your last reel."

    response = client.post(
        f"/leads/{lead['id']}/outreach/sent",
        json={
            "channel": "instagram_dm",
            "tone": "warm",
            "language": "en",
            "body": edited,
            "recipient": message["recipient"]["address"],
        },
    )

    assert response.status_code == 200
    after = client.get(f"/leads/{lead['id']}").json()
    assert after["status"] == "contacted"
    assert len(after["outreach"]) == 1
    sent = after["outreach"][0]
    assert sent["body"] == edited  # the words as sent, not as drafted
    assert sent["channel"] == "instagram_dm"
    assert sent["recipient"] == message["recipient"]["address"]
    assert sent["sentAt"]


def test_messages_are_listed_oldest_first(client):
    lead = lead_on(client, "linkedin")
    for body in ("First", "Second"):
        client.post(
            f"/leads/{lead['id']}/outreach/sent",
            json={"channel": "linkedin_dm", "tone": "direct", "language": "English", "body": body},
        )

    bodies = [m["body"] for m in client.get(f"/leads/{lead['id']}").json()["outreach"]]
    assert bodies == ["First", "Second"]


def test_an_empty_message_cannot_be_recorded(client):
    lead = lead_on(client, "instagram")

    response = client.post(
        f"/leads/{lead['id']}/outreach/sent",
        json={"channel": "instagram_dm", "tone": "warm", "language": "English", "body": ""},
    )

    assert response.status_code == 422


def test_recording_for_an_unknown_lead_is_a_404(client):
    response = client.post(
        "/leads/lead_nobody/outreach/sent",
        json={"channel": "email", "tone": "warm", "language": "English", "body": "Hi"},
    )

    assert response.status_code == 404


# ---------------------------------------------------------- recipient rules


def person(
    *platforms: LeadPlatform,
    evidence_length: int = 0,
    city: str | None = None,
    email: str | None = None,
    signals: list[LeadSignal] | None = None,
) -> Lead:
    return Lead.model_validate(
        {
            "id": "lead_x",
            "user_id": "u",
            "search_id": "s",
            "search_name": "S",
            "name": "Ana Ruiz",
            "headline": "x" * evidence_length or "Beauty team lead",
            "score": 50,
            "summary": "",
            "platforms": [p.model_dump() for p in platforms],
            "location": {"city": city} if city else None,
            "contacts": {"email": email},
            "signals": [s.model_dump() for s in signals or []],
        }
    )


def test_a_facebook_profile_known_only_by_number_has_no_chat_address():
    for url in (
        "https://www.facebook.com/profile.php?id=100012345678",
        "https://www.facebook.com/people/Ana-Ruiz/100012345678/",
        "https://www.facebook.com/100012345678",
    ):
        lead = person(LeadPlatform(platform=Platform.FACEBOOK, url=url))

        target = recipient(lead, OutreachChannel.FACEBOOK_DM)

        assert target is not None and target.chat_url is None
        assert target.profile_url == url


def test_the_instagram_username_comes_from_the_address_not_the_display_handle():
    lead = person(
        LeadPlatform(
            platform=Platform.INSTAGRAM,
            handle="@Ana Ruiz | Beauty",
            url="https://www.instagram.com/ana.ruiz.beauty/",
        )
    )

    target = recipient(lead, OutreachChannel.INSTAGRAM_DM)

    assert target is not None
    assert target.chat_url == "https://ig.me/m/ana.ruiz.beauty"


def test_email_goes_to_the_address_on_the_profile():
    lead = person(email="ana@example.com")

    target = recipient(lead, OutreachChannel.EMAIL)

    assert target is not None and target.address == "ana@example.com"


def test_long_evidence_still_fits_instagram_and_the_invite_note_stays_short():
    lead = person(
        LeadPlatform(platform=Platform.LINKEDIN, url="https://www.linkedin.com/in/ana-ruiz/"),
        evidence_length=3000,
        city="San Cristóbal de La Laguna, Santa Cruz de Tenerife, Canarias, España",
    )
    service = OutreachService()

    instagram = asyncio.run(
        service.draft(
            lead,
            channel=OutreachChannel.INSTAGRAM_DM,
            tone=OutreachTone.WARM,
            language=OutreachLanguage.EN,
        )
    )
    linkedin = asyncio.run(
        service.draft(
            lead,
            channel=OutreachChannel.LINKEDIN_DM,
            tone=OutreachTone.WARM,
            language=OutreachLanguage.EN,
        )
    )

    assert len(instagram.body) <= 1000
    assert linkedin.invite_note is not None
    assert len(linkedin.invite_note) <= INVITE_NOTE_MAX_LENGTH
    assert linkedin.invite_note.startswith("Hi Ana!")
