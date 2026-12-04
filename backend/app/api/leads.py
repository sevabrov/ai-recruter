"""
Lead endpoints (spec §57, §17).

    GET    /leads              filter, sort, paginate
    GET    /leads/facets       available countries and platforms
    GET    /leads/:id
    PATCH  /leads/:id          status / saved / archived
    POST   /leads/:id/save     §57's explicit save…
    DELETE /leads/:id/save     …and unsave — both thin wrappers over PATCH
    POST   /leads/:id/notes
    POST   /leads/:id/outreach        draft a message and say where it goes
    POST   /leads/:id/outreach/sent   record that the user sent it → contacted
    POST   /leads/:id/outreach/template   turn a message to this lead into a template

`/leads/facets` is declared before `/leads/{lead_id}`; otherwise "facets" would
be read as a lead id.
"""

from fastapi import APIRouter

from app.api.deps import ContainerDep, PrincipalDep, UserDep
from app.api.params import LeadQueryDep
from app.models.spend import SpendKind
from app.schemas.common import Paginated
from app.schemas.lead import (
    AddNoteIn,
    LeadFacetsOut,
    LeadOut,
    OutreachIn,
    OutreachOut,
    SentOutreachIn,
    UpdateLeadIn,
)
from app.schemas.template import TemplateTextOut, TemplatizeIn
from app.services.leads.outreach_writer import DraftText

router = APIRouter(prefix="/leads", tags=["leads"])


@router.get("", response_model=Paginated[LeadOut], response_model_exclude_none=True)
async def list_leads(
    query: LeadQueryDep,
    container: ContainerDep,
    user_id: UserDep,
) -> Paginated[LeadOut]:
    page = await container.leads.list(user_id, query)
    return Paginated[LeadOut](
        items=[LeadOut.model_validate(lead) for lead in page.items],
        total=page.total,
        page=page.page,
        page_size=page.page_size,
    )


@router.get("/facets", response_model=LeadFacetsOut)
async def lead_facets(container: ContainerDep, user_id: UserDep) -> LeadFacetsOut:
    countries, platforms = await container.leads.facets(user_id)
    return LeadFacetsOut(countries=countries, platforms=platforms)


@router.get("/{lead_id}", response_model=LeadOut, response_model_exclude_none=True)
async def get_lead(lead_id: str, container: ContainerDep, user_id: UserDep) -> LeadOut:
    return LeadOut.model_validate(await container.leads.get(user_id, lead_id))


@router.patch("/{lead_id}", response_model=LeadOut, response_model_exclude_none=True)
async def update_lead(
    lead_id: str,
    payload: UpdateLeadIn,
    container: ContainerDep,
    user_id: UserDep,
) -> LeadOut:
    lead = await container.leads.update(
        user_id,
        lead_id,
        status=payload.status,
        saved=payload.saved,
        archived=payload.archived,
    )
    return LeadOut.model_validate(lead)


@router.post("/{lead_id}/save", response_model=LeadOut, response_model_exclude_none=True)
async def save_lead(lead_id: str, container: ContainerDep, user_id: UserDep) -> LeadOut:
    return LeadOut.model_validate(await container.leads.update(user_id, lead_id, saved=True))


@router.delete("/{lead_id}/save", response_model=LeadOut, response_model_exclude_none=True)
async def unsave_lead(lead_id: str, container: ContainerDep, user_id: UserDep) -> LeadOut:
    return LeadOut.model_validate(await container.leads.update(user_id, lead_id, saved=False))


@router.post("/{lead_id}/notes", response_model=LeadOut, response_model_exclude_none=True)
async def add_note(
    lead_id: str,
    payload: AddNoteIn,
    container: ContainerDep,
    user_id: UserDep,
) -> LeadOut:
    return LeadOut.model_validate(await container.leads.add_note(user_id, lead_id, payload.body))


@router.post("/{lead_id}/outreach", response_model=OutreachOut)
async def draft_outreach(
    lead_id: str,
    payload: OutreachIn,
    container: ContainerDep,
    principal: PrincipalDep,
) -> OutreachOut:
    user_id = principal.user_id
    lead = await container.leads.get(user_id, lead_id)
    template = (
        await container.templates.get(user_id, payload.template_id) if payload.template_id else None
    )
    await _charge_writer(container, principal)
    current = payload.translate
    message = await container.outreach.draft(
        lead,
        channel=payload.channel,
        tone=payload.tone,
        language=payload.language,
        translate=(
            DraftText(body=current.body, subject=current.subject, invite_note=current.invite_note)
            if current
            else None
        ),
        template=template,
    )
    return OutreachOut.model_validate(message)


@router.post("/{lead_id}/outreach/template", response_model=TemplateTextOut)
async def templatize_outreach(
    lead_id: str,
    payload: TemplatizeIn,
    container: ContainerDep,
    principal: PrincipalDep,
) -> TemplateTextOut:
    """
    The message the user has for this lead, with the lead's own details made
    placeholders. Nothing is saved: the user checks it and saves it themselves.
    """
    lead = await container.leads.get(principal.user_id, lead_id)
    await _charge_writer(container, principal)
    text = await container.outreach.templatize(
        lead,
        DraftText(body=payload.body, subject=payload.subject, invite_note=payload.invite_note),
        language=payload.language,
    )
    return TemplateTextOut(
        language=payload.language,
        subject=text.subject,
        body=text.body,
        invite_note=text.invite_note,
    )


@router.post("/{lead_id}/outreach/sent", response_model=LeadOut, response_model_exclude_none=True)
async def record_sent_outreach(
    lead_id: str,
    payload: SentOutreachIn,
    container: ContainerDep,
    user_id: UserDep,
) -> LeadOut:
    """
    The message went out from the user's own account — the app cannot send it,
    and cannot see it sent, so this is the user saying so.

    The template it came from is remembered only if it is the caller's own: an id
    of somebody else's template is dropped, never linked to.
    """
    template_id = payload.template_id
    if template_id and await container.templates.find(user_id, template_id) is None:
        template_id = None
    lead = await container.leads.record_outreach(
        user_id,
        lead_id,
        channel=payload.channel,
        tone=payload.tone,
        language=payload.language,
        body=payload.body,
        subject=payload.subject,
        recipient=payload.recipient,
        template_id=template_id,
    )
    return LeadOut.model_validate(lead)


async def _charge_writer(container, principal) -> None:
    """A model-written draft is a paid call: charged, against the caps, before it is made."""
    if container.outreach.paid:
        await container.spend.charge(
            principal, SpendKind.OUTREACH, container.settings.cost_per_outreach_eur
        )
