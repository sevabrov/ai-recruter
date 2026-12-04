"""
The team's message templates: written once, filled in for each person.

A template is the team's own words. Filling it in may change the placeholders —
the person's name, place, company, one sentence about them — and nothing else; a
template that comes back reworded is not the team's template any more.
"""

import asyncio
import json

import httpx

from app.models.common import OutreachChannel, OutreachLanguage, OutreachTone
from app.models.lead import Lead
from app.models.template import OutreachTemplate
from app.services.leads import placeholders
from app.services.leads.outreach import OutreachService
from app.services.leads.outreach_writer import OpenAIOutreachWriter
from tests.test_outreach import draft, lead_on

UK_TEMPLATE = (
    "Привіт, {ім'я}! 👋\n\n{про_людину}\n\n"
    "Ми зараз шукаємо людей у команду у {місто}. Маєте 15 хвилин на дзвінок цього тижня?"
)


def create(client, **fields) -> dict:
    payload = {"name": "Перший контакт", "language": "uk", "body": UK_TEMPLATE, **fields}
    response = client.post("/outreach-templates", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


# -------------------------------------------------------------------- storage


def test_a_template_is_kept_with_its_placeholders_in_one_spelling(client):
    template = create(client)

    assert template["body"].startswith("Привіт, {name}! 👋\n\n{about}")
    assert "у {city}." in template["body"]
    assert client.get("/outreach-templates").json() == [template]


def test_a_placeholder_that_does_not_exist_is_refused(client):
    response = client.post(
        "/outreach-templates",
        json={"name": "Typo", "language": "en", "body": "Hi {nmae}, how are you?"},
    )
    assert response.status_code == 422
    assert "{nmae}" in response.text


def test_one_template_is_the_default_and_it_comes_first(client):
    first = create(client, name="First", isDefault=True)
    second = create(client, name="Second", isDefault=True)

    listed = client.get("/outreach-templates").json()
    assert [t["id"] for t in listed] == [second["id"], first["id"]]
    assert [t["isDefault"] for t in listed] == [True, False]


def test_a_template_is_changed_field_by_field_and_removed(client):
    template = create(client, subject="Про команду, {name}")

    changed = client.patch(
        f"/outreach-templates/{template['id']}", json={"name": "Renamed", "subject": None}
    ).json()
    assert (changed["name"], changed.get("subject"), changed["body"]) == (
        "Renamed",
        None,
        template["body"],
    )

    assert client.delete(f"/outreach-templates/{template['id']}").status_code == 204
    assert client.delete(f"/outreach-templates/{template['id']}").status_code == 404
    assert client.get("/outreach-templates").json() == []


# --------------------------------------------------------------------- drafts


def test_a_draft_from_a_template_keeps_the_teams_words_and_fills_in_the_person(client):
    template = create(client)
    lead = lead_on(client, "instagram")
    first = lead["name"].split(" ")[0]

    message = draft(client, lead, "instagram_dm", language="uk", templateId=template["id"])

    assert message["templateId"] == template["id"]
    assert message["body"].startswith(f"Привіт, {first}! 👋")
    assert "Маєте 15 хвилин на дзвінок цього тижня?" in message["body"]
    assert "{" not in message["body"]


def test_without_a_model_a_template_stays_in_its_own_language(client):
    """Nothing can translate it, and a built-in text is not the team's template."""
    template = create(client)
    lead = lead_on(client, "instagram")

    message = draft(client, lead, "instagram_dm", language="en", templateId=template["id"])
    assert message["language"] == "uk"
    assert "Маєте 15 хвилин" in message["body"]

    switched = draft(
        client,
        lead,
        "instagram_dm",
        language="en",
        templateId=template["id"],
        translate={"body": message["body"]},
    )
    assert switched["language"] == "uk"
    assert "Маєте 15 хвилин" in switched["body"]


def test_a_template_without_a_subject_or_note_borrows_the_built_in_ones(client):
    template = create(client)
    lead = lead_on(client, "linkedin")

    message = draft(client, lead, "linkedin_dm", language="uk", templateId=template["id"])

    assert message["inviteNote"]
    assert len(message["inviteNote"]) <= message["inviteNoteMaxLength"]


def test_an_unknown_template_is_a_404(client):
    lead = lead_on(client, "instagram")
    response = client.post(
        f"/leads/{lead['id']}/outreach",
        json={"channel": "instagram_dm", "tone": "warm", "language": "uk", "templateId": "tpl_x"},
    )
    assert response.status_code == 404


def test_a_sent_message_remembers_its_template(client):
    template = create(client)
    lead = lead_on(client, "instagram")
    message = draft(client, lead, "instagram_dm", language="uk", templateId=template["id"])

    sent = client.post(
        f"/leads/{lead['id']}/outreach/sent",
        json={
            "channel": "instagram_dm",
            "tone": "warm",
            "language": "uk",
            "body": message["body"],
            "templateId": template["id"],
        },
    ).json()

    assert sent["outreach"][-1]["templateId"] == template["id"]


# ------------------------------------------------------------ back to a template


def test_a_message_to_one_person_becomes_a_template_for_everybody(client):
    lead = next(
        lead
        for lead in client.get("/leads", params={"page_size": 200}).json()["items"]
        if (lead.get("location") or {}).get("city")
    )
    first = lead["name"].split(" ")[0]
    city = lead["location"]["city"]

    response = client.post(
        f"/leads/{lead['id']}/outreach/template",
        json={"language": "en", "body": f"Hi {first}! We are growing a team in {city}. Chat?"},
    )

    assert response.status_code == 200
    assert response.json()["body"] == "Hi {name}! We are growing a team in {city}. Chat?"
    assert client.get("/outreach-templates").json() == [], "nothing is saved yet"


def test_names_and_places_are_found_in_their_other_forms():
    facts = {"first_name": "Олена", "full_name": "Олена Петренко", "city": "Львів"}

    text = placeholders.templatize("Привіт, Олено! Ви у Львові? Олена Петренко, так?", facts)

    assert text == "Привіт, {name}! Ви у {city}? {name}, так?"


# ---------------------------------------------------------------- with a model


def person(**fields) -> Lead:
    return Lead.model_validate(
        {
            "id": "lead_x",
            "user_id": "u",
            "search_id": "s",
            "search_name": "S",
            "name": "Олена Петренко",
            "headline": "Б'юті-майстриня",
            "score": 80,
            "summary": "",
            "location": {"city": "Львів"},
            **fields,
        }
    )


def template() -> OutreachTemplate:
    return OutreachTemplate(
        id="tpl_1",
        user_id="user_demo",
        name="T",
        language=OutreachLanguage.UK,
        body=placeholders.normalize(UK_TEMPLATE) or "",
    )


def model_answering(body: str) -> OpenAIOutreachWriter:
    def handler(request: httpx.Request) -> httpx.Response:
        content = json.dumps({"subject": "", "body": body, "invite_note": ""})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return OpenAIOutreachWriter(
        "key", model="m", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def fill_with(writer: OpenAIOutreachWriter):
    return asyncio.run(
        OutreachService(writer).draft(
            person(),
            channel=OutreachChannel.INSTAGRAM_DM,
            tone=OutreachTone.WARM,
            language=OutreachLanguage.UK,
            template=template(),
        )
    )


def test_a_missing_place_takes_its_preposition_with_it():
    message = asyncio.run(
        OutreachService().draft(
            person(location=None),
            channel=OutreachChannel.INSTAGRAM_DM,
            tone=OutreachTone.WARM,
            language=OutreachLanguage.UK,
            template=template(),
        )
    )

    assert "Ми зараз шукаємо людей у команду. Маєте" in message.body


def test_the_model_puts_the_name_in_the_form_the_sentence_needs():
    filled = (
        "Привіт, Олено! 👋\n\nВаші роботи з макіяжем виглядають дуже професійно.\n\n"
        "Ми зараз шукаємо людей у команду у Львові. Маєте 15 хвилин на дзвінок цього тижня?"
    )

    message = fill_with(model_answering(filled))

    assert message.writer == "openai"
    assert message.body == filled


def test_a_template_the_model_reworded_is_filled_plainly_instead():
    message = fill_with(model_answering("Добрий день, Олено! Пропоную співпрацю. Напишіть мені."))

    assert message.writer == "template"
    assert message.body.startswith("Привіт, Олена! 👋")
    assert "у команду у Львів. Маєте 15 хвилин" in message.body


def test_doubled_braces_are_one_placeholder():
    assert placeholders.normalize("{{name}}, привіт! {{ім'я}} {{unknown}}") == (
        "{name}, привіт! {name} {{unknown}}"
    )
