"""
One person, however many searches found them.

Nine searches in one workspace stored 233 leads for 138 profiles: the same
Instagram account came back in eight of them, and the Leads screen listed it eight
times. A search merges what it found itself (spec §45); these tests are about what
it could not see — the searches before it.
"""

from tests.conftest import run_search


def leads_of(client, search_id: str, **params) -> dict:
    return client.get(f"/searches/{search_id}/leads", params=params).json()


def profile_urls(lead: dict) -> set[str]:
    return {platform["url"] for platform in lead["platforms"]}


def test_a_person_found_again_is_linked_to_the_first_time(client):
    first = run_search(client, name="First")
    second = run_search(client, name="Second")

    before = {
        url: lead for lead in leads_of(client, first["id"])["items"] for url in profile_urls(lead)
    }
    again = [
        lead for lead in leads_of(client, second["id"])["items"] if profile_urls(lead) & set(before)
    ]

    assert again, "the same criteria twice must find somebody twice"
    for lead in again:
        earlier = before[next(iter(profile_urls(lead) & set(before)))]
        assert lead["personId"] == earlier["personId"]
        assert lead["id"] != earlier["id"], "each search keeps its own lead"
        assert {"searchId": first["id"], "searchName": "First"}.items() <= next(
            entry for entry in lead["seenIn"] if entry["leadId"] == earlier["id"]
        ).items()


def test_only_new_leaves_out_the_people_an_earlier_search_found(client):
    first = run_search(client, name="First")
    second = run_search(client, name="Second")

    everyone = leads_of(client, second["id"])
    new = leads_of(client, second["id"], only_new=True)

    assert everyone["total"] > 0
    assert new["total"] < everyone["total"]
    # New means exactly this, in either search: no other search found them earlier.
    # (The test workspace's own searches already hold some of the same people.)
    for search in (first, second):
        leads = leads_of(client, search["id"], page_size=500)["items"]
        expected = {
            lead["id"]
            for lead in leads
            if not any(
                entry["searchId"] != lead["searchId"] and entry["foundAt"] < lead["createdAt"]
                for entry in lead["seenIn"]
            )
        }
        fresh = leads_of(client, search["id"], only_new=True, page_size=500)["items"]
        assert {lead["id"] for lead in fresh} == expected


def test_the_leads_screen_lists_a_person_once(client):
    run_search(client, name="First")
    run_search(client, name="Second")

    leads = client.get("/leads", params={"page_size": 500}).json()
    people = client.get("/leads", params={"page_size": 500, "people": True}).json()

    assert people["total"] < leads["total"]
    assert people["total"] == len(people["items"])
    ids = [lead["personId"] for lead in people["items"]]
    assert len(ids) == len(set(ids))
    assert {lead["personId"] for lead in leads["items"]} == set(ids)


def test_a_decision_about_a_person_holds_in_every_search(client):
    first = run_search(client, name="First")
    second = run_search(client, name="Second")
    lead = next(lead for lead in leads_of(client, second["id"])["items"] if lead["seenIn"])

    response = client.patch(f"/leads/{lead['id']}", json={"status": "contacted", "saved": True})
    assert response.status_code == 200

    for entry in lead["seenIn"]:
        other = client.get(f"/leads/{entry['leadId']}").json()
        assert (other["status"], other["saved"]) == ("contacted", True)

    # …and a third search that finds her again does not reset it to "new".
    third = run_search(client, name="Third")
    found = [
        other
        for other in leads_of(client, third["id"])["items"]
        if other["personId"] == lead["personId"]
    ]
    assert found and all(other["status"] == "contacted" for other in found)
    assert first["id"] in {entry["searchId"] for entry in found[0]["seenIn"]}
