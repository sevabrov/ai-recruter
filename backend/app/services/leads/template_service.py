"""
The team's message templates: kept, listed, changed, removed.

A template is stored with its placeholders in their canonical spelling, whatever
language they were typed in, so filling one never depends on who wrote it.
Templates are private to the account that wrote them: every method takes the
account, and another account's template is indistinguishable from a missing one.
Sharing with the rest of the workspace is a later, deliberate decision.
"""

import uuid
from datetime import UTC, datetime

from app.core.errors import NotFoundError
from app.db.repository import Repository
from app.models.common import OutreachLanguage
from app.models.template import OutreachTemplate
from app.services.leads import placeholders

#: Not set: leave the field as it is (None is a value — "no subject").
UNSET = object()


class TemplateService:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    async def list(self, user_id: str) -> list[OutreachTemplate]:
        return await self.repo.list_templates(user_id)

    async def find(self, user_id: str, template_id: str) -> OutreachTemplate | None:
        return await self.repo.get_template(user_id, template_id)

    async def get(self, user_id: str, template_id: str) -> OutreachTemplate:
        template = await self.repo.get_template(user_id, template_id)
        if template is None:
            raise NotFoundError(f"Template {template_id} not found", template_id=template_id)
        return template

    async def create(
        self,
        user_id: str,
        *,
        name: str,
        language: OutreachLanguage,
        body: str,
        subject: str | None = None,
        invite_note: str | None = None,
        is_default: bool = False,
    ) -> OutreachTemplate:
        template = OutreachTemplate(
            id=f"tpl_{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            name=name.strip(),
            language=language,
            subject=_text(subject),
            body=_text(body) or "",
            invite_note=_text(invite_note),
            is_default=is_default,
        )
        await self.repo.save_template(template)
        return template

    async def update(
        self,
        user_id: str,
        template_id: str,
        *,
        name: str | None = None,
        language: OutreachLanguage | None = None,
        body: str | None = None,
        subject: str | None | object = UNSET,
        invite_note: str | None | object = UNSET,
        is_default: bool | None = None,
    ) -> OutreachTemplate:
        current = await self.get(user_id, template_id)
        changes: dict[str, object] = {"updated_at": datetime.now(UTC)}
        if name is not None:
            changes["name"] = name.strip()
        if language is not None:
            changes["language"] = language
        if body is not None:
            changes["body"] = _text(body) or ""
        if subject is not UNSET:
            changes["subject"] = _text(subject)  # type: ignore[arg-type]
        if invite_note is not UNSET:
            changes["invite_note"] = _text(invite_note)  # type: ignore[arg-type]
        if is_default is not None:
            changes["is_default"] = is_default
        template = current.model_copy(update=changes)
        await self.repo.save_template(template)
        return template

    async def delete(self, user_id: str, template_id: str) -> None:
        if not await self.repo.delete_template(user_id, template_id):
            raise NotFoundError(f"Template {template_id} not found", template_id=template_id)


def _text(value: str | None) -> str | None:
    """Placeholders in their canonical spelling; an empty field is no field."""
    value = (value or "").replace("\r\n", "\n").strip()
    return placeholders.normalize(value) or None
