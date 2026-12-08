"""Tela "Atendimentos" do Barber Manager: acompanhar conversas, assumir, responder e devolver ao bot."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, Field, StringConstraints

from ...dependencies import CurrentUser, Data, tenant_repository
from ...repository import Repository
from ...schemas import Input
from ..access import require_tool
from ..bot_channel import channel_key, unseal
from .sender import SendFailed, send_text
from .store import TOOL
from .tools import local_day, local_time, money

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/tools/barbearia/attendance", tags=["Barber Manager"])

Phone = Annotated[str, Path(pattern=r"^[1-9][0-9]{7,14}$")]
SCOPE = "tenant_id = :tenant AND tool_slug = 'barbearia'"


class Conversation(BaseModel):
    phone: str
    name: str | None
    mode: Literal["bot", "human"]
    mode_reason: str | None
    last_message: str | None
    last_author: str | None
    last_activity_at: datetime | None


class Overview(BaseModel):
    enabled: bool
    can_manage: bool
    ai_configured: bool
    channel_active: bool
    waiting_human: int
    conversations: list[Conversation]


class Message(BaseModel):
    author: Literal["cliente", "bot", "equipe"]
    body: str
    created_at: datetime


class Booking(BaseModel):
    day: str
    time: str
    professional: str
    services: list[str]
    amount: str


class Detail(BaseModel):
    conversation: Conversation
    messages: list[Message]
    bookings: list[Booking]


class Preferences(Input):
    enabled: bool


class ModeChange(Input):
    mode: Literal["bot", "human"]


class Reply(Input):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    request_id: UUID = Field(description="Gerado pelo navegador; repetir o envio não duplica a mensagem.")


CONVERSATION_QUERY = """
    SELECT contact.phone, contact.name, contact.mode, contact.mode_reason,
        last.body AS last_message, last.author AS last_author,
        greatest(contact.last_inbound_at, contact.last_outbound_at) AS last_activity_at
    FROM futuranext.bot_contacts contact
    LEFT JOIN LATERAL (
        SELECT body, author FROM futuranext.bot_messages message
        WHERE message.tenant_id = contact.tenant_id AND message.tool_slug = contact.tool_slug
            AND message.phone = contact.phone
        ORDER BY id DESC LIMIT 1
    ) last ON true
    WHERE contact.tenant_id = :tenant AND contact.tool_slug = 'barbearia'
