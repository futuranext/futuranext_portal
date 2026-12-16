"""Barber Manager: fila de espera presencial (encaixe na loja) e lista de espera pelo WhatsApp.

Presencial: o cliente chega sem horário, a recepção (ou o barbeiro) o coloca na fila para um barbeiro
ou para o primeiro livre. A tela mostra a ordem e a previsão de espera; "Chamar" registra o
atendimento confirmado começando agora na agenda do barbeiro.

WhatsApp: o cliente que não achou horário entra na lista (pelo atendente ou pela recepção). Quando
vaga um horário que serve, o atendente oferece ao primeiro da lista, com prazo para responder; o
"sim" agenda pelo fluxo normal do atendente (barber_bot.engine.Engine.waitlist).
"""

import hashlib
import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import Connection
from sqlalchemy.exc import IntegrityError

from ..dependencies import CurrentUser, Data
from ..repository import Record, Repository
from ..schemas import Input
from .agenda import found, scoped_agenda
from .agenda_models import AGENDA_TZ, AgendaSlug, Phone, day_boundary
from .agenda_repository import AgendaRepository

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/tools/{tool_slug}/agenda/queue", tags=["Agenda"])

TOOL = "barbearia"
OPEN = ("aguardando", "oferecido")
QUEUE_FIELDS = (
    "id, channel, name, phone, professional_id, service_ids, day, after_time, before_time, status, offer, "
    "declined, slot_id, created_at, updated_at"
)
SCOPE = "tenant_id = :tenant AND tool_slug = :slug"
CALL_NAMESPACE = uuid.UUID("5d0c8a6e-3f7b-4f53-9b0e-7a1c2d9e4b21")
MAX_OPEN_PER_PHONE = 3

QueueName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Channel = Literal["presencial", "whatsapp"]


def local_today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(AGENDA_TZ).date()


def local_moment(day: date, moment: time) -> datetime | None:
    """Horário local de São Paulo em UTC; None para horários inexistentes (mudança de fuso)."""
    value = datetime.combine(day, moment).replace(tzinfo=AGENDA_TZ)
    converted = value.astimezone(UTC)
    if converted.astimezone(AGENDA_TZ).replace(tzinfo=None) != value.replace(tzinfo=None):
        return None
    return converted


# --- Previsão de espera (sem banco) -----------------------------------------------------------------

Interval = tuple[datetime, datetime]


def next_free(start: datetime, duration: timedelta, windows: list[Interval], busy: list[Interval]) -> datetime | None:
    """Primeiro início a partir de `start` com o atendimento inteiro dentro do expediente e sem conflito."""
    candidates = sorted({start, *(end for _, end in busy if end > start),
                         *(opens for opens, _ in windows if opens > start)})
    for moment in candidates:
        finish = moment + duration
        if not any(opens <= moment and finish <= closes for opens, closes in windows):
            continue
        if any(begin < finish and moment < end for begin, end in busy):
            continue
        return moment
    return None


def estimate(entries: list[Record], professionals: list[UUID], durations: dict[UUID, timedelta],
             windows: dict[UUID, list[Interval]], busy: dict[UUID, list[Interval]],
             now: datetime) -> dict[UUID, tuple[UUID, datetime]]:
    """Ordem de chegada: cada cliente fica com o barbeiro (o escolhido ou qualquer um) que libera primeiro.

    Devolve, por cliente da fila, o barbeiro previsto e o horário estimado de início. Quem não cabe no
    expediente de hoje fica de fora (sem previsão).
    """
    taken = {key: list(value) for key, value in busy.items()}
    result: dict[UUID, tuple[UUID, datetime]] = {}
    for entry in entries:
        duration = durations.get(entry["id"])
        if duration is None:
            continue
        chosen = entry.get("professional_id")
        candidates = [chosen] if chosen else professionals
        best: tuple[datetime, int, UUID] | None = None
        for order, professional in enumerate(candidates):
            moment = next_free(now, duration, windows.get(professional, []), taken.get(professional, []))
            if moment is not None and (best is None or (moment, order) < best[:2]):
                best = (moment, order, professional)
        if best is None:
            continue
        moment, _, professional = best
        taken.setdefault(professional, []).append((moment, moment + duration))
        result[entry["id"]] = (professional, moment)
    return result


# --- Banco -----------------------------------------------------------------------------------------

