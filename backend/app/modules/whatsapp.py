"""Ferramenta WhatsApp do portal: aceite por e-mail, pareamento, webhook do bot e chaves de API.

O serviço WhatsApp (pasta whatsapp/) roda na rede interna do Droplet. O portal autentica o
usuário, confere a licença e o aceite e então chama o serviço com um token exclusivo.
"""

import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import datetime, timedelta
from html import escape
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.dependencies import CurrentUser, Data, tenant_repository
from app.repository import Repository

from .access import require_tool
from .bot_channel import channel_key, contact_key, seal, unseal

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/tools/whatsapp", tags=["WhatsApp"])

TERMS_VERSION = "2026-11-17"
CONSENT_TTL = timedelta(hours=24)
CONSENT_RESEND = timedelta(minutes=2)
SUBJECT = "Confirme o uso do WhatsApp na FuturaNext"
UNAVAILABLE = "O serviço de WhatsApp está indisponível. Tente novamente em instantes."
TERMS = (
    "Vou conectar um número de WhatsApp que pertence à empresa ou que tenho autorização para usar.",
    (
        "A conexão usa o WhatsApp Web por meio de um gateway não oficial. O WhatsApp pode "
        "restringir, desconectar ou bloquear o número a qualquer momento, sem garantia de entrega."
    ),
    (
        "Só enviarei mensagens a pessoas que se relacionam com a empresa, sem spam nem envio em "
        "massa não solicitado, respeitando a LGPD e os termos do WhatsApp."
    ),
    "Quem responder SAIR, PARAR ou STOP deixa de receber mensagens automaticamente.",
    (
        "As chaves de API e o segredo do webhook são de responsabilidade da empresa e devem "
        "ficar guardados apenas no código do bot."
    ),
)


# --- Cliente do serviço interno -------------------------------------------------------------


class WhatsAppService:
    def __init__(self, client: httpx.Client, base_url: str, token: str) -> None:
        self._client = client
        self._base = base_url.rstrip("/")
        self._token = token

    def request(
        self, method: str, tenant_id: UUID, path: str = "", *,
        actor: UUID | None = None, body: dict[str, Any] | None = None, timeout: float = 10,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token}"}
        if actor:
            headers["X-Actor-Id"] = str(actor)
        try:
            response = self._client.request(
                method, f"{self._base}/service/v1/tenants/{tenant_id}/whatsapp{path}",
                json=body, headers=headers, timeout=timeout, follow_redirects=False,
            )
        except httpx.RequestError:
            raise HTTPException(503, UNAVAILABLE) from None
        if response.status_code in {404, 409, 422, 429}:
            raise HTTPException(response.status_code, _service_message(response))
        if not response.is_success:
            raise HTTPException(503, UNAVAILABLE)
        try:
            payload = response.json()
        except ValueError:
            raise HTTPException(503, UNAVAILABLE) from None
        if not isinstance(payload, dict):
            raise HTTPException(503, UNAVAILABLE)
        return payload


def _service_message(response: httpx.Response) -> str:
    try:
        message = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = None
    if isinstance(message, str) and 0 < len(message) <= 300:
        return message
    return "Não foi possível concluir a ação no WhatsApp."


def service(request: Request) -> WhatsAppService:
    client = getattr(request.app.state, "whatsapp", None)
    if client is None:
        raise HTTPException(503, "A ferramenta WhatsApp ainda não foi configurada pela FuturaNext.")
    return client


# --- Modelos ----------------------------------------------------------------------------------


class Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Instance(Model):
    id: str
    connection_state: str
    phone_masked: str | None = None
    last_connected_at: datetime | None = None
    last_disconnected_at: datetime | None = None
    last_error: str | None = None


class Webhook(Model):
    url: str
    include_message: bool
    updated_at: datetime | None = None


class ApiKey(Model):
    id: str
    name: str
    prefix: str
    created_at: datetime
    expires_at: datetime


