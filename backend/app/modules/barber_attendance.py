"""Barber Manager: atendimento pelo painel (TV, totem ou tablet) e serviços extras na comanda.

- "Iniciar atendimento": o cliente chegou; grava o início real e confirma o atendimento.
- "Aguardar mais 10 minutos": o cliente está atrasado; o painel para de perguntar por 10 minutos e,
  depois, oferece de novo iniciar, aguardar ou registrar a falta.
- Serviço extra: chegou para o corte e fez a barba também. O preço fica gravado no lançamento e
  entra no valor dos serviços do atendimento (total, comissão de serviço e relatórios).

Qualquer usuário da ferramenta opera (como a comanda); remarcar continua só com o administrador.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException

from ..dependencies import CurrentUser, Data
from .agenda import CLOSED_STATES, found, scoped_agenda
from .agenda_models import (
    ACTIVE_APPOINTMENT_STATES,
    AGENDA_TZ,
    AgendaSlug,
    ExtraServiceCreate,
    Slot,
)
from .barber_queue import barber_only

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/tools/{tool_slug}/agenda/appointments/{slot_id}", tags=["Agenda"],
)

WAIT_STEP = timedelta(minutes=10)
MAX_WAIT = timedelta(minutes=60)  # depois de 1 hora do horário, só iniciar ou registrar a falta
EARLY_START = timedelta(minutes=60)  # o cliente adiantado pode começar até 1 hora antes
MAX_EXTRAS = 10


def local_day(moment: datetime):
    return moment.astimezone(AGENDA_TZ).date()


@router.post("/start", response_model=Slot)
def start_attendance(tenant_id: UUID, tool_slug: AgendaSlug, slot_id: UUID, identity: CurrentUser, database: Data):
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        current = found(agenda.lock_slot(slot_id))
        if current["started_at"] is not None and current["status"] in ACTIVE_APPOINTMENT_STATES:
            return agenda.with_items(current)
        if current["status"] not in ACTIVE_APPOINTMENT_STATES:
            raise HTTPException(409, "Este atendimento já foi concluído, cancelado ou teve falta registrada.")
        now = datetime.now(UTC)
        if local_day(current["starts_at"]) != local_day(now) or now < current["starts_at"] - EARLY_START:
            raise HTTPException(422, "Só é possível iniciar no dia do atendimento, a partir de 1 hora antes.")
        return agenda.with_items(found(agenda.set_attendance(slot_id, now, None, "confirmed")))


@router.post("/wait", response_model=Slot)
def wait_for_client(tenant_id: UUID, tool_slug: AgendaSlug, slot_id: UUID, identity: CurrentUser, database: Data):
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        current = found(agenda.lock_slot(slot_id))
        if current["status"] not in ACTIVE_APPOINTMENT_STATES or current["started_at"] is not None:
            raise HTTPException(409, "Este atendimento não está aguardando o cliente.")
        now = datetime.now(UTC)
        if now < current["starts_at"] - timedelta(minutes=5):
            raise HTTPException(422, "O horário deste cliente ainda não chegou.")
        until = max(now, current["wait_until"] or now) + WAIT_STEP
        if until > current["starts_at"] + MAX_WAIT:
            raise HTTPException(409, "Já se passou 1 hora do horário. Inicie o atendimento ou registre a falta.")
        return agenda.with_items(found(agenda.set_attendance(slot_id, None, until, current["status"])))


@router.post("/services", response_model=Slot, status_code=201)
def add_extra_service(tenant_id: UUID, tool_slug: AgendaSlug, slot_id: UUID, payload: ExtraServiceCreate,
                      identity: CurrentUser, database: Data):
    """Lança mais um serviço no atendimento; o valor entra no total e na comissão de serviço."""
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        current = found(agenda.lock_slot(slot_id))
        prior = agenda.extra_request(payload.request_id)
        if prior is not None:
            if (prior["slot_id"], prior["service_id"]) != (slot_id, payload.service_id):
                raise HTTPException(409, "O identificador desta solicitação já foi usado.")
            return agenda.with_items(found(agenda.slot(slot_id, "appointment")))
        if current["status"] in CLOSED_STATES:
            raise HTTPException(409, "Atendimento cancelado ou com falta não recebe serviços.")
        if len(agenda.extra_services([slot_id])[slot_id]) >= MAX_EXTRAS:
            raise HTTPException(409, f"Limite de {MAX_EXTRAS} serviços extras por atendimento.")
        service = agenda._one(
            "SELECT id, price_cents, active FROM futuranext.agenda_services "
            "WHERE tenant_id = :tenant AND tool_slug = :slug AND id = :id",
            **agenda.scope, id=payload.service_id,
        )
        if service is None or not service["active"]:
            raise HTTPException(409, "Selecione um serviço ativo.")
        agenda.add_extra_service(slot_id, service["id"], service["price_cents"], payload.request_id)
        return agenda.with_items(found(agenda.slot(slot_id, "appointment")))


@router.delete("/services/{extra_id}", response_model=Slot)
def remove_extra_service(tenant_id: UUID, tool_slug: AgendaSlug, slot_id: UUID, extra_id: UUID,
                         identity: CurrentUser, database: Data):
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        found(agenda.lock_slot(slot_id))
        if not agenda.delete_extra_service(slot_id, extra_id):
            raise HTTPException(404, "Recurso indisponível.")
        return agenda.with_items(found(agenda.slot(slot_id, "appointment")))
