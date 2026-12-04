"""
Composition root and request dependencies.

Everything is built once at startup and hung off `app.state`, so handlers stay
thin and tests can construct the same container without a running server.

`current_principal` is the authentication seam (spec §55): every endpoint but
`/health` depends on it, and every service call takes the account it returns —
so a lookup is always scoped to the caller. See `core/auth.py` for who can be a
principal, and `tests/test_auth.py` for the guarantee that no route is reachable
without one.
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.auth import (
    DEV_PROVIDER,
    Principal,
    bearer_token,
    ensure_allowed,
    verify_assistant_token,
)
from app.core.config import Settings, get_settings
from app.core.errors import AuthenticationError
from app.db.bootstrap import upgrade_schema_async
from app.db.engine import create_engine, create_session_factory
from app.db.postgres import PostgresRepository
from app.db.repository import Repository
from app.models.lead import Lead
from app.services.adapters import (
    ReaderResources,
    build_brief_parser,
    build_outreach_writer,
    build_post_reader,
    build_profile_extractor,
    build_reader_resources,
    build_search_provider,
    build_signal_detector,
    use_live_search,
)
from app.services.brief.parser import ResilientBriefParser
from app.services.dashboard.dashboard_service import DashboardService
from app.services.leads.lead_service import LeadService
from app.services.leads.outreach import OutreachService
from app.services.leads.template_service import TemplateService
from app.services.scoring.scoring_service import ScoringService
from app.services.search.pipeline import SearchPipeline
from app.services.search.providers.base import SearchProvider
from app.services.search.query_generator import TemplateQueryGenerator
from app.services.search.search_service import SearchService
from app.services.spend.spend_service import SpendService
from app.workers.job_service import JobService


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine
    repository: Repository
    provider: SearchProvider
    #: Shared with `POST /searches/estimate`, so the queries the wizard previews
    #: are the queries the worker fires — not a second implementation of them.
    query_generator: TemplateQueryGenerator
    #: None until a ScrapeGraphAI key is configured.
    reader: ReaderResources | None
    #: Reads the client's free-text brief into criteria; rules when no model.
    brief_parser: ResilientBriefParser
    jobs: JobService
    searches: SearchService
    leads: LeadService
    outreach: OutreachService
    templates: TemplateService
    dashboard: DashboardService
    spend: SpendService


def build_container(
    settings: Settings | None = None, catalogue: list[Lead] | None = None
) -> Container:
    """
    Wires everything together. Nothing here touches the network: the engine only
    opens connections when a session is used, so building a container is cheap and
    `open_container` owns the part that can fail.

    `catalogue` is what the offline stand-ins (no Brave key) can find. The app
    passes none, so offline searches find no one; the test suite passes its own.
    """
    settings = settings or get_settings()
    engine = create_engine(settings)
    repository = PostgresRepository(create_session_factory(engine))

    scoring = ScoringService()
    query_generator = TemplateQueryGenerator()
    catalogue = catalogue or []

    # The provider is shared by every job on purpose: it owns the connection pool
    # and the per-key rate limiter, neither of which may be duplicated per search.
    # The page reader's sockets and limiter are shared for the same reason, while
    # the extractor around them is per job because its cost counters are.
    provider = build_search_provider(settings, catalogue)
    reader = build_reader_resources(settings)
    post_reader = build_post_reader(settings, reader)
    # Pacing is for the offline stand-ins. Real providers bring their own latency, and
    # adding a quarter of a second per step to it would be nothing but a delay.
    pipeline_settings = (
        settings.model_copy(update={"pipeline_step_delay_ms": 0})
        if use_live_search(settings)
        else settings
    )

    def pipeline_factory() -> SearchPipeline:
        # One pipeline per job: it holds that run's progress and usage counters, and
        # so does its extractor chain — the page reader counts credits per search.
        return SearchPipeline(
            repository=repository,
            settings=pipeline_settings,
            query_generator=query_generator,
            provider=provider,
            extractor=build_profile_extractor(settings, catalogue, repository, reader),
            detector=build_signal_detector(settings),
            scoring=scoring,
            post_reader=post_reader,
        )

    spend = SpendService(repository, settings)
    jobs = JobService(repository, pipeline_factory, spend, settings)
    searches = SearchService(repository, jobs, spend)
    leads = LeadService(repository)

    return Container(
        settings=settings,
        engine=engine,
        repository=repository,
        provider=provider,
        query_generator=query_generator,
        reader=reader,
        brief_parser=build_brief_parser(settings),
        jobs=jobs,
        searches=searches,
        leads=leads,
        outreach=OutreachService(build_outreach_writer(settings)),
        templates=TemplateService(repository),
        dashboard=DashboardService(searches, leads),
        spend=spend,
    )


async def open_container(
    settings: Settings | None = None, catalogue: list[Lead] | None = None
) -> Container:
    """
    Build it, bring the schema up to date, make sure the development owner exists
    when there is one, and close whatever a crashed process left running.
    """
    container = build_container(settings, catalogue)
    settings = container.settings
    if settings.run_migrations_on_startup:
        await upgrade_schema_async(settings.database_url)
    if settings.auth_mode == "dev":
        await container.repository.ensure_owner(settings.dev_user_id, settings.dev_workspace_id)
    await container.leads.link_people()
    await container.jobs.start()
    return container


async def close_container(container: Container) -> None:
    """
    In-flight jobs stop first — they are the only thing still using the providers'
    sockets or the database pool — then everything is released.
    """
    await container.jobs.shutdown()
    await container.provider.aclose()
    if container.reader is not None:
        await container.reader.aclose()
    await container.engine.dispose()


def get_container(request: Request) -> Container:
    return request.app.state.container


async def current_principal(
    request: Request, container: Annotated[Container, Depends(get_container)]
) -> Principal:
    """
    The caller, or a refusal. Fails closed: a token that is present is verified
    and its failure is final; only a request with *no* token, in `AUTH_MODE=dev`,
    is the development owner.
    """
    cached = getattr(request.state, "principal", None)
    if cached is not None:
        return cached

    settings = container.settings
    header = request.headers.get("authorization")
    if header is not None:
        claims = verify_assistant_token(bearer_token(header), settings)
        user_id = await container.repository.resolve_identity(
            claims.issuer, claims.workspace_id, claims.subject, claims.email
        )
        principal = Principal(
            user_id=user_id,
            workspace_id=claims.workspace_id,
            provider=claims.issuer,
            subject=claims.subject,
            email=claims.email,
        )
    elif settings.auth_mode == "dev":
        principal = Principal(
            user_id=settings.dev_user_id,
            workspace_id=settings.dev_workspace_id,
            provider=DEV_PROVIDER,
            subject=settings.dev_user_id,
        )
    else:
        raise AuthenticationError("Authentication required")

    ensure_allowed(principal, settings)
    request.state.principal = principal
    return principal


def current_user_id(principal: Annotated[Principal, Depends(current_principal)]) -> str:
    return principal.user_id


ContainerDep = Annotated[Container, Depends(get_container)]
PrincipalDep = Annotated[Principal, Depends(current_principal)]
UserDep = Annotated[str, Depends(current_user_id)]
