"""Clinic Manager (fase 5): assistente do portal, consumo de IA com preços editáveis e e-mails da clínica."""

import base64
import json
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_clinic_manager_postgres import Clinic, book, setup_team
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.clinic_manager.emails import ClinicMailWorker
from app.modules.portal_help import system_prompt
from app.repository import Repository
from app.settings import Settings

postgres_platform = test_postgres.platform


class Mailer:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    def deliver(self, *, recipient: str, subject: str, html: str) -> bool:
        self.sent.append({"recipient": recipient, "subject": subject, "html": html})
        return True


@pytest.fixture(scope="module")
def five(postgres_platform: Platform) -> Iterator[Clinic]:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        carol = add_auth_user(connection, email_for("carol5", platform.suffix))
        dani = add_auth_user(connection, email_for("dani5", platform.suffix))
    with platform.database.session(platform.admin, "aal2") as connection:
        repo = Repository(connection)
        tenant = repo.create_organization("Clínica Cinco", f"c5-{platform.suffix}")["id"]
        products = {item["slug"]: item["id"] for item in repo.list_products()}
    for subject, name, role in ((carol, "carol5", "cliente_admin"), (dani, "dani5", "cliente_usuario")):
        confirm_membership(platform.database, platform.admin, subject, tenant, email_for(name, platform.suffix), role)
    with platform.database.session(platform.admin, "aal2", tenant) as connection:
        assert Repository(connection).upsert_entitlement(tenant, products["clinica"], True, None, None)
    people = {str(item): item for item in (carol, dani, platform.admin)}
    settings = Settings(_env_file=None, fiscal_master_key=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
                        clinic_openai_api_key="sk-clinic-test", clinic_portal_ai_daily_limit=3)
    app = create_app(settings)
    calls: list[dict] = []

    def openai(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-clinic-test"
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "gpt-4o-mini", "choices": [{"message": {
            "content": "Abra a aba **Agenda** e clique em \"Novo agendamento\"."}}],
            "usage": {"prompt_tokens": 2000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 1000}}})

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        app.state.http = httpx.Client(transport=httpx.MockTransport(openai))
        state = Clinic(client, platform, tenant, carol, dani)
        object.__setattr__(state, "calls", calls)
        yield state


def ask(five: Clinic, subject, question: str = "Como agendo?"):
    return five.client.post(f"{five.path()}/assistant", headers=five.who(subject),
                            json={"messages": [{"role": "user", "content": question}], "page": "/portal/produtos"})


def test_assistant_uses_clinic_manual_indicators_and_limits(five: Clinic) -> None:
    team = setup_team(five)
    assert book(five, team, "09:00").status_code == 201
    answer = ask(five, five.dani)
    assert answer.status_code == 200, answer.text
    assert answer.json()["reply"] == 'Abra a aba Agenda e clique em "Novo agendamento".'
    system = five.calls[-1]["messages"][0]["content"]
    assert "MANUAL DO CLINIC MANAGER" in system and "Comandas abertas" in system and "diagnóstico" in system
    # Indicadores só com contagens: nenhum nome ou telefone de cliente; recepção não vê o financeiro.
    assert "Maria Teste" not in system and "98888" not in system and "Recebido no mês" not in system
    assert ask(five, five.carol).status_code == 200
    assert "Recebido no mês" in five.calls[-1]["messages"][0]["content"]
    assert ask(five, five.dani).status_code == 200
    assert ask(five, five.dani).status_code == 429  # limite diário da clínica (3)
    with five.platform.owner.begin() as connection:
        rows = connection.execute(text("""SELECT assistant, input_tokens, cached_tokens, output_tokens, status
            FROM clinic_manager.ai_usage WHERE tenant_id = :tenant"""), {"tenant": five.tenant}).all()
    assert [tuple(row) for row in rows] == [("portal", 2000, 1000, 100, "ok")] * 3
    five.client.app.state.settings.clinic_portal_ai_enabled = False
    try:
        assert ask(five, five.carol).status_code == 503
    finally:
        five.client.app.state.settings.clinic_portal_ai_enabled = True


def test_usage_panel_prices_are_editable_and_restricted(five: Clinic) -> None:
    admin = five.platform.admin
    assert five.client.get("/api/v1/admin/clinic-ai/usage", headers=five.who(five.carol)).status_code == 403
    assert five.client.put("/api/v1/admin/clinic-ai/prices", headers=five.who(five.carol), json=[]).status_code == 403
    before = five.client.get("/api/v1/admin/clinic-ai/usage", headers=five.who(admin)).json()
    assert "gpt-4o-mini" in before["unpriced_models"]
    prices = five.client.put("/api/v1/admin/clinic-ai/prices", headers=five.who(admin), json=[
        {"model": "gpt-4o-mini", "input_per_million": "0.15", "cached_input_per_million": "0.075",
         "output_per_million": "0.60"}])
    assert prices.status_code == 200, prices.text
    report = five.client.get(f"/api/v1/admin/clinic-ai/usage?tenant={five.tenant}&assistant=portal",
                             headers=five.who(admin)).json()
    row = report["rows"][0]
    assert row["calls"] == 3 and row["company"] == "Clínica Cinco"
    # 3 × (1000 × 0,15 + 1000 × 0,075 + 100 × 0,60) / 1 milhão
    assert float(row["cost"]) == pytest.approx(3 * (1000 * 0.15 + 1000 * 0.075 + 100 * 0.60) / 1_000_000)
    assert report["unpriced_models"] == []
    own = five.client.get(f"{five.path()}/ai-usage", headers=five.who(five.carol)).json()
    assert own == [{"assistant": "portal", "calls": 3, "failures": 0, "input_tokens": 6000, "output_tokens": 300}]
    assert five.client.get(f"{five.path()}/ai-usage", headers=five.who(five.dani)).status_code == 403


