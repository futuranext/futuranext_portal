"""Assistente de cadastros do chat de ajuda: áudio, imagem, propostas e confirmação (Barber e Clinic Manager)."""

import base64
import json
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.agenda_models import AGENDA_TZ
from app.repository import Repository
from app.settings import Settings

postgres_platform = test_postgres.platform


@dataclass
class AI:
    """OpenAI simulado: transcrição fixa e respostas do chat em sequência (podem ler o pedido)."""

    transcript: str = ""
    script: list[Callable[[dict], dict] | dict] = field(default_factory=list)
    chats: list[dict] = field(default_factory=list)
    transcriptions: list[httpx.Request] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.keys.append(request.headers["authorization"])
        if request.url.path.endswith("/audio/transcriptions"):
            self.transcriptions.append(request)
            return httpx.Response(200, json={"text": self.transcript, "usage": {"input_tokens": 50, "output_tokens": 20}})
        payload = json.loads(request.content)
        self.chats.append(payload)
        step = self.script.pop(0)
        message = step(payload) if callable(step) else step
        return httpx.Response(200, json={"model": payload["model"], "choices": [{"message": message}],
                                         "usage": {"prompt_tokens": 900, "completion_tokens": 60}})


def call(name: str, **arguments) -> dict:
    return {"content": None, "tool_calls": [{"id": f"c{uuid4().hex[:6]}", "type": "function",
                                             "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def say(content: str) -> dict:
    return {"content": content}


@dataclass
class Setup:
    client: TestClient
    platform: Platform
    tenant: UUID
    admin: UUID
    user: UUID
    ai: AI

    def who(self, subject: UUID) -> dict:
        return {"X-Test-Actor": str(subject)}

    def ask(self, tool: str, text_: str = "", subject: UUID | None = None, **attachments):
        messages = [{"role": "user", "content": text_}] if text_ else []
        return self.client.post(f"/api/v1/tenants/{self.tenant}/assistant/{tool}/interpret",
                                headers=self.who(subject or self.admin), json={"messages": messages, **attachments})

    def confirm(self, tool: str, proposal: dict, **changes):
        data = {item["name"]: item["value"] for item in proposal["fields"]} | changes
        response = self.client.post(f"/api/v1/tenants/{self.tenant}/assistant/{tool}/confirm", headers=self.who(self.admin),
                                    json={"proposal_id": proposal["id"], "action": proposal["action"], "data": data})
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture(scope="module")
def setup(postgres_platform: Platform) -> Iterator[Setup]:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        admin = add_auth_user(connection, email_for("eva6", platform.suffix))
        user = add_auth_user(connection, email_for("fabio6", platform.suffix))
    with platform.database.session(platform.admin, "aal2") as connection:
        repo = Repository(connection)
        tenant = repo.create_organization("Empresa Seis", f"e6-{platform.suffix}")["id"]
        products = {item["slug"]: item["id"] for item in repo.list_products()}
    for subject, name, role in ((admin, "eva6", "cliente_admin"), (user, "fabio6", "cliente_usuario")):
        confirm_membership(platform.database, platform.admin, subject, tenant, email_for(name, platform.suffix), role)
    with platform.database.session(platform.admin, "aal2", tenant) as connection:
        for slug in ("barbearia", "clinica"):
            assert Repository(connection).upsert_entitlement(tenant, products[slug], True, None, None)
    people = {str(admin): admin, str(user): user}
    settings = Settings(_env_file=None, fiscal_master_key=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
                        bot_openai_api_key="sk-barber-test", clinic_openai_api_key="sk-clinic-test",
                        bot_worker_enabled=False, clinic_worker_enabled=False)
    app = create_app(settings)
    ai = AI()

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        app.state.http = httpx.Client(transport=httpx.MockTransport(ai))
        yield Setup(client, platform, tenant, admin, user, ai)


def day_ahead(days: int = 3):
    return datetime.now(AGENDA_TZ).date() + timedelta(days=days)


def tool_result(payload: dict) -> list:
    return json.loads(payload["messages"][-1]["content"])


def test_only_admins_see_and_use_the_assistant(setup: Setup) -> None:
    status = setup.client.get(f"/api/v1/tenants/{setup.tenant}/assistant/barbearia", headers=setup.who(setup.user)).json()
    assert status == {"available": False, "admin": False}
    assert setup.client.get(f"/api/v1/tenants/{setup.tenant}/assistant/barbearia",
                            headers=setup.who(setup.admin)).json()["available"] is True
    assert setup.ask("barbearia", "Cadastre o barbeiro João", setup.user).status_code == 403
    assert setup.ask("cotacao", "oi").status_code == 422


def test_barber_audio_image_proposals_and_confirmation(setup: Setup) -> None:
    agenda = f"/api/v1/tenants/{setup.tenant}/tools/barbearia/agenda"
    # Texto: proposta de profissional; nada é gravado antes de confirmar.
    setup.ai.script = [call("propor_profissional", nome="João Navalha", comissao_servicos_pct=40), say("Preparei o cadastro.")]
    answer = setup.ask("barbearia", "Cadastre o barbeiro João Navalha com 40% de comissão").json()
    proposal = answer["proposals"][0]
    assert proposal["action"] == "professional" and proposal["fields"][0]["value"] == "João Navalha"
    assert setup.client.get(agenda, headers=setup.who(setup.admin)).json()["professionals"] == []
    assert setup.confirm("barbearia", proposal) == {"ok": True, "message": "Profissional João Navalha cadastrado."}
    professional = setup.client.get(agenda, headers=setup.who(setup.admin)).json()["professionals"][0]
    assert professional["commission_bp"] == 4000
    assert setup.ai.keys[-1] == "Bearer sk-barber-test"

    # Áudio: transcrito com a chave do Barber e transformado em proposta de serviço.
    setup.ai.transcript = "Cadastra o serviço corte degradê, quarenta minutos, quarenta e cinco reais"
    setup.ai.script = [call("propor_servico", nome="Corte degradê", duracao_minutos=40, preco_reais=45), say("Pronto.")]
    # Áudio de ~40 s (300 KB): acima do limite geral de 64 KB do corpo, aceito nesta rota.
    audio = {"mime": "audio/webm;codecs=opus", "data": base64.b64encode(b"\x1a\x45\xdf\xa3" + b"0" * 300_000).decode()}
    answer = setup.ask("barbearia", audio=audio).json()
    assert answer["transcript"].startswith("Cadastra o serviço")
    assert b'gpt-4o-mini-transcribe' in setup.ai.transcriptions[-1].content
    assert setup.ai.transcriptions[-1].headers["authorization"] == "Bearer sk-barber-test"
    service = answer["proposals"][0]
    assert {item["name"]: item["value"] for item in service["fields"]} == {
        "name": "Corte degradê", "duration_minutes": 40, "price": "45,00"}
    assert setup.confirm("barbearia", service)["ok"]
    service_id = setup.client.get(agenda, headers=setup.who(setup.admin)).json()["services"][0]["id"]

    # Produto com estoque inicial.
    setup.ai.script = [call("propor_produto", nome="Pomada modeladora", preco_reais=39.9, estoque_inicial=12), say("Ok.")]
    product = setup.ask("barbearia", "Produto pomada modeladora 39,90, 12 unidades").json()["proposals"][0]
    assert setup.confirm("barbearia", product)["ok"]
    offering = setup.client.get(agenda, headers=setup.who(setup.admin)).json()["offerings"][0]
    assert offering["price_cents"] == 3990 and offering["stock_quantity"] == 12

    # Imagem: agendamento com as mesmas regras da agenda (expediente, conflito, idempotência).
    day = day_ahead()
    setup.client.post(f"{agenda}/hours", headers=setup.who(setup.admin), json={
        "professional_id": professional["id"], "weekday": day.weekday(), "opens_at": "09:00", "closes_at": "18:00"})
    image = {"mime": "image/png", "data": base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()}
    setup.ai.script = [call("propor_agendamento", profissional_id=professional["id"], servico_id=service_id,
                            data=day.isoformat(), hora="10:00", cliente_nome="Pedro Lima",
                            cliente_telefone="(11) 97777-6666"), say("Confira o agendamento.")]
    booking = setup.ask("barbearia", "agenda esse cliente", image=image).json()["proposals"][0]
    sent = setup.ai.chats[-2]["messages"][-1]["content"]
    assert any(part.get("type") == "image_url" for part in sent) and sent[0]["text"] == "agenda esse cliente"
    assert setup.confirm("barbearia", booking)["message"].startswith("Agendado: Pedro Lima")
    assert setup.confirm("barbearia", booking)["ok"]  # repetir a confirmação não duplica
    slots = [slot for slot in setup.client.get(f"{agenda}?from={day}&to={day + timedelta(days=1)}",
                                               headers=setup.who(setup.admin)).json()["slots"] if slot["kind"] == "appointment"]
    assert len(slots) == 1 and slots[0]["client_phone"] == "5511977776666"
    clash = dict(booking, id=str(uuid4()))
    result = setup.confirm("barbearia", clash, client_name="Outro")
    assert result["ok"] is False and "sobrepõe" in result["message"]
    outside = setup.confirm("barbearia", dict(booking, id=str(uuid4())), time="20:00")
    assert outside["ok"] is False

    # Cancelamento: busca o agendamento do cliente e só então propõe.
    setup.ai.script = [call("buscar_agendamentos", cliente="pedro"),
                       lambda payload: call("propor_cancelamento", agendamento_id=tool_result(payload)[0]["id"]),
                       say("Confirme o cancelamento.")]
    cancel = setup.ask("barbearia", "Cancela o horário do Pedro").json()["proposals"][0]
    assert cancel["action"] == "cancel" and "Pedro Lima" in cancel["fields"][0]["options"][0][1]
    assert setup.confirm("barbearia", cancel) == {"ok": True, "message": "Agendamento cancelado."}
    setup.ai.script = [call("propor_cancelamento", agendamento_id=str(uuid4())), say("Não achei.")]
    assert setup.ask("barbearia", "cancela qualquer um").json()["proposals"] == []


def test_clinic_uses_its_key_records_usage_and_guards_health_data(setup: Setup) -> None:
    clinic = f"/api/v1/tenants/{setup.tenant}/clinic"
    setup.ai.script = [call("propor_profissional", nome="Dra. Bia Souza", especialidade="Biomedicina",
                            comissao_servicos_pct=30), say("Ok.")]
    pro = setup.ask("clinica", "Cadastre a Dra. Bia Souza, biomédica, 30%").json()["proposals"][0]
    assert setup.ai.keys[-1] == "Bearer sk-clinic-test"
    assert "SAÚDE" in setup.ai.chats[-1]["messages"][0]["content"]
    assert setup.confirm("clinica", pro)["ok"]
    setup.ai.script = [call("propor_servico", nome="Limpeza de pele", duracao_minutos=60, preco_reais=180,
                            categoria="Facial"), say("Ok.")]
    assert setup.confirm("clinica", setup.ask("clinica", "procedimento limpeza de pele").json()["proposals"][0])["ok"]
    setup.ai.script = [call("propor_cliente", nome="Ana Paula Reis", telefone="11966665555",
                            data_nascimento="1990-04-02"), say("Ok.")]
    person = setup.ask("clinica", "cliente Ana Paula").json()["proposals"][0]
    assert setup.confirm("clinica", person) == {"ok": True, "message": "Cliente Ana Paula Reis cadastrado."}
    bad = setup.confirm("clinica", dict(person, id=str(uuid4())), birth_date="2999-01-01")
    assert bad["ok"] is False

    model = setup.client.get(clinic, headers=setup.who(setup.admin)).json()
    professional, procedure = model["professionals"][0], model["procedures"][0]
    day = day_ahead(4)
    setup.client.put(f"{clinic}/procedures/{procedure['id']}", headers=setup.who(setup.admin), json={
        **{key: procedure[key] for key in ("name", "category", "duration_minutes", "price_cents")},
        "professional_ids": [professional["id"]]})
    setup.client.post(f"{clinic}/hours", headers=setup.who(setup.admin), json={
        "professional_id": professional["id"], "weekday": day.weekday(), "opens_at": "09:00", "closes_at": "17:00"})
    setup.ai.script = [call("buscar_clientes", texto="Ana Paula"),
                       lambda payload: call("propor_agendamento", profissional_id=professional["id"],
                                            servico_id=procedure["id"], data=day.isoformat(), hora="14:00",
                                            cliente_nome="Ana Paula", cliente_id=tool_result(payload)[0]["id"]),
                       say("Confira.")]
    booking = setup.ask("clinica", "agenda a Ana Paula").json()["proposals"][0]
    client_field = next(item for item in booking["fields"] if item["name"] == "client_id")
    assert client_field["value"] != "novo" and "já cadastrado" in client_field["options"][0][1]
    assert setup.confirm("clinica", booking)["ok"]
    # Cliente novo direto no agendamento.
    setup.ai.script = [call("propor_agendamento", profissional_id=professional["id"], servico_id=procedure["id"],
                            data=day.isoformat(), hora="15:00", cliente_nome="Lia Nova", cliente_telefone="11955554444"),
                       say("Ok.")]
    fresh = setup.ask("clinica", "agenda Lia Nova 15h").json()["proposals"][0]
    assert setup.confirm("clinica", fresh)["ok"]
    setup.ai.script = [call("buscar_agendamentos", cliente="Lia"),
                       lambda payload: call("propor_cancelamento", agendamento_id=tool_result(payload)[0]["id"],
                                            motivo="Viagem"), say("Ok.")]
    cancel = setup.ask("clinica", "cancela a Lia").json()["proposals"][0]
    assert setup.confirm("clinica", cancel)["ok"]
    with setup.platform.owner.begin() as connection:
        statuses = dict(connection.execute(text("""SELECT client.full_name, item.status FROM clinic_manager.appointments item
            JOIN clinic_manager.clients client ON client.id = item.client_id WHERE item.tenant_id = :tenant"""),
            {"tenant": setup.tenant}).all())
        usage = connection.scalar(text("""SELECT count(*) FROM clinic_manager.ai_usage
            WHERE tenant_id = :tenant AND assistant = 'portal'"""), {"tenant": setup.tenant})
    assert statuses == {"Ana Paula Reis": "scheduled", "Lia Nova": "cancelled"}
    assert usage >= 10
    # Formato de imagem não aceito e arquivo grande demais.
    assert setup.ask("clinica", image={"mime": "image/gif", "data": "R0lG"}).status_code == 415
    huge = {"mime": "image/png", "data": base64.b64encode(b"0" * (5 * 1024 * 1024 + 1)).decode()}
    setup.ai.script = []
    assert setup.ask("clinica", "veja", image=huge).status_code == 413


def test_large_bodies_only_on_upload_routes(setup: Setup) -> None:
    big = "A" * 200_000
    other = setup.client.post(f"/api/v1/tenants/{setup.tenant}/assistant/barbearia/confirm",
                              headers=setup.who(setup.admin),
                              json={"proposal_id": str(uuid4()), "action": "service", "data": {"name": big}})
    assert other.status_code == 413
    files = setup.client.post(f"/api/v1/tenants/{setup.tenant}/clinic/clients/{uuid4()}/files",
                              headers=setup.who(setup.admin),
                              json={"kind": "document", "title": "Termo", "content_type": "application/pdf", "data": big})
    assert files.status_code != 413
