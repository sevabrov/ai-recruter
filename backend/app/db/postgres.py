"""
The PostgreSQL repository (Phase 3).

Every method is one short transaction, because that is the unit the callers
actually want: the worker writes progress dozens of times per search and must not
hold a transaction open across a stage, and two searches running at once must not
serialise behind each other.

Two things are worth reading closely:

* `query_leads` is the whole `/leads` screen in one statement — filters as WHERE,
  sort as ORDER BY (always with a tiebreak, so paging cannot repeat or skip a row),
  page as LIMIT/OFFSET, and the total from a COUNT over the same predicate.
* `patch_search` locks the row it is about to update, which closes the window
  where a cancel arriving mid-stage would be overwritten by the worker's next
  progress write.
* `add_leads` links each lead to the person it is (`_link`): a search only merges
  the leads it found itself, so the same profile found by five searches was five
  unrelated rows. Linking happens here because only the store sees every search.
"""

import hashlib
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import Select, and_, case, delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import SpendLimitError, TooManyActiveSearchesError
from app.core.logging import get_logger
from app.db.engine import SessionFactory
from app.db.mappers import (
    apply_job,
    apply_lead,
    apply_scrape,
    apply_search,
    apply_template,
    note_row,
    outreach_row,
    rejection_row,
    scrape_key,
    to_job,
    to_lead,
    to_rejection,
    to_scrape,
    to_search,
    to_template,
)
from app.db.repository import Repository
from app.db.tables import (
    JobRow,
    LeadNoteRow,
    LeadRow,
    OutreachMessageRow,
    OutreachTemplateRow,
    ScrapeRow,
    SearchRejectionRow,
    SearchRow,
    SpendEntryRow,
    UserIdentityRow,
    UserRow,
)
from app.models.common import (
    HIGH_QUALITY_THRESHOLD,
    SOCIAL_PLATFORMS,
    LeadSort,
    LeadStatus,
    Platform,
    SearchStatus,
)
from app.models.job import Job, JobStatus
from app.models.lead import Lead, LeadNote, LeadSighting, SentOutreach
from app.models.query import LeadPoint, LeadQuery, LeadStats, Page
from app.models.rejection import RejectedCandidate, RejectionReason
from app.models.scrape import USABLE_OUTCOMES, ScrapeOutcome, ScrapeRecord, SourceReliability
from app.models.search import RUNNING_STATUSES, Search
from app.models.spend import SpendKind, SpendPeriod, SpendPolicy, SpendScope, SpendStatus
from app.models.template import OutreachTemplate

log = get_logger(__name__)

#: A search in one of these states is finished; the worker must not write over it.
FINISHED_STATUSES = (SearchStatus.CANCELLED.value, SearchStatus.FAILED.value)

#: Searches counted against the limits on searches running at once.
ACTIVE_STATUSES = tuple(status.value for status in RUNNING_STATUSES)

#: Jobs a process may still be working on.
LIVE_JOB_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)

#: Serialises everything that checks a spending limit and then records spend, so
#: two requests cannot both pass a check that only one of them fits under. One
#: lock for the whole service: starts are rare, and the transaction is short.
SPEND_LOCK_KEY = 0x5E4C_0011