def test_help_chat_prioritizes_the_open_tool() -> None:
    assert "Ferramenta aberta: barbearia" in system_prompt("/portal/produtos", "barbearia")
    assert "Ferramenta aberta" not in system_prompt("/portal/produtos")


def test_emails_respect_consent_and_never_repeat(five: Clinic) -> None:
    team = setup_team(five)
    yes = five.post("/clients", {"full_name": "Ana Autoriza", "email": "ana@cliente.test", "email_opt_in": True}, five.dani)
    no = five.post("/clients", {"full_name": "Bia Recusa", "email": "bia@cliente.test", "email_opt_in": False}, five.dani)
    first = book(five, {**team, "client": yes}, "10:00").json()
    book(five, {**team, "client": no}, "11:00")
    mailer = Mailer()
    worker = ClinicMailWorker(five.platform.database, mailer)
    result = worker.send(five.tenant)
    sent = [item for item in mailer.sent if item["recipient"] == "ana@cliente.test"]
    assert len(sent) == 1 and "agendamento confirmado" in sent[0]["subject"]
    assert team["procedure"]["name"] in sent[0]["html"] and "Ana" in sent[0]["html"]
    assert all(item["recipient"] != "bia@cliente.test" for item in mailer.sent) and result["skipped"] >= 1
    assert worker.send(five.tenant)["sent"] == 0  # nada repetido

    cancel = five.client.patch(f"{five.path()}/appointments/{first['id']}", headers=five.who(five.dani),
                               json={"status": "cancelled", "cancel_reason": "Viagem"})
    assert cancel.status_code == 200
    worker.send(five.tenant)
    assert "cancelado" in mailer.sent[-1]["subject"]

    # Lembrete nas próximas 24 h e aviso de pacote perto do vencimento, uma vez cada.
    start = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(hours=6)
    with five.platform.owner.begin() as connection:
        connection.execute(text("""INSERT INTO clinic_manager.appointments (tenant_id, kind, status, professional_id,
                procedure_id, client_id, starts_at, ends_at, price_cents, label, source, request_id, request_digest)
            VALUES (:tenant, 'appointment', 'scheduled', :pro, :proc, :client, :start, :end, 100, 'Peeling', 'manual',
                    :request, repeat('b', 64))"""), {"tenant": five.tenant, "pro": team["professional"]["id"],
            "proc": team["procedure"]["id"], "client": yes["id"], "start": start, "end": start + timedelta(hours=1),
            "request": uuid4()})
    five.post("/packages", {"client_id": yes["id"], "procedure_id": team["procedure"]["id"], "sessions_total": 3,
                            "price_cents": 30000, "expires_on": (datetime.now(UTC).date() + timedelta(days=3)).isoformat()},
              five.dani)
    assert worker.schedule(five.tenant) == 2 and worker.schedule(five.tenant) == 0
    worker.send(five.tenant)
    subjects = [item["subject"] for item in mailer.sent[-2:]]
    assert any("lembrete" in subject for subject in subjects) and any("pacote" in subject for subject in subjects)

    # Recibo da comanda fechada, por pedido da recepção; nenhum e-mail tem dados de saúde.
    sale = five.client.post(f"{five.path()}/sales", headers=five.who(five.dani), json={"client_id": yes["id"]}).json()
    five.client.post(f"{five.path()}/sales/{sale['id']}/items", headers=five.who(five.dani),
                     json={"kind": "procedure", "procedure_id": team["procedure"]["id"]})
    assert five.client.post(f"{five.path()}/sales/{sale['id']}/email", headers=five.who(five.dani)).status_code == 409
    five.client.post(f"{five.path()}/sales/{sale['id']}/payments", headers=five.who(five.dani),
                     json={"method": "pix", "amount_cents": team["procedure"]["price_cents"]})
    five.client.post(f"{five.path()}/sales/{sale['id']}/close", headers=five.who(five.dani))
    assert five.client.post(f"{five.path()}/sales/{sale['id']}/email", headers=five.who(five.dani)).json() == {"queued": True}
    worker.send(five.tenant)
    assert "recibo" in mailer.sent[-1]["subject"] and "Pix" in mailer.sent[-1]["html"]
    assert all("anamnese" not in item["html"].lower() for item in mailer.sent)
    statuses = five.client.get(f"{five.path()}/emails", headers=five.who(five.carol)).json()
    assert {item["status"] for item in statuses} <= {"sent", "skipped"}
    assert five.client.get(f"{five.path()}/emails", headers=five.who(five.dani)).status_code == 403
