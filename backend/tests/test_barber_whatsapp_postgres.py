"""Barber Manager: WhatsApp incluso, canal automático do bot, webhook assinado e exclusão de cadastros."""

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_postgres import Platform

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.bot_channel import unseal
from app.settings import Settings

postgres_platform = test_postgres.platform
MASTER_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
INSTANCE = str(uuid4())
KEY_ID = str(uuid4())


@dataclass
class FakeWhatsApp:
    """Simula o serviço interno do WhatsApp (o real é testado em whatsapp/tests)."""

    state: str = "disconnected"
    calls: list[tuple[str, str]] = field(default_factory=list)
    secret: str = "whsec_" + "s" * 40
    api_key: str = "wp_ABCDEFG" + "k" * 30

    def overview(self) -> dict:
        return {
            "instance": {"id": INSTANCE, "connection_state": self.state, "phone_masked": "+55 11 ••••-1234"},
            "webhook": {"url": "https://bot.example/hook", "include_message": True},
            "keys": [{"id": KEY_ID, "name": "Barber Manager (automática)", "prefix": self.api_key[:10],
                      "created_at": "2026-12-08T10:00:00Z", "expires_at": "2027-12-08T10:00:00Z"}],
        }

    def request(self, method, tenant_id, path="", *, actor=None, body=None, timeout=10):
        self.calls.append((method, path))
        payload = self.overview()
        if (method, path) == ("PUT", "/webhook"):
            assert body["url"].endswith(f"/api/v1/integrations/barber/whatsapp/{tenant_id}")
            payload["webhook_secret"] = self.secret
        if (method, path) == ("POST", "/keys"):
            payload["api_key"] = self.api_key
        return payload


@dataclass
class Barber:
    client: TestClient
    platform: Platform
    whatsapp: FakeWhatsApp

    def path(self, suffix: str = "") -> str:
        return f"/api/v1/tenants/{self.platform.tenant_a}/tools/barbearia{suffix}"

    def headers(self, subject: UUID) -> dict[str, str]:
        return {"X-Test-Actor": str(subject)}


@pytest.fixture
def barber(postgres_platform: Platform) -> Iterator[Barber]:
    platform = postgres_platform
    app = create_app(Settings(
        _env_file=None, fiscal_master_key=MASTER_KEY, public_api_url="https://api.example.test",
    ))
    people = {str(platform.alice): platform.alice, str(platform.bob): platform.bob}

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    fake = FakeWhatsApp()
    with TestClient(app) as client:
        app.state.whatsapp = fake
        yield Barber(client, platform, fake)
    with platform.owner.begin() as connection:
        connection.execute(text("DELETE FROM futuranext.bot_inbound_events WHERE tenant_id = :t"),
                           {"t": platform.tenant_a})
        connection.execute(text("DELETE FROM futuranext.bot_channels WHERE tenant_id = :t"),
                           {"t": platform.tenant_a})


def signed(secret: str, body: bytes, event_id: str, timestamp: int | None = None) -> dict[str, str]:
    stamp = str(timestamp or int(time.time()))
    digest = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {"X-Event-Id": event_id, "X-Timestamp": stamp, "X-Signature": "sha256=" + digest,
            "Content-Type": "application/json"}


def test_barber_license_includes_whatsapp(postgres_platform: Platform) -> None:
    with postgres_platform.owner.begin() as connection:
        assert connection.scalar(text("SELECT whatsapp.tenant_licensed(:t)"),
                                 {"t": postgres_platform.tenant_a})
        # Empresa B tem só a clínica: continua sem WhatsApp.
        assert not connection.scalar(text("SELECT whatsapp.tenant_licensed(:t)"),
                                     {"t": postgres_platform.tenant_b})


