"""
One account's data is invisible to another (spec §55).

Anna runs a search and works on its leads; Boris, in the same workspace, tries
every way in. Each answer must be the one a missing record gets — a 404 or an
empty list — so not even the existence of Anna's data leaks.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.accounts import auth_settings, headers
from tests.conftest import MIHI_SPAIN, confirmed_start, wait_for

ANNA = headers("anna", "ws_team")
BORIS = headers("boris", "ws_team")


@pytest.fixture
def team(clean_database, catalogue):
    with TestClient(create_app(auth_settings(clean_database), catalogue)) as client:
        yield client


@pytest.fixture
def annas_search(team) -> dict:
    response = confirmed_start(team, "Anna's search", MIHI_SPAIN, headers=ANNA)
    assert response.status_code == 202, response.text
    search_id = response.json()["searchId"]
    deadline_payload = _wait(team, search_id)
    assert deadline_payload["status"] == "completed"
    leads = team.get(f"/searches/{search_id}/leads", headers=ANNA).json()["items"]
    assert leads, "the catalogue should give Anna someone to work on"
    return {"id": search_id, "lead": leads[0]["id"]}


def _wait(client: TestClient, search_id: str) -> dict:
    original = client.headers.copy()
    client.headers.update(ANNA)
    try:
        return wait_for(client, search_id)
    finally:
        client.headers.clear()
        client.headers.update(original)


def test_searches_are_private(team, annas_search):
    sid = annas_search["id"]
    assert [s["id"] for s in team.get("/searches", headers=ANNA).json()] == [sid]

    assert team.get("/searches", headers=BORIS).json() == []
    assert team.get(f"/searches/{sid}", headers=BORIS).status_code == 404
    assert team.get(f"/searches/{sid}/leads", headers=BORIS).status_code == 404
    assert team.get(f"/searches/{sid}/rejected", headers=BORIS).status_code == 404
    assert team.post(f"/searches/{sid}/cancel", headers=BORIS).status_code == 404


def test_leads_and_notes_are_private(team, annas_search):
    lead = annas_search["lead"]
    assert team.get("/leads", headers=BORIS).json()["total"] == 0
    assert team.get("/leads/facets", headers=BORIS).json() == {"countries": [], "platforms": []}
    assert team.get(f"/leads/{lead}", headers=BORIS).status_code == 404
    assert team.patch(f"/leads/{lead}", headers=BORIS, json={"saved": True}).status_code == 404
    assert team.post(f"/leads/{lead}/save", headers=BORIS).status_code == 404
    assert team.delete(f"/leads/{lead}/save", headers=BORIS).status_code == 404
    assert (
        team.post(f"/leads/{lead}/notes", headers=BORIS, json={"body": "mine now"}).status_code
        == 404
    )
    draft = {"channel": "instagram_dm", "tone": "warm", "language": "en"}
    assert team.post(f"/leads/{lead}/outreach", headers=BORIS, json=draft).status_code == 404
    sent = {**draft, "body": "Hello"}
    assert team.post(f"/leads/{lead}/outreach/sent", headers=BORIS, json=sent).status_code == 404

    # And Anna's lead is exactly as she left it.
    mine = team.get(f"/leads/{lead}", headers=ANNA).json()
    assert mine["saved"] is False
    assert mine["notes"] == []


def test_jobs_and_the_dashboard_are_private(team, annas_search):
    jobs = team.get("/jobs", headers=ANNA).json()["items"]
    assert len(jobs) == 1
    assert team.get("/jobs", headers=BORIS).json() == {"running": 0, "items": []}
    assert team.get(f"/jobs/{jobs[0]['id']}", headers=BORIS).status_code == 404

    board = team.get("/dashboard", headers=BORIS).json()
    assert board["stats"]["totalLeads"]["value"] == 0
    assert board["recentSearches"] == []


# ------------------------------------------------------------------ templates
def _template(client: TestClient, who: dict, name: str, *, default: bool = False) -> str:
    response = client.post(
        "/outreach-templates",
        headers=who,
        json={"name": name, "language": "en", "body": "Hi {name}", "isDefault": default},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_templates_are_private(team):
    annas = _template(team, ANNA, "Anna's")
    assert [t["id"] for t in team.get("/outreach-templates", headers=ANNA).json()] == [annas]
    assert team.get("/outreach-templates", headers=BORIS).json() == []
    assert (
        team.patch(f"/outreach-templates/{annas}", headers=BORIS, json={"name": "x"}).status_code
        == 404
    )
    assert team.delete(f"/outreach-templates/{annas}", headers=BORIS).status_code == 404
    assert team.get("/outreach-templates", headers=ANNA).json()[0]["name"] == "Anna's"


def test_a_new_default_only_replaces_the_authors_own(team):
    annas = _template(team, ANNA, "Anna's default", default=True)
    _template(team, BORIS, "Boris's default", default=True)
    boris_second = _template(team, BORIS, "Boris's newer default")
    team.patch(f"/outreach-templates/{boris_second}", headers=BORIS, json={"isDefault": True})

    anna = team.get("/outreach-templates", headers=ANNA).json()
    assert [(t["id"], t["isDefault"]) for t in anna] == [(annas, True)]
    boris = {
        t["name"]: t["isDefault"] for t in team.get("/outreach-templates", headers=BORIS).json()
    }
    assert boris == {"Boris's default": False, "Boris's newer default": True}


def test_someone_elses_template_cannot_be_filled_in(team, annas_search):
    """Boris uses Anna's template id on his own lead: as if it did not exist."""
    annas = _template(team, ANNA, "Anna's")
    response = confirmed_start(team, "Boris's search", MIHI_SPAIN, headers=BORIS)
    original = team.headers.copy()
    team.headers.update(BORIS)
    try:
        wait_for(team, response.json()["searchId"])
    finally:
        team.headers.clear()
        team.headers.update(original)
    boris_lead = team.get("/leads", headers=BORIS).json()["items"][0]["id"]

    draft = {"channel": "instagram_dm", "tone": "warm", "language": "en", "templateId": annas}
    assert team.post(f"/leads/{boris_lead}/outreach", headers=BORIS, json=draft).status_code == 404

    # Recording a sent message does not link it to Anna's template either.
    sent = {
        "channel": "instagram_dm",
        "tone": "warm",
        "language": "en",
        "body": "Hi",
        "templateId": annas,
    }
    lead = team.post(f"/leads/{boris_lead}/outreach/sent", headers=BORIS, json=sent).json()
    assert lead["outreach"][-1].get("templateId") is None

    # His own template is linked as usual.
    his = _template(team, BORIS, "Boris's")
    lead = team.post(
        f"/leads/{boris_lead}/outreach/sent", headers=BORIS, json={**sent, "templateId": his}
    ).json()
    assert lead["outreach"][-1]["templateId"] == his
