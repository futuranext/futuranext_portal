"""WhatsApp do Clinic Manager: conexão do número, canal próprio do atendente, webhook e atendimentos.

Usa o serviço central de WhatsApp e o aceite por e-mail da plataforma (módulo whatsapp), mas o canal,
a fila e as conversas ficam em clinic_manager.wa_*. Um WhatsApp por ferramenta: se a empresa usa o
atendente do Barber Manager, ou se o número já envia eventos para outra integração, o atendente da
clínica não é ligado e a tela explica o motivo. Nada aqui altera o Barber Manager.
"""

import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from ...dependencies import CurrentUser, Data, tenant_repository
from ...schemas import Input
from ..access import require_tool
from ..bot_channel import channel_key, contact_key, seal, unseal
from ..whatsapp import (
    CONSENT_RESEND,
    CONSENT_TTL,
    SUBJECT,
    TERMS_VERSION,
    ConsentConfirmation,
    Integration,
    WhatsAppStatus,
    authorize,
    company_name,
    consent_html,
    consent_link,
    consent_row,
    consent_state,
    service,
    status_response,
    token_hash,
)
from .bot import SendFailed, local_day, local_time, location_lines, send_text
from .models import SLUG, phone_number
from .routes import clinic

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic/whatsapp", tags=["Clinic Manager"])
webhook_router = APIRouter(include_in_schema=False)
KEY_NAME = "Clinic Manager (automática)"
SIGNATURE_WINDOW = 300
Phone = Annotated[str, Path(pattern=r"^[1-9][0-9]{7,14}$")]


def webhook_url(settings, tenant_id: UUID) -> str | None:
    base = settings.public_api_url
    return f"{base.rstrip('/')}/api/v1/integrations/clinic/whatsapp/{tenant_id}" if base else None


def ensure_channel(request: Request, database, identity, tenant_id: UUID, payload: dict[str, Any],
                   can_manage: bool) -> Integration:
    """Cria webhook e chave do atendente da clínica quando o número conecta. Idempotente, sem expor segredos."""
    settings = request.app.state.settings
    instance = payload.get("instance") or {}
    key, url = channel_key(settings), webhook_url(settings, tenant_id)
    if not settings.clinic_whatsapp_bot_enabled:
        return Integration(status="unavailable", message="O atendente automático da clínica está desligado pela FuturaNext.")
    if key is None or url is None:
        return Integration(status="unavailable", message="A integração automática ainda não foi configurada pela FuturaNext.")
    with tenant_repository(database, identity, tenant_id) as repo:
        if repo.connection.scalar(text("SELECT clinic_manager.barber_bot_in_use(:tenant)"), {"tenant": tenant_id}):
            return Integration(status="unavailable", message=(
                "Esta empresa usa o atendente do Barber Manager no WhatsApp. Por enquanto cada empresa tem um "
                "WhatsApp e um atendente: para usar o atendente da clínica, fale com o suporte da FuturaNext "
                "(cadastro da clínica como outra empresa, com outro número)."))
        current = repo.connection.execute(text("""SELECT instance_id, key_id, provisioned_at
            FROM clinic_manager.wa_channel WHERE tenant_id = :tenant"""), {"tenant": tenant_id}).mappings().one_or_none()
        hook = (payload.get("webhook") or {}).get("url")
        if current and str(current["instance_id"]) == instance.get("id"):
            if hook and hook != url:
                return Integration(status="unavailable", message=(
                    "Outra integração passou a receber as mensagens deste número. Reconecte o WhatsApp nesta "
                    "tela para voltar a usar o atendente da clínica."))
            return Integration(status="active", provisioned_at=current["provisioned_at"])
        if instance.get("connection_state") != "connected":
            return Integration(status="pending", message="A integração é criada quando o número conectar.")
        if hook and hook != url:
            return Integration(status="unavailable", message=(
                "Este número já envia as mensagens para outra integração (webhook da ferramenta WhatsApp). "
                "Remova essa integração antes de ligar o atendente da clínica, para não substituí-la."))
        if not can_manage:
            return Integration(status="pending", message="Um administrador da clínica precisa abrir esta tela para concluir.")
        if not repo.connection.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:name))"),
                                      {"name": f"clinic-channel:{tenant_id}"}):
            return Integration(status="pending", message="Integração em andamento.")
        client = service(request)
        try:
            created_hook = client.request("PUT", tenant_id, "/webhook", actor=identity.user_id,
                                          body={"url": url, "include_message": True, "rotate_secret": True})
            created = client.request("POST", tenant_id, "/keys", actor=identity.user_id, body={"name": KEY_NAME})
        except HTTPException:
            return Integration(status="pending", message="Não foi possível concluir a integração agora. "
                                                         "Ela será tentada de novo ao abrir esta tela.")
        secret, api_key = created_hook.get("webhook_secret"), created.get("api_key")
        if not isinstance(secret, str) or not isinstance(api_key, str):
            return Integration(status="pending", message="Integração incompleta. Tente novamente.")
        key_id = next((item["id"] for item in created.get("keys") or []
                       if api_key.startswith(item.get("prefix") or "\0")), None)
        repo.connection.execute(text("DELETE FROM clinic_manager.wa_channel WHERE tenant_id = :tenant"),
                                {"tenant": tenant_id})
        row = repo.connection.execute(text("""
            INSERT INTO clinic_manager.wa_channel (tenant_id, instance_id, key_id, webhook_secret, api_key, provisioned_by)
            VALUES (:tenant, :instance, :key_id, :secret, :api_key,
                    (SELECT user_id FROM futuranext.profiles WHERE user_id = :actor))
            RETURNING provisioned_at
        """), {"tenant": tenant_id, "instance": instance["id"], "key_id": key_id,
               "secret": seal(key, secret.encode(), tenant_id, SLUG, "webhook"),
               "api_key": seal(key, api_key.encode(), tenant_id, SLUG, "api_key"),
               "actor": identity.user_id}).mappings().one()
    if current and current.get("key_id") and str(current["key_id"]) != str(key_id):
        try:
            client.request("DELETE", tenant_id, f"/keys/{current['key_id']}", actor=identity.user_id)
        except HTTPException:
            pass
    return Integration(status="active", provisioned_at=row["provisioned_at"])


