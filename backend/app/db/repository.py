"""
Storage seam (spec §23).

Services depend on this protocol, never on SQLAlchemy: `app/services/` contains no
import from `app/db/` beyond this file and the models it speaks. Phase 3 filled it
in with PostgreSQL (`postgres.py`); if the store ever changes again, this is the
only contract a replacement has to satisfy.

Phase 2 answered the lead queries by loading every row and filtering in Python,
because an in-memory dict cannot push predicates down. A database can, so
`query_leads`, `lead_facets` and `lead_stats` take the question instead of handing
back the whole table — the filters became WHERE clauses, the sort became ORDER BY
and the page became LIMIT/OFFSET.
"""

from datetime import datetime
from typing import Protocol

from app.models.common import Platform
from app.models.job import Job
from app.models.lead import Lead, LeadNote, SentOutreach
from app.models.query import LeadPoint, LeadQuery, LeadStats, Page
from app.models.rejection import RejectedCandidate, RejectionReason
from app.models.scrape import ScrapeRecord, SourceReliability
from app.models.search import Search
from app.models.spend import SpendKind, SpendPolicy
from app.models.template import OutreachTemplate


class Repository(Protocol):
    # ------------------------------------------------------------- searches
    async def list_searches(self, user_id: str) -> list[Search]: ...

    async def get_search(self, search_id: str) -> Search | None: ...

    async def save_search(self, search: Search) -> None:
        """Insert or replace — searches are updated in place as the job runs."""

    async def patch_search(
        self,
        search_id: str,
        updates: dict[str, object],
        *,
        skip_finished: bool = True,
    ) -> Search | None:
        """
        Apply `updates` to a stored search inside one transaction, with the row
        locked for the duration.

        This is how the worker writes progress without racing the user's cancel:
        read-modify-write across two transactions can resurrect a search that was
        cancelled in between. Returns None when the search is gone — or, with
        `skip_finished`, when it is already cancelled or failed — which tells the
        pipeline to stop.
        """

    # ----------------------------------------------------------- rejections
    async def add_rejections(self, rejections: list[RejectedCandidate]) -> None:
        """Store what a finished run turned away, alongside what it kept."""

    async def list_rejections(
        self,
        search_id: str,
        *,
        reason: RejectionReason | None = None,
        limit: int = 500,
    ) -> tuple[list[RejectedCandidate], dict[RejectionReason, int]]:
        """
        One search's refused candidates, and how many of each reason there are.

        The counts are over the whole run, never over the page returned: a screen
        that says "38 refused" and lists 20 of them has to get the 38 from the
        database, or it is quoting its own truncation back at the user.
        """

    # ---------------------------------------------------------------- leads
    async def query_leads(self, user_id: str, query: LeadQuery) -> Page: ...

    async def get_lead(self, lead_id: str) -> Lead | None: ...

    async def add_leads(self, leads: list[Lead]) -> None:
        """
        Insert or replace, and link each lead to the person it is: every other
        lead of the user sharing one of its `identity_keys` gets the same
        `person_id`. A new lead of a known person takes over its status.
        """

    async def unlinked_leads(self, limit: int = 500) -> list[Lead]:
        """Leads saved before people were linked (no `person_id`), oldest first."""

    async def update_person(self, lead_id: str, values: dict[str, object]) -> None:
        """Write these columns on every *other* lead of the same person."""

    async def save_lead(self, lead: Lead) -> None:
        """
        Insert or replace the lead's own columns. Notes are *not* written here:
        they are appended through `add_note`, so a stale copy of a lead can never
        delete a note somebody added meanwhile.
        """

    async def add_note(self, lead_id: str, note: LeadNote) -> None: ...

    async def add_outreach(self, lead_id: str, message: SentOutreach) -> None:
        """Append a sent message to the lead's record, the way `add_note` does."""

    # ------------------------------------------------------------ templates
    async def list_templates(self, user_id: str) -> list[OutreachTemplate]:
        """The account's own message templates: the default first, then newest first."""

    async def get_template(self, user_id: str, template_id: str) -> OutreachTemplate | None:
        """None when there is no such template *of this account*."""

    async def save_template(self, template: OutreachTemplate) -> None:
        """
        Insert or replace. Saving a default makes the author's other templates not
        one — never another account's.
        """

    async def delete_template(self, user_id: str, template_id: str) -> bool:
        """False when the account has no such template."""

    async def lead_facets(self, user_id: str) -> tuple[list[str], list[Platform]]:
        """Countries and platforms actually present, for the filter menus."""

    async def lead_stats(self, user_id: str) -> LeadStats: ...

    async def lead_points(self, user_id: str) -> list[LeadPoint]:
        """Every lead's platforms, score and creation time, for the dashboard charts."""

    # ----------------------------------------------------------------- jobs
    async def list_jobs(self, user_id: str) -> list[Job]: ...

    async def get_job(self, job_id: str) -> Job | None: ...

    async def save_job(self, job: Job) -> None: ...

    async def touch_jobs(self, instance_id: str, job_ids: list[str]) -> None:
        """The heartbeat: these jobs are alive in this process, now."""

    async def stale_jobs(self, before: datetime) -> list[Job]:
        """Queued or running jobs with no sign of life since `before`."""

    # -------------------------------------------------------------- spending
    async def start_search(
        self, search: Search, *, reservation_eur: float, policy: SpendPolicy
    ) -> tuple[Search, bool]:
        """
        Store a new search and reserve its quoted ceiling, in one locked
        transaction that first checks the limits on running searches and money
        (`SpendLimitError`). A search with the same idempotency key from the same
        account is returned instead, with False: nothing new was started.
        """

    async def charge(
        self,
        user_id: str,
        workspace_id: str,
        kind: SpendKind,
        amount_eur: float,
        policy: SpendPolicy,
    ) -> None:
        """Record a paid call outside a search, after checking the caps it counts against."""

    async def settle_search_spend(self, search_id: str, amount_eur: float | None) -> int:
        """
        Close the search's reservation at what it measured; None closes it at the
        reservation itself, for a run whose measurement may be incomplete.
        """

    async def unsettled_searches(self, before: datetime) -> list[str]:
        """Searches no longer running whose reservation, made before `before`, is still open."""

    async def spent(self, *, user_id: str | None = None, since: datetime | None = None) -> float:
        """What the ledger counts against caps, optionally for one account and since a time."""

    # --------------------------------------------------------- scrape cache
    async def get_scrape(self, canonical_url: str) -> ScrapeRecord | None:
        """The last recorded read of this page, however long ago (spec §53)."""

    async def save_scrape(self, record: ScrapeRecord) -> None:
        """Insert or replace the entry for `record.canonical_url`."""

    async def source_reliability(self) -> list[SourceReliability]:
        """
        Per-platform counts of what reading actually yielded — the answer to
        Milestone 5's "record which sources consistently provide usable content".
        """

    # ------------------------------------------------------------- lifecycle
    async def ping(self) -> bool:
        """Whether the store answers — reported by `GET /health`."""

    async def ensure_owner(self, user_id: str, workspace_id: str = "ws_local") -> None:
        """Create the development owner's row if it does not exist yet."""

    async def resolve_identity(
        self, provider: str, workspace_id: str, subject: str, email: str | None
    ) -> str:
        """
        The account behind this identity, created on first sight. Never looked up
        by email: an unknown (provider, workspace, subject) is a new account.
        """
