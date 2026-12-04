"""
The schema (spec §23).

Two rules decide whether something gets a column of its own:

* **anything the product filters, sorts or counts by is a column** — score,
  country, status, saved, archived, created_at. Those are the WHERE and ORDER BY
  clauses behind `/leads`, so they must be indexable, not buried in a document.
* **everything else is JSONB** — the evidence-bearing value objects (signals,
  score breakdown, platforms, sources, criteria, progress, usage) are read and
  written whole, never queried field by field. Storing them as documents keeps
  one definition of their shape (the Pydantic models in `app/models/`) instead of
  a second one spread over a dozen child tables.

The two filters that need both are `platforms` and `signals`: the full objects
live in JSONB for display, and a flat `text[]` mirror exists for querying, so
"has a LinkedIn profile" and "MLM *and* leadership were detected" are index-backed
array operations rather than document scans. `app/db/mappers.py` is the only place
that knows the mirror exists.

Notes are a real child table: they are appended one at a time by a user action,
which is exactly the case a document column handles badly.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)

# The postgresql ARRAY, not the generic one: `&&` (overlap) and `@>` (contains)
# are what the platform and signal filters compile to.
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _now() -> Any:
    """Server-side default, so a clock skew on the API host cannot reorder rows."""
    return text("now()")


class UserRow(Base):
    """
    An account: one person inside one workspace (spec §55). Created the first time
    an identity is seen (`UserIdentityRow`), or as the development owner. Every
    owned table points here, so data is private to the account that made it.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320))
    name: Mapped[str | None] = mapped_column(String(200))
    workspace_id: Mapped[str] = mapped_column(
        String(128), nullable=False, server_default=text("'ws_local'"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


class UserIdentityRow(Base):
    """
    Who vouched for an account: the provider (the AI assistant's token issuer, or
    `google` once standalone sign-in arrives), the workspace on its side and its
    subject. Never matched by email — the same address from two providers or in
    two workspaces is two accounts until someone links them deliberately.
    """

    __tablename__ = "user_identities"

    provider: Mapped[str] = mapped_column(String(200), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    subject: Mapped[str] = mapped_column(String(200), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: As the provider last reported it. Shown, never used to find an account.
    email: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=_now())


class SearchRow(Base):
    """One search run (spec §24): the request, how far it got and what it cost."""

    __tablename__ = "searches"
    __table_args__ = (
        Index("ix_searches_user_created", "user_id", "created_at"),
        # A retried POST /searches with the same key finds the search it started.
        Index(
            "ux_searches_user_idempotency",
            "user_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: Denormalised from the account, so the workspace's running searches are one
    #: indexed count rather than a join on every start.
    workspace_id: Mapped[str] = mapped_column(
        String(128), nullable=False, server_default=text("'ws_local'"), index=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    lead_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    high_quality_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    target: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    country: Mapped[str | None] = mapped_column(String(120))

    # Documents: written and read whole by the pipeline and the progress screen.
    sources: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    criteria: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    queries: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    error: Mapped[str | None] = mapped_column(Text)

    leads: Mapped[list["LeadRow"]] = relationship(
        back_populates="search", cascade="all, delete-orphan", passive_deletes=True
    )


class LeadRow(Base):
    """A discovered person (spec §25) with the evidence behind their score."""

    __tablename__ = "leads"
    __table_args__ = (
        # The results screen sorts by score inside one search.
        Index("ix_leads_user_score", "user_id", "score"),
        Index("ix_leads_search_score", "search_id", "score"),
        # Array containment/overlap is only cheap with GIN behind it.
        Index("ix_leads_platform_kinds", "platform_kinds", postgresql_using="gin"),
        Index("ix_leads_detected_signals", "detected_signals", postgresql_using="gin"),
        Index("ix_leads_profile_keys", "profile_keys", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    search_id: Mapped[str] = mapped_column(
        ForeignKey("searches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    search_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    headline: Mapped[str] = mapped_column(Text, nullable=False, default="")
    company: Mapped[str | None] = mapped_column(String(200))
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")

    # GeoLocation is flattened: country is a filter and a facet, so it is a column.
    country: Mapped[str | None] = mapped_column(String(120), index=True)
    region: Mapped[str | None] = mapped_column(String(120))
    city: Mapped[str | None] = mapped_column(String(120))
    languages: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)

    score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    score_breakdown: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )

    platforms: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    signals: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)

    #: Queryable mirrors of the two documents above — see the module docstring.
    platform_kinds: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default="{}"
    )
    detected_signals: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default="{}"
    )

    email: Mapped[str | None] = mapped_column(String(320))
    website: Mapped[str | None] = mapped_column(String(500))
    phone: Mapped[str | None] = mapped_column(String(64))

    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    saved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Canonical URLs this person was merged from (spec §45).
    merged_urls: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)

    #: The person this lead is, across searches: the id of the person's first lead.
    #: Null only for a lead saved before people were linked, which is its own person.
    person_id: Mapped[str | None] = mapped_column(String(160), index=True)
    #: Identity keys (`url:…`, `handle:…`, `email:…`, `site:…`) a new lead is matched
    #: on: sharing any one of them makes two leads the same person.
    profile_keys: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default="{}"
    )

    search: Mapped[SearchRow] = relationship(back_populates="leads")
    notes: Mapped[list["LeadNoteRow"]] = relationship(
        back_populates="lead",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="LeadNoteRow.created_at, LeadNoteRow.id",
        # Loaded with the lead: a lead is never shown without its notes, and the
        # async session must not lazy-load on attribute access.
        lazy="selectin",
    )
    outreach: Mapped[list["OutreachMessageRow"]] = relationship(
        back_populates="lead",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="OutreachMessageRow.sent_at, OutreachMessageRow.id",
        # Loaded with the lead for the same reason as notes: the lead page shows
        # them, and the outreach dialog warns before a second message.
        lazy="selectin",
    )


class SearchRejectionRow(Base):
    """
    A candidate the run turned away (spec §43).

    A sibling of `leads` rather than a document on `searches`: the results screen
    counts these by reason and lists one reason at a time, which is a GROUP BY and
    a WHERE — the two things a JSONB array on the parent row does worst. Volume is
    bounded by what one run can discover (queries × results per query), so this
    stays in the hundreds per search.
    """

    __tablename__ = "search_rejections"
    __table_args__ = (Index("ix_search_rejections_search_reason", "search_id", "reason"),)

    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    search_id: Mapped[str] = mapped_column(
        ForeignKey("searches.id", ondelete="CASCADE"), nullable=False, index=True
    )

    url: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)

    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: The explanation as a code and its facts, for the interface's own language.
    detail_code: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    detail_params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    #: Whether the page itself was opened, as opposed to only its search result.
    read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    name: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    snippet: Mapped[str] = mapped_column(Text, nullable=False, default="")
    query: Mapped[str] = mapped_column(Text, nullable=False, default="")
    promise: Mapped[int | None] = mapped_column(Integer)

    #: On a refused post: whose post it was, and what became of them.
    author_url: Mapped[str | None] = mapped_column(Text)
    author_name: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    author_outcome: Mapped[str | None] = mapped_column(String(32))
    #: Which required signals a judged candidate did not show, and the posts the
    #: candidate was found through. Small lists read with the row, never queried.
    missing: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    found_via: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LeadNoteRow(Base):
    """Appended by a user, one at a time — hence a table rather than a document."""

    __tablename__ = "lead_notes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    lead_id: Mapped[str] = mapped_column(
        ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False, default="You")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    lead: Mapped[LeadRow] = relationship(back_populates="notes")


class OutreachMessageRow(Base):
    """
    A message the user confirmed they sent from their own account. Appended one
    at a time, like a note — the app never sends anything itself, so a row is the
    user's record that it went out, with the words as they were sent.
    """

    __tablename__ = "outreach_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    lead_id: Mapped[str] = mapped_column(
        ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    tone: Mapped[str] = mapped_column(String(32), nullable=False)
    language: Mapped[str] = mapped_column(String(40), nullable=False)
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    recipient: Mapped[str | None] = mapped_column(Text)
    #: The template it was written from, if any. Not a foreign key: deleting a
    #: template must not rewrite the record of what was sent.
    template_id: Mapped[str | None] = mapped_column(String(64))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    lead: Mapped[LeadRow] = relationship(back_populates="outreach")


class OutreachTemplateRow(Base):
    """
    A message template, private to the account that wrote it. Sharing with the
    rest of the workspace is a later, deliberate decision.
    """

    __tablename__ = "outreach_templates"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False)
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    invite_note: Mapped[str | None] = mapped_column(Text)
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JobRow(Base):
    """
    Background work (spec §39–40). Phase 2 kept jobs in memory, so a restart lost
    the audit trail; now `GET /jobs` survives one. Phase 7 hands these same rows
    to Celery.
    """

    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    search_id: Mapped[str | None] = mapped_column(
        ForeignKey("searches.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The process running the job, and when it last said it was alive. A job whose
    #: heartbeat stopped belongs to a process that died (`JobService.recover`).
    instance_id: Mapped[str | None] = mapped_column(String(64))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SpendEntryRow(Base):
    """
    Money committed to paid providers, for the spending caps (core/config.py).

    A search writes one entry when it starts, `reserved` at its quoted ceiling, and
    settles it at what the run measured when it ends. A paid model call outside a
    search writes one `settled` entry. A cap counts a reserved entry at its
    reservation and a settled one at its amount, so a running search is counted
    at the most it may still spend.

    No foreign keys on purpose: removing an account must not rewrite the record of
    what the service spent.
    """

    __tablename__ = "spend_entries"
    __table_args__ = (
        Index("ix_spend_entries_user_created", "user_id", "created_at"),
        Index("ix_spend_entries_workspace_created", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(128), nullable=False)
    #: `search`, `brief_parse` or `outreach`.
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    search_id: Mapped[str | None] = mapped_column(String(64), index=True)
    #: `reserved` or `settled`.
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    reserved_eur: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    amount_eur: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ScrapeRow(Base):
    """
    The scrape cache (spec §53) and, from the same rows, the record of which
    sources can be read at all (Milestone 5).

    The primary key is a hash of the canonical URL rather than the URL itself: a
    profile URL with a long query string would otherwise be too big for a btree
    index, and a cache that starts refusing rows is worse than no cache.

    There is no `user_id` here on purpose — a page is a page, and nothing in this
    table is derived from anyone's criteria. It is the one table shared across
    users, which is exactly why it holds no personal data of the account's.
    """

    __tablename__ = "scrape_cache"
    __table_args__ = (
        # The reliability report groups by platform and counts by outcome.
        Index("ix_scrape_cache_platform_outcome", "platform", "outcome"),
    )

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Which adapter read the page. A cached answer is only reused by its own reader.
    reader: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: The extracted profile, whole. Null for every outcome except a usable read.
    profile: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_scraped_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