class PostgresRepository(Repository):
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session = session_factory

    # ------------------------------------------------------------- searches
    async def list_searches(self, user_id: str) -> list[Search]:
        async with self._session() as session:
            rows = await session.scalars(
                select(SearchRow)
                .where(SearchRow.user_id == user_id)
                .order_by(SearchRow.created_at.desc(), SearchRow.id.desc())
            )
            return [to_search(row) for row in rows]

    async def get_search(self, search_id: str) -> Search | None:
        async with self._session() as session:
            row = await session.get(SearchRow, search_id)
            return to_search(row) if row else None

    async def save_search(self, search: Search) -> None:
        async with self._session() as session, session.begin():
            row = await session.get(SearchRow, search.id)
            if row is None:
                row = SearchRow()
                session.add(row)
            apply_search(row, search)

    async def patch_search(
        self,
        search_id: str,
        updates: dict[str, object],
        *,
        skip_finished: bool = True,
    ) -> Search | None:
        async with self._session() as session, session.begin():
            row = await session.scalar(
                select(SearchRow).where(SearchRow.id == search_id).with_for_update()
            )
            if row is None:
                return None
            if skip_finished and row.status in FINISHED_STATUSES:
                return None

            updated = to_search(row).model_copy(update=updates)
            apply_search(row, updated)
            return updated

    # ----------------------------------------------------------- rejections
    async def add_rejections(self, rejections: list[RejectedCandidate]) -> None:
        if not rejections:
            return
        async with self._session() as session, session.begin():
            # A re-run of the same search re-records its refusals; the id is the
            # search plus the address, so the second run replaces the first.
            await session.execute(
                delete(SearchRejectionRow).where(
                    SearchRejectionRow.search_id.in_({entry.search_id for entry in rejections})
                )
            )
            session.add_all([rejection_row(entry) for entry in rejections])

    async def list_rejections(
        self,
        search_id: str,
        *,
        reason: RejectionReason | None = None,
        limit: int = 500,
    ) -> tuple[list[RejectedCandidate], dict[RejectionReason, int]]:
        async with self._session() as session:
            counted = await session.execute(
                select(SearchRejectionRow.reason, func.count())
                .where(SearchRejectionRow.search_id == search_id)
                .group_by(SearchRejectionRow.reason)
            )
            counts = {RejectionReason(value): total for value, total in counted}

            where = [SearchRejectionRow.search_id == search_id]
            if reason is not None:
                where.append(SearchRejectionRow.reason == reason.value)
            rows = await session.scalars(
                select(SearchRejectionRow)
                .where(*where)
                # Most promising first: a refusal the run itself rated highly is
                # the one worth a second look, which is the point of the list.
                .order_by(
                    SearchRejectionRow.promise.desc().nullslast(),
                    SearchRejectionRow.created_at,
                    SearchRejectionRow.id,
                )
                .limit(limit)
            )
            return [to_rejection(row) for row in rows], counts

    # ---------------------------------------------------------------- leads
    async def query_leads(self, user_id: str, query: LeadQuery) -> Page:
        where = _conditions(user_id, query)
        offset = max(0, (query.page - 1) * query.page_size)

        async with self._session() as session:
            if query.people:
                # One row per person: of the leads that pass the filters, the one
                # found last — it carries the newest reading of the profile.
                picked = (
                    select(LeadRow.id)
                    .where(*where)
                    .distinct(_person(LeadRow))
                    .order_by(_person(LeadRow), LeadRow.created_at.desc(), LeadRow.id.desc())
                    .subquery()
                )
                total = await session.scalar(select(func.count()).select_from(picked))
                stmt = select(LeadRow).where(LeadRow.id.in_(select(picked.c.id)))
            else:
                total = await session.scalar(
                    select(func.count()).select_from(LeadRow).where(*where)
                )
                stmt = select(LeadRow).where(*where)
            rows = await session.scalars(
                _ordered(stmt, query.sort).limit(query.page_size).offset(offset)
            )
            leads = [to_lead(row) for row in rows]
            return Page(
                items=await _with_sightings(session, user_id, leads),
                total=total or 0,
                page=query.page,
                page_size=query.page_size,
            )

    async def get_lead(self, lead_id: str) -> Lead | None:
        async with self._session() as session:
            row = await session.get(LeadRow, lead_id)
            if row is None:
                return None
            [lead] = await _with_sightings(session, row.user_id, [to_lead(row)])
            return lead

    async def add_leads(self, leads: list[Lead]) -> None:
        if not leads:
            return
        async with self._session() as session, session.begin():
            for lead in leads:
                row = await session.get(LeadRow, lead.id)
                fresh = row is None
                if row is None:
                    row = LeadRow()
                    session.add(row)
                apply_lead(row, lead)
                await session.flush()
                await _link(session, row, carry_over=fresh)

    async def unlinked_leads(self, limit: int = 500) -> list[Lead]:
        async with self._session() as session:
            rows = await session.scalars(
                select(LeadRow)
                .where(LeadRow.person_id.is_(None))
                .order_by(LeadRow.created_at, LeadRow.id)
                .limit(limit)
            )
            return [to_lead(row) for row in rows]

    async def update_person(self, lead_id: str, values: dict[str, object]) -> None:
        if not values:
            return
        async with self._session() as session, session.begin():
            row = await session.get(LeadRow, lead_id)
            if row is None:
                return
            await session.execute(
                update(LeadRow)
                .where(
                    LeadRow.user_id == row.user_id,
                    _person(LeadRow) == (row.person_id or row.id),
                    LeadRow.id != row.id,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )

    async def save_lead(self, lead: Lead) -> None:
        async with self._session() as session, session.begin():
            row = await session.get(LeadRow, lead.id)
            if row is None:
                row = LeadRow()
                session.add(row)
            apply_lead(row, lead)

    async def add_note(self, lead_id: str, note: LeadNote) -> None:
        async with self._session() as session, session.begin():
            row = await session.get(LeadRow, lead_id)
            if row is None:
                return
            session.add(note_row(lead_id, note))
            row.updated_at = note.created_at

    async def add_outreach(self, lead_id: str, message: SentOutreach) -> None:
        async with self._session() as session, session.begin():
            row = await session.get(LeadRow, lead_id)
            if row is None:
                return
            session.add(outreach_row(lead_id, message))

    # ------------------------------------------------------------ templates
    async def list_templates(self, user_id: str) -> list[OutreachTemplate]:
        async with self._session() as session:
            rows = await session.scalars(
                select(OutreachTemplateRow)
                .where(OutreachTemplateRow.user_id == user_id)
                .order_by(
                    OutreachTemplateRow.is_default.desc(),
                    OutreachTemplateRow.updated_at.desc(),
                    OutreachTemplateRow.id,
                )
            )
            return [to_template(row) for row in rows]

    async def get_template(self, user_id: str, template_id: str) -> OutreachTemplate | None:
        async with self._session() as session:
            row = await session.get(OutreachTemplateRow, template_id)
            return to_template(row) if row and row.user_id == user_id else None

    async def save_template(self, template: OutreachTemplate) -> None:
        async with self._session() as session, session.begin():
            row = await session.get(OutreachTemplateRow, template.id)
            if row is not None and row.user_id != template.user_id:
                # Ids are random, so this is a forged id, never a collision.
                raise ValueError(f"Template {template.id} belongs to another account")
            if template.is_default:
                # Only the author's own default gives way to the new one.
                await session.execute(
                    update(OutreachTemplateRow)
                    .where(
                        OutreachTemplateRow.user_id == template.user_id,
                        OutreachTemplateRow.id != template.id,
                    )
                    .values(is_default=False)
                )
            if row is None:
                row = OutreachTemplateRow()
                session.add(row)
            apply_template(row, template)

    async def delete_template(self, user_id: str, template_id: str) -> bool:
        async with self._session() as session, session.begin():
            result = await session.execute(
                delete(OutreachTemplateRow).where(
                    OutreachTemplateRow.id == template_id,
                    OutreachTemplateRow.user_id == user_id,
                )
            )
            return bool(result.rowcount)

    async def lead_facets(self, user_id: str) -> tuple[list[str], list[Platform]]:
        async with self._session() as session:
            countries = list(
                await session.scalars(
                    select(LeadRow.country)
                    .where(LeadRow.user_id == user_id, LeadRow.country.is_not(None))
                    .distinct()
                    .order_by(LeadRow.country)
                )
            )
            kinds = set(
                await session.scalars(
                    select(func.unnest(LeadRow.platform_kinds))
                    .where(LeadRow.user_id == user_id)
                    .distinct()
                )
            )

        # Enum order, not alphabetical: the filter chips read the same every time.
        return countries, [platform for platform in Platform if platform.value in kinds]

    async def lead_stats(self, user_id: str) -> LeadStats:
        stmt = select(
            func.count().label("total"),
            func.count().filter(LeadRow.score >= HIGH_QUALITY_THRESHOLD).label("high_quality"),
            func.count().filter(LeadRow.saved.is_(True)).label("saved"),
        ).where(LeadRow.user_id == user_id)

        async with self._session() as session:
            row = (await session.execute(stmt)).one()
            return LeadStats(total=row.total, high_quality=row.high_quality, saved=row.saved)

    async def lead_points(self, user_id: str) -> list[LeadPoint]:
        stmt = select(LeadRow.platform_kinds, LeadRow.score, LeadRow.created_at).where(
            LeadRow.user_id == user_id
        )
        async with self._session() as session:
            rows = await session.execute(stmt)
            return [
                LeadPoint(
                    platforms=[Platform(kind) for kind in row.platform_kinds],
                    score=row.score,
                    created_at=row.created_at,
                )
                for row in rows
            ]

    # ----------------------------------------------------------------- jobs
    async def list_jobs(self, user_id: str) -> list[Job]:
        async with self._session() as session:
            rows = await session.scalars(
                select(JobRow)
                .where(JobRow.user_id == user_id)
                .order_by(JobRow.created_at.desc(), JobRow.id.desc())
            )
            return [to_job(row) for row in rows]

    async def get_job(self, job_id: str) -> Job | None:
        async with self._session() as session:
            row = await session.get(JobRow, job_id)
            return to_job(row) if row else None

    async def save_job(self, job: Job) -> None:
        async with self._session() as session, session.begin():
            row = await session.get(JobRow, job.id)
            if row is None:
                row = JobRow()
                session.add(row)
            apply_job(row, job)

    async def touch_jobs(self, instance_id: str, job_ids: list[str]) -> None:
        if not job_ids:
            return
        async with self._session() as session, session.begin():
            await session.execute(
                update(JobRow)
                .where(JobRow.id.in_(job_ids), JobRow.status.in_(LIVE_JOB_STATUSES))
                .values(instance_id=instance_id, heartbeat_at=func.now())
            )

    async def stale_jobs(self, before: datetime) -> list[Job]:
        last_sign_of_life = func.coalesce(JobRow.heartbeat_at, JobRow.started_at, JobRow.created_at)
        async with self._session() as session:
            rows = await session.scalars(
                select(JobRow)
                .where(JobRow.status.in_(LIVE_JOB_STATUSES), last_sign_of_life < before)
                .order_by(JobRow.created_at)
            )
            return [to_job(row) for row in rows]

    # --------------------------------------------------------- scrape cache
    async def get_scrape(self, canonical_url: str) -> ScrapeRecord | None:
        async with self._session() as session:
            row = await session.get(ScrapeRow, scrape_key(canonical_url))
            return to_scrape(row) if row else None

    async def save_scrape(self, record: ScrapeRecord) -> None:
        async with self._session() as session, session.begin():
            row = await session.get(ScrapeRow, scrape_key(record.canonical_url))
            if row is None:
                row = ScrapeRow()
                session.add(row)
            apply_scrape(row, record)

    async def source_reliability(self) -> list[SourceReliability]:
        """
        One row per platform, counted in the database: a workspace that has read
        thousands of pages must not load them to answer this.
        """
        counts = {
            outcome: func.count().filter(ScrapeRow.outcome == outcome.value).label(outcome.value)
            for outcome in ScrapeOutcome
        }
        stmt = select(
            ScrapeRow.platform.label("platform"),
            func.count().label("pages"),
            func.max(ScrapeRow.last_scraped_at).label("last_read_at"),
            *counts.values(),
        ).group_by(ScrapeRow.platform)

        async with self._session() as session:
            rows = {row.platform: row for row in await session.execute(stmt)}

        # Enum order, not alphabetical, and only platforms that were actually tried.
        return [
            SourceReliability(
                platform=platform,
                pages=row.pages,
                usable=sum(getattr(row, outcome.value) for outcome in USABLE_OUTCOMES),
                not_a_person=row.not_a_person,
                empty=row.empty,
                blocked=row.blocked,
                failed=row.failed,
                last_read_at=row.last_read_at,
            )
            for platform in Platform
            if (row := rows.get(platform.value)) is not None
        ]

    # ------------------------------------------------------------- lifecycle
    async def ping(self) -> bool:
        try:
            async with self._session() as session:
                await session.execute(select(1))
            return True
        except Exception:
            log.warning("database_unreachable", exc_info=True)
            return False

    async def ensure_owner(self, user_id: str, workspace_id: str = "ws_local") -> None:
        """
        The development owner's row, created on first boot. Every other table points
        at it, so it has to exist before the first search is saved.
        """
        async with self._session() as session, session.begin():
            await session.execute(
                insert(UserRow)
                .values(id=user_id, workspace_id=workspace_id)
                .on_conflict_do_nothing(index_elements=["id"])
            )

    # -------------------------------------------------------------- identity
    async def resolve_identity(
        self, provider: str, workspace_id: str, subject: str, email: str | None
    ) -> str:
        async with self._session() as session, session.begin():
            row = await session.get(UserIdentityRow, (provider, workspace_id, subject))
            if row is not None:
                row.last_seen_at = datetime.now(UTC)
                if email and row.email != email:
                    row.email = email
                return row.user_id

            # Derived, not random: two first requests racing each other insert the
            # same account, and the loser's insert is a no-op instead of an orphan.
            user_id = account_id(provider, workspace_id, subject)
            await session.execute(
                insert(UserRow)
                .values(id=user_id, workspace_id=workspace_id, email=email)
                .on_conflict_do_nothing(index_elements=["id"])
            )
            await session.execute(
                insert(UserIdentityRow)
                .values(
                    provider=provider,
                    workspace_id=workspace_id,
                    subject=subject,
                    user_id=user_id,
                    email=email,
                )
                .on_conflict_do_nothing()
            )
            return user_id

    # -------------------------------------------------------------- spending
    async def start_search(
        self, search: Search, *, reservation_eur: float, policy: SpendPolicy
    ) -> tuple[Search, bool]:
        async with self._session() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(SPEND_LOCK_KEY)))
            if search.idempotency_key:
                existing = await session.scalar(
                    select(SearchRow).where(
                        SearchRow.user_id == search.user_id,
                        SearchRow.idempotency_key == search.idempotency_key,
                    )
                )
                if existing is not None:
                    return to_search(existing), False

            await _check_active(session, search.user_id, search.workspace_id, policy)
            amount = _money(reservation_eur)
            await _check_caps(session, search.user_id, search.workspace_id, amount, policy)

            session.add(apply_search(SearchRow(), search))
            if amount > 0:
                session.add(
                    SpendEntryRow(
                        id=_spend_id(),
                        user_id=search.user_id,
                        workspace_id=search.workspace_id,
                        kind=SpendKind.SEARCH.value,
                        search_id=search.id,
                        status=SpendStatus.RESERVED.value,
                        reserved_eur=amount,
                        created_at=datetime.now(UTC),
                    )
                )
            return search, True

    async def charge(
        self,
        user_id: str,
        workspace_id: str,
        kind: SpendKind,
        amount_eur: float,
        policy: SpendPolicy,
    ) -> None:
        amount = _money(amount_eur)
        async with self._session() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(SPEND_LOCK_KEY)))
            await _check_caps(session, user_id, workspace_id, amount, policy)
            now = datetime.now(UTC)
            session.add(
                SpendEntryRow(
                    id=_spend_id(),
                    user_id=user_id,
                    workspace_id=workspace_id,
                    kind=kind.value,
                    status=SpendStatus.SETTLED.value,
                    reserved_eur=amount,
                    amount_eur=amount,
                    created_at=now,
                    settled_at=now,
                )
            )

    async def settle_search_spend(self, search_id: str, amount_eur: float | None) -> int:
        amount = _money(amount_eur) if amount_eur is not None else SpendEntryRow.reserved_eur
        async with self._session() as session, session.begin():
            result = await session.execute(
                update(SpendEntryRow)
                .where(
                    SpendEntryRow.search_id == search_id,
                    SpendEntryRow.status == SpendStatus.RESERVED.value,
                )
                .values(status=SpendStatus.SETTLED.value, amount_eur=amount, settled_at=func.now())
            )
            return result.rowcount

    async def unsettled_searches(self, before: datetime) -> list[str]:
        running = select(SearchRow.id).where(SearchRow.status.in_(ACTIVE_STATUSES))
        async with self._session() as session:
            rows = await session.scalars(
                select(SpendEntryRow.search_id)
                .where(
                    SpendEntryRow.status == SpendStatus.RESERVED.value,
                    SpendEntryRow.search_id.is_not(None),
                    SpendEntryRow.created_at < before,
                    SpendEntryRow.search_id.not_in(running),
                )
                .distinct()
            )
            return [search_id for search_id in rows if search_id]

    async def spent(self, *, user_id: str | None = None, since: datetime | None = None) -> float:
        stmt = select(func.coalesce(func.sum(_charged()), 0))
        if user_id is not None:
            stmt = stmt.where(SpendEntryRow.user_id == user_id)
        if since is not None:
            stmt = stmt.where(SpendEntryRow.created_at >= since)
        async with self._session() as session:
            return float(await session.scalar(stmt) or 0)

    async def purge(self) -> None:
        """Leave the database empty. Used by the test suite."""
        async with self._session() as session, session.begin():
            await session.execute(delete(LeadNoteRow))
            await session.execute(delete(OutreachMessageRow))
            await session.execute(delete(OutreachTemplateRow))
            await session.execute(delete(LeadRow))
            await session.execute(delete(JobRow))
            await session.execute(delete(SearchRow))
            await session.execute(delete(ScrapeRow))
            await session.execute(delete(SpendEntryRow))