"""


def conversations(repo: Repository, tenant_id: UUID, phone: str | None = None) -> list[dict]:
    query = CONVERSATION_QUERY
    if phone:
        return repo._rows(query + " AND contact.phone = :phone", tenant=tenant_id, phone=phone)
    return repo._rows(
        query + " ORDER BY contact.mode = 'human' DESC, last_activity_at DESC NULLS LAST LIMIT 100",
        tenant=tenant_id,
    )


@router.get("", response_model=Overview)
def overview(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    settings = request.app.state.settings
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, TOOL)
        enabled = repo._scalar(f"SELECT enabled FROM futuranext.bot_preferences WHERE {SCOPE}", tenant=tenant_id)
        channel = repo._scalar(f"SELECT EXISTS (SELECT FROM futuranext.bot_channels WHERE {SCOPE})",
                               tenant=tenant_id)
        items = conversations(repo, tenant_id)
        return Overview(
            enabled=enabled is None or bool(enabled),
            can_manage=repo.can_use_tool(tenant_id, TOOL, write=True),
            ai_configured=bool(settings.bot_openai_api_key and settings.bot_worker_enabled),
            channel_active=bool(channel),
            waiting_human=sum(1 for item in items if item["mode"] == "human"),
            conversations=items,
        )


@router.put("/settings", response_model=Preferences)
def update_preferences(tenant_id: UUID, payload: Preferences, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, TOOL, write=True)
        repo._rows(
            """INSERT INTO futuranext.bot_preferences (tenant_id, tool_slug, enabled, updated_by)
            VALUES (:tenant, 'barbearia', :enabled,
                    (SELECT user_id FROM futuranext.profiles WHERE user_id = futuranext.actor()))
            ON CONFLICT (tenant_id, tool_slug) DO UPDATE SET enabled = excluded.enabled,
                updated_at = now(), updated_by = excluded.updated_by
            RETURNING enabled""",
            tenant=tenant_id, enabled=payload.enabled,
        )
    return payload


def detail(repo: Repository, tenant_id: UUID, phone: str) -> Detail:
    found = conversations(repo, tenant_id, phone)
    if not found:
        raise HTTPException(404, "Conversa não encontrada.")
    messages = repo._rows(
        f"""SELECT author, body, created_at FROM futuranext.bot_messages
        WHERE {SCOPE} AND phone = :phone ORDER BY id DESC LIMIT 100""",
        tenant=tenant_id, phone=phone,
    )[::-1]
    rows = repo._rows(
        """SELECT booking.booking_id, slot.starts_at, slot.service_price_cents,
            professional.name AS professional, service.name AS service
        FROM futuranext.bot_bookings booking
        JOIN futuranext.agenda_slots slot ON slot.id = booking.slot_id
        JOIN futuranext.agenda_professionals professional ON professional.id = slot.professional_id
        JOIN futuranext.agenda_services service ON service.id = slot.service_id
        WHERE booking.tenant_id = :tenant AND booking.tool_slug = 'barbearia' AND booking.phone = :phone
            AND slot.status IN ('scheduled', 'confirmed') AND slot.ends_at > now()
        ORDER BY slot.starts_at, booking.position""",
        tenant=tenant_id, phone=phone,
    )
    groups: dict[UUID, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["booking_id"], []).append(row)
    bookings = [Booking(day=local_day(slots[0]["starts_at"]), time=local_time(slots[0]["starts_at"]),
                        professional=slots[0]["professional"], services=[slot["service"] for slot in slots],
                        amount=money(sum(slot["service_price_cents"] or 0 for slot in slots)))
                for slots in groups.values()]
    return Detail(conversation=found[0], messages=messages, bookings=bookings)


@router.get("/conversations/{phone}", response_model=Detail)
def conversation(tenant_id: UUID, phone: Phone, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, TOOL)
        return detail(repo, tenant_id, phone)


def set_mode(repo: Repository, tenant_id: UUID, phone: str, mode: str, reason: str | None) -> None:
    changed = repo._rows(
        f"""UPDATE futuranext.bot_contacts SET mode = :mode, mode_reason = :reason, mode_changed_at = now(),
            updated_at = now(),
            -- Ao devolver ao bot, descarta ação pendente antiga para não confirmar algo esquecido.
            state = CASE WHEN :mode = 'bot' THEN state - 'pendente' ELSE state END
        WHERE {SCOPE} AND phone = :phone AND mode IS DISTINCT FROM :mode RETURNING phone""",
        tenant=tenant_id, phone=phone, mode=mode, reason=reason,
    )
    if not changed and not repo._scalar(
        f"SELECT EXISTS (SELECT FROM futuranext.bot_contacts WHERE {SCOPE} AND phone = :phone)",
        tenant=tenant_id, phone=phone,
    ):
        raise HTTPException(404, "Conversa não encontrada.")


@router.post("/conversations/{phone}/mode", response_model=Detail)
def change_mode(tenant_id: UUID, phone: Phone, payload: ModeChange, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, TOOL)
        set_mode(repo, tenant_id, phone, payload.mode,
                 "Assumido pela equipe" if payload.mode == "human" else None)
        return detail(repo, tenant_id, phone)


@router.post("/conversations/{phone}/messages", response_model=Detail)
def reply(tenant_id: UUID, phone: Phone, payload: Reply, request: Request, identity: CurrentUser,
          database: Data):
    settings = request.app.state.settings
    key = channel_key(settings)
    http = request.app.state.http
    if key is None or http is None or not settings.whatsapp_service_url:
        raise HTTPException(503, "O envio pelo WhatsApp ainda não foi configurado pela FuturaNext.")
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, TOOL)
        channel = repo._one(f"SELECT instance_id, api_key FROM futuranext.bot_channels WHERE {SCOPE}",
                            tenant=tenant_id)
        if channel is None:
            raise HTTPException(409, "Conecte o WhatsApp na aba WhatsApp antes de responder.")
        # Quem responde pela tela assume a conversa: o bot deixa de responder este cliente.
        set_mode(repo, tenant_id, phone, "human", "Assumido pela equipe")
        api_key = unseal(key, bytes(channel["api_key"]), tenant_id, TOOL, "api_key")
        if api_key is None:
            raise HTTPException(503, "A integração do WhatsApp precisa ser refeita. Reconecte o número.")
        try:
            send_text(http, settings.whatsapp_service_url, api_key.decode(), str(channel["instance_id"]), phone,
                      payload.text, f"team:{payload.request_id}")
        except SendFailed as error:
            message = {
                "OPTED_OUT": "Este cliente pediu para não receber mensagens (SAIR/PARAR).",
                "NOT_CONNECTED": "O WhatsApp está desconectado. Reconecte na aba WhatsApp.",
            }.get(error.code, "Não foi possível enviar pelo WhatsApp agora. Tente novamente.")
            raise HTTPException(409 if not error.retry else 503, message) from None
        repo._rows(
            """INSERT INTO futuranext.bot_messages (tenant_id, tool_slug, phone, author, body, created_by)
            VALUES (:tenant, 'barbearia', :phone, 'equipe', :body, futuranext.actor()) RETURNING id""",
            tenant=tenant_id, phone=phone, body=payload.text,
        )
        repo._rows(
            f"UPDATE futuranext.bot_contacts SET last_outbound_at = now(), updated_at = now() "
            f"WHERE {SCOPE} AND phone = :phone RETURNING phone",
            tenant=tenant_id, phone=phone,
        )
        return detail(repo, tenant_id, phone)
