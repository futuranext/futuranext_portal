"""Agenda manual e contrato de conversa para estética e barbearia."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy.exc import IntegrityError

from ..dependencies import CurrentUser, Data, tenant_repository
from ..repository import Record
from .access import require_tool
from .agenda_models import (
    ACTIVE_APPOINTMENT_STATES,
    AGENDA_TZ,
    NEXT_APPOINTMENT_STATES,
    PAYMENT_METHODS,
    AgendaSlug,
    AppointmentCreate,
    AppointmentUpdate,
    BlockCreate,
    ClientBlockInput,
    ClientPhoneInput,
    ClientPolicy,
    ClientsReport,
    Closing,
    Conversation,
    Hours,
    HoursCreate,
    HoursInput,
    ItemCreate,
    Occupancy,
    Offering,
    OfferingCreate,
    OfferingInput,
    PaymentFees,
    PaymentInput,
    Professional,
    ProfessionalInput,
    Service,
    ServiceInput,
    Slot,
    Snapshot,
    StockChange,
    phone_number,
    report_range,
    slot_amounts,
    week_range,
)
from .agenda_repository import AgendaRepository

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/tools/{tool_slug}/agenda", tags=["Agenda"])


@contextmanager
def scoped_agenda(
    database: Data,
    identity: CurrentUser,
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    *,
    write=False,
) -> Iterator[AgendaRepository]:
    try:
        with tenant_repository(database, identity, tenant_id) as repository:
            require_tool(repository, tenant_id, tool_slug, write=write)
            yield AgendaRepository(repository.connection, tenant_id, tool_slug)
    except IntegrityError as error:
        state = getattr(error.orig, "sqlstate", None)
        constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        if state == "23514" and constraint == "agenda_offerings_stock_check":
            raise HTTPException(409, OUT_OF_STOCK) from error
        if state != "23P01":
            raise
        raise HTTPException(409, "Este período sobrepõe um horário já registrado.") from error


OUT_OF_STOCK = (
    "Estoque insuficiente para este produto. Peça ao administrador para registrar a entrada "
    "em Cadastros > Produtos."
)


def found(result: Record | None) -> Record:
    if result is None:
        raise HTTPException(404, "Recurso indisponível.")
    return result


@router.get("", response_model=Snapshot)
def snapshot(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    identity: CurrentUser,
    database: Data,
    begin: Annotated[date | None, Query(alias="from")] = None,
    finish: Annotated[date | None, Query(alias="to")] = None,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        try:
            first, last = week_range(begin, finish)
            return agenda.snapshot(first, last)
        except (ValueError, OverflowError) as error:
            raise HTTPException(422, "Escolha um período de 1 a 31 dias.") from error


@router.get("/occupancy", response_model=Occupancy)
def occupancy(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    identity: CurrentUser,
    database: Data,
    begin: Annotated[date | None, Query(alias="from")] = None,
    finish: Annotated[date | None, Query(alias="to")] = None,
):
    """Relatório de ocupação da agenda por dia e profissional (fim do período exclusivo)."""
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        try:
            first, last = report_range(begin, finish)
        except (ValueError, OverflowError) as error:
            raise HTTPException(422, "Escolha um período de 1 a 366 dias.") from error
        return agenda.occupancy(first, last)


@router.post("/professionals", response_model=Professional, status_code=201)
def create_professional(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: ProfessionalInput,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return found(agenda.save_catalog("professional", payload.model_dump()))


@router.patch("/professionals/{professional_id}", response_model=Professional)
def update_professional(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    professional_id: UUID,
    payload: ProfessionalInput,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return found(agenda.save_catalog("professional", payload.model_dump(), professional_id))


@router.post("/services", response_model=Service, status_code=201)
def create_service(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: ServiceInput,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return found(agenda.save_catalog("service", payload.model_dump()))


@router.patch("/services/{service_id}", response_model=Service)
def update_service(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    service_id: UUID,
    payload: ServiceInput,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return found(agenda.save_catalog("service", payload.model_dump(), service_id))


IN_USE = (
    "Este serviço já foi usado em agendamentos e não pode ser excluído. "
    "Desative-o para deixar de oferecer e manter o histórico."
)


def delete_item(agenda: AgendaRepository, kind, item_id: UUID) -> Response:
    try:
        with agenda.connection.begin_nested():
            deleted = agenda.delete_catalog(kind, item_id)
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23503":
            raise HTTPException(409, IN_USE) from error
        raise
    if not deleted:
        raise HTTPException(404, "Recurso indisponível.")
    return Response(status_code=204)


@router.delete("/services/{service_id}", status_code=204)
def delete_service(
    tenant_id: UUID, tool_slug: AgendaSlug, service_id: UUID, identity: CurrentUser, database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return delete_item(agenda, "service", service_id)


@router.delete("/offerings/{offering_id}", status_code=204)
def delete_offering(
    tenant_id: UUID, tool_slug: AgendaSlug, offering_id: UUID, identity: CurrentUser, database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return delete_item(agenda, "offering", offering_id)


@router.post("/offerings", response_model=Offering, status_code=201)
def create_offering(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: OfferingCreate,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        saved = found(agenda.save_catalog("offering", payload.model_dump(exclude={"stock_quantity"})))
        if payload.stock_quantity:
            saved = found(agenda.change_stock(saved["id"], payload.stock_quantity))
        return saved


@router.post("/offerings/{offering_id}/stock", response_model=Offering)
def change_stock(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    offering_id: UUID,
    payload: StockChange,
    identity: CurrentUser,
    database: Data,
):
    """Entrada de estoque (compra) ou ajuste do saldo. Só o administrador."""
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        try:
            with agenda.connection.begin_nested():
                return found(agenda.change_stock(offering_id, payload.change))
        except IntegrityError as error:
            raise HTTPException(409, "O ajuste deixaria o saldo negativo.") from error


@router.put("/payment-fees", response_model=PaymentFees)
def update_payment_fees(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: PaymentFees,
    identity: CurrentUser,
    database: Data,
):
    """Taxa da maquininha de cada forma de pagamento, descontada antes da comissão."""
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return agenda.save_payment_fees(payload.model_dump())


@router.patch("/offerings/{offering_id}", response_model=Offering)
def update_offering(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    offering_id: UUID,
    payload: OfferingInput,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return found(agenda.save_catalog("offering", payload.model_dump(), offering_id))


@router.post("/hours", response_model=Hours, status_code=201)
def create_hours(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: HoursCreate,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        found(agenda.lock_professional(payload.professional_id))
        return found(agenda.save_hours(payload.model_dump()))


@router.patch("/hours/{hours_id}", response_model=Hours)
def update_hours(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    hours_id: UUID,
    payload: HoursInput,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        current = found(agenda.hours(hours_id))
        found(agenda.lock_professional(current["professional_id"]))
        saved = found(agenda.save_hours(payload.model_dump(), hours_id))
        if agenda.future_outside_hours(current["professional_id"]):
            raise HTTPException(
                409, "Remarque os atendimentos futuros antes de alterar este expediente."
            )
        return saved


def booking_end(
    agenda: AgendaRepository,
    professional: UUID,
    start: datetime,
    duration: timedelta,
) -> datetime:
    config = agenda.conversation()
    now = datetime.now(UTC)
    if start < now + timedelta(minutes=config.minimum_notice_minutes):
        raise HTTPException(422, "O início precisa respeitar a antecedência configurada.")
    if start > now + timedelta(days=config.booking_horizon_days):
        raise HTTPException(422, "O início ultrapassa o período de reserva configurado.")
    finish = start + duration
    if not agenda.inside_hours(professional, start, finish):
        raise HTTPException(
            409, "O atendimento inteiro precisa caber no expediente do profissional."
        )
    return finish


def fingerprint(kind: str, payload: AppointmentCreate | BlockCreate) -> str:
    return sha256(f"{kind}:{payload.model_dump_json()}".encode()).hexdigest()


def replay(agenda: AgendaRepository, request: UUID, digest: str) -> Record | None:
    prior = agenda.request_result(request)
    if prior is not None and prior["request_digest"] != digest:
        raise HTTPException(409, "O identificador desta solicitação já foi usado.")
    return prior


@router.post("/appointments", response_model=Slot, status_code=201)
def create_appointment(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: AppointmentCreate,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        professional = found(agenda.lock_professional(payload.professional_id))
        digest = fingerprint("appointment", payload)
        prior = replay(agenda, payload.request_id, digest)
        if prior:
            return prior
        service = found(agenda.lock_service(payload.service_id))
        if not professional["active"] or not service["active"]:
            raise HTTPException(409, "Selecione um profissional e um serviço ativos.")
        ends_at = booking_end(
            agenda,
            payload.professional_id,
            payload.starts_at,
            timedelta(minutes=service["duration_minutes"]),
        )
        saved = agenda.insert_slot(
            {
                "professional_id": payload.professional_id,
                "service_id": payload.service_id,
                "service_price_cents": service["price_cents"],
                "kind": "appointment",
                "status": "scheduled",
                "starts_at": payload.starts_at,
                "ends_at": ends_at,
                "label": payload.client_name,
                "client_phone": payload.client_phone,
                "request_id": payload.request_id,
                "request_digest": digest,
            }
        )
        return found(saved or replay(agenda, payload.request_id, digest))


@router.patch("/appointments/{slot_id}", response_model=Slot)
def update_appointment(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    slot_id: UUID,
    payload: AppointmentUpdate,
    identity: CurrentUser,
    database: Data,
):
    reschedule = payload.starts_at is not None
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=reschedule) as agenda:
        existing = found(agenda.slot(slot_id, "appointment"))
        professional_id = existing["professional_id"]
        reader = agenda.lock_professional if reschedule else agenda.professional
        professional = found(reader(professional_id))
        current = found(agenda.slot(slot_id, "appointment"))
        old_status = current["status"]
        old_start: datetime = current["starts_at"].astimezone(UTC)
        old_end: datetime = current["ends_at"].astimezone(UTC)
        if payload.starts_at is not None:
            if payload.starts_at == old_start:
                return agenda.with_items(current)
            if old_status not in ACTIVE_APPOINTMENT_STATES or not professional["active"]:
                raise HTTPException(409, "Este atendimento não pode ser remarcado.")
            new_end = booking_end(agenda, professional_id, payload.starts_at, old_end - old_start)
            return agenda.with_items(found(agenda.update_slot(slot_id, "scheduled", payload.starts_at, new_end)))

        current = found(agenda.lock_slot(slot_id))
        old_status = current["status"]
        status = payload.status
        if status == old_status:
            return agenda.with_items(current)
        if status is None or status not in NEXT_APPOINTMENT_STATES.get(old_status, ()):
            raise HTTPException(409, "A mudança de estado não é permitida.")
        if status in {"completed", "no_show"} and old_start > datetime.now(UTC):
            raise HTTPException(422, "O atendimento ainda não começou.")
        if status in CLOSED_STATES:
            # Falta ou cancelamento não recebe pagamento nem consome produtos.
            agenda.clear_items(slot_id)
            if current["payment_method"] is not None:
                agenda.set_payment(slot_id, None)
        return agenda.with_items(found(agenda.update_slot(slot_id, status, old_start, old_end)))


CLOSED_STATES = frozenset({"cancelled", "no_show"})


@router.put("/appointments/{slot_id}/payment", response_model=Slot)
def register_payment(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    slot_id: UUID,
    payload: PaymentInput,
    identity: CurrentUser,
    database: Data,
):
    """Registra (ou corrige) a forma de pagamento. O atendimento que já começou passa a concluído;
    a taxa e os percentuais de comissão ficam gravados neste momento."""
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        current = found(agenda.lock_slot(slot_id))
        if current["status"] in CLOSED_STATES:
            raise HTTPException(409, "Atendimento cancelado ou com falta não recebe pagamento.")
        if current["status"] != "completed" and current["starts_at"] > datetime.now(UTC):
            raise HTTPException(422, "O atendimento ainda não começou.")
        professional = found(agenda.professional(current["professional_id"]))
        payment = {
            "payment_method": payload.payment_method,
            "payment_fee_bp": agenda.payment_fees().get(payload.payment_method, 0),
            "commission_bp": professional["commission_bp"],
            "product_commission_bp": professional["product_commission_bp"],
        }
        return agenda.with_items(found(agenda.set_payment(slot_id, payment)))


@router.delete("/appointments/{slot_id}/payment", response_model=Slot)
def remove_payment(
    tenant_id: UUID, tool_slug: AgendaSlug, slot_id: UUID, identity: CurrentUser, database: Data,
):
    """Desfaz o registro do pagamento; o atendimento continua concluído."""
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        current = found(agenda.lock_slot(slot_id))
        if current["payment_method"] is None:
            return agenda.with_items(current)
        return agenda.with_items(found(agenda.set_payment(slot_id, None)))


@router.post("/appointments/{slot_id}/items", response_model=Slot, status_code=201)
def add_item(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    slot_id: UUID,
    payload: ItemCreate,
    identity: CurrentUser,
    database: Data,
):
    """Lança um produto na comanda e debita o estoque (se o produto controla estoque)."""
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        current = found(agenda.lock_slot(slot_id))
        prior = agenda.item_request(payload.request_id)
        if prior is not None:
            if (prior["slot_id"], prior["offering_id"], prior["quantity"]) != (
                slot_id, payload.offering_id, payload.quantity
            ):
                raise HTTPException(409, "O identificador desta solicitação já foi usado.")
            return agenda.with_items(current)
        if current["status"] in CLOSED_STATES:
            raise HTTPException(409, "Atendimento cancelado ou com falta não recebe produtos.")
        offering = found(agenda.offering_for_sale(payload.offering_id))
        if not offering["active"]:
            raise HTTPException(409, "Selecione um produto ativo.")
        agenda.add_item(slot_id, payload.offering_id, payload.quantity, offering["price_cents"], payload.request_id)
        return agenda.with_items(current)


@router.delete("/appointments/{slot_id}/items/{item_id}", response_model=Slot)
def delete_slot_item(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    slot_id: UUID,
    item_id: UUID,
    identity: CurrentUser,
    database: Data,
):
    """Remove o produto da comanda e devolve a quantidade ao estoque."""
    with scoped_agenda(database, identity, tenant_id, tool_slug) as agenda:
        current = found(agenda.lock_slot(slot_id))
        if not agenda.delete_slot_item(slot_id, item_id):
            raise HTTPException(404, "Recurso indisponível.")
        return agenda.with_items(current)


@router.get("/closing", response_model=Closing)
def closing(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    identity: CurrentUser,
    database: Data,
    begin: Annotated[date | None, Query(alias="from")] = None,
    finish: Annotated[date | None, Query(alias="to")] = None,
):
    """Fechamento do período (fim exclusivo; padrão: hoje): totais por forma de pagamento e
    comissão por profissional. Só o administrador."""
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        today = datetime.now(AGENDA_TZ).date()
        try:
            first, last = report_range(begin or today, finish or (begin or today) + timedelta(days=1))
        except (ValueError, OverflowError) as error:
            raise HTTPException(422, "Escolha um período de 1 a 366 dias.") from error
        rows = agenda.closing_rows(first, last)
        methods = {method: dict.fromkeys(
            ("appointments", "service_cents", "products_cents", "fee_cents"), 0) for method in PAYMENT_METHODS}
        people: dict[UUID, dict[str, int]] = {}
        pending = []
        for row in rows:
            if row["payment_method"] is None:
                pending.append(row)
                continue
            amounts = slot_amounts(row["service_cents"], row["products_cents"], row["payment_fee_bp"],
                                   row["commission_bp"], row["product_commission_bp"])
            method = methods[row["payment_method"]]
            person = people.setdefault(row["professional_id"], dict.fromkeys(
                ("appointments", "service_cents", "products_cents", "fee_cents",
                 "service_commission_cents", "product_commission_cents"), 0))
            for target in (method, person):
                target["appointments"] += 1
                target["service_cents"] += row["service_cents"]
                target["products_cents"] += row["products_cents"]
                target["fee_cents"] += amounts["fee_cents"]
            person["service_commission_cents"] += amounts["service_commission_cents"]
            person["product_commission_cents"] += amounts["product_commission_cents"]
        return {
            "range_start": first,
            "range_end": last,
            "professionals": agenda.catalog("professional"),
            "methods": [
                {"method": key, **value,
                 "net_cents": value["service_cents"] + value["products_cents"] - value["fee_cents"]}
                for key, value in methods.items()
            ],
            "by_professional": [
                {"professional_id": key, **value,
                 "commission_cents": value["service_commission_cents"] + value["product_commission_cents"]}
                for key, value in people.items()
            ],
            "pending": pending,
        }


@router.post("/blocks", response_model=Slot, status_code=201)
def create_block(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: BlockCreate,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        professional = found(agenda.lock_professional(payload.professional_id))
        digest = fingerprint("block", payload)
        prior = replay(agenda, payload.request_id, digest)
        if prior:
            return prior
        if not professional["active"]:
            raise HTTPException(409, "Selecione um profissional ativo.")
        if payload.ends_at <= datetime.now(UTC):
            raise HTTPException(422, "Informe um horário de término futuro.")
        saved = agenda.insert_slot(
            {
                **payload.model_dump(),
                "kind": "block",
                "status": "blocked",
                "service_id": None,
                "service_price_cents": None,
                "request_digest": digest,
            }
        )
        return found(saved or replay(agenda, payload.request_id, digest))


@router.post("/blocks/{slot_id}/cancel", response_model=Slot)
def cancel_block(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    slot_id: UUID,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        existing = found(agenda.slot(slot_id, "block"))
        found(agenda.lock_professional(existing["professional_id"]))
        current = found(agenda.slot(slot_id, "block"))
        return found(
            agenda.update_slot(
                slot_id,
                "cancelled",
                current["starts_at"],
                current["ends_at"],
            )
        )


@router.put("/conversation", response_model=Conversation)
def update_conversation(
    tenant_id: UUID,
    tool_slug: AgendaSlug,
    payload: Conversation,
    identity: CurrentUser,
    database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return found(agenda.save_conversation(payload))


# --- Clientes: telefone no atendimento, faltas e bloqueio (só o administrador) --------------------

CLIENT_ROWS = 500


def valid_phone(phone: str) -> str:
    try:
        return phone_number(phone)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.put("/appointments/{slot_id}/client", response_model=Slot)
def set_client_phone(
    tenant_id: UUID, tool_slug: AgendaSlug, slot_id: UUID, payload: ClientPhoneInput,
    identity: CurrentUser, database: Data,
):
    """Telefone do cliente no atendimento: é por ele que as faltas são contadas."""
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        found(agenda.lock_slot(slot_id))
        return agenda.with_items(found(agenda.set_client_phone(slot_id, payload.client_phone)))


@router.get("/clients", response_model=ClientsReport)
def clients(tenant_id: UUID, tool_slug: AgendaSlug, identity: CurrentUser, database: Data):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        limit = agenda.no_show_limit()
        rows = agenda.clients(limit, CLIENT_ROWS + 1)
        for row in rows:
            name = str(row["name"] or "").removesuffix(" · WhatsApp").strip()
            row["name"] = name or None
        return {"no_show_limit": limit, "alerts": agenda.client_alerts(limit),
                "clients": rows[:CLIENT_ROWS], "truncated": len(rows) > CLIENT_ROWS}


@router.put("/clients/policy", response_model=ClientPolicy)
def save_client_policy(
    tenant_id: UUID, tool_slug: AgendaSlug, payload: ClientPolicy, identity: CurrentUser, database: Data,
):
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        return {"no_show_limit": agenda.save_no_show_limit(payload.no_show_limit)}


@router.put("/clients/{phone}/block")
def block_client(
    tenant_id: UUID, tool_slug: AgendaSlug, phone: str, payload: ClientBlockInput,
    identity: CurrentUser, database: Data,
):
    """Bloqueia o cliente: no WhatsApp a conversa passa para a equipe, sem o atendente automático."""
    number = valid_phone(phone)
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        saved = found(agenda.block_client(number, payload.reason))
        return {"phone": saved["phone"], "reason": saved["reason"], "blocked": True}


@router.delete("/clients/{phone}/block", status_code=204)
def unblock_client(tenant_id: UUID, tool_slug: AgendaSlug, phone: str, identity: CurrentUser, database: Data):
    number = valid_phone(phone)
    with scoped_agenda(database, identity, tenant_id, tool_slug, write=True) as agenda:
        agenda.unblock_client(number)
    return Response(status_code=204)
