"""
The team's message templates.

    GET    /outreach-templates          the default first, then newest first
    POST   /outreach-templates
    PATCH  /outreach-templates/:id      only what is sent changes
    DELETE /outreach-templates/:id

A template is filled in for a lead by `POST /leads/:id/outreach` with a
`templateId`; a message is turned into one by `POST /leads/:id/outreach/template`.
"""

from fastapi import APIRouter, Response

from app.api.deps import ContainerDep
from app.schemas.template import TemplateIn, TemplateOut, TemplatePatch

router = APIRouter(prefix="/outreach-templates", tags=["outreach"])


@router.get("", response_model=list[TemplateOut])
async def list_templates(container: ContainerDep) -> list[TemplateOut]:
    return [TemplateOut.model_validate(t) for t in await container.templates.list()]


@router.post("", response_model=TemplateOut, status_code=201)
async def create_template(payload: TemplateIn, container: ContainerDep) -> TemplateOut:
    template = await container.templates.create(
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
    template_id: str, payload: TemplatePatch, container: ContainerDep
) -> TemplateOut:
    sent = payload.model_fields_set
    template = await container.templates.update(
        template_id,
        **{
            field: getattr(payload, field)
            for field in ("name", "language", "body", "subject", "invite_note", "is_default")
            if field in sent
        },
    )
    return TemplateOut.model_validate(template)


@router.delete("/{template_id}", status_code=204)
async def delete_template(template_id: str, container: ContainerDep) -> Response:
    await container.templates.delete(template_id)
    return Response(status_code=204)