class QueueRepository(Repository):
    """Fila da empresa. Usada pela API (usuários da ferramenta) e pelo atendente (bot_session)."""

    def __init__(self, connection: Connection, tenant_id: UUID, slug: str = TOOL):
        super().__init__(connection)
        self.scope = {"tenant": tenant_id, "slug": slug}

    def entry(self, entry_id: UUID, *, lock: bool = False) -> Record | None:
        return self._one(
            f"SELECT {QUEUE_FIELDS} FROM futuranext.agenda_queue WHERE {SCOPE} AND id = :id"
            + (" FOR UPDATE" if lock else ""),
            **self.scope, id=entry_id,
        )

    def by_request(self, request_id: UUID) -> Record | None:
        return self._one(
            f"SELECT {QUEUE_FIELDS} FROM futuranext.agenda_queue WHERE {SCOPE} AND request_id = :id",
            **self.scope, id=request_id,
        )

    def add(self, data: Record) -> Record | None:
        return self._one(
            f"""INSERT INTO futuranext.agenda_queue (tenant_id, tool_slug, channel, name, phone, professional_id,
                service_ids, day, after_time, before_time, request_id)
            VALUES (:tenant, :slug, :channel, :name, :phone, :professional_id, CAST(:service_ids AS uuid[]),
                :day, :after_time, :before_time, :request_id)
            ON CONFLICT (tenant_id, tool_slug, request_id) DO NOTHING RETURNING {QUEUE_FIELDS}""",
            **self.scope, **{"phone": None, "professional_id": None, "after_time": None, "before_time": None,
                             **data, "service_ids": [str(item) for item in data["service_ids"]]},
        )

    def update(self, entry_id: UUID, **fields: Any) -> Record | None:
        allowed = {"status", "offer", "declined", "slot_id", "professional_id"}
        if not fields or not set(fields) <= allowed:
            raise ValueError("Campos da fila inválidos.")
        assignments = ", ".join(
            f"{key} = CAST(:{key} AS jsonb)" if key in {"offer", "declined"} else f"{key} = :{key}" for key in fields
        )
        values = {key: (None if value is None else _json(value)) if key in {"offer", "declined"} else value
                  for key, value in fields.items()}
        return self._one(
            f"""UPDATE futuranext.agenda_queue SET {assignments}, updated_at = now()
            WHERE {SCOPE} AND id = :id RETURNING {QUEUE_FIELDS}""",
            **self.scope, **values, id=entry_id,
        )

    def open_entries(self, today: date) -> list[Record]:
        """Fila presencial de hoje e lista de espera do WhatsApp de hoje em diante, por ordem de chegada."""
        return self._rows(
            f"""SELECT {QUEUE_FIELDS} FROM futuranext.agenda_queue WHERE {SCOPE} AND status IN ('aguardando', 'oferecido')
                AND ((channel = 'presencial' AND day = :today) OR (channel = 'whatsapp' AND day >= :today))
            ORDER BY created_at, id LIMIT 200""",
            **self.scope, today=today,
        )

    def called_today(self, today: date) -> list[Record]:
        return self._rows(
            f"""SELECT {QUEUE_FIELDS} FROM futuranext.agenda_queue WHERE {SCOPE} AND channel = 'presencial'
                AND day = :today AND status = 'chamado' ORDER BY updated_at DESC, id LIMIT 10""",
            **self.scope, today=today,
        )

    def open_whatsapp(self) -> list[Record]:
        return self._rows(
            f"""SELECT {QUEUE_FIELDS} FROM futuranext.agenda_queue WHERE {SCOPE} AND channel = 'whatsapp'
                AND status IN ('aguardando', 'oferecido') ORDER BY created_at, id LIMIT 200""",
            **self.scope,
        )

    def open_for_phone(self, phone: str) -> list[Record]:
        return self._rows(
            f"""SELECT {QUEUE_FIELDS} FROM futuranext.agenda_queue WHERE {SCOPE} AND channel = 'whatsapp'
                AND phone = :phone AND status IN ('aguardando', 'oferecido') ORDER BY day, created_at""",
            **self.scope, phone=phone,
        )

    def close_for_phone(self, phone: str, day: date | None, status: str, slot_id: UUID | None = None) -> int:
        """Encerra as inscrições abertas do telefone (do dia, ou todas): agendou ou desistiu."""
        return len(self._rows(
            f"""UPDATE futuranext.agenda_queue SET status = :status, slot_id = coalesce(:slot, slot_id),
                updated_at = now()
            WHERE {SCOPE} AND channel = 'whatsapp' AND phone = :phone AND status IN ('aguardando', 'oferecido')
                AND (CAST(:day AS date) IS NULL OR day = :day) RETURNING id""",
            **self.scope, phone=phone, day=day, status=status, slot=slot_id,
        ))

    def today_busy(self, begin: datetime, end: datetime) -> list[Record]:
        return self._rows(
            f"""SELECT professional_id, starts_at, ends_at FROM futuranext.agenda_slots
            WHERE {SCOPE} AND status IN ('scheduled', 'confirmed', 'blocked') AND starts_at < :end AND ends_at > :begin""",
            **self.scope, begin=begin, end=end,
        )

    def active_catalog(self) -> tuple[list[Record], list[Record], list[Record]]:
        professionals = self._rows(
            f"SELECT id, name FROM futuranext.agenda_professionals WHERE {SCOPE} AND active ORDER BY name, id",
            **self.scope)
        services = self._rows(
            f"SELECT id, name, duration_minutes, price_cents FROM futuranext.agenda_services WHERE {SCOPE} AND active",
            **self.scope)
        hours = self._rows(
            f"SELECT professional_id, weekday, opens_at, closes_at FROM futuranext.agenda_hours WHERE {SCOPE} AND active",
            **self.scope)
        return professionals, services, hours


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


