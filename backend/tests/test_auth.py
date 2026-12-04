"""
Who may call the API (core/auth.py, api/deps.py).

The guarantees, each pinned by a test below:

* no route but `/health` answers without an identity when auth is required;
* a token that is present and wrong is refused in *every* mode — nothing falls
  back to the development owner;
* an identity is (issuer, workspace, subject): never matched by email;
* the pilot's allow-list is enforced by this service, not only by the caller;
* a shared environment refuses to start with a development setting.
"""

import jwt
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.core.config import Settings, UnsafeConfiguration
from app.main import create_app
from tests.accounts import SECRET, auth_settings, headers, token

#: Reachable without an identity, on purpose: the load balancer's health check.
PUBLIC = {("GET", "/health")}


@pytest.fixture
def required_client(clean_database, catalogue):
    with TestClient(create_app(auth_settings(clean_database), catalogue)) as client:
        yield client


def _routes(app) -> list[tuple[str, str]]:
    return sorted(
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods
    )


def _concrete(path: str) -> str:
    """A route path with every parameter filled in by something that does not exist."""
    return (
        path.replace("{search_id}", "srch_x")
        .replace("{lead_id}", "lead_x")
        .replace("{job_id}", "job_x")
        .replace("{template_id}", "tpl_x")
    )


# ------------------------------------------------------------ every endpoint
def test_every_route_but_health_refuses_a_request_without_a_token(required_client):
    routes = _routes(required_client.app)
    assert len(routes) > 20  # the list is the app's, not a hand-kept copy

    for method, path in routes:
        if (method, path) in PUBLIC:
            continue
        response = required_client.request(method, _concrete(path), json={})
        assert response.status_code == 401, f"{method} {path} answered {response.status_code}"
        assert response.json()["code"] == "unauthorized"


def test_health_needs_no_token(required_client):
    assert required_client.get("/health").status_code == 200


def test_the_endpoints_that_used_to_be_open_are_closed_now(required_client):
    """The four the review named: brief parsing, the estimate, sources and templates."""
    assert (
        required_client.post("/searches/parse", json={"text": "beauty in Spain"}).status_code == 401
    )
    assert required_client.post("/searches/estimate", json={"criteria": {}}).status_code == 401
    assert required_client.get("/sources").status_code == 401
    assert required_client.get("/outreach-templates").status_code == 401


def test_a_valid_token_is_let_in(required_client):
    response = required_client.get("/searches", headers=headers())
    assert response.status_code == 200
    assert response.json() == []


# ------------------------------------------------------------- fail closed
BAD_TOKENS = {
    "wrong secret": lambda: token(secret="another-secret-that-is-also-long-enough-0000"),
    "expired": lambda: token(issued_ago=600, lifetime=60),
    "lives too long": lambda: token(lifetime=3600),
    "wrong audience": lambda: token(aud="another-service"),
    "wrong issuer": lambda: token(iss="somebody-else"),
    "no workspace": lambda: token(workspace_id=None),
    "no subject": lambda: token(sub=None),
    "empty subject": lambda: token(subject=""),
    "unsigned": lambda: jwt.encode(
        {"iss": "ai-assistant", "aud": "ai-recruiter", "sub": "x", "workspace_id": "w"},
        key=None,
        algorithm="none",
    ),
    "garbage": lambda: "not-a-jwt",
}


@pytest.mark.parametrize("case", sorted(BAD_TOKENS))
def test_a_bad_token_is_refused(required_client, case):
    response = required_client.get(
        "/searches", headers={"Authorization": f"Bearer {BAD_TOKENS[case]()}"}
    )
    assert response.status_code == 401
    # The same answer whatever was wrong: which check failed is for the log.
    assert response.json()["detail"] == "Invalid token"


@pytest.mark.parametrize("header", ["Basic abc", "Bearer", "Bearer a b", "token"])
def test_a_malformed_authorization_header_is_refused(required_client, header):
    assert required_client.get("/searches", headers={"Authorization": header}).status_code == 401


