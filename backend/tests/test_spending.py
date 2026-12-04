"""
Money: the price is confirmed, the caps hold, and nothing is paid for twice.

* a paid search starts only with its quoted ceiling confirmed;
* a repeated start with the same `Idempotency-Key` is the same search;
* limits on searches running at once, per account, workspace and service;
* spending caps per account, workspace and service, per day and per month —
  counting a running search at its reservation and a finished one at its cost;
* two starts at the same moment cannot both pass a cap only one fits under;
* paid model calls outside a search are charged, and refused before the model
  is called once a cap is reached.
"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.errors import ProviderError
from app.main import create_app
from app.services.brief.parser import ResilientBriefParser
from app.services.leads.outreach import OutreachService
from app.services.leads.outreach_writer import OpenAIOutreachWriter
from tests.accounts import auth_settings, headers
from tests.conftest import MIHI_SPAIN, make_settings, run_search, wait_for

NO_CAPS = {
    "spend_cap_user_daily_eur": 0,
    "spend_cap_user_monthly_eur": 0,
    "spend_cap_workspace_daily_eur": 0,
    "spend_cap_workspace_monthly_eur": 0,
    "spend_cap_system_daily_eur": 0,
    "spend_cap_system_monthly_eur": 0,
}


def app_with(database_url: str, catalogue, *, slow: bool = False, **overrides) -> TestClient:
    settings = make_settings(database_url).model_copy(
        update={**({"pipeline_step_delay_ms": 40} if slow else {}), **overrides}
    )
    return TestClient(create_app(settings, catalogue))


def quote(client: TestClient, criteria: dict = MIHI_SPAIN, **kw) -> float:
    return client.post("/searches/estimate", json={"criteria": criteria}, **kw).json()["maxCostEur"]


def start(client: TestClient, *, confirm: float | None = None, key: str | None = None, **kw):
    body: dict = {"name": "Spend", "criteria": MIHI_SPAIN}
    if confirm is not None:
        body["confirmedMaxCostEur"] = confirm
    extra = dict(kw.pop("headers", {}))
    if key:
        extra["Idempotency-Key"] = key
    return client.post("/searches", json=body, headers=extra, **kw)


# --------------------------------------------------------------- confirmation
def test_a_paid_search_needs_its_price_confirmed(client):
    price = quote(client)
    assert price > 0

    missing = start(client)
    assert missing.status_code == 409
    assert missing.json()["code"] == "cost_confirmation_required"
    assert missing.json()["maxCostEur"] == price

    too_low = start(client, confirm=round(price - 0.05, 2))
    assert too_low.status_code == 409

    assert start(client, confirm=price).status_code == 202
    assert client.get("/searches").json()[0]["name"] == "Spend"


def test_a_refused_start_stores_nothing(client):
    before = len(client.get("/searches").json())
    assert start(client).status_code == 409
    assert len(client.get("/searches").json()) == before


# ---------------------------------------------------------------- idempotency
def test_the_same_idempotency_key_starts_one_search(client):
    price = quote(client)
    first = start(client, confirm=price, key="attempt-0001")
    again = start(client, confirm=price, key="attempt-0001")
    other = start(client, confirm=price, key="attempt-0002")

    assert first.status_code == again.status_code == other.status_code == 202
    assert first.json()["searchId"] == again.json()["searchId"]
    assert other.json()["searchId"] != first.json()["searchId"]
    wait_for(client, first.json()["searchId"])
    wait_for(client, other.json()["searchId"])
    searches = {job["searchId"] for job in client.get("/jobs").json()["items"]}
    assert first.json()["searchId"] in searches
    assert (
        len(
            [
                j
                for j in client.get("/jobs").json()["items"]
                if j["searchId"] == first.json()["searchId"]
            ]
        )
        == 1
    )


@pytest.mark.parametrize("key", ["short", "has spaces in it", "x" * 129, "semi;colon-key"])
def test_a_malformed_idempotency_key_is_refused(client, key):
    assert start(client, confirm=quote(client), key=key).status_code == 422


# ------------------------------------------------------- searches at once
def test_an_account_may_run_only_so_many_searches_at_once(empty_database, catalogue):
    # Empty: the test workspace holds a search frozen mid-run, which would take a slot.
    with app_with(empty_database, catalogue, slow=True, max_active_searches_per_user=1) as client:
        price = quote(client)
        first = start(client, confirm=price)
        assert first.status_code == 202
        second = start(client, confirm=price)
        assert second.status_code == 429
        assert second.json()["code"] == "too_many_active_searches"
        assert second.json()["scope"] == "user"

        wait_for(client, first.json()["searchId"])
        assert start(client, confirm=price).status_code == 202


def test_a_workspace_may_run_only_so_many_searches_at_once(empty_database, catalogue):
    # Empty: the test workspace holds a search frozen mid-run, which would take a slot.
    settings = auth_settings(
        empty_database, pipeline_step_delay_ms=40, max_active_searches_per_workspace=1
    )
    with TestClient(create_app(settings, catalogue)) as client:
        anna, boris, carl = (
            headers("anna", "ws_team"),
            headers("boris", "ws_team"),
            headers("carl", "ws_other"),
        )
        price = quote(client, headers=anna)
        assert start(client, confirm=price, headers=anna).status_code == 202
        refused = start(client, confirm=price, headers=boris)
        assert refused.status_code == 429
        assert refused.json()["scope"] == "workspace"
        # Another workspace is not held up by this one.
        assert start(client, confirm=price, headers=carl).status_code == 202


def test_the_service_may_run_only_so_many_searches_at_once(empty_database, catalogue):
    # Empty: the test workspace holds a search frozen mid-run, which would take a slot.
    settings = auth_settings(
        empty_database, pipeline_step_delay_ms=40, max_active_searches_system=1
    )
    with TestClient(create_app(settings, catalogue)) as client:
        price = quote(client, headers=headers("anna", "ws_a"))
        assert start(client, confirm=price, headers=headers("anna", "ws_a")).status_code == 202
        refused = start(client, confirm=price, headers=headers("boris", "ws_b"))
        assert refused.status_code == 429
        assert refused.json()["scope"] == "system"


# ------------------------------------------------------------- money caps
async def _spent_before(
    database_url: str, amount: float, *, user_id: str, workspace_id: str, at: datetime
) -> None:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO spend_entries (id, user_id, workspace_id, kind, status, "
                    "reserved_eur, amount_eur, created_at, settled_at) VALUES "
                    "(:id, :user, :ws, 'search', 'settled', :amount, :amount, :at, :at)"
                ),
                {
                    "id": f"spd_{at.timestamp()}_{user_id}",
                    "user": user_id,
                    "ws": workspace_id,
                    "amount": amount,
                    "at": at,
                },
            )
    finally:
        await engine.dispose()


def spent_before(
    database_url: str,
    amount: float,
    *,
    user_id: str = "user_demo",
    workspace_id: str = "ws_local",
    at: datetime | None = None,
) -> None:
    asyncio.run(
        _spent_before(
            database_url,
            amount,
            user_id=user_id,
            workspace_id=workspace_id,
            at=at or datetime.now(UTC),
        )
    )


def test_the_daily_account_cap_refuses_what_does_not_fit(clean_database, catalogue):
    with app_with(
        clean_database, catalogue, **{**NO_CAPS, "spend_cap_user_daily_eur": 0.30}
    ) as client:
        price = quote(client)
        assert 0.10 < price < 0.30
        spent_before(clean_database, 0.30 - price + 0.01)

        refused = start(client, confirm=price)
        assert refused.status_code == 429
        body = refused.json()
        assert (body["code"], body["scope"], body["period"]) == ("spend_cap_reached", "user", "day")
        assert body["capEur"] == 0.30


def test_yesterdays_spend_does_not_count_today(clean_database, catalogue):
    with app_with(
        clean_database, catalogue, **{**NO_CAPS, "spend_cap_user_daily_eur": 0.30}
    ) as client:
        spent_before(clean_database, 0.29, at=datetime.now(UTC) - timedelta(days=1))
        assert start(client, confirm=quote(client)).status_code == 202


def test_the_monthly_account_cap(clean_database, catalogue):
    month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=1, microsecond=0)
    with app_with(
        clean_database, catalogue, **{**NO_CAPS, "spend_cap_user_monthly_eur": 0.30}
    ) as client:
        spent_before(clean_database, 0.29, at=month_start)
        refused = start(client, confirm=quote(client))
        assert refused.status_code == 429
        assert refused.json()["period"] == "month"


def test_the_workspace_cap_counts_every_account_in_it(clean_database, catalogue):
    settings = auth_settings(clean_database, **{**NO_CAPS, "spend_cap_workspace_daily_eur": 0.30})
    with TestClient(create_app(settings, catalogue)) as client:
        anna, boris = headers("anna", "ws_team"), headers("boris", "ws_team")
        price = quote(client, headers=anna)
        assert start(client, confirm=price, headers=anna).status_code == 202
        refused = start(client, confirm=price, headers=boris)
        assert refused.status_code == 429
        assert refused.json()["scope"] == "workspace"


def test_the_service_cap_counts_every_workspace(clean_database, catalogue):
    with app_with(
        clean_database, catalogue, **{**NO_CAPS, "spend_cap_system_daily_eur": 0.30}
    ) as client:
        spent_before(clean_database, 0.29, user_id="someone", workspace_id="ws_far_away")
        refused = start(client, confirm=quote(client))
        assert refused.status_code == 429
        assert refused.json()["scope"] == "system"


def test_a_running_search_counts_at_its_reservation(clean_database, catalogue):
    with app_with(
        clean_database, catalogue, slow=True, **{**NO_CAPS, "spend_cap_user_daily_eur": 0.40}
    ) as client:
        price = quote(client)
        first = start(client, confirm=price)
        assert first.status_code == 202
        # 2 × the ceiling does not fit under 0.40 while the first may still spend all of it.
        assert start(client, confirm=price).status_code == 429


def test_a_finished_search_is_settled_at_what_it_measured(clean_database, catalogue):
    with app_with(clean_database, catalogue) as client:
        price = quote(client)
        search = run_search(client)
        entry = asyncio.run(_entry(clean_database, search["id"]))
    assert entry["status"] == "settled"
    assert entry["reserved"] == pytest.approx(price)
    assert entry["amount"] == pytest.approx(search["usage"]["estimatedCostEur"])
    assert entry["amount"] <= entry["reserved"]


async def _entry(database_url: str, search_id: str) -> dict:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT status, reserved_eur, amount_eur "
                        "FROM spend_entries WHERE search_id = :id"
                    ),
                    {"id": search_id},
                )
            ).one()
            return {
                "status": row.status,
                "reserved": float(row.reserved_eur),
                "amount": float(row.amount_eur),
            }
    finally:
        await engine.dispose()


def test_two_starts_at_once_cannot_both_pass_a_cap_only_one_fits(clean_database, catalogue):
    with app_with(
        clean_database, catalogue, slow=True, **{**NO_CAPS, "spend_cap_user_daily_eur": 0.40}
    ) as client:
        price = quote(client)
        with ThreadPoolExecutor(max_workers=6) as pool:
            codes = list(pool.map(lambda _: start(client, confirm=price).status_code, range(6)))
    assert sorted(codes) == [202] + [429] * 5


# ------------------------------------------------- paid calls outside a search
class CountingModelParser:
    """A brief parser that stands for the paid model, and counts its calls."""

    name = "openai"

    def __init__(self) -> None:
        self.calls = 0

    async def parse(self, text: str, locale: str):
        self.calls += 1
        raise ProviderError("the model is a stand-in here")  # the rules then answer


def test_reading_a_brief_with_the_model_is_charged(clean_database, catalogue):
    with app_with(clean_database, catalogue, **NO_CAPS) as client:
        model = CountingModelParser()
        client.app.state.container.brief_parser = ResilientBriefParser(model)
        assert (
            client.post("/searches/parse", json={"text": "beauty leaders in Spain"}).status_code
            == 200
        )
        assert model.calls == 1
        kinds = asyncio.run(_kinds(clean_database))
    assert kinds == [("brief_parse", 0.02)]


def test_a_brief_is_not_sent_to_the_model_past_the_cap(clean_database, catalogue):
    with app_with(
        clean_database, catalogue, **{**NO_CAPS, "spend_cap_user_daily_eur": 0.01}
    ) as client:
        model = CountingModelParser()
        client.app.state.container.brief_parser = ResilientBriefParser(model)
        refused = client.post("/searches/parse", json={"text": "beauty leaders in Spain"})
    assert refused.status_code == 429
    assert model.calls == 0


def test_the_rules_reading_a_brief_cost_nothing(client, clean_database):
    assert (
        client.post("/searches/parse", json={"text": "beauty leaders in Spain"}).status_code == 200
    )
    assert asyncio.run(_kinds(clean_database)) == []


def counting_writer() -> tuple[OpenAIOutreachWriter, list[int]]:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        content = json.dumps({"subject": "", "body": "Hi there", "invite_note": ""})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    writer = OpenAIOutreachWriter(
        "key", model="m", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return writer, calls


def test_a_model_written_draft_is_charged_and_refused_past_the_cap(clean_database, catalogue):
    with app_with(
        clean_database, catalogue, **{**NO_CAPS, "spend_cap_user_daily_eur": 0.05}
    ) as client:
        writer, calls = counting_writer()
        client.app.state.container.outreach = OutreachService(writer)
        lead = client.get("/leads").json()["items"][0]["id"]
        draft = {"channel": "instagram_dm", "tone": "warm", "language": "en"}

        assert client.post(f"/leads/{lead}/outreach", json=draft).status_code == 200
        assert len(calls) == 1
        # 0.03 + 0.03 > 0.05: the second draft is refused before the model is asked.
        refused = client.post(f"/leads/{lead}/outreach", json=draft)
        assert refused.status_code == 429
        assert len(calls) == 1
        kinds = asyncio.run(_kinds(clean_database))
    assert kinds == [("outreach", 0.03)]


async def _kinds(database_url: str) -> list[tuple[str, float]]:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rows = await connection.execute(
                text(
                    "SELECT kind, amount_eur FROM spend_entries "
                    "WHERE search_id IS NULL ORDER BY created_at"
                )
            )
            return [(row.kind, float(row.amount_eur)) for row in rows]
    finally:
        await engine.dispose()