# --------------------------------------------------------------------- people
def _person(table):
    """The person a lead row is: its `person_id`, or itself before it was linked."""
    return func.coalesce(table.person_id, table.id)


async def _link(session: AsyncSession, row: LeadRow, *, carry_over: bool) -> None:
    """
    Make `row` the same person as every other lead of this user that shares an
    identity key with it.

    The person is named after its earliest lead. A lead that matches two people
    (an Instagram profile seen in one search, the Facebook page in another, and
    now a lead carrying both) joins them into one. A lead new to the store also
    takes over what the user already decided about the person — a status other
    than *new*, a bookmark — so "contacted" does not turn back into "new" because
    another search found her again.
    """
    keys = list(row.profile_keys or [])
    matches = []
    if keys:
        person = _person(LeadRow)
        first = func.min(LeadRow.created_at)
        matches = (
            await session.execute(
                select(person.label("person"), first.label("first"))
                .where(
                    LeadRow.user_id == row.user_id,
                    LeadRow.id != row.id,
                    LeadRow.profile_keys.overlap(keys),
                )
                .group_by(person)
                .order_by(first, person)
            )
        ).all()

    if not matches:
        row.person_id = row.person_id or row.id
        return

    target = matches[0].person
    others = {match.person for match in matches[1:]}
    if row.person_id and row.person_id != target:
        others.add(row.person_id)
    row.person_id = target
    if others:
        await session.execute(
            update(LeadRow)
            .where(LeadRow.user_id == row.user_id, _person(LeadRow).in_(others))
            .values(person_id=target)
            .execution_options(synchronize_session=False)
        )

    if carry_over:
        latest = await session.scalar(
            select(LeadRow)
            .where(
                LeadRow.user_id == row.user_id,
                _person(LeadRow) == target,
                LeadRow.id != row.id,
            )
            .order_by(func.coalesce(LeadRow.updated_at, LeadRow.created_at).desc())
            .limit(1)
        )
        if latest is not None:
            if latest.status != LeadStatus.NEW.value:
                row.status = latest.status
            row.saved = row.saved or latest.saved


