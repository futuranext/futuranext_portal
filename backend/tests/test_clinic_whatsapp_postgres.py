"""Clinic Manager (fase 4): webhook próprio, fila, atendente com confirmação, conversas e bloqueios."""

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_clinic_manager_postgres import Clinic, setup_team
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.bot_channel import channel_key, seal
from app.modules.clinic_manager.ai import AIUnavailable, Reply, ToolCall, Usage
from app.modules.clinic_manager.bot import Engine, EngineSettings, system_prompt
from app.modules.clinic_manager.models import CLINIC_TZ
from app.modules.clinic_manager.repository import ClinicRepository
from app.repository import Repository
from app.settings import Settings

postgres_platform = test_postgres.platform
SECRET = b"segredo-do-webhook-da-clinica-123456"
PHONE = "5511988887777"


class Script:
    """IA de teste: cada passo recebe as mensagens e devolve a resposta."""

    model = "fake-model"

    def __init__(self) -> None:
        self.steps: list[Callable[[list[dict]], Reply]] = []
        self.prompts: list[str] = []

    def complete(self, messages, tools=None) -> Reply:
        self.prompts.append(messages[0]["content"])
        if not self.steps:
            raise AIUnavailable("EMPTY", Usage(self.model, status="error"))
        return self.steps.pop(0)(messages)


def say(message: str) -> Callable[[list[dict]], Reply]:
    return lambda _messages: Reply(message, Usage("fake-model", 100, 20, 10, 5))


