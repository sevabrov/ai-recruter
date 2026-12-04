"""
Configuration (spec §22, §52).

Every limit is configuration, never a hardcoded constant, and provider keys are
read here only — no other module touches os.environ. Values come from the
process environment, which docker compose fills from the repository-root `.env`.
"""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.models.common import DEV_WORKSPACE_ID

#: Environments where the service is reachable by someone other than its developer.
#: `Settings` refuses to start in one of them with a development-only setting.
SHARED_ENVIRONMENTS = ("staging", "production")

#: A shorter HMAC key can be brute-forced offline from a single captured token.
MIN_JWT_SECRET_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Local runs read the same file compose passes in as env_file.
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ------------------------------------------------------------------ app
    app_name: str = "ai-recruiter-api"
    version: str = "0.5.2"
    phase: int = 5
    debug: bool = True

    # Browsers must be able to talk to us with credentials, so origins are
    # explicit — a wildcard is invalid together with allow_credentials.
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    #: Where this process runs. `staging` and `production` turn every check in
    #: `Settings.unsafe_settings` into a refusal to start.
    environment: Literal["local", "test", "staging", "production"] = "local"
    #: Serve /docs, /redoc and /openapi.json. Off outside development: the schema is
    #: a map of every endpoint, and nobody but the AI assistant has to read it there.
    expose_docs: bool = True

    # ------------------------------------------------------------- identity
    #: `dev` — a request without a token is the single development owner below.
    #: `required` — a request without a valid token is refused (401).
    #: A token that is present but invalid is refused in *both* modes: nothing ever
    #: falls back to the development owner because a signature did not check out.
    auth_mode: Literal["dev", "required"] = "dev"
    #: The development owner, used only in `AUTH_MODE=dev` for requests with no token.
    dev_user_id: str = "user_demo"
    dev_workspace_id: str = DEV_WORKSPACE_ID
    #: The HMAC key the AI assistant signs its short-lived tokens with (HS256).
    #: Empty: no token can be valid, so every token is refused.
    assistant_jwt_secret: SecretStr = SecretStr("")
    #: The `iss` the assistant puts in its tokens; also the identity provider name.
    assistant_jwt_issuer: str = "ai-assistant"
    #: The `aud` a token must be addressed to, so one minted for another service
    #: cannot be replayed here.
    jwt_audience: str = "ai-recruiter"
    #: The longest `exp - iat` accepted. The assistant mints a token per request.
    jwt_max_lifetime_seconds: int = 300
    #: Clock skew tolerated between the assistant and this server.
    jwt_leeway_seconds: int = 10
    #: The pilot's allow-list. Empty lists let everyone in — allowed only locally;
    #: `staging` and `production` refuse to start without one of them filled in.
    #: A principal is let in when its workspace OR its subject is listed.
    access_allowed_workspaces: list[str] = []
    access_allowed_subjects: list[str] = []

    # ------------------------------------------------------------ persistence
    # The default is the host-side URL, so `uvicorn app.main:app` on a laptop finds
    # the compose Postgres. Inside compose the service name is passed in instead.
    database_url: str = "postgresql+asyncpg://airecruiter:airecruiter@localhost:5432/airecruiter"
    # The pool has to cover the pipeline's per-stage workers (see the concurrency
    # limits below) plus the requests arriving while a search runs.
    db_pool_size: int = 10
    db_max_overflow: int = 10
    #: Log every statement. Useful when a query looks wrong, far too loud otherwise.
    db_echo: bool = False
    #: `alembic upgrade head` during startup, so one command brings up a new volume.
    run_migrations_on_startup: bool = True

    # Phase 7 (Celery broker). Not connected yet.
    redis_url: str = "redis://localhost:6379/0"

    # -------------------------------------------------------------- providers
    # Empty means "not configured": the pipeline falls back to a stand-in adapter
    # and `/health` reports which stage is live (spec §46–47).
    brave_search_api_key: str = ""
    scrapegraph_api_key: str = ""
    openai_api_key: str = ""
    #: Reads the client's free-text brief into criteria (one call per brief).
    #: gpt-4.1 because it was the one of four compared on the same Ukrainian brief
    #: that kept brand spellings in both scripts and one must-have, at under 2 s.
    openai_model: str = "gpt-4.1"
    openai_endpoint: str = "https://api.openai.com/v1/chat/completions"
    openai_timeout_seconds: float = 30.0
    #: Judge candidates against the search's requirements with the model (Phase 6),
    #: whenever a key is set. `false` keeps the free keyword judge.
    llm_signals: bool = True
    #: One call per candidate, so the cheap model: the question is narrow ("is this
    #: in the text, and where?") and every quote it returns is checked by code.
    openai_judge_model: str = "gpt-4.1-mini"
    #: Model judgements bought per lead asked for: a search for 10 leads may have 100
    #: candidates judged. Measured: a strict network-marketing search accepted 4 of
    #: the first 60 it judged, so a fixed 60 ran out long before 10 leads.
    judgements_per_lead: int = 10
    #: …and how many a lead *usually* takes, for the expected price next to the
    #: ceiling. Measured over fourteen runs (November 2026): 1.5 to 3.8 judged
    #: candidates per lead asked for — the search stops once it has enough.
    expected_judgements_per_lead: int = 4
    #: The most candidates one search may have judged by the model, whatever it asks
    #: for. Past the budget candidates are judged by their words, for free — which is
    #: what lets the wizard quote a ceiling: candidates whose pages are never read are
    #: judged too, and there can be many more of them than pages.
    max_judgements_per_search: int = 300
    #: Candidates judged in one model call. The instructions and the requirements
    #: go once per batch, which is most of a call's tokens.
    judge_batch_size: int = 6
    google_cse_api_key: str = ""
    google_cse_engine_id: str = ""
    #: "brave" — live as soon as the key is there; "fixture" — never, whatever keys
    #: are set, which is what the test suite wants.
    search_provider: str = "brave"

    # ---------------------------------------------- Brave Search (spec §28, §52)
    brave_endpoint: str = "https://api.search.brave.com/res/v1/web/search"
    #: Brave's own maximum per request is 20, and one query stays one billed call.
    brave_results_per_query: int = 20
    brave_timeout_seconds: float = 10.0
    #: The free and Base plans allow one request per second *per key*, so this is a
    #: property of the subscription rather than of a search. Raise it with the plan;
    #: 0 turns the throttle off.
    brave_rate_limit_per_second: float = 1.0
    #: A professional lead search should see public profiles the default filter can
    #: hide; "moderate" and "strict" are the other values Brave accepts.
    brave_safesearch: str = "off"

    # -------------------------------------------- ScrapeGraphAI (spec §33, §53)
    #: The v2 Extract service. Configuration rather than a constant because the
    #: legacy `api.scrapegraphai.com/v1/smartscraper` host is deprecated but still
    #: answers for older accounts — either one works without a code change.
    scrapegraph_endpoint: str = "https://v2-api.scrapegraphai.com/api/extract"
    #: Reading a page is not a search: it fetches, renders and extracts, so seconds.
    scrapegraph_timeout_seconds: float = 120.0
    #: Per key, like every provider limit here. Lower it to match a smaller plan.
    scrapegraph_rate_limit_per_second: float = 1.0
    #: When a page cannot be read, build the profile from the search result instead
    #: of losing the lead. False makes unreadable pages simply disappear.
    scrapegraph_fallback_to_snippets: bool = True
    #: How many times *one page* may be read. One, deliberately: the service bills a
    #: request it served, and our timeout does not un-bill it — a retry pays for the
    #: same page again. The page falls back to its search snippet instead.
    scrapegraph_read_attempts: int = 1
    #: What one page costs in the plan's own units. The v2 response does not report
    #: credits, so this is the only way the credit counter can be truthful — measure
    #: a run against the dashboard and set it to what actually moved. The documented
    #: price of an Extract call is five.
    scrapegraph_credits_per_page: int = 5
    #: …and what the residential proxy adds on top, per the same documentation.
    scrapegraph_stealth_credits: int = 5
    #: Fetch social profiles through the provider's residential proxy, with the page
    #: rendered before it is read (`fetchConfig.stealth`).
    #:
    #: On by default because the measurement was decisive: without it, 20 of 23
    #: Instagram pages and 15 of 15 Facebook pages came back 502/504 — a datacentre
    #: address asking for un-rendered HTML is the request a social network is surest
    #: to refuse. It doubles the price of those pages, and only the platforms that
    #: need it pay (`scrapegraph_extractor.STEALTH_PLATFORMS`): a personal website
    #: is read the cheap way.
    scrapegraph_stealth: bool = True
    #: How long to let a page settle after it loads, in milliseconds. A profile is a
    #: JavaScript application; its bio is not in the first response.
    scrapegraph_page_wait_ms: int = 2000

    # ------------------------------------- our own browser (Instagram, Facebook)
    #: Read public Instagram profiles and Facebook pages with a headless Chromium on
    #: this server instead of ScrapeGraphAI. Measured: the provider opened 8 of 145
    #: Instagram profiles, the browser — without logging in, from a datacentre —
    #: 20 of 20. Free per page. LinkedIn stays with ScrapeGraphAI (a browser without
    #: a login gets a sign-up wall there). Only with live search.
    browser_reader: bool = True
    #: Pages open at once. One browser, shared by every search on this server.
    browser_concurrency: int = 4
    #: How long one page may take before its search result is used instead.
    browser_timeout_seconds: float = 15.0

    # ----------------------------------------------------- limits (spec §52)
    search_concurrency: int = 10
    extraction_concurrency: int = 10
    llm_concurrency: int = 10
    max_retries: int = 3
    #: How long a page's extraction may be reused (spec §53). A week: profiles change
    #: slowly, and re-reading one is a paid request. 0 disables the cache.
    scrape_cache_ttl_hours: int = 168

    # --------------------------------------------------- what one search may spend
    #: The ceiling on *paid* page reads in a single search. A live search finds
    #: 100+ candidate pages, and reading all of them is the difference between
    #: cents and a plan's monthly credits. Candidates past the budget still become
    #: leads — from their search snippet, for free — so the limit costs depth, not
    #: coverage. Cache hits are not paid reads and never count against it.
    #: 0 means unlimited, which is what the fixture demo and the tests want.
    max_pages_per_search: int = 25
    #: "Find me this many leads." Reached, the search stops reading and stops
    #: judging: candidates are processed best-first, so stopping early drops the
    #: weakest ones rather than an arbitrary tail. 0 means "as many as there are".
    #: The wizard sets this per search; this value is the default it starts from.
    target_leads: int = 0
    #: How many pages one lead costs, used to turn "find me 10 leads" into a page
    #: budget and a price the wizard can show before anything is spent. Not a
    #: guess to be left alone: the run reports both numbers, so set this to what a
    #: finished search actually measured (pagesRead ÷ leads).
    pages_per_lead: int = 3
    #: The ceiling on generated queries, and therefore on billed search calls. One
    #: query is one call (€0.005 on Brave's Base plan), and a search asked for in
    #: three languages writes three sets of them — so the money side of asking in
    #: more languages needs a limit of its own. The wizard shows the real number
    #: before the search starts; this is only the maximum it may reach.
    #:
    #: With a lead target, the queries are not all sent at once: see
    #: `queries_per_wave`. This is then the most the waves may add up to.
    max_queries_per_search: int = 96
    #: A search with a lead target sends its queries this many at a time, reads and
    #: judges what they found, and sends the next wave only while it is short of
    #: the target. A run asked for 50 leads used to stop at 8 with half its planned
    #: queries never sent, because one fixed batch was all it ever asked; a run
    #: that has its leads after one wave no longer pays for the rest. Without a
    #: target every query up to the ceiling goes out in one wave, as before.
    queries_per_wave: int = 12
    #: How many pages of results one query may ask for, its first included. A
    #: query whose page came back (nearly) full has more behind it, and the next
    #: page is a different twenty people for the same well-aimed question.
    max_result_pages: int = 3

    # ------------------------------------------------ cost model (spec §54)
    cost_per_search_call_eur: float = 0.005
    #: What one *paid request* to the page reader costs. Billed per request the
    #: service served — including one that answered too late for us to use, because
    #: the credit went either way. Cached pages and pages the budget refused are
    #: free and are counted separately, so the figure stays a measurement.
    cost_per_page_eur: float = 0.010
    #: Charged per judged profile, and only while a detector that really calls an
    #: LLM is plugged in: the keyword stand-in costs nothing, and billing it would
    #: put money on the usage screen that nobody spent.
    #: One candidate judged by gpt-4.1-mini, in a batch of six: ~0.7k tokens in and
    #: ~0.2k out each, the shared instructions included. A ceiling.
    cost_per_llm_call_eur: float = 0.0008

    # --------------------------------------------------------------- pipeline
    # Pacing, not throttling. The offline stand-ins answer instantly, so a
    # whole search would finish in about a second and the progress screen would
    # never be seen. Each pipeline step therefore pauses briefly, which keeps the
    # run in the "seconds, not minutes" band the spec asks for (§13).
    # Ignored once live search is on: a real provider brings its own latency
    # (see api/deps.py). Set to 0 for an instant fixture run.
    pipeline_step_delay_ms: int = 250

    # ------------------------------------------------- spending (per account)
    #: Ceilings on money spent, in EUR, per UTC day and per UTC calendar month, for
    #: one account, one workspace and the whole service. A search reserves its
    #: quoted ceiling before it starts; paid model calls outside a search (reading a
    #: brief, drafting a message) are charged as they happen. 0 = no cap, which only
    #: `local` and `test` accept.
    spend_cap_user_daily_eur: float = 5.0
    spend_cap_user_monthly_eur: float = 50.0
    spend_cap_workspace_daily_eur: float = 20.0
    spend_cap_workspace_monthly_eur: float = 200.0
    spend_cap_system_daily_eur: float = 50.0
    spend_cap_system_monthly_eur: float = 500.0
    #: Searches running at once. 0 = unlimited (local and test only).
    max_active_searches_per_user: int = 2
    max_active_searches_per_workspace: int = 4
    max_active_searches_system: int = 8
    #: What one paid model call outside a search is charged, as a ceiling: there is
    #: no token count to bill from. gpt-4.1 reading a 4 000-character brief, or
    #: writing one message, stays well under both.
    cost_per_brief_parse_eur: float = 0.02
    cost_per_outreach_eur: float = 0.03

    # ------------------------------------------------- background job safety
    #: A running job writes a heartbeat this often…
    job_heartbeat_seconds: float = 10.0
    #: …and one silent for longer is taken to be dead: its process was killed.
    job_stale_after_seconds: float = 60.0
    #: How often a live process looks for jobs that died elsewhere.
    job_recovery_interval_seconds: float = 30.0
    #: Mark searches a crash left mid-flight as failed, and settle what they had
    #: reserved. They are never run again by themselves: a re-run would pay for the
    #: same queries, pages and judgements a second time. Tests turn this off to
    #: keep their fixtures still.
    recover_interrupted_searches: bool = True

    def unsafe_settings(self) -> list[str]:
        """
        What makes this configuration unfit for a shared environment; empty when
        it is fit, and always empty locally. `create_app` refuses to start on any.

        A misconfigured staging that starts anyway is a public API spending real
        money for anyone who finds it, so every problem is listed and none is
        tolerated. Checked here rather than in a validator on purpose: a pydantic
        validation error prints the raw input — provider keys included — to the log.
        """
        if self.environment not in SHARED_ENVIRONMENTS:
            return []
        problems: list[str] = []
        if self.auth_mode != "required":
            problems.append("AUTH_MODE must be 'required'")
        if len(self.assistant_jwt_secret.get_secret_value()) < MIN_JWT_SECRET_LENGTH:
            problems.append(
                f"ASSISTANT_JWT_SECRET must be at least {MIN_JWT_SECRET_LENGTH} characters"
            )
        if self.debug:
            problems.append("DEBUG must be false")
        if self.expose_docs:
            problems.append("EXPOSE_DOCS must be false")
        if "*" in self.cors_origins:
            problems.append("CORS_ORIGINS must list origins, not '*'")
        if not (self.access_allowed_workspaces or self.access_allowed_subjects):
            problems.append("ACCESS_ALLOWED_WORKSPACES or ACCESS_ALLOWED_SUBJECTS must be set")
        for name in (
            "spend_cap_user_daily_eur",
            "spend_cap_user_monthly_eur",
            "spend_cap_workspace_daily_eur",
            "spend_cap_workspace_monthly_eur",
            "spend_cap_system_daily_eur",
            "spend_cap_system_monthly_eur",
            "max_active_searches_per_user",
            "max_active_searches_per_workspace",
            "max_active_searches_system",
            # A quote is a ceiling only while every budget it is made of has one.
            "max_pages_per_search",
            "max_queries_per_search",
            "max_judgements_per_search",
        ):
            if getattr(self, name) <= 0:
                problems.append(f"{name.upper()} must be greater than 0")
        return problems


class UnsafeConfiguration(RuntimeError):
    """A shared environment configured with a development setting. Never starts."""


def ensure_safe(settings: Settings) -> None:
    problems = settings.unsafe_settings()
    if problems:
        raise UnsafeConfiguration(
            f"Unsafe configuration for ENVIRONMENT={settings.environment}: " + "; ".join(problems)
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