async def _with_sightings(session: AsyncSession, user_id: str, leads: list[Lead]) -> list[Lead]:
    """Each lead with the other leads its person became, oldest first."""
    people = {lead.person_id or lead.id for lead in leads}
    if not people:
        return leads
    person = _person(LeadRow)
    rows = (
        await session.execute(
            select(
                LeadRow.id,
                person.label("person"),
                LeadRow.search_id,
                LeadRow.search_name,
                LeadRow.created_at,
                LeadRow.score,
            )
            .where(LeadRow.user_id == user_id, person.in_(people))
            .order_by(LeadRow.created_at, LeadRow.id)
        )
    ).all()
    by_person: dict[str, list] = {}
    for entry in rows:
        by_person.setdefault(entry.person, []).append(entry)
    return [
        lead.model_copy(
            update={
                "seen_in": [
                    LeadSighting(
                        lead_id=entry.id,
                        search_id=entry.search_id,
                        search_name=entry.search_name,
                        found_at=entry.created_at,
                        score=entry.score,
                    )
                    for entry in by_person.get(lead.person_id or lead.id, [])
                    if entry.id != lead.id
                ]
            }
        )
        for lead in leads
    ]


# ------------------------------------------------------------------ predicates
def _conditions(user_id: str, query: LeadQuery) -> list:
    where = [LeadRow.user_id == user_id]

    if not query.include_archived:
        where.append(LeadRow.archived.is_(False))
    if query.search_id:
        where.append(LeadRow.search_id == query.search_id)
    if query.saved_only:
        where.append(LeadRow.saved.is_(True))
    if query.min_score is not None:
        where.append(LeadRow.score >= query.min_score)
    if query.statuses:
        where.append(LeadRow.status.in_([status.value for status in query.statuses]))
    if query.countries:
        where.append(LeadRow.country.in_(query.countries))
    if query.platforms:
        # Any of them: asking for Instagram or LinkedIn means either will do.
        where.append(LeadRow.platform_kinds.overlap([p.value for p in query.platforms]))
    if query.signals:
        # All of them (spec §17): MLM *and* leadership means both were detected.
        where.append(LeadRow.detected_signals.contains(list(query.signals)))
    if query.has_email:
        where.append(and_(LeadRow.email.is_not(None), LeadRow.email != ""))
    if query.has_social:
        where.append(LeadRow.platform_kinds.overlap([p.value for p in SOCIAL_PLATFORMS]))
    if query.only_new:
        # Not found before: no lead of the same person, from another search, is older.
        earlier = aliased(LeadRow)
        where.append(
            ~exists().where(
                earlier.user_id == LeadRow.user_id,
                _person(earlier) == _person(LeadRow),
                earlier.search_id != LeadRow.search_id,
                earlier.created_at < LeadRow.created_at,
            )
        )

    needle = (query.query or "").strip()
    if needle:
        where.append(_haystack().ilike(f"%{_escape(needle)}%", escape="\\"))

    return where