def call(name: str, arguments: Callable[[list[dict]], dict] | dict) -> Callable[[list[dict]], Reply]:
    def step(messages: list[dict]) -> Reply:
        args = arguments(messages) if callable(arguments) else arguments
        raw = {"role": "assistant", "content": None, "tool_calls": [
            {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}
        return Reply("", Usage("fake-model", 120, 30), [ToolCall(name, name, args)], raw)
    return step


def last_tool(messages: list[dict]):
    content = [item for item in messages if item.get("role") == "tool"][-1]["content"]
    try:
        return json.loads(content)
    except ValueError:
        return content


@pytest.fixture(scope="module")
def wa(postgres_platform: Platform) -> Iterator[Clinic]:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        carol = add_auth_user(connection, email_for("carol4", platform.suffix))
        dani = add_auth_user(connection, email_for("dani4", platform.suffix))
    with platform.database.session(platform.admin, "aal2") as connection:
        repo = Repository(connection)
        tenant = repo.create_organization("Clínica W", f"w-{platform.suffix}")["id"]
        products = {item["slug"]: item["id"] for item in repo.list_products()}
    for subject, name, role in ((carol, "carol4", "cliente_admin"), (dani, "dani4", "cliente_usuario")):
        confirm_membership(platform.database, platform.admin, subject, tenant, email_for(name, platform.suffix), role)
    with platform.database.session(platform.admin, "aal2", tenant) as connection:
        assert Repository(connection).upsert_entitlement(tenant, products["clinica"], True, None, None)
    people = {str(item): item for item in (carol, dani)}
    settings = Settings(_env_file=None, fiscal_master_key=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
                        public_api_url="http://testserver")
    app = create_app(settings)

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        state = Clinic(client, platform, tenant, carol, dani)
        object.__setattr__(state, "settings", settings)
        object.__setattr__(state, "barber_product", products["barbearia"])
        yield state


def provision(wa: Clinic) -> None:
    key = channel_key(wa.settings)
    with wa.platform.owner.begin() as connection:
        connection.execute(text("DELETE FROM clinic_manager.wa_channel WHERE tenant_id = :tenant"), {"tenant": wa.tenant})
        connection.execute(text("""INSERT INTO clinic_manager.wa_channel (tenant_id, instance_id, webhook_secret, api_key)
            VALUES (:tenant, :instance, :secret, :api_key)"""), {
            "tenant": wa.tenant, "instance": uuid4(), "secret": seal(key, SECRET, wa.tenant, "clinica", "webhook"),
            "api_key": seal(key, b"wp_test_key", wa.tenant, "clinica", "api_key")})


def deliver(wa: Clinic, message: str, *, secret: bytes = SECRET, event_id: str | None = None) -> httpx.Response:
    body = json.dumps({"type": "message.received", "data": {"phone": PHONE, "message": message,
                                                             "name": "Maria"}}).encode()
    stamp = str(int(time.time()))
    signature = "sha256=" + hmac.new(secret, stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return wa.client.post(f"/api/v1/integrations/clinic/whatsapp/{wa.tenant}", content=body, headers={
        "x-event-id": event_id or uuid4().hex, "x-timestamp": stamp, "x-signature": signature,
        "content-type": "application/json"})


def engine(wa: Clinic, chat: Script, sent: list[dict], limit: int = 100) -> Engine:
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    return Engine(wa.platform.database, chat, http, EngineSettings(channel_key(wa.settings), "http://whatsapp", limit))


def run(bot: Engine, wa: Clinic) -> str:
    with wa.platform.owner.begin() as connection:
        contact = connection.scalar(text("""SELECT contact FROM clinic_manager.wa_events WHERE tenant_id = :tenant
            AND processed_at IS NULL ORDER BY id LIMIT 1"""), {"tenant": wa.tenant})
        connection.execute(text("UPDATE clinic_manager.wa_events SET locked_until = NULL WHERE tenant_id = :tenant"),
                           {"tenant": wa.tenant})
    return bot.process(wa.tenant, contact)


def test_webhook_requires_channel_and_signature(wa: Clinic) -> None:
    with wa.platform.owner.begin() as connection:
        connection.execute(text("DELETE FROM clinic_manager.wa_channel WHERE tenant_id = :tenant"), {"tenant": wa.tenant})
    assert deliver(wa, "oi").status_code == 404
    provision(wa)
    assert deliver(wa, "oi", secret=b"outro-segredo-qualquer-0000000000").status_code == 401
    event = uuid4().hex
    assert deliver(wa, "oi", event_id=event).status_code == 200
    assert deliver(wa, "oi", event_id=event).status_code == 200  # repetido não duplica
    with wa.platform.owner.begin() as connection:
        rows = connection.execute(text("SELECT payload, contact FROM clinic_manager.wa_events WHERE tenant_id = :tenant"),
                                  {"tenant": wa.tenant}).all()
        # O evento fica cifrado e o telefone não aparece em claro na fila.
        assert len(rows) == 1 and PHONE.encode() not in bytes(rows[0].payload) and PHONE not in rows[0].contact
        # Nada da clínica entra na fila do Barber Manager.
        assert connection.scalar(text("SELECT count(*) FROM futuranext.bot_inbound_events WHERE tenant_id = :tenant"),
                                 {"tenant": wa.tenant}) == 0
        connection.execute(text("DELETE FROM clinic_manager.wa_events WHERE tenant_id = :tenant"), {"tenant": wa.tenant})


def test_booking_needs_the_client_confirmation(wa: Clinic) -> None:
    provision(wa)
    team = setup_team(wa)
    wa.client.put(f"{wa.path()}/procedures/{team['procedure']['id']}", headers=wa.who(wa.carol),
                  json={**{key: team["procedure"][key] for key in (
                      "name", "category", "duration_minutes", "price_cents", "needs_room", "recommended_sessions",
                      "session_interval_days")}, "online_booking": True, "professional_ids": [team["professional"]["id"]]})
    chat, sent = Script(), []
    bot = engine(wa, chat, sent)
    day = team["day"].isoformat()
    chat.steps = [
        call("horarios", {"procedimento_id": team["procedure"]["id"], "dia": day}),
        call("agendar", lambda messages: {"procedimento_id": team["procedure"]["id"],
                                          "profissional_id": last_tool(messages)[0]["profissional_id"],
                                          "inicio": last_tool(messages)[0]["inicio"]}),
        # Na mesma rodada a IA tenta confirmar sem o sim do cliente: recusado.
        call("confirmar", {}),
        lambda messages: Reply("Posso confirmar 09:00?" if "ainda não respondeu" in last_tool(messages) else "erro",
                               Usage("fake-model", 50, 10)),
    ]
    assert deliver(wa, "Quero agendar limpeza de pele").status_code == 200
    assert run(bot, wa) == "replied"
    # Conversa nova: a saudação da clínica abre a primeira resposta; a seguinte não repete.
    assert sent[-1]["message"].endswith("\n\nPosso confirmar 09:00?") and sent[-1]["phone"] == PHONE
    assert sent[-1]["message"].startswith("Olá! Aqui é o atendimento virtual da ")
    assert "Início de conversa" in chat.prompts[0]
    assert "procedimento" in chat.prompts[0].lower() and "diagnóstico" in chat.prompts[0]
    with wa.platform.owner.begin() as connection:
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.appointments WHERE tenant_id = :tenant "
                                      "AND source = 'whatsapp'"), {"tenant": wa.tenant}) == 0

    # Uma confirmação só: o "sim" grava na hora, sem passar pela IA, e o cliente recebe o comprovante.
    chat.steps = []
    deliver(wa, "Sim, pode confirmar")
    assert run(bot, wa) == "replied"
    assert sent[-1]["message"].startswith("Pronto, agendamento confirmado! ")
    assert team["procedure"]["name"] in sent[-1]["message"] and "valor R$" in sent[-1]["message"]
    with wa.platform.owner.begin() as connection:
        booked = connection.execute(text("""SELECT status, source, client_id FROM clinic_manager.appointments
            WHERE tenant_id = :tenant AND source = 'whatsapp'"""), {"tenant": wa.tenant}).all()
        usage = connection.execute(text("""SELECT assistant, model, input_tokens, status FROM clinic_manager.ai_usage
            WHERE tenant_id = :tenant"""), {"tenant": wa.tenant}).all()
    assert [(row.status, str(row.client_id)) for row in booked] == [("scheduled", team["client"]["id"])]
    assert len(usage) == 4 and all(row.assistant == "whatsapp" and row.status == "ok" for row in usage)

    # A recepção vê a conversa, assume e responde; com a equipe no comando, o atendente não responde.
    talks = wa.client.get(f"{wa.path()}/whatsapp/conversations", headers=wa.who(wa.dani)).json()
    assert talks[0]["phone"] == PHONE and talks[0]["client_id"] == team["client"]["id"]
    detail = wa.client.post(f"{wa.path()}/whatsapp/conversations/{PHONE}/mode", headers=wa.who(wa.dani),
                            json={"mode": "human"}).json()
    assert [item["author"] for item in detail["messages"]] == ["cliente", "bot", "cliente", "bot"]
    deliver(wa, "Oi?")
    assert run(bot, wa) == "skipped"
    wa.client.post(f"{wa.path()}/whatsapp/conversations/{PHONE}/mode", headers=wa.who(wa.dani), json={"mode": "bot"})


def test_bot_context_never_sees_health_or_money(wa: Clinic) -> None:
    provision(wa)
    with wa.platform.database.bot_session(wa.tenant, "clinica") as connection:
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.clinical_notes")) == 0
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.anamnesis_forms")) == 0
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.sales")) == 0
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.procedures")) > 0
    # Contexto de atendente do Barber Manager não abre a clínica.
    with wa.platform.database.bot_session(wa.tenant, "barbearia") as connection:
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.procedures")) == 0


def test_handoff_opt_out_and_daily_limit(wa: Clinic) -> None:
    provision(wa)
    chat, sent = Script(), []
    chat.steps = [call("falar_com_equipe", {"motivo": "Dúvida de saúde"}), say("Vou chamar a equipe.")]
    deliver(wa, "Estou grávida, posso fazer peeling?")
    assert run(engine(wa, chat, sent), wa) == "transferred"
    talks = wa.client.get(f"{wa.path()}/whatsapp/bot", headers=wa.who(wa.dani)).json()
    assert talks["waiting_human"] == 1 and talks["channel_active"]
    wa.client.post(f"{wa.path()}/whatsapp/conversations/{PHONE}/mode", headers=wa.who(wa.dani), json={"mode": "bot"})

    deliver(wa, "oi")
    assert run(engine(wa, Script(), sent, limit=0), wa) == "limit"
    assert sent[-1]["message"].startswith("Uma pessoa da nossa equipe")
    wa.client.post(f"{wa.path()}/whatsapp/conversations/{PHONE}/mode", headers=wa.who(wa.dani), json={"mode": "bot"})

    deliver(wa, "SAIR")
    count = len(sent)
    assert run(engine(wa, Script(), sent), wa) == "opt_out" and len(sent) == count
    wa.client.post(f"{wa.path()}/whatsapp/conversations/{PHONE}/mode", headers=wa.who(wa.dani), json={"mode": "bot"})
    with wa.platform.owner.begin() as connection:
        connection.execute(text("UPDATE clinic_manager.wa_contacts SET opted_out = false WHERE tenant_id = :tenant"),
                           {"tenant": wa.tenant})


def test_reminder_is_sent_once(wa: Clinic) -> None:
    provision(wa)
    team = setup_team(wa)
    start = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(hours=5)
    with wa.platform.owner.begin() as connection:
        connection.execute(text("""INSERT INTO clinic_manager.appointments (tenant_id, kind, status, professional_id,
                procedure_id, client_id, starts_at, ends_at, price_cents, label, source, request_id, request_digest)
            VALUES (:tenant, 'appointment', 'scheduled', :pro, :proc, :client, :start, :end, 100, 'Limpeza', 'manual',
                    :request, repeat('a', 64))"""), {"tenant": wa.tenant, "pro": team["professional"]["id"],
            "proc": team["procedure"]["id"], "client": team["client"]["id"], "start": start,
            "end": start + timedelta(hours=1), "request": uuid4()})
    contact = {"address": "Rua das Flores, 10 - Centro", "maps_url": "https://maps.app.goo.gl/abc123"}
    wa.client.put(f"{wa.path()}/settings/contact", headers=wa.who(wa.carol), json=contact).raise_for_status()
    sent: list[dict] = []
    bot = engine(wa, Script(), sent)
    assert bot.notify(wa.tenant)["lembrete"] >= 1
    assert "Lembrete" in sent[-1]["message"] and start.astimezone(CLINIC_TZ).strftime("%H:%M") in sent[-1]["message"]
    assert "📍 Rua das Flores, 10 - Centro" in sent[-1]["message"]
    assert "Como chegar: https://maps.app.goo.gl/abc123" in sent[-1]["message"]
    count = len(sent)
    assert bot.notify(wa.tenant)["lembrete"] == 0 and len(sent) == count


def test_barber_bot_blocks_the_clinic_bot(wa: Clinic) -> None:
    def in_use() -> bool:
        with wa.platform.database.session(wa.carol, "aal2", wa.tenant) as connection:
            return bool(connection.scalar(text("SELECT clinic_manager.barber_bot_in_use(:tenant)"),
                                          {"tenant": wa.tenant}))

    assert not in_use()
    with wa.platform.database.session(wa.platform.admin, "aal2", wa.tenant) as connection:
        assert Repository(connection).upsert_entitlement(wa.tenant, wa.barber_product, True, None, None)
    try:
        assert in_use()

        class Service:
            def request(self, method, tenant, path="", **_):
                assert method == "GET"
                return {"instance": {"id": str(uuid4()), "connection_state": "connected"}, "webhook": None}

        wa.client.app.state.whatsapp = Service()
        status = wa.client.get(f"{wa.path()}/whatsapp", headers=wa.who(wa.carol)).json()
        assert status["integration"]["status"] == "unavailable"
        assert "Barber Manager" in status["integration"]["message"]
        assert status["webhook"] is None and status["keys"] == []
    finally:
        wa.client.app.state.whatsapp = None
        with wa.platform.database.session(wa.platform.admin, "aal2", wa.tenant) as connection:
            Repository(connection).upsert_entitlement(wa.tenant, wa.barber_product, False, None, None)


def test_segmented_campaign_goes_only_to_authorized_clients(wa: Clinic) -> None:
    provision(wa)
    team = setup_team(wa)  # cliente com WhatsApp autorizado
    quiet = wa.post("/clients", {"full_name": "Sem Autorização", "phone": "(11) 97777-1212"}, wa.dani)
    base = f"/api/v1/tenants/{wa.tenant}/clinic"
    for offset, person in enumerate((team["client"], quiet)):
        with wa.platform.owner.begin() as connection:
            connection.execute(text("""INSERT INTO clinic_manager.appointments (tenant_id, kind, status, professional_id,
                    procedure_id, client_id, starts_at, ends_at, price_cents, label, source, request_id, request_digest)
                VALUES (:tenant, 'appointment', 'completed', :pro, :proc, :client, now() - make_interval(days => :ago),
                        now() - make_interval(days => :ago) + interval '1 hour', 100, 'Limpeza', 'manual', :request,
                        repeat('b', 64))"""),
                {"tenant": wa.tenant, "pro": team["professional"]["id"], "proc": team["procedure"]["id"],
                 "client": person["id"], "request": uuid4(), "ago": 100 + offset})
    filters = {"did_procedure_ids": [team["procedure"]["id"]], "last_visit_min_days": 90}
    who = {"X-Test-Actor": str(wa.dani)}
    assert wa.client.post(f"{base}/campaigns/preview", headers=who, json={"filters": filters}).status_code == 403
    preview = wa.client.post(f"{base}/campaigns/preview", headers=wa.who(wa.carol), json={"filters": filters}).json()
    assert (preview["total"], preview["reachable"]) == (2, 1)
    created = wa.client.post(f"{base}/campaigns", headers=wa.who(wa.carol), json={
        "name": "Volta da limpeza", "message": "Oi {nome}, que tal agendar sua limpeza de pele?", "filters": filters})
    assert created.status_code == 201, created.text
    assert created.json()["total"] == 1
    sent: list[dict] = []
    bot = engine(wa, Script(), sent)
    assert bot.notify(wa.tenant)["campanha"] == 1
    assert sent[-1]["message"].startswith("Oi Maria, que tal agendar") and "SAIR" in sent[-1]["message"]
    assert bot.notify(wa.tenant)["campanha"] == 0  # uma vez só
    [campaign] = wa.client.get(f"{base}/campaigns", headers=wa.who(wa.carol)).json()
    assert (campaign["status"], campaign["sent"], campaign["pending"]) == ("done", 1, 0)


def test_team_sends_appointment_confirmation(wa: Clinic) -> None:
    provision(wa)
    team = setup_team(wa)
    person = wa.post("/clients", {"full_name": "Joana Sem Autorização", "phone": "(11) 97777-6666"}, wa.dani)
    start = datetime.now(UTC).replace(second=0, microsecond=0) + timedelta(days=2)
    appointment = uuid4()
    with wa.platform.owner.begin() as connection:
        connection.execute(text("""INSERT INTO clinic_manager.appointments (id, tenant_id, kind, status, professional_id,
                procedure_id, client_id, starts_at, ends_at, price_cents, label, source, request_id, request_digest)
            VALUES (:id, :tenant, 'appointment', 'scheduled', :pro, :proc, :client, :start, :end, 100, 'Limpeza',
                    'manual', :request, repeat('a', 64))"""), {"id": appointment, "tenant": wa.tenant,
            "pro": team["professional"]["id"], "proc": team["procedure"]["id"], "client": person["id"],
            "start": start, "end": start + timedelta(hours=1), "request": uuid4()})
    path = f"{wa.path()}/whatsapp/appointments/{appointment}/confirmation"
    wa.client.put(f"{wa.path()}/settings/contact", headers=wa.who(wa.carol), json={}).raise_for_status()
    assert "Como chegar" not in wa.client.get(path, headers=wa.who(wa.dani)).json()["text"]
    wa.client.put(f"{wa.path()}/settings/contact", headers=wa.who(wa.carol),
                  json={"maps_url": "https://maps.app.goo.gl/xyz"}).raise_for_status()

    draft = wa.client.get(path, headers=wa.who(wa.dani)).json()
    assert "🗺️ Como chegar: https://maps.app.goo.gl/xyz" in draft["text"] and "📍" not in draft["text"]
    assert draft["connected"] and draft["phone"] == "5511977776666" and not draft["whatsapp_opt_in"]
    assert "Joana" in draft["text"] and "Limpeza" in draft["text"] and "✅" in draft["text"]
    assert start.astimezone(CLINIC_TZ).strftime("%H:%M") in draft["text"] and draft["sent_at"] is None

    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    state = wa.client.app.state
    original = state.settings, state.http
    state.settings = state.settings.model_copy(update={"whatsapp_service_url": "http://whatsapp"})
    state.http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        body = {"text": "Olá, Joana! 😊 Confirma amanhã?", "request_id": str(uuid4())}
        answer = wa.client.post(path, headers=wa.who(wa.dani), json=body)
        assert answer.status_code == 200, answer.text
        assert answer.json()["sent_at"] is not None
        assert sent[-1]["message"] == body["text"]
        # Mesmo pedido repetido não duplica o registro na conversa.
        assert wa.client.post(path, headers=wa.who(wa.dani), json=body).status_code == 200
    finally:
        state.settings, state.http = original
    with wa.platform.owner.begin() as connection:
        contact = connection.execute(text("""SELECT mode, mode_reason, client_id FROM clinic_manager.wa_contacts
            WHERE tenant_id = :tenant AND phone = '5511977776666'"""), {"tenant": wa.tenant}).mappings().one()
        messages = connection.scalar(text("""SELECT count(*) FROM clinic_manager.wa_messages WHERE tenant_id = :tenant
            AND phone = '5511977776666' AND author = 'equipe'"""), {"tenant": wa.tenant})
        status, reminded = connection.execute(text("""SELECT status, reminded_at FROM clinic_manager.appointments
            WHERE id = :id"""), {"id": appointment}).one()
    # A equipe confirma à mão: a conversa fica com a equipe e o atendimento continua agendado.
    assert contact["mode"] == "human" and contact["mode_reason"] == "Confirmação enviada pela equipe"
    assert str(contact["client_id"]) == person["id"] and messages == 1
    assert status == "scheduled" and reminded is not None

    with wa.platform.owner.begin() as connection:
        connection.execute(text("UPDATE clinic_manager.appointments SET status = 'confirmed' WHERE id = :id"),
                           {"id": appointment})
    state.settings = state.settings.model_copy(update={"whatsapp_service_url": "http://whatsapp"})
    state.http = httpx.Client(transport=httpx.MockTransport(handler))
    try:  # atendimento já confirmado não recebe a mensagem
        assert wa.client.post(path, headers=wa.who(wa.dani), json={"text": "oi", "request_id": str(uuid4())}).status_code == 409
    finally:
        state.settings, state.http = original


def test_admin_saves_clinic_contact_for_messages_and_bot(wa: Clinic) -> None:
    route = f"{wa.path()}/settings/contact"
    body = {"address": "Av. Brasil, 500 - Sala 3", "maps_url": "https://www.google.com/maps/place/Clinica",
            "phone": "(11) 3333-4444", "instagram": "https://www.instagram.com/clinica.bela/", "website": "clinicabela.com.br",
            "email": "Contato@ClinicaBela.com.br", "directions": "Estacionamento conveniado em frente."}
    # Só o administrador da clínica altera; a recepção vê os dados no cadastro geral.
    assert wa.client.put(route, headers=wa.who(wa.dani), json=body).status_code == 403
    saved = wa.client.put(route, headers=wa.who(wa.carol), json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["instagram"] == "@clinica.bela" and saved.json()["website"] == "https://clinicabela.com.br"
    assert saved.json()["email"] == "contato@clinicabela.com.br"
    overview = wa.client.get(wa.path(), headers=wa.who(wa.dani)).json()
    assert overview["contact"]["maps_url"] == body["maps_url"]
    assert overview["settings"]["slot_step_minutes"] == 15  # configurações da agenda intactas
    for wrong in ({"maps_url": "https://evil.example/maps"}, {"maps_url": "http://maps.app.goo.gl/x"},
                  {"instagram": "@@ bad"}, {"email": "x"}):
        assert wa.client.put(route, headers=wa.who(wa.carol), json=wrong).status_code == 422

    with wa.platform.owner.begin() as connection:
        info = ClinicRepository(connection, wa.tenant, None).contact()
    prompt = system_prompt("Clínica", {"greeting": "", "knowledge": ""}, {"name": "Ana"}, None, datetime.now(UTC),
                           info=info)
    assert "DADOS DA CLÍNICA" in prompt and "https://www.google.com/maps/place/Clinica" in prompt
    assert "@clinica.bela" in prompt and "Estacionamento conveniado" in prompt
    assert "Link do Google Maps:" not in system_prompt("Clínica", {"greeting": "", "knowledge": ""}, {"name": "Ana"}, None,
                                                   datetime.now(UTC))