def day_windows(hours: list[Record], day: date) -> dict[UUID, list[Interval]]:
    result: dict[UUID, list[Interval]] = {}
    for row in hours:
        if row["weekday"] != day.weekday():
            continue
        opens, closes = local_moment(day, row["opens_at"]), local_moment(day, row["closes_at"])
        if opens is not None and closes is not None:
            result.setdefault(row["professional_id"], []).append((opens, closes))
    return result


# --- API -------------------------------------------------------------------------------------------

class QueueCreate(Input):
    channel: Channel = "presencial"
    name: QueueName
    phone: Phone | None = None
    professional_id: UUID | None = None
    service_ids: list[UUID] = Field(min_length=1, max_length=5)
    day: date | None = None
    after_time: time | None = None
    before_time: time | None = None
    request_id: UUID

    @field_validator("phone", mode="before")
    @classmethod
    def blank_phone(cls, value: object) -> object:
        return None if value is None or str(value).strip() == "" else value

    @model_validator(mode="after")
    def coherent(self) -> "QueueCreate":
        if self.channel == "presencial" and len(self.service_ids) != 1:
            raise ValueError("Na fila presencial, escolha um serviço.")
        if self.channel == "whatsapp" and not self.phone:
            raise ValueError("Informe o WhatsApp do cliente para avisar quando vagar um horário.")
        if self.after_time and self.before_time and self.after_time > self.before_time:
            raise ValueError("A faixa de horário está invertida.")
        return self


class QueueCall(Input):
    professional_id: UUID | None = None


class QueueEntry(BaseModel):
    id: UUID
    channel: Channel
    name: str
    phone: str | None
    professional_id: UUID | None
    service_ids: list[UUID]
    day: date
    after_time: time | None
    before_time: time | None
    status: str
    offer: dict[str, Any] | None
    slot_id: UUID | None
    created_at: datetime
    updated_at: datetime
    position: int | None = None
    estimated_professional_id: UUID | None = None
    estimated_start: datetime | None = None


class QueueView(BaseModel):
    now: datetime
    entries: list[QueueEntry]
    called: list[QueueEntry]


def barber_only(tool_slug: str) -> None:
    if tool_slug != TOOL:
        raise HTTPException(404, "Recurso indisponível.")


def queue_view(agenda: AgendaRepository, now: datetime) -> Record:
    queue = QueueRepository(agenda.connection, agenda.scope["tenant"])
    today = local_today(now)
    entries = queue.open_entries(today)
    professionals, services, hours = queue.active_catalog()
    durations_by_service = {row["id"]: timedelta(minutes=row["duration_minutes"]) for row in services}
    walk_in = [entry for entry in entries if entry["channel"] == "presencial" and entry["status"] == "aguardando"]
    durations = {entry["id"]: durations_by_service[entry["service_ids"][0]] for entry in walk_in
                 if entry["service_ids"][0] in durations_by_service}
    end = day_boundary(today + timedelta(days=1))
    busy: dict[UUID, list[Interval]] = {}
    for row in queue.today_busy(now, end):
        busy.setdefault(row["professional_id"], []).append((row["starts_at"], row["ends_at"]))
    start = now.replace(second=0, microsecond=0)
    forecast = estimate(walk_in, [row["id"] for row in professionals], durations, day_windows(hours, today), busy, start)
    for position, entry in enumerate(walk_in, 1):
        entry["position"] = position
        if entry["id"] in forecast:
            entry["estimated_professional_id"], entry["estimated_start"] = forecast[entry["id"]]
    return {"now": now, "entries": entries, "called": queue.called_today(today)}


@router.get("", response_model=QueueView)
def list_queue(tenant_id: UUID, tool_slug: AgendaSlug, identity: CurrentUser, database: Data):
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        return queue_view(agenda, datetime.now(UTC))