def _haystack():
    """One free-text field over the columns the search box is expected to match."""
    return func.concat_ws(
        " ",
        LeadRow.name,
        LeadRow.headline,
        LeadRow.company,
        LeadRow.city,
        LeadRow.country,
        LeadRow.summary,
    )


def _escape(needle: str) -> str:
    """`%` and `_` typed into the search box are literals, not wildcards."""
    return needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _ordered(stmt: Select, sort: LeadSort) -> Select:
    # Every order ends in the primary key: without a total order, LIMIT/OFFSET is
    # free to return the same row on two different pages.
    if sort is LeadSort.NAME_ASC:
        return stmt.order_by(func.lower(LeadRow.name), LeadRow.id)
    if sort is LeadSort.NEWEST:
        return stmt.order_by(LeadRow.created_at.desc(), LeadRow.id)
    return stmt.order_by(LeadRow.score.desc(), func.lower(LeadRow.name), LeadRow.id)


# ------------------------------------------------------------------- spending
def account_id(provider: str, workspace_id: str, subject: str) -> str:
    """The account an identity maps to: stable, and unguessable from outside."""
    digest = hashlib.sha256(f"{provider}\0{workspace_id}\0{subject}".encode()).hexdigest()
    return f"usr_{digest[:24]}"


def _spend_id() -> str:
    return f"spd_{uuid.uuid4().hex[:16]}"