def test_channel_is_created_automatically_when_the_number_connects(barber: Barber) -> None:
    alice, bob = barber.headers(barber.platform.alice), barber.headers(barber.platform.bob)
    assert barber.client.get(barber.path("/whatsapp"), headers=bob).status_code == 404

    pending = barber.client.get(barber.path("/whatsapp"), headers=alice).json()
    assert pending["webhook"] is None and pending["keys"] == [] and pending["api_base_url"] is None
    assert pending["integration"]["status"] == "pending"
    assert ("PUT", "/webhook") not in barber.whatsapp.calls

    barber.whatsapp.state = "connected"
    active = barber.client.get(barber.path("/whatsapp"), headers=alice).json()
    assert active["integration"]["status"] == "active"
    # Segredos nunca voltam para a tela.
    assert active["webhook"] is None and active["webhook_secret"] is None and active["api_key"] is None
    assert barber.whatsapp.calls.count(("PUT", "/webhook")) == 1
    assert barber.whatsapp.calls.count(("POST", "/keys")) == 1

    again = barber.client.get(barber.path("/whatsapp"), headers=alice).json()
    assert again["integration"]["status"] == "active"
    assert barber.whatsapp.calls.count(("POST", "/keys")) == 1

    with barber.platform.owner.begin() as connection:
        row = connection.execute(text(
            "SELECT key_id, webhook_secret, api_key FROM futuranext.bot_channels WHERE tenant_id = :t"
        ), {"t": barber.platform.tenant_a}).one()
    assert str(row.key_id) == KEY_ID
    key = base64.urlsafe_b64decode(MASTER_KEY + "=")
    tenant = barber.platform.tenant_a
    assert barber.whatsapp.secret.encode() not in bytes(row.webhook_secret)
    assert unseal(key, bytes(row.webhook_secret), tenant, "barbearia", "webhook") == barber.whatsapp.secret.encode()
    assert unseal(key, bytes(row.api_key), tenant, "barbearia", "api_key") == barber.whatsapp.api_key.encode()
    # O valor cifrado não abre com outro propósito nem para outra empresa.
    assert unseal(key, bytes(row.api_key), tenant, "barbearia", "webhook") is None
    assert unseal(key, bytes(row.api_key), barber.platform.tenant_b, "barbearia", "api_key") is None


def test_signed_events_are_queued_once(barber: Barber) -> None:
    barber.whatsapp.state = "connected"
    status = barber.client.get(barber.path("/whatsapp"), headers=barber.headers(barber.platform.alice))
    assert status.json()["integration"]["status"] == "active", status.text
    tenant = barber.platform.tenant_a
    url = f"/api/v1/integrations/barber/whatsapp/{tenant}"
    body = json.dumps({"id": "evt-1", "type": "message.received",
                       "data": {"phone": "5511999999999", "message": "Cancelar"}}).encode()

    wrong = barber.client.post(url, content=body, headers=signed("whsec_errado", body, "evt-1"))
    assert wrong.status_code == 401, wrong.text
    old = signed(barber.whatsapp.secret, body, "evt-1", int(time.time()) - 3600)
    assert barber.client.post(url, content=body, headers=old).status_code == 401
    for _ in range(2):
        response = barber.client.post(url, content=body, headers=signed(barber.whatsapp.secret, body, "evt-1"))
        assert response.status_code == 200, response.text
    other = f"/api/v1/integrations/barber/whatsapp/{barber.platform.tenant_b}"
    assert barber.client.post(other, content=body,
                              headers=signed(barber.whatsapp.secret, body, "evt-1")).status_code == 404

    with barber.platform.owner.begin() as connection:
        rows = connection.execute(text(
            "SELECT event_type, payload FROM futuranext.bot_inbound_events WHERE tenant_id = :t"
        ), {"t": tenant}).all()
    assert [row.event_type for row in rows] == ["message.received"]
    assert b"Cancelar" not in bytes(rows[0].payload)


