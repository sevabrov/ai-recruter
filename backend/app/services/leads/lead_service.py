"""
Lead service (spec §14, §17, §57).

Ownership, note creation and the update rules live here; matching rows does not.
Phase 2 loaded every lead and filtered in Python because a dict cannot do better —
now the question travels to the database as one statement (`db/postgres.py`), and
this class stays what it should be: the place where a lead's lifecycle is decided.

The signatures did not change when the store did. `LeadQuery` moved to `app/models/`
so both sides of the seam can speak it.
"""

# `list` is a method name here, so annotations must stay lazy to keep the builtin.
from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime

from app.core.errors import NotFoundError
from app.db.repository import Repository
from app.models.common import LeadStatus, OutreachChannel, OutreachTone, Platform
from app.models.lead import Lead, LeadNote, SentOutreach
from app.models.query import LeadPoint, LeadQuery, LeadStats, Page
from app.services.search.deduplicator import merge_keys


class LeadService:
    def __init__(self, repository: Repository) -> None:
        self.repo = repository

    async def list(self, user_id: str, query: LeadQuery) -> Page:
        return await self.repo.query_leads(user_id, query)

    async def get(self, user_id: str, lead_id: str) -> Lead:
        lead = await self.repo.get_lead(lead_id)
        if lead is None or lead.user_id != user_id:
            raise NotFoundError(f"Lead {lead_id} not found", lead_id=lead_id)
        return lead

    async def update(
        self,
        user_id: str,
        lead_id: str,
        *,
        status: LeadStatus | None = None,
        saved: bool | None = None,
        archived: bool | None = None,
    ) -> Lead:
        lead = await self.get(user_id, lead_id)
        updates: dict[str, object] = {"updated_at": datetime.now(UTC)}
        if status is not None:
            updates["status"] = status
        if saved is not None:
            updates["saved"] = saved
        if archived is not None:
            updates["archived"] = archived

        updated = lead.model_copy(update=updates)
        await self.repo.save_lead(updated)
        # Status, bookmark and archive are decisions about the person, not about
        # one search's copy of them: the Leads screen shows the person once, and
        # whichever of their leads it shows must say the same thing.
        shared = {key: value for key, value in updates.items() if key != "updated_at"}
        if shared:
            await self.repo.update_person(
                lead_id,
                {
                    key: value.value if isinstance(value, LeadStatus) else value
                    for key, value in shared.items()
                },
            )
        return await self.get(user_id, lead_id)

    async def add_note(self, user_id: str, lead_id: str, body: str, author: str = "You") -> Lead:
        lead = await self.get(user_id, lead_id)
        note = LeadNote(
            id=f"note_{_digest(lead_id + body + str(len(lead.notes)))}",
            body=body.strip(),
            author=author,
            created_at=datetime.now(UTC),
        )
        # Appended as its own row, so two notes written at once cannot overwrite
        # each other the way a whole-document rewrite could.
        await self.repo.add_note(lead_id, note)
        return await self.get(user_id, lead_id)

    async def record_outreach(
        self,
        user_id: str,
        lead_id: str,
        *,
        channel: OutreachChannel,
        tone: OutreachTone,
        language: str,
        body: str,
        subject: str | None = None,
        recipient: str | None = None,
        template_id: str | None = None,
    ) -> Lead:
        """
        The user sent a message from their own account: keep it, and the lead
        becomes *contacted* — whatever it was before, a message has now gone out.
        """
        lead = await self.get(user_id, lead_id)
        now = datetime.now(UTC)
        message = SentOutreach(
            id=f"out_{uuid.uuid4().hex[:12]}",
            channel=channel,
            tone=tone,
            language=language,
            subject=(subject or "").strip() or None,
            body=body.strip(),
            recipient=recipient,
            template_id=template_id,
            sent_at=now,
        )
        await self.repo.add_outreach(lead_id, message)
        await self.repo.save_lead(
            lead.model_copy(update={"status": LeadStatus.CONTACTED, "updated_at": now})
        )
        await self.repo.update_person(lead_id, {"status": LeadStatus.CONTACTED.value})
        return await self.get(user_id, lead_id)

    async def link_people(self, batch: int = 500) -> int:
        """
        Link the leads saved before people existed, oldest first, so the first
        lead of a person names it. Runs on start; a no-op once everything is linked.
        """
        linked = 0
        while leads := await self.repo.unlinked_leads(batch):
            await self.repo.add_leads(
                [
                    lead.model_copy(update={"identity_keys": sorted(merge_keys(lead))})
                    for lead in leads
                ]
            )
            linked += len(leads)
        return linked

    async def facets(self, user_id: str) -> tuple[list[str], list[Platform]]:
        """Filter options built from the data present, not a hardcoded list."""
        return await self.repo.lead_facets(user_id)

    async def stats(self, user_id: str) -> LeadStats:
        return await self.repo.lead_stats(user_id)

    async def points(self, user_id: str) -> list[LeadPoint]:
        return await self.repo.lead_points(user_id)


def _digest(value: str) -> str:
    return hashlib.sha1(value.encode()).hexdigest()[:10]