def _money(value: float) -> Decimal:
    """Rounded up to the cent: a reservation is never smaller than the quote."""
    cents = Decimal(str(max(0.0, value))) * 100
    return cents.to_integral_value(rounding="ROUND_CEILING") / 100


def _charged():
    """What one ledger entry counts against a cap right now."""
    return case(
        (SpendEntryRow.status == SpendStatus.RESERVED.value, SpendEntryRow.reserved_eur),
        else_=func.coalesce(SpendEntryRow.amount_eur, SpendEntryRow.reserved_eur),
    )


def period_start(period: SpendPeriod, now: datetime) -> datetime:
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day if period is SpendPeriod.DAY else day.replace(day=1)


async def _check_caps(
    session: AsyncSession,
    user_id: str,
    workspace_id: str,
    amount: Decimal,
    policy: SpendPolicy,
) -> None:
    if amount <= 0:
        return
    now = datetime.now(UTC)
    for cap in policy.caps:
        if cap.limit_eur <= 0:
            continue
        stmt = select(func.coalesce(func.sum(_charged()), 0)).where(
            SpendEntryRow.created_at >= period_start(cap.period, now)
        )
        if cap.scope is SpendScope.USER:
            stmt = stmt.where(SpendEntryRow.user_id == user_id)
        elif cap.scope is SpendScope.WORKSPACE:
            stmt = stmt.where(SpendEntryRow.workspace_id == workspace_id)
        used = Decimal(await session.scalar(stmt) or 0)
        limit = Decimal(str(cap.limit_eur))
        if used + amount > limit:
            raise SpendLimitError(
                f"The {cap.scope.value} spending limit for this {cap.period.value} is reached",
                scope=cap.scope.value,
                period=cap.period.value,
                capEur=float(limit),
                usedEur=float(used),
                requestedEur=float(amount),
            )


async def _check_active(
    session: AsyncSession, user_id: str, workspace_id: str, policy: SpendPolicy
) -> None:
    limits = (
        (SpendScope.USER, policy.max_active_per_user, SearchRow.user_id == user_id),
        (
            SpendScope.WORKSPACE,
            policy.max_active_per_workspace,
            SearchRow.workspace_id == workspace_id,
        ),
        (SpendScope.SYSTEM, policy.max_active_system, None),
    )
    for scope, limit, condition in limits:
        if limit <= 0:
            continue
        stmt = select(func.count()).where(SearchRow.status.in_(ACTIVE_STATUSES))
        if condition is not None:
            stmt = stmt.where(condition)
        running = await session.scalar(stmt) or 0
        if running >= limit:
            raise TooManyActiveSearchesError(
                f"{running} searches are already running ({scope.value} limit {limit})",
                scope=scope.value,
                limit=limit,
            )