def test_services_and_products_can_be_deleted_without_losing_history(barber: Barber) -> None:
    alice, bob = barber.headers(barber.platform.alice), barber.headers(barber.platform.bob)
    agenda = barber.path("/agenda")
    service = barber.client.post(agenda + "/services", headers=alice, json={
        "name": "Serviço para excluir", "duration_minutes": 30, "price_cents": 4500}).json()
    used = barber.client.post(agenda + "/services", headers=alice, json={
        "name": "Serviço com histórico", "duration_minutes": 30, "price_cents": 4500}).json()
    product = barber.client.post(agenda + "/offerings", headers=alice, json={
        "name": "Pomada para excluir", "price_cents": 3900}).json()
    professional = barber.client.post(agenda + "/professionals", headers=alice,
                                      json={"name": "Barbeiro de teste"}).json()
    with barber.platform.owner.begin() as connection:
        connection.execute(text("""
            INSERT INTO futuranext.agenda_slots (tenant_id, tool_slug, professional_id, service_id,
                service_price_cents, request_id, request_digest, kind, status, starts_at, ends_at, label)
            VALUES (:t, 'barbearia', :p, :s, 4500, gen_random_uuid(), repeat('a', 64), 'appointment',
                'completed', now() - interval '2 days', now() - interval '2 days' + interval '30 minutes',
                'Cliente antigo')
        """), {"t": barber.platform.tenant_a, "p": professional["id"], "s": used["id"]})

    other = f"/api/v1/tenants/{barber.platform.tenant_b}/tools/clinica/agenda"
    assert barber.client.delete(f"{other}/services/{service['id']}", headers=bob).status_code == 403
    assert barber.client.delete(f"{agenda}/services/{service['id']}", headers=bob).status_code == 404

    assert barber.client.delete(f"{agenda}/services/{service['id']}", headers=alice).status_code == 204
    assert barber.client.delete(f"{agenda}/services/{service['id']}", headers=alice).status_code == 404
    blocked = barber.client.delete(f"{agenda}/services/{used['id']}", headers=alice)
    assert blocked.status_code == 409 and "Desative" in blocked.json()["detail"]
    assert barber.client.delete(f"{agenda}/offerings/{product['id']}", headers=alice).status_code == 204

    snapshot = barber.client.get(agenda, headers=alice).json()
    names = {item["name"] for item in snapshot["services"]} | {item["name"] for item in snapshot["offerings"]}
    assert "Serviço com histórico" in names
    assert not {"Serviço para excluir", "Pomada para excluir"} & names


def test_template_copy_leaves_out_the_model_company_knowledge(postgres_platform: Platform) -> None:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        original = connection.scalar(text(
            "SELECT flow FROM futuranext.tool_flows WHERE is_template AND tool_slug = 'barbearia'"))
        stylus = dict(original)
        stylus["faq"] = [{"pergunta": "Onde fica?", "resposta": "Rua da Stylus, 10"}]
        stylus["base_conhecimento"] = "Endereço da Stylus"
        connection.execute(text(
            "UPDATE futuranext.tool_flows SET flow = CAST(:f AS jsonb) WHERE is_template"
        ), {"f": json.dumps(stylus)})
        connection.execute(text("DELETE FROM futuranext.tool_flows WHERE tenant_id = :t"),
                           {"t": platform.tenant_a})
    try:
        with platform.database.session(platform.alice, "aal2", platform.tenant_a) as connection:
            connection.execute(text("SELECT futuranext.ensure_tool_flow(:t, 'barbearia')"),
                               {"t": platform.tenant_a})
            copy = connection.scalar(text("SELECT flow FROM futuranext.tool_flows WHERE tenant_id = :t"),
                                     {"t": platform.tenant_a})
        assert copy["faq"] == [] and copy["base_conhecimento"] == ""
        assert copy["regras"]["observacoes"] == ""
        assert copy["etapas"] == original["etapas"]
    finally:
        with platform.owner.begin() as connection:
            connection.execute(text(
                "UPDATE futuranext.tool_flows SET flow = CAST(:f AS jsonb) WHERE is_template"
            ), {"f": json.dumps(original)})