def respond(request, database, identity, tenant_id, consent, can_manage, payload) -> WhatsAppStatus:
    result = status_response(request, consent, can_manage, payload, integrated=True)
    if payload is not None:
        result.integration = ensure_channel(request, database, identity, tenant_id, payload, can_manage)
    return result


@router.get("", response_model=WhatsAppStatus)
def get_status(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    _, consent, can_manage = authorize(database, identity, tenant_id, tool=SLUG)
    client = getattr(request.app.state, "whatsapp", None)
    payload = None
    if client is not None:
        try:
            payload = client.request("GET", tenant_id, timeout=8)
        except HTTPException as error:
            if error.status_code != 503:
                raise
    return respond(request, database, identity, tenant_id, consent, can_manage, payload)


@router.post("/consent", response_model=WhatsAppStatus)
def request_consent(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    service(request)
    mailer = request.app.state.first_access_mailer
    if mailer is None:
        raise HTTPException(503, "O envio de e-mails do portal ainda não foi configurado.")
    if not identity.email:
        raise HTTPException(409, "Sua conta precisa de um e-mail confirmado para o aceite.")
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, SLUG, write=True)
        current = consent_row(repo, tenant_id, identity.user_id)
        state = consent_state(current)
        if state.status == "accepted":
            return status_response(request, state, True, None, integrated=True)
        if current and current["token_hash"] and current["requested_at"] > current["now"] - CONSENT_RESEND:
            raise HTTPException(429, "Aguarde dois minutos para pedir um novo e-mail de aceite.")
        token = secrets.token_urlsafe(32)
        repo.connection.execute(text("""
            INSERT INTO futuranext.whatsapp_consents AS consent
                (tenant_id, user_id, email, terms_version, token_hash, requested_at, expires_at)
            VALUES (:tenant_id, :user_id, :email, :terms, :hash, now(), now() + :ttl)
            ON CONFLICT (tenant_id, user_id) DO UPDATE SET
                email = EXCLUDED.email, terms_version = EXCLUDED.terms_version,
                token_hash = EXCLUDED.token_hash, requested_at = EXCLUDED.requested_at,
                expires_at = EXCLUDED.expires_at, accepted_at = NULL
        """), {"tenant_id": tenant_id, "user_id": identity.user_id, "email": identity.email.lower(),
               "terms": TERMS_VERSION, "hash": token_hash(token), "ttl": CONSENT_TTL})
        link = consent_link(request.app.state.settings.frontend_url, tenant_id, token, SLUG)
        if not mailer.deliver(recipient=identity.email, subject=SUBJECT,
                              html=consent_html(link, company_name(repo, tenant_id), identity.email)):
            raise HTTPException(503, "Não foi possível enviar o e-mail de aceite. Tente novamente.")
        state = consent_state(consent_row(repo, tenant_id, identity.user_id))
    return status_response(request, state, True, None, integrated=True)


@router.post("/consent/confirm", response_model=WhatsAppStatus)
def confirm_consent(tenant_id: UUID, body: ConsentConfirmation, request: Request, identity: CurrentUser,
                    database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, SLUG, write=True)
        current = consent_row(repo, tenant_id, identity.user_id)
        if consent_state(current).status == "accepted":
            return status_response(request, consent_state(current), True, None, integrated=True)
        invalid = HTTPException(422, "Este link de aceite não vale para a sua conta. Solicite um novo e-mail.")
        if not current or not current["token_hash"] or not hmac.compare_digest(current["token_hash"],
                                                                              token_hash(body.token)):
            raise invalid
        if current["expires_at"] <= current["now"]:
            raise HTTPException(410, "O link de aceite expirou. Solicite um novo e-mail.")
        repo.connection.execute(text("""UPDATE futuranext.whatsapp_consents SET accepted_at = now(), token_hash = NULL
            WHERE tenant_id = :tenant_id AND user_id = :user_id AND token_hash = :hash"""),
            {"tenant_id": tenant_id, "user_id": identity.user_id, "hash": current["token_hash"]})
        state = consent_state(consent_row(repo, tenant_id, identity.user_id))
    return status_response(request, state, True, None, integrated=True)


@router.post("/connect", response_model=WhatsAppStatus)
def connect(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    client = service(request)
    company, consent, can_manage = authorize(database, identity, tenant_id, tool=SLUG, write=True, accepted=True)
    payload = client.request("POST", tenant_id, "/instance", actor=identity.user_id,
                             body={"company_name": company}, timeout=30)
    if (payload.get("instance") or {}).get("connection_state") != "connected":
        client.request("POST", tenant_id, "/connect", actor=identity.user_id, timeout=30)
    return respond(request, database, identity, tenant_id, consent, can_manage, client.request("GET", tenant_id))


@router.get("/qr")
def qr_code(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    client = service(request)
    authorize(database, identity, tenant_id, tool=SLUG, write=True, accepted=True)
    payload = client.request("GET", tenant_id, "/qr", actor=identity.user_id)
    image = payload.get("base64")
    if not isinstance(image, str) or not image.startswith("data:image/png;base64,"):
        raise HTTPException(409, "O QR Code ainda não está disponível.")
    return {"base64": image, "expires_at": payload.get("expires_at")}


@router.post("/disconnect", response_model=WhatsAppStatus)
def disconnect(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    client = service(request)
    _, consent, can_manage = authorize(database, identity, tenant_id, tool=SLUG, write=True, accepted=True)
    payload = client.request("POST", tenant_id, "/disconnect", actor=identity.user_id, timeout=20)
    return status_response(request, consent, can_manage, payload, integrated=True)


# --- Preferências do atendente ------------------------------------------------------------------

class BotSettings(Input):
    enabled: bool = True
    reminders: bool = True
    reminder_hours: int = Field(24, ge=2, le=72)
    rescue: bool = False
    rescue_days: int = Field(60, ge=30, le=365)
    greeting: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    knowledge: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] = ""


BOT_FIELDS = tuple(BotSettings.model_fields)


def bot_overview(repo, settings) -> dict:
    stored = repo._one(f"SELECT {', '.join(BOT_FIELDS)} FROM clinic_manager.wa_settings WHERE tenant_id = :tenant")
    channel = repo._one("SELECT provisioned_at FROM clinic_manager.wa_channel WHERE tenant_id = :tenant")
    waiting = repo._one("SELECT count(*) AS total FROM clinic_manager.wa_contacts WHERE tenant_id = :tenant "
                        "AND mode = 'human' AND NOT opted_out")
    return {"settings": stored or BotSettings().model_dump(), "channel_active": channel is not None,
            "ai_configured": bool(settings.clinic_openai_api_key and settings.clinic_worker_enabled
                                  and settings.clinic_whatsapp_bot_enabled),
            "waiting_human": waiting["total"]}


@router.get("/bot")
def get_bot(tenant_id: UUID, request: Request, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        return bot_overview(repo, request.app.state.settings)


@router.put("/bot")
def put_bot(tenant_id: UUID, body: BotSettings, request: Request, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id, admin=True) as repo:
        values = body.model_dump()
        repo._one(f"""
            INSERT INTO clinic_manager.wa_settings (tenant_id, {', '.join(values)}, updated_by)
            VALUES (:tenant, {', '.join(':' + name for name in values)}, :actor)
            ON CONFLICT (tenant_id) DO UPDATE SET {', '.join(f'{name} = EXCLUDED.{name}' for name in values)},
                updated_at = now(), updated_by = EXCLUDED.updated_by
            RETURNING tenant_id""", actor=identity.user_id, **values)
        return bot_overview(repo, request.app.state.settings)


# --- Atendimentos (conversas) ------------------------------------------------------------------

class Reply(Input):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    request_id: UUID


class ModeChange(Input):
    mode: Literal["bot", "human"]


class Conversation(BaseModel):
    phone: str
    name: str | None
    client_id: UUID | None
    mode: str
    mode_reason: str | None
    opted_out: bool
    last_message: str | None
    last_author: str | None
    last_activity_at: datetime | None


CONVERSATIONS = """
    SELECT contact.phone, contact.name, contact.client_id, contact.mode, contact.mode_reason, contact.opted_out,
           last.body AS last_message, last.author AS last_author,
           greatest(contact.last_inbound_at, contact.last_outbound_at) AS last_activity_at
    FROM clinic_manager.wa_contacts contact
    LEFT JOIN LATERAL (SELECT body, author FROM clinic_manager.wa_messages message
        WHERE message.tenant_id = contact.tenant_id AND message.phone = contact.phone ORDER BY id DESC LIMIT 1) last ON true
    WHERE contact.tenant_id = :tenant
"""


def conversation_detail(repo, phone: str) -> dict:
    found = repo._one(CONVERSATIONS + " AND contact.phone = :phone", phone=phone)
    if not found:
        raise HTTPException(404, "Conversa não encontrada.")
    messages = repo._all("""SELECT author, body, created_at FROM clinic_manager.wa_messages
        WHERE tenant_id = :tenant AND phone = :phone ORDER BY id DESC LIMIT 100""", phone=phone)[::-1]
    return {"conversation": found, "messages": messages}


@router.get("/conversations")
def conversations(tenant_id: UUID, database: Data, identity: CurrentUser) -> list[Conversation]:
    with clinic(database, identity, tenant_id) as repo:
        return repo._all(CONVERSATIONS + " ORDER BY contact.mode = 'human' DESC, last_activity_at DESC NULLS LAST "
                                         "LIMIT 100")


@router.get("/conversations/{phone}")
def conversation(tenant_id: UUID, phone: Phone, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        return conversation_detail(repo, phone)


def _set_mode(repo, phone: str, mode: str, reason: str | None) -> None:
    changed = repo._one("""UPDATE clinic_manager.wa_contacts SET mode = :mode, mode_reason = :reason, updated_at = now(),
            state = CASE WHEN :mode = 'bot' THEN state - 'pendente' ELSE state END
        WHERE tenant_id = :tenant AND phone = :phone RETURNING phone""", phone=phone, mode=mode, reason=reason)
    if not changed:
        raise HTTPException(404, "Conversa não encontrada.")


@router.post("/conversations/{phone}/mode")
def change_mode(tenant_id: UUID, phone: Phone, body: ModeChange, database: Data, identity: CurrentUser) -> dict:
    with clinic(database, identity, tenant_id) as repo:
        _set_mode(repo, phone, body.mode, "Assumido pela equipe" if body.mode == "human" else None)
        return conversation_detail(repo, phone)


@router.post("/conversations/{phone}/messages")
def reply(tenant_id: UUID, phone: Phone, body: Reply, request: Request, database: Data, identity: CurrentUser) -> dict:
    settings = request.app.state.settings
    key, http = channel_key(settings), request.app.state.http
    if key is None or http is None or not settings.whatsapp_service_url:
        raise HTTPException(503, "O envio pelo WhatsApp ainda não foi configurado pela FuturaNext.")
    with clinic(database, identity, tenant_id) as repo:
        channel = repo._one("SELECT instance_id, api_key FROM clinic_manager.wa_channel WHERE tenant_id = :tenant")
        if channel is None:
            raise HTTPException(409, "Conecte o WhatsApp na aba WhatsApp antes de responder.")
        _set_mode(repo, phone, "human", "Assumido pela equipe")
        api_key = unseal(key, bytes(channel["api_key"]), tenant_id, SLUG, "api_key")
        if api_key is None:
            raise HTTPException(503, "A integração do WhatsApp precisa ser refeita. Reconecte o número.")
        try:
            send_text(http, settings.whatsapp_service_url, api_key.decode(), str(channel["instance_id"]), phone,
                      body.text, f"team:{body.request_id}")
        except SendFailed as error:
            message = {"OPTED_OUT": "Este cliente pediu para não receber mensagens (SAIR/PARAR).",
                       "NOT_CONNECTED": "O WhatsApp está desconectado. Reconecte na aba WhatsApp."}.get(
                error.code, "Não foi possível enviar pelo WhatsApp agora. Tente novamente.")
            raise HTTPException(409 if not error.retry else 503, message) from None
        repo.connection.execute(text("""INSERT INTO clinic_manager.wa_messages (tenant_id, phone, author, body, created_by)
            VALUES (:tenant, :phone, 'equipe', :body, :actor)"""),
            {"tenant": tenant_id, "phone": phone, "body": body.text, "actor": identity.user_id})
        repo.connection.execute(text("""UPDATE clinic_manager.wa_contacts SET last_outbound_at = now(), updated_at = now()
            WHERE tenant_id = :tenant AND phone = :phone"""), {"tenant": tenant_id, "phone": phone})
        return conversation_detail(repo, phone)


# --- Confirmação do atendimento enviada pela equipe ---------------------------------------------
# Pedido de 21/12/2026: no atendimento agendado, a equipe envia a mensagem de confirmação (texto pronto,
# editável). A conversa passa para a equipe: o "SIM" do cliente não confirma sozinho; a equipe marca
# "Confirmado" na agenda. Vale também para clientes sem autorização de WhatsApp no cadastro (decisão do
# responsável); quem respondeu SAIR/PARAR continua bloqueado pelo serviço.

CONFIRMATION_REASON = "Confirmação enviada pela equipe"


def _confirmation_target(repo, appointment_id: UUID) -> dict:
    found = repo._one("""
        SELECT item.id, item.status, item.starts_at, item.label, item.client_id, item.group_id,
               coalesce(nullif(client.social_name, ''), client.full_name) AS client_name, client.phone,
               client.whatsapp_opt_in, professional.name AS professional
        FROM clinic_manager.appointments item
        JOIN clinic_manager.clients client ON client.tenant_id = item.tenant_id AND client.id = item.client_id
        LEFT JOIN clinic_manager.professionals professional
            ON professional.tenant_id = item.tenant_id AND professional.id = item.professional_id
        WHERE item.tenant_id = :tenant AND item.id = :id AND item.kind = 'appointment'""", id=appointment_id)
    if found is None:
        raise HTTPException(404, "Atendimento não encontrado.")
    try:
        found["phone"] = phone_number(found["phone"]) if found["phone"] else None
    except ValueError:
        found["phone"] = None
    # Vários procedimentos no mesmo atendimento: a mensagem lista todos os horários do grupo.
    found["items"] = repo._all("""
        SELECT item.label, item.starts_at, professional.name AS professional
        FROM clinic_manager.appointments item
        LEFT JOIN clinic_manager.professionals professional
            ON professional.tenant_id = item.tenant_id AND professional.id = item.professional_id
        WHERE item.tenant_id = :tenant AND item.kind = 'appointment' AND item.status NOT IN ('cancelled', 'no_show')
          AND coalesce(item.group_id, item.id) = :group ORDER BY item.starts_at, item.created_at""",
        group=found["group_id"] or found["id"]) or [found]
    return found


def confirmation_text(company: str, target: dict, info: dict | None = None) -> str:
    first = (target["client_name"] or "").split(" ")[0]
    items = target["items"]

    def line(item: dict, *, hour: bool) -> str:
        with_whom = f" com {item['professional']}" if item["professional"] else ""
        return f"✨ {item['label']}{with_whom}" + (f" às {local_time(item['starts_at'])}" if hour else "")

    start = items[0]["starts_at"]
    if len(items) == 1:
        body = f"{line(items[0], hour=False)}\n📅 {local_day(start)} às {local_time(start)}"
    else:
        body = f"📅 {local_day(start)}\n" + "\n".join(line(item, hour=True) for item in items)
    location = "\n".join(location_lines(info))
    return (f"Olá{', ' + first if first else ''}! 😊\n"
            f"Passando para confirmar seu horário na {company}:\n"
            f"{body}\n\n" + (f"{location}\n\n" if location else "") +
            "Podemos confirmar? Responda SIM ✅ ou escreva aqui se precisar remarcar.")


class ConfirmationDraft(BaseModel):
    text: str
    phone: str | None
    whatsapp_opt_in: bool
    connected: bool
    opted_out: bool
    sent_at: datetime | None


@router.get("/appointments/{appointment_id}/confirmation")
def confirmation_draft(tenant_id: UUID, appointment_id: UUID, database: Data, identity: CurrentUser) -> ConfirmationDraft:
    with clinic(database, identity, tenant_id) as repo:
        target = _confirmation_target(repo, appointment_id)
        connected = repo._one("SELECT tenant_id FROM clinic_manager.wa_channel WHERE tenant_id = :tenant") is not None
        contact = repo._one("SELECT opted_out FROM clinic_manager.wa_contacts WHERE tenant_id = :tenant AND phone = :phone",
                            phone=target["phone"]) if target["phone"] else None
        sent = repo._one("""SELECT max(created_at) AS at FROM clinic_manager.wa_messages
            WHERE tenant_id = :tenant AND phone = :phone AND author = 'equipe' AND event_id LIKE :event""",
            phone=target["phone"], event=f"confirmacao:{appointment_id}:%") if target["phone"] else None
        return ConfirmationDraft(text=confirmation_text(company_name(repo, tenant_id), target, repo.contact()), phone=target["phone"],
                                 whatsapp_opt_in=bool(target["whatsapp_opt_in"]), connected=connected,
                                 opted_out=bool(contact and contact["opted_out"]), sent_at=sent and sent["at"])


@router.post("/appointments/{appointment_id}/confirmation")
def send_confirmation(tenant_id: UUID, appointment_id: UUID, body: Reply, request: Request, database: Data,
                      identity: CurrentUser) -> ConfirmationDraft:
    settings = request.app.state.settings
    key, http = channel_key(settings), request.app.state.http
    if key is None or http is None or not settings.whatsapp_service_url:
        raise HTTPException(503, "O envio pelo WhatsApp ainda não foi configurado pela FuturaNext.")
    with clinic(database, identity, tenant_id) as repo:
        target = _confirmation_target(repo, appointment_id)
        if target["status"] != "scheduled":
            raise HTTPException(409, "Só atendimentos agendados (ainda não confirmados) recebem a confirmação.")
        if target["starts_at"] <= datetime.now(target["starts_at"].tzinfo):
            raise HTTPException(409, "Este atendimento já passou.")
        phone = target["phone"]
        if phone is None:
            raise HTTPException(409, "O cliente não tem celular válido no cadastro.")
        channel = repo._one("SELECT instance_id, api_key FROM clinic_manager.wa_channel WHERE tenant_id = :tenant")
        if channel is None:
            raise HTTPException(409, "Conecte o WhatsApp na aba WhatsApp antes de enviar.")
        name = (target["client_name"] or "")[:120] or None
        repo.connection.execute(text("""INSERT INTO clinic_manager.wa_contacts (tenant_id, phone, name, client_id)
            VALUES (:tenant, :phone, :name, :client) ON CONFLICT (tenant_id, phone) DO NOTHING"""),
            {"tenant": tenant_id, "phone": phone, "name": name, "client": target["client_id"]})
        contact = repo._one("SELECT opted_out FROM clinic_manager.wa_contacts WHERE tenant_id = :tenant AND phone = :phone",
                            phone=phone)
        if contact["opted_out"]:
            raise HTTPException(409, "Este cliente pediu para não receber mensagens (SAIR/PARAR).")
        _set_mode(repo, phone, "human", CONFIRMATION_REASON)
        api_key = unseal(key, bytes(channel["api_key"]), tenant_id, SLUG, "api_key")
        if api_key is None:
            raise HTTPException(503, "A integração do WhatsApp precisa ser refeita. Reconecte o número.")
        try:
            send_text(http, settings.whatsapp_service_url, api_key.decode(), str(channel["instance_id"]), phone,
                      body.text, f"team:{body.request_id}")
        except SendFailed as error:
            message = {"OPTED_OUT": "Este cliente pediu para não receber mensagens (SAIR/PARAR).",
                       "NOT_CONNECTED": "O WhatsApp está desconectado. Reconecte na aba WhatsApp."}.get(
                error.code, "Não foi possível enviar pelo WhatsApp agora. Tente novamente.")
            raise HTTPException(409 if not error.retry else 503, message) from None
        repo.connection.execute(text("""INSERT INTO clinic_manager.wa_messages
                (tenant_id, phone, author, body, created_by, event_id)
            VALUES (:tenant, :phone, 'equipe', :body, :actor, :event) ON CONFLICT DO NOTHING"""),
            {"tenant": tenant_id, "phone": phone, "body": body.text, "actor": identity.user_id,
             "event": f"confirmacao:{appointment_id}:{body.request_id}"})
        repo.connection.execute(text("""UPDATE clinic_manager.wa_contacts SET last_outbound_at = now(), updated_at = now()
            WHERE tenant_id = :tenant AND phone = :phone"""), {"tenant": tenant_id, "phone": phone})
        # Conta como lembrete: o lembrete automático não sai de novo para este atendimento.
        repo.connection.execute(text("""UPDATE clinic_manager.appointments SET reminded_at = now()
            WHERE tenant_id = :tenant AND id = :id AND reminded_at IS NULL"""), {"tenant": tenant_id, "id": appointment_id})
    return confirmation_draft(tenant_id, appointment_id, database, identity)


# --- Recebimento dos eventos (webhook próprio da clínica) ----------------------------------------

@webhook_router.post("/api/v1/integrations/clinic/whatsapp/{tenant_id}")
async def clinic_event(tenant_id: UUID, request: Request, database: Data):
    """Valida a assinatura HMAC do serviço WhatsApp e guarda o evento cifrado na fila da clínica."""
    key = channel_key(request.app.state.settings)
    if key is None:
        raise HTTPException(503, "Integração indisponível.")
    event_id = request.headers.get("x-event-id", "")
    timestamp = request.headers.get("x-timestamp", "")
    signature = request.headers.get("x-signature", "")
    if not (1 <= len(event_id) <= 120 and timestamp.isdigit() and signature.startswith("sha256=")):
        raise HTTPException(401, "Assinatura inválida.")
    if abs(time.time() - int(timestamp)) > SIGNATURE_WINDOW:
        raise HTTPException(401, "Assinatura expirada.")
    body = await request.body()

    def store() -> bool:
        with database.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            sealed = connection.scalar(text("SELECT clinic_manager.wa_secret(:tenant)"), {"tenant": tenant_id})
            secret = unseal(key, bytes(sealed), tenant_id, SLUG, "webhook") if sealed else None
            if secret is None:
                raise HTTPException(404, "Integração não encontrada.")
            expected = "sha256=" + hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected.encode(), signature.encode()):
                raise HTTPException(401, "Assinatura inválida.")
            try:
                event = json.loads(body)
                kind = event.get("type")
                phone = (event.get("data") or {}).get("phone")
            except (ValueError, AttributeError):
                kind = phone = None
            if not isinstance(kind, str) or not 1 <= len(kind) <= 60:
                raise HTTPException(422, "Evento inválido.")
            valid = isinstance(phone, str) and phone.isdigit() and 8 <= len(phone) <= 15 and phone[0] != "0"
            contact = contact_key(key, tenant_id, phone) if valid else None
            return bool(connection.scalar(
                text("SELECT clinic_manager.wa_record(:tenant, :event, :kind, :payload, :contact)"),
                {"tenant": tenant_id, "event": event_id, "kind": kind,
                 "payload": seal(key, body, tenant_id, SLUG, "event"), "contact": contact}))

    await run_in_threadpool(store)
    return {"received": True}