class Consent(BaseModel):
    status: Literal["accepted", "pending", "expired", "none"]
    email: str | None = None
    requested_at: datetime | None = None
    expires_at: datetime | None = None
    accepted_at: datetime | None = None


class Integration(BaseModel):
    """Canal do bot criado automaticamente (Barber Manager). Os segredos nunca saem do servidor."""

    status: Literal["active", "pending", "unavailable"]
    provisioned_at: datetime | None = None
    message: str | None = None


class WhatsAppStatus(BaseModel):
    configured: bool
    can_manage: bool
    terms_version: str = TERMS_VERSION
    terms: tuple[str, ...] = TERMS
    consent: Consent
    api_base_url: str | None = None
    instance: Instance | None = None
    webhook: Webhook | None = None
    keys: list[ApiKey] = []
    webhook_secret: str | None = None
    api_key: str | None = None
    integration: Integration | None = None


class ConsentConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")


class WebhookInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    url: str = Field(min_length=12, max_length=2048)
    include_message: bool = True
    rotate_secret: bool = False


class KeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)


# --- Aceite -----------------------------------------------------------------------------------


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def consent_row(repo: Repository, tenant_id: UUID, user_id: UUID) -> dict[str, Any] | None:
    row = repo.connection.execute(text("""
        SELECT email, terms_version, token_hash, requested_at, expires_at, accepted_at, now() AS now
        FROM futuranext.whatsapp_consents WHERE tenant_id = :tenant_id AND user_id = :user_id
    """), {"tenant_id": tenant_id, "user_id": user_id}).mappings().one_or_none()
    return dict(row) if row else None


def consent_state(row: dict[str, Any] | None) -> Consent:
    if row is None:
        return Consent(status="none")
    if row["accepted_at"] and row["terms_version"] == TERMS_VERSION:
        status = "accepted"
    elif row["token_hash"] and row["expires_at"] > row["now"]:
        status = "pending"
    elif row["token_hash"]:
        status = "expired"
    else:
        status = "none"
    return Consent(
        status=status, email=row["email"], requested_at=row["requested_at"],
        expires_at=row["expires_at"] if status in {"pending", "expired"} else None,
        accepted_at=row["accepted_at"] if status == "accepted" else None,
    )


def consent_link(frontend_url: str, tenant_id: UUID, token: str, tool: str = "whatsapp") -> str:
    return (f"{frontend_url.rstrip('/')}/portal/produtos?ferramenta={tool}"
            f"&empresa={tenant_id}#aceite={token}")


