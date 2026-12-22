"""Rotas do Clinic Manager: /api/v1/tenants/{tenant_id}/clinic."""

from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ...dependencies import CurrentUser, Data, tenant_repository
from ..access import require_tool
from .availability import first_free_room, free, inside, openings, shifts
from .emails import appointment_ref, enqueue
from .models import (
    CLINIC_TZ,
    FINAL_STATES,
    NEEDS_START,
    NEXT_STATES,
    SLUG,
    AppointmentCreate,
    AppointmentUpdate,
    BlockCreate,
    ClientInput,
    ClinicContact,
    EquipmentInput,
    HoursInput,
    ProcedureInput,
    ProfessionalInput,
    RoomInput,
    Settings,
    UnitInput,
    aware,
    day_range,
    local_bounds,
)
from .repository import ClinicRepository, Record

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic", tags=["Clinic Manager"])

CONFLICTS = {
    "appointments_professional_overlap": "O profissional já tem um atendimento ou bloqueio neste horário.",
    "appointments_room_overlap": "A sala já está ocupada neste horário.",
    "appointments_equipment_overlap": "O equipamento já está em uso neste horário.",
    "hours_overlap": "Este expediente sobrepõe outro do mesmo profissional no mesmo dia.",
    "clients_cpf": "Já existe um cliente com este CPF.",
}


@contextmanager
def clinic(database: Data, identity: CurrentUser, tenant_id: UUID, *, admin: bool = False) -> Iterator[ClinicRepository]:
    try:
        with tenant_repository(database, identity, tenant_id) as repository:
            require_tool(repository, tenant_id, SLUG, write=admin)
            yield ClinicRepository(repository.connection, tenant_id, identity.user_id)
    except IntegrityError as error:
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        state = getattr(error.orig, "sqlstate", None)
        if constraint in CONFLICTS:
            raise HTTPException(409, CONFLICTS[constraint]) from error
        if state == "23503":
            raise HTTPException(422, "Um dos cadastros escolhidos não existe nesta empresa.") from error
        raise


def require(item: Record | None, what: str = "Registro") -> Record:
    if item is None:
        raise HTTPException(404, f"{what} não encontrado.")
    return item


# --- Visão geral ---------------------------------------------------------------------------------

@router.get("")
def overview(tenant_id: UUID, database: Data, identity: CurrentUser,
             start: Annotated[date | None, Query(alias="from")] = None,
             end: Annotated[date | None, Query(alias="to")] = None) -> dict:
    try:
        first, last = day_range(start, end)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    with clinic(database, identity, tenant_id) as repo:
        lower, upper = local_bounds(first, last)
        return {
            "range_start": first.isoformat(), "range_end": last.isoformat(),
            "settings": repo.settings(),
            "contact": repo.contact(),
            **{table: repo.catalog(table) for table in ("units", "rooms", "equipment", "professionals", "procedures")},
            "links": repo.links(),
            "hours": repo.hours(),
            "appointments": repo.appointments(lower, upper),
        }