@router.post("", response_model=QueueEntry, status_code=201)
def add_to_queue(tenant_id: UUID, tool_slug: AgendaSlug, payload: QueueCreate, identity: CurrentUser,
                 database: Data):
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        queue = QueueRepository(agenda.connection, tenant_id)
        prior = queue.by_request(payload.request_id)
        if prior is not None:
            return prior
        today = local_today()
        day = today if payload.channel == "presencial" else payload.day or today
        if day < today:
            raise HTTPException(422, "Escolha hoje ou uma data futura.")
        professionals, services, _ = queue.active_catalog()
        if payload.professional_id and payload.professional_id not in {row["id"] for row in professionals}:
            raise HTTPException(409, "Selecione um barbeiro ativo.")
        active = {row["id"] for row in services}
        if any(service not in active for service in payload.service_ids):
            raise HTTPException(409, "Selecione serviços ativos.")
        if payload.channel == "whatsapp" and payload.phone and len(queue.open_for_phone(payload.phone)) >= MAX_OPEN_PER_PHONE:
            raise HTTPException(409, "Este cliente já está na lista de espera em 3 datas.")
        saved = queue.add({**payload.model_dump(exclude={"day"}), "day": day})
        return found(saved or queue.by_request(payload.request_id))


@router.post("/{entry_id}/call", response_model=QueueEntry)
def call_next(tenant_id: UUID, tool_slug: AgendaSlug, entry_id: UUID, payload: QueueCall, identity: CurrentUser,
              database: Data):
    """Chama o cliente da fila presencial: registra o atendimento confirmado começando agora."""
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        queue = QueueRepository(agenda.connection, tenant_id)
        entry = found(queue.entry(entry_id, lock=True))
        if entry["channel"] != "presencial":
            raise HTTPException(409, "A lista de espera do WhatsApp é chamada pelo atendente automático.")
        if entry["status"] == "chamado":
            return entry
        if entry["status"] != "aguardando":
            raise HTTPException(409, "Este cliente não está mais na fila.")
        professional_id = payload.professional_id or entry["professional_id"]
        if professional_id is None:
            raise HTTPException(422, "Escolha o barbeiro que vai atender.")
        professional = found(agenda.professional(professional_id))
        if not professional["active"]:
            raise HTTPException(409, "Selecione um barbeiro ativo.")
        service = agenda._one(
            "SELECT id, duration_minutes, price_cents, active FROM futuranext.agenda_services "
            "WHERE tenant_id = :tenant AND tool_slug = :slug AND id = :id",
            **agenda.scope, id=entry["service_ids"][0],
        )
        if service is None or not service["active"]:
            raise HTTPException(409, "O serviço escolhido não está mais ativo. Remova e inclua o cliente de novo.")
        start = datetime.now(UTC).replace(second=0, microsecond=0)
        finish = start + timedelta(minutes=service["duration_minutes"])
        if not agenda.inside_hours(professional_id, start, finish):
            raise HTTPException(409, "O atendimento passaria do expediente de hoje deste barbeiro.")
        request_id = uuid.uuid5(CALL_NAMESPACE, f"{entry_id}:{professional_id}:{start.isoformat()}")
        digest = hashlib.sha256(f"fila:{entry_id}:{professional_id}:{start.isoformat()}".encode()).hexdigest()
        try:
            with agenda.connection.begin_nested():
                slot = agenda.insert_slot({
                    "professional_id": professional_id, "service_id": service["id"],
                    "service_price_cents": service["price_cents"], "kind": "appointment", "status": "confirmed",
                    "starts_at": start, "ends_at": finish, "label": entry["name"], "client_phone": entry["phone"],
                    "request_id": request_id, "request_digest": digest,
                }) or agenda.request_result(request_id)
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) != "23P01":
                raise
            raise HTTPException(409, "Este barbeiro está ocupado agora. Escolha outro ou aguarde.") from error
        slot = found(slot)
        if slot["started_at"] is None:  # o cliente está na loja: o atendimento já começa
            agenda.set_attendance(slot["id"], start, None, "confirmed")
        return found(queue.update(entry_id, status="chamado", slot_id=slot["id"], professional_id=professional_id))


@router.delete("/{entry_id}", status_code=204)
def leave_queue(tenant_id: UUID, tool_slug: AgendaSlug, entry_id: UUID, identity: CurrentUser, database: Data):
    """Tira o cliente da fila (desistiu). O registro fica no histórico."""
    barber_only(tool_slug)
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        queue = QueueRepository(agenda.connection, tenant_id)
        entry = found(queue.entry(entry_id, lock=True))
        if entry["status"] in OPEN:
            queue.update(entry_id, status="desistiu")
    return Response(status_code=204)