def consent_html(link: str, company: str, recipient: str) -> str:
    items = "".join(f'<li style="margin:0 0 8px;">{escape(item)}</li>' for item in TERMS)
    return f"""<!doctype html>
<html lang="pt-BR">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{SUBJECT}</title></head>
<body style="margin:0;background:#f3f7f3;color:#102838;font-family:Arial,sans-serif;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#f3f7f3">
    <tr><td align="center" style="padding:24px 16px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#ffffff"
        style="max-width:560px;border:1px solid #d8e3de;border-radius:12px;">
        <tr><td bgcolor="#081a2a"
          style="padding:20px 24px;border-radius:11px 11px 0 0;color:#fff;font-size:22px;font-weight:bold;">
          Futura<span style="color:#08ce88;">Next</span>
        </td></tr>
        <tr><td style="padding:28px 24px 30px;font-size:16px;line-height:1.55;">
          <h1 style="margin:0 0 16px;font-size:24px;line-height:1.25;">Confirme o uso do WhatsApp</h1>
          <p style="margin:0 0 16px;">Recebemos um pedido para conectar o WhatsApp da empresa
            <strong>{escape(company)}</strong> com a conta <strong>{escape(recipient)}</strong>.
            Ao confirmar, você declara que:</p>
          <ul style="margin:0 0 20px;padding-left:20px;">{items}</ul>
          <table role="presentation" cellpadding="0" cellspacing="0">
            <tr><td bgcolor="#08ce88" style="border-radius:8px;mso-padding-alt:14px 22px;">
              <a href="{escape(link)}" style="display:inline-block;padding:14px 22px;color:#062d22;
                font-weight:bold;line-height:1.25;text-decoration:none;">Li e aceito</a>
            </td></tr>
          </table>
          <p style="margin:20px 0 0;">O link vale por 24 horas e só funciona com você conectado
            ao portal. Se não foi você, ignore este e-mail.</p>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""


# --- Regras comuns ----------------------------------------------------------------------------


def company_name(repo: Repository, tenant_id: UUID) -> str:
    name = repo.connection.scalar(
        text("SELECT name FROM futuranext.organizations WHERE id = :id"), {"id": tenant_id},
    )
    return name or "Empresa"


def authorize(
    database, identity, tenant_id: UUID, *, tool: str = "whatsapp", write: bool = False,
    accepted: bool = False,
) -> tuple[str, Consent, bool]:
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, tool, write=write)
        can_manage = repo.can_use_tool(tenant_id, tool, write=True)
        consent = consent_state(consent_row(repo, tenant_id, identity.user_id)) if can_manage \
            else Consent(status="none")
        if accepted and consent.status != "accepted":
            raise HTTPException(
                409, "Confirme o aceite enviado ao seu e-mail antes de conectar o WhatsApp.",
            )
        return company_name(repo, tenant_id), consent, can_manage


def status_response(
    request: Request, consent: Consent, can_manage: bool, payload: dict[str, Any] | None,
    *, integrated: bool = False,
) -> WhatsAppStatus:
    payload = payload or {}
    settings = request.app.state.settings
    # Ferramentas com WhatsApp integrado (Barber Manager) não expõem webhook nem chaves.
    show_secrets = can_manage and not integrated
    return WhatsAppStatus(
        configured=getattr(request.app.state, "whatsapp", None) is not None,
        can_manage=can_manage,
        consent=consent,
        api_base_url=None if integrated else settings.whatsapp_public_api_url,
        instance=payload.get("instance"),
        webhook=payload.get("webhook") if show_secrets else None,
        keys=(payload.get("keys") or []) if show_secrets else [],
        webhook_secret=payload.get("webhook_secret") if show_secrets else None,
        api_key=payload.get("api_key") if show_secrets else None,
    )


# --- Canal automático do bot (Barber Manager) -------------------------------------------------

BOT_TOOL = "barbearia"
BOT_KEY_NAME = "Barber Manager (automática)"


def bot_webhook_url(settings, tenant_id: UUID) -> str | None:
    base = settings.public_api_url
    return f"{base.rstrip('/')}/api/v1/integrations/barber/whatsapp/{tenant_id}" if base else None


def channel_row(repo: Repository, tenant_id: UUID) -> dict[str, Any] | None:
    row = repo.connection.execute(text("""
        SELECT instance_id, key_id, provisioned_at FROM futuranext.bot_channels
        WHERE tenant_id = :tenant_id AND tool_slug = :tool
    """), {"tenant_id": tenant_id, "tool": BOT_TOOL}).mappings().one_or_none()
    return dict(row) if row else None


def ensure_bot_channel(
    request: Request, database, identity, tenant_id: UUID, payload: dict[str, Any], can_manage: bool,
) -> Integration:
    """Cria webhook e chave do bot quando o número fica conectado. Idempotente e sem exibir segredos."""
    instance = payload.get("instance") or {}
    settings = request.app.state.settings
    key = channel_key(settings)
    url = bot_webhook_url(settings, tenant_id)
    if key is None or url is None:
        return Integration(status="unavailable",
                           message="A integração automática ainda não foi configurada pela FuturaNext.")
    with tenant_repository(database, identity, tenant_id) as repo:
        current = channel_row(repo, tenant_id)
        if current and str(current["instance_id"]) == instance.get("id"):
            return Integration(status="active", provisioned_at=current["provisioned_at"])
        if instance.get("connection_state") != "connected":
            return Integration(status="pending", message="A integração é criada quando o número conectar.")
        if not can_manage:
            return Integration(status="pending",
                               message="Um administrador da empresa precisa abrir esta tela para concluir.")
        # Dois acessos simultâneos não criam duas chaves: o segundo só informa que está em andamento.
        if not repo.connection.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:name))"),
                                      {"name": f"bot-channel:{tenant_id}"}):
            return Integration(status="pending", message="Integração em andamento.")
        client = service(request)
        try:
            hook = client.request("PUT", tenant_id, "/webhook", actor=identity.user_id, body={
                "url": url, "include_message": True, "rotate_secret": True,
            })
            created = client.request("POST", tenant_id, "/keys", actor=identity.user_id,
                                     body={"name": BOT_KEY_NAME})
        except HTTPException:
            return Integration(status="pending", message="Não foi possível concluir a integração agora. "
                                                         "Ela será tentada de novo ao abrir esta tela.")
        secret, api_key = hook.get("webhook_secret"), created.get("api_key")
        if not isinstance(secret, str) or not isinstance(api_key, str):
            return Integration(status="pending", message="Integração incompleta. Tente novamente.")
        key_id = next((item["id"] for item in created.get("keys") or []
                       if api_key.startswith(item.get("prefix") or "\0")), None)
        repo.connection.execute(text(
            "DELETE FROM futuranext.bot_channels WHERE tenant_id = :tenant_id AND tool_slug = :tool"
        ), {"tenant_id": tenant_id, "tool": BOT_TOOL})
        row = repo.connection.execute(text("""
            INSERT INTO futuranext.bot_channels (tenant_id, tool_slug, instance_id, key_id,
                webhook_secret, api_key, provisioned_by)
            VALUES (:tenant_id, :tool, :instance_id, :key_id, :webhook_secret, :api_key,
                (SELECT user_id FROM futuranext.profiles WHERE user_id = :actor))
            RETURNING provisioned_at
        """), {
            "tenant_id": tenant_id, "tool": BOT_TOOL, "instance_id": instance["id"], "key_id": key_id,
            "webhook_secret": seal(key, secret.encode(), tenant_id, BOT_TOOL, "webhook"),
            "api_key": seal(key, api_key.encode(), tenant_id, BOT_TOOL, "api_key"),
            "actor": identity.user_id,
        }).mappings().one()
    if current and current.get("key_id") and str(current["key_id"]) != str(key_id):
        try:
            client.request("DELETE", tenant_id, f"/keys/{current['key_id']}", actor=identity.user_id)
        except HTTPException:
            pass
    return Integration(status="active", provisioned_at=row["provisioned_at"])


# --- Rotas ------------------------------------------------------------------------------------


def register(target: APIRouter, tool: str) -> None:
    """Pareamento do WhatsApp. Em ferramentas com WhatsApp integrado, sem webhook e chaves."""
    integrated = tool != "whatsapp"

    def respond(request, database, identity, tenant_id, consent, can_manage, payload):
        result = status_response(request, consent, can_manage, payload, integrated=integrated)
        if integrated and payload is not None:
            result.integration = ensure_bot_channel(
                request, database, identity, tenant_id, payload, can_manage,
            )
        return result

    @target.get("", response_model=WhatsAppStatus)
    def get_status(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
        _, consent, can_manage = authorize(database, identity, tenant_id, tool=tool)
        client = getattr(request.app.state, "whatsapp", None)
        payload = None
        if client is not None:
            try:
                payload = client.request("GET", tenant_id, timeout=8)
            except HTTPException as error:
                if error.status_code != 503:
                    raise
        return respond(request, database, identity, tenant_id, consent, can_manage, payload)

    @target.post("/consent", response_model=WhatsAppStatus)
    def request_consent(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
        service(request)
        mailer = request.app.state.first_access_mailer
        if mailer is None:
            raise HTTPException(503, "O envio de e-mails do portal ainda não foi configurado.")
        if not identity.email:
            raise HTTPException(409, "Sua conta precisa de um e-mail confirmado para o aceite.")

        with tenant_repository(database, identity, tenant_id) as repo:
            require_tool(repo, tenant_id, tool, write=True)
            current = consent_row(repo, tenant_id, identity.user_id)
            state = consent_state(current)
            if state.status == "accepted":
                return status_response(request, state, True, None, integrated=integrated)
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
            """), {
                "tenant_id": tenant_id, "user_id": identity.user_id, "email": identity.email.lower(),
                "terms": TERMS_VERSION, "hash": token_hash(token), "ttl": CONSENT_TTL,
            })
            company = company_name(repo, tenant_id)
            link = consent_link(request.app.state.settings.frontend_url, tenant_id, token, tool)
            # Falha no envio desfaz o registro: o usuário pode pedir de novo sem esperar.
            if not mailer.deliver(recipient=identity.email, subject=SUBJECT,
                                  html=consent_html(link, company, identity.email)):
                raise HTTPException(503, "Não foi possível enviar o e-mail de aceite. Tente novamente.")
            state = consent_state(consent_row(repo, tenant_id, identity.user_id))
        return status_response(request, state, True, None, integrated=integrated)

    @target.post("/consent/confirm", response_model=WhatsAppStatus)
    def confirm_consent(
        tenant_id: UUID, body: ConsentConfirmation, request: Request,
        identity: CurrentUser, database: Data,
    ):
        with tenant_repository(database, identity, tenant_id) as repo:
            require_tool(repo, tenant_id, tool, write=True)
            current = consent_row(repo, tenant_id, identity.user_id)
            if consent_state(current).status == "accepted":
                return status_response(request, consent_state(current), True, None, integrated=integrated)
            invalid = HTTPException(
                422, "Este link de aceite não vale para a sua conta. Solicite um novo e-mail.",
            )
            if not current or not current["token_hash"]:
                raise invalid
            if not hmac.compare_digest(current["token_hash"], token_hash(body.token)):
                raise invalid
            if current["expires_at"] <= current["now"]:
                raise HTTPException(410, "O link de aceite expirou. Solicite um novo e-mail.")
            repo.connection.execute(text("""
                UPDATE futuranext.whatsapp_consents SET accepted_at = now(), token_hash = NULL
                WHERE tenant_id = :tenant_id AND user_id = :user_id AND token_hash = :hash
            """), {"tenant_id": tenant_id, "user_id": identity.user_id, "hash": current["token_hash"]})
            state = consent_state(consent_row(repo, tenant_id, identity.user_id))
        return status_response(request, state, True, None, integrated=integrated)

    @target.post("/connect", response_model=WhatsAppStatus)
    def connect(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
        client = service(request)
        company, consent, can_manage = authorize(
            database, identity, tenant_id, tool=tool, write=True, accepted=True,
        )
        payload = client.request("POST", tenant_id, "/instance", actor=identity.user_id,
                                 body={"company_name": company}, timeout=30)
        if (payload.get("instance") or {}).get("connection_state") != "connected":
            client.request("POST", tenant_id, "/connect", actor=identity.user_id, timeout=30)
        return respond(request, database, identity, tenant_id, consent, can_manage,
                       client.request("GET", tenant_id))

    @target.get("/qr")
    def qr_code(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
        client = service(request)
        authorize(database, identity, tenant_id, tool=tool, write=True, accepted=True)
        payload = client.request("GET", tenant_id, "/qr", actor=identity.user_id)
        image = payload.get("base64")
        if not isinstance(image, str) or not image.startswith("data:image/png;base64,"):
            raise HTTPException(409, "O QR Code ainda não está disponível.")
        return {"base64": image, "expires_at": payload.get("expires_at")}

    @target.post("/disconnect", response_model=WhatsAppStatus)
    def disconnect(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
        client = service(request)
        _, consent, can_manage = authorize(
            database, identity, tenant_id, tool=tool, write=True, accepted=True,
        )
        payload = client.request("POST", tenant_id, "/disconnect", actor=identity.user_id, timeout=20)
        return status_response(request, consent, can_manage, payload, integrated=integrated)


register(router, "whatsapp")
barber_router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/tools/barbearia/whatsapp", tags=["Barber Manager"],
)
register(barber_router, BOT_TOOL)


def managed(
    request: Request, tenant_id: UUID, identity, database, method: str, path: str,
    body: dict[str, Any] | None = None, timeout: float = 10,
) -> WhatsAppStatus:
    client = service(request)
    _, consent, can_manage = authorize(database, identity, tenant_id, write=True, accepted=True)
    payload = client.request(method, tenant_id, path, actor=identity.user_id, body=body,
                             timeout=timeout)
    return status_response(request, consent, can_manage, payload)


@router.put("/webhook", response_model=WhatsAppStatus)
def save_webhook(
    tenant_id: UUID, body: WebhookInput, request: Request, identity: CurrentUser, database: Data,
):
    return managed(request, tenant_id, identity, database, "PUT", "/webhook", body.model_dump())


@router.delete("/webhook", response_model=WhatsAppStatus)
def delete_webhook(tenant_id: UUID, request: Request, identity: CurrentUser, database: Data):
    return managed(request, tenant_id, identity, database, "DELETE", "/webhook")


@router.post("/keys", response_model=WhatsAppStatus, status_code=201)
def create_key(
    tenant_id: UUID, body: KeyInput, request: Request, identity: CurrentUser, database: Data,
):
    return managed(request, tenant_id, identity, database, "POST", "/keys", body.model_dump())


@router.delete("/keys/{key_id}", response_model=WhatsAppStatus)
def revoke_key(
    tenant_id: UUID, key_id: UUID, request: Request, identity: CurrentUser, database: Data,
):
    return managed(request, tenant_id, identity, database, "DELETE", f"/keys/{key_id}")


# --- Recebimento dos eventos do bot (webhook criado automaticamente) ---------------------------

webhook_router = APIRouter(include_in_schema=False)
SIGNATURE_WINDOW = 300
BOT_PHONE = re.compile(r"[1-9][0-9]{7,14}")


@webhook_router.post("/api/v1/integrations/barber/whatsapp/{tenant_id}")
async def bot_event(tenant_id: UUID, request: Request, database: Data):
    """Valida a assinatura HMAC do serviço WhatsApp e guarda o evento cifrado na fila do bot."""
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
            sealed = connection.scalar(text("SELECT futuranext.bot_channel_secret(:tenant, :tool)"),
                                       {"tenant": tenant_id, "tool": BOT_TOOL})
            secret = unseal(key, bytes(sealed), tenant_id, BOT_TOOL, "webhook") if sealed else None
            if secret is None:
                raise HTTPException(404, "Integração não encontrada.")
            expected = "sha256=" + hmac.new(secret, timestamp.encode() + b"." + body,
                                            hashlib.sha256).hexdigest()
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
            contact = (contact_key(key, tenant_id, phone)
                       if isinstance(phone, str) and BOT_PHONE.fullmatch(phone) else None)
            return bool(connection.scalar(
                text("SELECT futuranext.record_bot_event(:tenant, :tool, :event, :kind, :payload, :contact)"),
                {"tenant": tenant_id, "tool": BOT_TOOL, "event": event_id, "kind": kind,
                 "payload": seal(key, body, tenant_id, BOT_TOOL, "event"), "contact": contact},
            ))

    await run_in_threadpool(store)
    return {"received": True}