@router.put("/settings")
def save_settings(tenant_id: UUID, body: Settings, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return repo.save_settings(body.model_dump())


@router.put("/settings/contact")
def save_contact(tenant_id: UUID, body: ClinicContact, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return repo.save_contact(body.model_dump())


# --- Cadastros -----------------------------------------------------------------------------------

def _member(repo: ClinicRepository, user_id: UUID | None) -> None:
    if user_id is None:
        return
    found = repo.connection.execute(text("""
        SELECT 1 FROM futuranext.organization_memberships
        WHERE tenant_id = :tenant AND user_id = :user AND active
    """), {"tenant": repo.tenant, "user": user_id}).first()
    if found is None:
        raise HTTPException(422, "O usuário escolhido não faz parte desta empresa.")


def _catalog_routes(table: str, model: type, label: str) -> None:
    def create(tenant_id: UUID, body: model, database: Data, identity: CurrentUser) -> dict:  # type: ignore[valid-type]
        with clinic(database, identity, tenant_id, admin=True) as repo:
            values = body.model_dump()
            linked = values.pop("professional_ids", None) if table == "procedures" else values.pop("procedure_ids", None)
            _member(repo, values.get("user_id"))
            item = repo.create(table, values)
            if linked is not None:
                repo.set_links(**{("procedure_id" if table == "procedures" else "professional_id"): item["id"]},
                               others=linked)
            return item

    def update(tenant_id: UUID, item_id: UUID, body: model, database: Data, identity: CurrentUser) -> dict:  # type: ignore[valid-type]
        with clinic(database, identity, tenant_id, admin=True) as repo:
            values = body.model_dump()
            linked = values.pop("professional_ids", None) if table == "procedures" else values.pop("procedure_ids", None)
            _member(repo, values.get("user_id"))
            item = require(repo.update(table, item_id, values), label)
            if linked is not None:
                repo.set_links(**{("procedure_id" if table == "procedures" else "professional_id"): item_id},
                               others=linked)
            return item

    router.add_api_route(f"/{table}", create, methods=["POST"], status_code=201, name=f"create_{table}")
    router.add_api_route(f"/{table}/{{item_id}}", update, methods=["PUT"], name=f"update_{table}")


_catalog_routes("units", UnitInput, "Unidade")
_catalog_routes("rooms", RoomInput, "Sala")
_catalog_routes("equipment", EquipmentInput, "Equipamento")
_catalog_routes("professionals", ProfessionalInput, "Profissional")
_catalog_routes("procedures", ProcedureInput, "Procedimento")


@router.post("/hours", status_code=201)
def create_hours(tenant_id: UUID, body: HoursInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return repo.create_hours(body.model_dump())


@router.put("/hours/{hours_id}")
def update_hours(tenant_id: UUID, hours_id: UUID, body: HoursInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        current = require(next((item for item in repo.hours() if item["id"] == hours_id), None), "Expediente")
        values = body.model_dump()
        if current["professional_id"] != body.professional_id:
            raise HTTPException(422, "O expediente pertence a outro profissional.")
        changed = (current["weekday"], current["opens_at"], current["closes_at"], current["active"]) != (
            body.weekday, body.opens_at, body.closes_at, body.active)
        if changed:
            _keep_future_bookings(repo, current, values)
        return require(repo.update_hours(hours_id, values), "Expediente")


def _keep_future_bookings(repo: ClinicRepository, current: Record, values: Record) -> None:
    """Recusa mudar o expediente se algum atendimento futuro (sem encaixe) ficaria fora dele."""
    now = datetime.now(UTC)
    others = [item for item in repo.hours(current["professional_id"]) if item["active"] and item["id"] != current["id"]]
    for appointment in repo.appointments(now, now + timedelta(days=366)):
        if appointment["kind"] != "appointment" or appointment["status"] not in ("scheduled", "confirmed")                 or appointment["professional_id"] != current["professional_id"] or appointment["fit_in"]:
            continue
        day = appointment["starts_at"].astimezone(CLINIC_TZ).date()
        if day.weekday() != current["weekday"]:
            continue
        windows = [(item["opens_at"], item["closes_at"]) for item in others if item["weekday"] == day.weekday()]
        if values["active"] and values["weekday"] == day.weekday():
            windows.append((values["opens_at"], values["closes_at"]))
        if not inside(appointment["starts_at"], appointment["ends_at"], shifts(day, windows)):
            raise HTTPException(409, "Há atendimentos futuros neste expediente. Remarque-os antes de alterar.")


# --- Clientes ------------------------------------------------------------------------------------

@router.get("/clients")
def list_clients(tenant_id: UUID, database: Data, identity: CurrentUser,
                 search: Annotated[str, Query(max_length=80)] = "",
                 procedure_id: UUID | None = None, with_package: bool = False,
                 limit: Annotated[int, Query(ge=0, le=5000)] = 200) -> list[dict]:
    """`limit=0` devolve todos (opção "Todos" da lista de clientes)."""
    with clinic(database, identity, tenant_id) as repo:
        return repo.clients(search, limit or None, procedure_id, with_package)


@router.post("/clients", status_code=201)
def create_client(tenant_id: UUID, body: ClientInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        return repo.create_client(body.model_dump())


@router.get("/clients/{client_id}")
def client_detail(tenant_id: UUID, client_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        return {**require(repo.client(client_id), "Cliente"), "history": repo.client_history(client_id)}


@router.put("/clients/{client_id}")
def update_client(tenant_id: UUID, client_id: UUID, body: ClientInput, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        return require(repo.update_client(client_id, body.model_dump()), "Cliente")


# --- Disponibilidade e agenda --------------------------------------------------------------------

def _intervals(rows: list[Record], key: str) -> dict[UUID, list[tuple[datetime, datetime]]]:
    grouped: dict[UUID, list[tuple[datetime, datetime]]] = defaultdict(list)
    for row in rows:
        if row[key]:
            grouped[row[key]].append((row["starts_at"], row["ends_at"]))
    return grouped


def _windows(repo: ClinicRepository, professional_id: UUID, day: date) -> list[tuple]:
    return [(item["opens_at"], item["closes_at"]) for item in repo.hours(professional_id)
            if item["active"] and item["weekday"] == day.weekday()]


def _active_rooms(repo: ClinicRepository, unit_id: UUID | None) -> list[UUID]:
    return [room["id"] for room in repo.catalog("rooms")
            if room["active"] and (unit_id is None or room["unit_id"] in (None, unit_id))]


@router.get("/availability")
def availability(tenant_id: UUID, database: Data, identity: CurrentUser, procedure_id: UUID, day: date,
                 professional_id: UUID | None = None, unit_id: UUID | None = None) -> list[dict]:
    with clinic(database, identity, tenant_id) as repo:
        procedure = require(repo.catalog_item("procedures", procedure_id), "Procedimento")
        if not procedure["active"]:
            raise HTTPException(409, "Procedimento inativo.")
        settings = repo.settings()
        team = {item["id"]: item for item in repo.catalog("professionals") if item["active"]}
        able = {link["professional_id"] for link in repo.links() if link["procedure_id"] == procedure_id}
        chosen = [professional_id] if professional_id else sorted(able & team.keys(), key=str)
        lower, upper = local_bounds(day, day + timedelta(days=1))
        busy = repo.busy(lower, upper)
        now = datetime.now(UTC)
        hours = {person: _windows(repo, person, day) for person in chosen if person in team and person in able}
        found = openings(
            day, timedelta(minutes=procedure["duration_minutes"]), settings["slot_step_minutes"], hours,
            _intervals(busy, "professional_id"),
            rooms=_active_rooms(repo, unit_id) if procedure["needs_room"] else None,
            room_busy=_intervals(busy, "room_id"),
            equipment_busy=_intervals(busy, "equipment_id").get(procedure["equipment_id"], [])
            if procedure["equipment_id"] else None,
            earliest=now, latest=now + timedelta(days=settings["booking_horizon_days"]),
        )
        return [{"starts_at": item.starts_at, "professional_id": item.professional_id,
                 "professional": team[item.professional_id]["name"], "room_id": item.room_id} for item in found]


def _digest(body: AppointmentCreate | BlockCreate) -> str:
    # group_id vazio fica de fora: pedidos anteriores ao campo mantêm o mesmo resumo.
    skip = {"request_id"} | ({"group_id"} if getattr(body, "group_id", True) is None else set())
    return sha256(body.model_dump_json(exclude=skip).encode()).hexdigest()


def _replay(repo: ClinicRepository, request_id: UUID, digest: str) -> Record | None:
    previous = repo.by_request(request_id)
    if previous is None:
        return None
    if previous.pop("request_digest") != digest:
        raise HTTPException(409, "Este identificador de pedido já foi usado com outros dados.")
    return previous


@router.post("/appointments", status_code=201)
def create_appointment(tenant_id: UUID, body: AppointmentCreate, database: Data, identity: CurrentUser) -> dict:
    digest = _digest(body)
    with clinic(database, identity, tenant_id) as repo:
        if (previous := _replay(repo, body.request_id, digest)) is not None:
            return previous
        procedure = require(repo.catalog_item("procedures", body.procedure_id), "Procedimento")
        client = require(repo.client(body.client_id), "Cliente")
        staff = require(repo.lock_professional(body.professional_id), "Profissional")
        if not (procedure["active"] and client["active"] and staff["active"]):
            raise HTTPException(409, "Procedimento, cliente ou profissional inativo.")
        if not repo.performs(body.procedure_id, body.professional_id):
            raise HTTPException(409, "Este profissional não realiza o procedimento escolhido.")
        start = aware(body.starts_at)
        end = start + timedelta(minutes=procedure["duration_minutes"])
        _check_time(repo, body.professional_id, start, end, fit_in=body.fit_in)
        room = _room_for(repo, procedure, body.room_id, body.unit_id, start, end)
        equipment = body.equipment_id or procedure["equipment_id"]
        group = _group_for(repo, body.group_id, body.client_id) if body.group_id else None
        price = procedure["price_cents"]
        if body.package_id:
            from .records import package_for_booking  # evita import circular

            package_for_booking(repo, body.package_id, body.client_id, body.procedure_id,
                                start.astimezone(CLINIC_TZ).date())
            price = 0
        created = repo.insert_appointment({
            "kind": "appointment", "status": "scheduled", "unit_id": body.unit_id,
            "professional_id": body.professional_id, "procedure_id": body.procedure_id, "client_id": body.client_id,
            "room_id": room, "equipment_id": equipment, "starts_at": start, "ends_at": end,
            "price_cents": price, "label": procedure["name"][:120], "notes": body.notes,
            "source": "manual", "fit_in": body.fit_in, "package_id": body.package_id, "group_id": group,
            "request_id": body.request_id, "request_digest": digest,
        })
        if group:
            sale = repo._one("""SELECT id FROM clinic_manager.sales WHERE tenant_id = :tenant AND appointment_id = :id
                AND status = 'open'""", id=group)
            if sale:  # comanda do atendimento já aberta: o procedimento novo entra nela
                from .finance import appointment_item  # evita import circular

                appointment_item(repo, sale["id"], created)
        enqueue(repo.connection, tenant_id, "confirmation", appointment_ref(created), identity.user_id)
        return created


def _group_for(repo: ClinicRepository, appointment_id: UUID, client_id: UUID) -> UUID:
    """Primeiro horário do atendimento ao qual o novo procedimento se junta."""
    joined = require(repo.appointment(appointment_id), "Atendimento")
    main = joined["group_id"] or joined["id"]
    if joined["kind"] != "appointment" or joined["client_id"] != client_id:
        raise HTTPException(409, "O procedimento extra precisa ser do mesmo cliente do atendimento.")
    if not repo.group(main):
        raise HTTPException(409, "Este atendimento foi cancelado. Faça um novo agendamento.")
    if repo._one("""SELECT id FROM clinic_manager.sales WHERE tenant_id = :tenant AND appointment_id = :id
            AND status = 'closed'""", id=main):
        raise HTTPException(409, "A comanda deste atendimento já foi fechada. Faça um novo agendamento.")
    return main


def _check_time(repo: ClinicRepository, professional_id: UUID, start: datetime, end: datetime, *, fit_in: bool,
                exclude: UUID | None = None) -> None:
    """Prazo, expediente e ocupação. O encaixe (só pela equipe) pode ficar fora do expediente e no mesmo horário
    de outro atendimento; os demais, inclusive os do WhatsApp, só em horário livre (chamar sob lock_professional)."""
    now = datetime.now(UTC)
    settings = repo.settings()
    if start < now - timedelta(minutes=5):
        raise HTTPException(422, "Escolha um horário futuro.")
    if start > now + timedelta(days=settings["booking_horizon_days"]):
        raise HTTPException(422, f"A agenda está aberta para os próximos {settings['booking_horizon_days']} dias.")
    if not fit_in:
        day = start.astimezone(CLINIC_TZ).date()
        if not inside(start, end, shifts(day, _windows(repo, professional_id, day))):
            raise HTTPException(409, "Fora do expediente do profissional. Marque como encaixe para agendar mesmo assim.")
        taken = [row for row in repo.busy(start, end, exclude) if row["professional_id"] == professional_id]
        if taken:
            raise HTTPException(409, "Horário ocupado. Marque como encaixe para agendar no mesmo horário.")


def _room_for(repo: ClinicRepository, procedure: Record, room_id: UUID | None, unit_id: UUID | None,
              start: datetime, end: datetime, exclude: UUID | None = None) -> UUID | None:
    if room_id:
        room = require(repo.catalog_item("rooms", room_id), "Sala")
        if not room["active"]:
            raise HTTPException(409, "Sala inativa.")
        return room_id
    if not procedure["needs_room"]:
        return None
    busy = _intervals(repo.busy(start, end, exclude), "room_id")
    room = first_free_room(start, end, _active_rooms(repo, unit_id), busy)
    if room is None:
        raise HTTPException(409, "Nenhuma sala livre neste horário.")
    return room


@router.patch("/appointments/{appointment_id}")
def update_appointment(tenant_id: UUID, appointment_id: UUID, body: AppointmentUpdate, database: Data,
                       identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        current = require(repo.appointment(appointment_id, lock=True), "Atendimento")
        if current["kind"] != "appointment":
            raise HTTPException(404, "Atendimento não encontrado.")
        if current["status"] in FINAL_STATES:
            raise HTTPException(409, "Este atendimento já foi encerrado.")
        changes: Record = {}
        now = datetime.now(UTC)
        if body.status and body.status != current["status"]:
            if body.status not in NEXT_STATES.get(current["status"], ()):
                raise HTTPException(409, "Mudança de situação não permitida.")
            if body.status in NEEDS_START and current["starts_at"] > now:
                raise HTTPException(409, "Só é possível concluir ou marcar falta depois do horário de início.")
            if body.status == "checked_in" and current["starts_at"] > now + timedelta(hours=12):
                raise HTTPException(409, "A chegada só pode ser registrada no dia do atendimento.")
            changes["status"] = body.status
            if body.status == "cancelled":
                changes["cancel_reason"] = body.cancel_reason
        moving = body.starts_at is not None or (body.professional_id and body.professional_id != current["professional_id"])
        if moving:
            if current["status"] not in ("scheduled", "confirmed") or changes.get("status") == "cancelled":
                raise HTTPException(409, "Só atendimentos agendados ou confirmados podem ser remarcados.")
            professional = body.professional_id or current["professional_id"]
            staff = require(repo.lock_professional(professional), "Profissional")
            if not staff["active"] or not repo.performs(current["procedure_id"], professional):
                raise HTTPException(409, "Este profissional não realiza o procedimento.")
            start = aware(body.starts_at) if body.starts_at else current["starts_at"]
            end = start + (current["ends_at"] - current["starts_at"])
            _check_time(repo, professional, start, end, fit_in=body.fit_in, exclude=appointment_id)
            procedure = require(repo.catalog_item("procedures", current["procedure_id"]), "Procedimento")
            room = body.room_id
            if room is None and current["room_id"]:
                taken = _intervals(repo.busy(start, end, appointment_id), "room_id").get(current["room_id"], [])
                room = current["room_id"] if free(start, end, taken) else None
            if room is None:
                room = _room_for(repo, procedure, None, current["unit_id"], start, end, appointment_id)
            changes.update({"starts_at": start, "ends_at": end, "professional_id": professional, "room_id": room,
                            "status": changes.get("status", "scheduled")})
        elif body.room_id and body.room_id != current["room_id"]:
            require(repo.catalog_item("rooms", body.room_id), "Sala")
            changes["room_id"] = body.room_id
        if body.notes is not None:
            changes["notes"] = body.notes
        if not changes:
            return {key: value for key, value in current.items() if key != "request_digest"}
        updated = require(repo.update_appointment(appointment_id, changes), "Atendimento")
        if changes.get("status") == "cancelled":
            enqueue(repo.connection, tenant_id, "cancellation", str(appointment_id), identity.user_id)
        elif moving:
            enqueue(repo.connection, tenant_id, "confirmation", appointment_ref(updated), identity.user_id)
        return updated


@router.post("/blocks", status_code=201)
def create_block(tenant_id: UUID, body: BlockCreate, database: Data, identity: CurrentUser) -> dict:
    digest = _digest(body)
    with clinic(database, identity, tenant_id) as repo:
        if (previous := _replay(repo, body.request_id, digest)) is not None:
            return previous
        for table, item in (("professionals", body.professional_id), ("rooms", body.room_id),
                            ("equipment", body.equipment_id)):
            if item:
                require(repo.catalog_item(table, item), "Cadastro")
        if body.professional_id:
            repo.lock_professional(body.professional_id)
        return repo.insert_appointment({
            "kind": "block", "status": "blocked", "unit_id": None, "professional_id": body.professional_id,
            "procedure_id": None, "client_id": None, "room_id": body.room_id, "equipment_id": body.equipment_id,
            "starts_at": aware(body.starts_at), "ends_at": aware(body.ends_at), "price_cents": None,
            "label": body.label, "notes": "", "source": "manual", "fit_in": False, "package_id": None,
            "request_id": body.request_id, "request_digest": digest,
        })


@router.post("/blocks/{block_id}/cancel")
def cancel_block(tenant_id: UUID, block_id: UUID, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        current = require(repo.appointment(block_id, lock=True), "Bloqueio")
        if current["kind"] != "block":
            raise HTTPException(404, "Bloqueio não encontrado.")
        if current["status"] == "cancelled":
            return {key: value for key, value in current.items() if key != "request_digest"}
        return require(repo.update_appointment(block_id, {"status": "cancelled"}), "Bloqueio")


@router.get("/audit")
def audit(tenant_id: UUID, database: Data, identity: CurrentUser,
          limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[dict]:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        return repo.audit(limit)