@pytest.mark.parametrize("case", sorted(BAD_TOKENS))
def test_development_mode_never_falls_back_to_the_owner_on_a_bad_token(client, case):
    """`client` runs in AUTH_MODE=dev, where no token at all is the owner — a bad one is not."""
    assert client.get("/searches").status_code == 200
    response = client.get("/searches", headers={"Authorization": f"Bearer {BAD_TOKENS[case]()}"})
    assert response.status_code == 401


def test_without_a_configured_secret_no_token_is_valid(clean_database):
    settings = auth_settings(clean_database, assistant_jwt_secret=Settings().assistant_jwt_secret)
    with TestClient(create_app(settings)) as client:
        assert client.get("/searches", headers=headers()).status_code == 401


# ---------------------------------------------------------------- identity
def _account(client: TestClient, **kw) -> str:
    """The account a token maps to, read off a template it creates."""
    response = client.post(
        "/outreach-templates",
        headers=headers(**kw),
        json={"name": "probe", "language": "en", "body": "Hi {name}"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_one_subject_in_two_workspaces_is_two_accounts(required_client):
    _account(required_client, subject="anna", workspace_id="ws_alpha")
    mine = required_client.get("/outreach-templates", headers=headers("anna", "ws_alpha")).json()
    other = required_client.get("/outreach-templates", headers=headers("anna", "ws_beta")).json()
    assert len(mine) == 1
    assert other == []


def test_accounts_are_never_merged_by_email(required_client):
    _account(required_client, subject="anna", email="same@example.com")
    stranger = required_client.get(
        "/outreach-templates", headers=headers("mallory", email="same@example.com")
    ).json()
    assert stranger == []


def test_the_same_identity_is_the_same_account_every_time(required_client):
    _account(required_client, subject="anna")
    again = required_client.get("/outreach-templates", headers=headers("anna")).json()
    assert len(again) == 1


# -------------------------------------------------------------- allow-list
def test_the_pilot_allow_list_lets_in_only_who_it_names(clean_database):
    settings = auth_settings(
        clean_database,
        access_allowed_workspaces=["ws_pilot"],
        access_allowed_subjects=["vip"],
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/searches", headers=headers("anna", "ws_pilot")).status_code == 200
        assert client.get("/searches", headers=headers("vip", "ws_elsewhere")).status_code == 200
        refused = client.get("/searches", headers=headers("anna", "ws_elsewhere"))
        assert refused.status_code == 403
        assert refused.json()["code"] == "recruiter_access_denied"


# ---------------------------------------------------------- configuration
SAFE_SHARED = {
    "environment": "staging",
    "auth_mode": "required",
    "assistant_jwt_secret": SECRET,
    "debug": False,
    "expose_docs": False,
    "access_allowed_workspaces": ["ws_pilot"],
}


def test_a_safe_shared_configuration_starts():
    assert Settings(**SAFE_SHARED).unsafe_settings() == []


@pytest.mark.parametrize(
    "unsafe",
    [
        {"auth_mode": "dev"},
        {"assistant_jwt_secret": "short"},
        {"debug": True},
        {"expose_docs": True},
        {"access_allowed_workspaces": []},
        {"spend_cap_user_daily_eur": 0},
        {"max_active_searches_system": 0},
        {"max_pages_per_search": 0},
        {"cors_origins": ["*"]},
    ],
)
def test_a_shared_environment_refuses_a_development_setting(unsafe):
    with pytest.raises(UnsafeConfiguration, match="Unsafe configuration"):
        create_app(Settings(**{**SAFE_SHARED, **unsafe}))


def test_the_refusal_does_not_print_the_secrets():
    leaky = Settings(**{**SAFE_SHARED, "debug": True, "openai_api_key": "sk-very-secret"})
    with pytest.raises(UnsafeConfiguration) as refused:
        create_app(leaky)
    assert "sk-very-secret" not in str(refused.value)
    assert SECRET not in str(refused.value)


def test_the_api_schema_is_not_published_when_docs_are_off(clean_database):
    settings = auth_settings(clean_database, expose_docs=False)
    with TestClient(create_app(settings)) as client:
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/docs").status_code == 404
