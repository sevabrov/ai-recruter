"""
The account's own message templates (private: another account's are 404).

    GET    /outreach-templates          the default first, then newest first
    POST   /outreach-templates
    PATCH  /outreach-templates/:id      only what is sent changes
    DELETE /outreach-templates/:id

A template is filled in for a lead by `POST /leads/:id/outreach` with a
`templateId`; a message is turned into one by `POST /leads/:id/outreach/template`.
"""

from fastapi import APIRouter, Response

from app.api.deps import ContainerDep, UserDep
from app.schemas.template import TemplateIn, TemplateOut, TemplatePatch

router = APIRouter(prefix="/outreach-templates", tags=["outreach"])


@router.get("", response_model=list[TemplateOut])
async def list_templates(container: ContainerDep, user_id: UserDep) -> list[TemplateOut]:
    return [TemplateOut.model_validate(t) for t in await container.templates.list(user_id)]


@router.post("", response_model=TemplateOut, status_code=201)
async def create_template(
    payload: TemplateIn, container: ContainerDep, user_id: UserDep
) -> TemplateOut:
    template = await container.templates.create(
        user_id,
        name=payload.name,
        language=payload.language,
        body=payload.body,
        subject=payload.subject,
        invite_note=payload.invite_note,
        is_default=payload.is_default,
    )
    return TemplateOut.model_validate(template)


@router.patch("/{template_id}", response_model=TemplateOut)
async def update_template(
    template_id: str, payload: TemplatePatch, container: ContainerDep, user_id: UserDep
) -> TemplateOut:
    sent = payload.model_fields_set
    template = await container.templates.update(
        user_id,
        template_id,
        **{
            field: getattr(payload, field)
            for field in ("name", "language", "body", "subject", "invite_note", "is_default")
            if field in sent
        },
    )
    return TemplateOut.model_validate(template)


@router.delete("/{template_id}", status_code=204)
async def delete_template(template_id: str, container: ContainerDep, user_id: UserDep) -> Response:
    await container.templates.delete(user_id, template_id)
    return Response(status_code=204)
