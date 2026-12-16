"""Atendente do Barber Manager com PostgreSQL real: fila, IA simulada, agenda, equipe e isolamento."""

import base64
import json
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
from sqlalchemy.exc import DBAPIError
from test_postgres import Platform

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.agenda_models import AGENDA_TZ
from app.modules.barber_bot.engine import Engine
from app.modules.barber_bot.engine import Settings as BotSettings
from app.modules.barber_bot.llm import (
    Completion,
    LLMUnavailable,
    ToolCall,
    TranscriptionUnavailable,
)
from app.modules.barber_bot.store import BotStore
from app.modules.barber_bot.worker import BotWorker
from app.modules.bot_channel import contact_key, seal
from app.settings import Settings

postgres_platform = test_postgres.platform
MASTER_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
KEY = bytes(range(32))
PHONE = "5519988887777"
API_KEY = "wp_TESTKEY" + "k" * 30


@dataclass
class ScriptedLLM:
    """IA simulada: cada turno é uma lista de passos (função que recebe o histórico e responde)."""

    steps: list[Callable[[list[dict]], Completion]] = field(default_factory=list)
    seen: list[list[dict]] = field(default_factory=list)
    tool_results: list[dict] = field(default_factory=list)

    def complete(self, messages: list[dict], tools: list[dict]) -> Completion:
        self.seen.append(messages)
        for message in messages:
            if message.get("role") == "tool" and message not in self.tool_results:
                self.tool_results.append(message)
        if not self.steps:
            raise AssertionError("A IA simulada recebeu uma chamada inesperada.")
        return self.steps.pop(0)(messages)


def call(name: str, **arguments) -> Callable[[list[dict]], Completion]:
    identifier = f"call_{uuid4().hex[:8]}"
    raw = {"role": "assistant", "content": None, "tool_calls": [
        {"id": identifier, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}
    return lambda _messages: Completion("", [ToolCall(identifier, name, arguments)], raw)


def say(content: str) -> Callable[[list[dict]], Completion]:
    return lambda _messages: Completion(content, [], {"role": "assistant", "content": content})


def fail(_messages: list[dict]) -> Completion:
    raise LLMUnavailable("HTTP_500")


@dataclass
class FakeTranscriber:
    """Transcrição simulada: devolve os textos em ordem; uma exceção na lista é levantada."""

    results: list = field(default_factory=list)
    heard: list[tuple[bytes, str]] = field(default_factory=list)

    def transcribe(self, audio: bytes, mimetype: str) -> str:
        self.heard.append((audio, mimetype))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@dataclass
class Bot:
    platform: Platform
    engine: Engine
    llm: ScriptedLLM
    sent: list[dict]
    tomorrow: str
    transcriber: FakeTranscriber
    media: list[dict]
    counter: int = 0

    @property
    def tenant(self) -> UUID:
        return self.platform.tenant_a

    def receive(self, message: str, phone: str = PHONE, media: dict | None = None) -> str:
        """Simula o webhook gravando o evento e roda o processamento do cliente."""
        self.counter += 1
        event_id = f"evt-{uuid4().hex[:12]}"
        data = {"phone": phone, "message": message, "message_id": f"m-{self.counter}"}
        if media:
            data["media"] = media
        body = json.dumps({"id": event_id, "type": "message.received", "data": data}).encode()
        contact = contact_key(KEY, self.tenant, phone)
        with self.platform.database.engine.begin() as connection:
            assert connection.scalar(text(
                "SELECT futuranext.record_bot_event(:t, 'barbearia', :e, 'message.received', :p, :c)"),
                {"t": self.tenant, "e": event_id, "p": seal(KEY, body, self.tenant, "barbearia", "event"),
                 "c": contact})
        return self.engine.process(self.tenant, contact)

    def tool_result(self, name_hint: str) -> dict:
        for message in reversed(self.llm.tool_results):
            data = json.loads(message["content"])
            if name_hint in json.dumps(data, ensure_ascii=False):
                return data
        raise AssertionError(f"Resultado com {name_hint!r} não encontrado.")


def cleanup(platform: Platform) -> None:
    with platform.owner.begin() as connection:
        for table in ("bot_notifications", "bot_bookings", "bot_messages", "bot_contacts", "bot_preferences",
                      "bot_inbound_events", "agenda_client_blocks", "agenda_client_policy"):
            connection.execute(text(f"DELETE FROM futuranext.{table} WHERE tenant_id = :t"),
                               {"t": platform.tenant_a})
        connection.execute(text("DELETE FROM futuranext.agenda_slots WHERE tenant_id = :t"),
                           {"t": platform.tenant_a})
        connection.execute(text("DELETE FROM futuranext.bot_channels WHERE tenant_id = :t"),
                           {"t": platform.tenant_a})


@pytest.fixture
def bot(postgres_platform: Platform) -> Iterator[Bot]:
    platform = postgres_platform
    cleanup(platform)
    tenant = platform.tenant_a
    with platform.owner.begin() as connection:
        connection.execute(text("""
            INSERT INTO futuranext.bot_channels (tenant_id, tool_slug, instance_id, webhook_secret, api_key)
            VALUES (:t, 'barbearia', :i, :w, :k)
        """), {"t": tenant, "i": uuid4(), "w": seal(KEY, b"whsec_x" * 5, tenant, "barbearia", "webhook"),
               "k": seal(KEY, API_KEY.encode(), tenant, "barbearia", "api_key")})
        professional = connection.scalar(text("""
            INSERT INTO futuranext.agenda_professionals (tenant_id, tool_slug, name)
            VALUES (:t, 'barbearia', :n) RETURNING id"""), {"t": tenant, "n": f"Pedro {uuid4().hex[:4]}"})
        for weekday in range(7):
            connection.execute(text("""
                INSERT INTO futuranext.agenda_hours (tenant_id, tool_slug, professional_id, weekday,
                    opens_at, closes_at) VALUES (:t, 'barbearia', :p, :d, '09:00', '18:00')
            """), {"t": tenant, "p": professional, "d": weekday})
        connection.execute(text("UPDATE futuranext.agenda_services SET active = false WHERE tenant_id = :t"),
                           {"t": tenant})
        connection.execute(text("""
            INSERT INTO futuranext.agenda_services (tenant_id, tool_slug, name, duration_minutes, price_cents)
            VALUES (:t, 'barbearia', 'AA Corte', 30, 4500), (:t, 'barbearia', 'AB Barba', 30, 3500)
        """), {"t": tenant})
        connection.execute(text("""
            INSERT INTO futuranext.agenda_conversation (tenant_id, tool_slug, greeting, confirmation,
                cancellation, handoff, faq, minimum_notice_minutes, booking_horizon_days,
                cancellation_notice_minutes)
            VALUES (:t, 'barbearia', '', '', '', '', '', 0, 30, 60)
            ON CONFLICT (tenant_id, tool_slug) DO UPDATE SET minimum_notice_minutes = 0,
                booking_horizon_days = 30, cancellation_notice_minutes = 60
        """), {"t": tenant})
    sent: list[dict] = []
    media: list[dict] = []

    def whatsapp(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        if request.url.path == "/api/v1/inbound-media":
            media.append(dict(request.url.params))
            return httpx.Response(200, json={"base64": base64.b64encode(b"OggS-audio").decode(),
                                             "mimetype": "audio/ogg; codecs=opus", "seconds": 5})
        sent.append(json.loads(request.content))
        return httpx.Response(202, json={"id": str(uuid4())})

    llm = ScriptedLLM()
    transcriber = FakeTranscriber()
    http = httpx.Client(transport=httpx.MockTransport(whatsapp))
    engine = Engine(platform.database, llm, http, BotSettings(KEY, "http://whatsapp.test", 100),
                    transcriber=transcriber)
    tomorrow = (datetime.now(AGENDA_TZ) + timedelta(days=1)).date().isoformat()
    yield Bot(platform, engine, llm, sent, tomorrow, transcriber, media)
    cleanup(platform)


def messages(bot: Bot) -> list[tuple[str, str]]:
    with bot.platform.owner.begin() as connection:
        rows = connection.execute(text(
            "SELECT author, body FROM futuranext.bot_messages WHERE tenant_id = :t ORDER BY id"),
            {"t": bot.tenant}).all()
    return [(row.author, row.body) for row in rows]


def slots(bot: Bot) -> list:
    with bot.platform.owner.begin() as connection:
        return connection.execute(text("""
            SELECT slot.status, slot.label, slot.starts_at, booking.phone FROM futuranext.agenda_slots slot
            JOIN futuranext.bot_bookings booking ON booking.slot_id = slot.id
            WHERE slot.tenant_id = :t ORDER BY slot.starts_at"""), {"t": bot.tenant}).all()


def test_booking_needs_a_later_yes_and_cancelling_asks_the_d5_question(bot: Bot) -> None:
    day = bot.tomorrow
    # Turno 1: consulta, tenta agendar sem nome, salva o nome, prepara e tenta confirmar no mesmo turno.
    bot.llm.steps = [
        call("consultar_disponibilidade", servicos=["S1", "S2"], data=day, a_partir_de="10:00", ate="11:00"),
        call("preparar_agendamento", servicos=["S1", "S2"], barbeiro="B1", data=day, horario="10:00"),
        call("salvar_nome_cliente", nome="João"),
        call("preparar_agendamento", servicos=["S1", "S2"], barbeiro="B1", data=day, horario="10:00"),
        call("confirmar_acao"),
        say("João, confere: corte e barba amanhã às 10:00 com o Pedro, R$ 80,00. Posso confirmar?"),
    ]
    assert bot.receive("Oi, quero corte e barba amanhã às 10h") == "replied"
    results = [json.loads(item["content"]) for item in bot.llm.tool_results]
    assert results[0]["opcoes"][0]["horarios"][0] == "10:00"
    assert results[0]["duracao_total"] == "1h" and results[0]["valor_total"] == "R$ 80,00"
    assert "nome" in results[1]["erro"]
    assert results[3]["pendente"] and results[3]["resumo"]["valor"] == "R$ 80,00"
    assert "espere o cliente responder" in results[4]["erro"]
    assert slots(bot) == []
    assert bot.sent[-1]["phone"] == PHONE and "Posso confirmar" in bot.sent[-1]["message"]
    # Início de conversa: as instruções pedem a saudação; o histórico enviado começa pelo cliente.
    first = bot.llm.seen[0]
    assert "Início de conversa" in first[0]["content"] and first[1]["role"] == "user"

    # Turno 2: "sim" confirma e grava os dois serviços em sequência.
    bot.llm.steps = [call("confirmar_acao"), say("Agendado! Até amanhã.")]
    assert bot.receive("sim") == "replied"
    booked = slots(bot)
    assert [row.status for row in booked] == ["scheduled", "scheduled"]
    assert booked[0].label == "João · WhatsApp" and booked[0].phone == PHONE
    assert booked[1].starts_at - booked[0].starts_at == timedelta(minutes=30)
    assert "Ação pendente: nenhuma" not in bot.llm.seen[-2][0]["content"]  # havia ação pendente

    # O mesmo horário não aparece mais como livre.
    bot.llm.steps = [call("consultar_disponibilidade", servicos=["S1"], data=day, a_partir_de="10:00",
                          ate="10:30"), say("Às 10h não tenho mais vaga.")]
    bot.receive("tem horário às 10h?")
    assert bot.tool_result("duracao_total")["opcoes"] == [] or \
        "10:00" not in bot.tool_result("duracao_total")["opcoes"][0]["horarios"]

    # Turno: cancelar → pergunta D5 → "sim" cancela.
    bot.llm.steps = [call("consultar_agendamentos"), call("preparar_cancelamento", agendamento="A1"),
                     lambda messages: Completion(json.loads(messages[-1]["content"])["mensagem_confirmacao"])]
    bot.receive("Cancelar")
    question = bot.sent[-1]["message"]
    assert question.startswith("Deseja cancelar o atendimento com o barbeiro Pedro")
    assert "Responda sim para confirmar" in question
    assert [row.status for row in slots(bot)] == ["scheduled", "scheduled"]
    bot.llm.steps = [call("confirmar_acao"), say("Cancelado.")]
    bot.receive("sim")
    assert [row.status for row in slots(bot)] == ["cancelled", "cancelled"]

    authors = [author for author, _ in messages(bot)]
    assert authors == ["cliente", "bot"] * 5
    with bot.platform.owner.begin() as connection:
        contact = connection.execute(text(
            "SELECT name, turns, state FROM futuranext.bot_contacts WHERE tenant_id = :t"),
            {"t": bot.tenant}).one()
    assert contact.name == "João" and contact.turns == 5 and "pendente" not in contact.state


def test_transfer_stops_the_bot_until_the_team_returns_it(bot: Bot) -> None:
    bot.llm.steps = [call("transferir_atendimento_humano", motivo="Reclamação"),
                     say("Vou chamar alguém da equipe para continuar com você.")]
    assert bot.receive("Quero reclamar do atendimento") == "transferred"
    assert bot.receive("Alô?") == "human_mode"  # sem chamada à IA nem resposta
    assert len(bot.sent) == 1
    assert messages(bot)[-1] == ("cliente", "Alô?")

    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_contacts SET mode = 'bot' WHERE tenant_id = :t"),
                           {"t": bot.tenant})
    bot.llm.steps = [say("Oi de novo!")]
    assert bot.receive("Oi") == "replied"


def test_ai_outage_retries_then_hands_over_to_the_team(bot: Bot) -> None:
    bot.llm.steps = [fail]
    assert bot.receive("Oi") == "llm_retry"
    contact = contact_key(KEY, bot.tenant, PHONE)
    with bot.platform.owner.begin() as connection:
        connection.execute(text(
            "UPDATE futuranext.bot_inbound_events SET locked_until = now() - interval '1 second' "
            "WHERE tenant_id = :t"), {"t": bot.tenant})
    bot.llm.steps = [fail]
    assert bot.engine.process(bot.tenant, contact) == "llm_retry"
    with bot.platform.owner.begin() as connection:
        connection.execute(text(
            "UPDATE futuranext.bot_inbound_events SET locked_until = NULL WHERE tenant_id = :t"),
            {"t": bot.tenant})
    bot.llm.steps = [fail]
    assert bot.engine.process(bot.tenant, contact) == "transferred"
    assert "instabilidade" in bot.sent[-1]["message"]
    # A mensagem do cliente foi gravada uma única vez apesar das tentativas.
    assert [author for author, _ in messages(bot)] == ["cliente", "bot"]

    # Devolvida ao assistente, a IA não vê o aviso de falha como se fosse fala dela (senão o repete).
    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_contacts SET mode = 'bot' WHERE tenant_id = :t"),
                           {"t": bot.tenant})
    bot.llm.steps = [say("Olá! Como posso ajudar?")]
    assert bot.receive("Oi de novo") == "replied"
    history = bot.llm.seen[-1][1:]
    assert [m["role"] for m in history] == ["user"]
    assert "instabilidade" not in json.dumps(history, ensure_ascii=False)


def test_opt_out_disabled_bot_and_stale_messages_get_no_reply(bot: Bot) -> None:
    assert bot.receive("SAIR") == "opt_out"
    with bot.platform.owner.begin() as connection:
        connection.execute(text(
            "INSERT INTO futuranext.bot_preferences (tenant_id, tool_slug, enabled) VALUES (:t, 'barbearia', false)"),
            {"t": bot.tenant})
    assert bot.receive("Oi") == "bot_disabled"
    assert bot.sent == []


def test_bot_context_is_limited_to_its_company_and_cannot_edit_catalog(bot: Bot) -> None:
    platform = bot.platform
    with platform.database.bot_session(platform.tenant_a, "barbearia") as connection:
        store = BotStore(connection, platform.tenant_a)
        assert store.profile()["flow"]["etapa_inicial"]
        assert store.catalog()["services"]
        with pytest.raises(DBAPIError, match="row-level security"), connection.begin_nested():
            connection.execute(text("UPDATE futuranext.agenda_services SET price_cents = 1 "
                                    "WHERE tenant_id = :t"), {"t": platform.tenant_a})
    # Outra empresa (sem canal do bot) não aparece nem com o contexto do bot.
    with platform.database.bot_session(platform.tenant_b, "barbearia") as connection:
        store = BotStore(connection, platform.tenant_b)
        assert store.profile() is None and store.catalog()["services"] == []
    # O contexto do bot não serve para ler a empresa A a partir da empresa B.
    with platform.database.bot_session(platform.tenant_b, "barbearia") as connection:
        assert connection.scalar(text("SELECT count(*) FROM futuranext.agenda_services WHERE tenant_id = :t"),
                                 {"t": platform.tenant_a}) == 0
    # Um usuário logado não ganha o contexto do bot.
    with platform.database.session(platform.alice, "aal2", platform.tenant_a) as connection:
        connection.execute(text("SELECT set_config('fn.bot', 'barbearia', true)"))
        assert not connection.scalar(text("SELECT futuranext.bot_scope(:t, 'barbearia')"),
                                     {"t": platform.tenant_a})


def test_worker_dispatches_pending_contacts(bot: Bot) -> None:
    bot.llm.steps = [say("Olá!")]
    worker = BotWorker(bot.engine, threads=1)
    event_id = "evt-worker"
    body = json.dumps({"id": event_id, "type": "message.received",
                       "data": {"phone": PHONE, "message": "Oi"}}).encode()
    with bot.platform.database.engine.begin() as connection:
        connection.execute(text(
            "SELECT futuranext.record_bot_event(:t, 'barbearia', :e, 'message.received', :p, :c)"),
            {"t": bot.tenant, "e": event_id, "p": seal(KEY, body, bot.tenant, "barbearia", "event"),
             "c": contact_key(KEY, bot.tenant, PHONE)})
    assert worker.tick() == 1
    worker.pool.shutdown(wait=True)
    # Conversa nova: a saudação configurada abre a resposta (o "Olá!" da IA não se repete).
    assert bot.sent[-1]["message"].startswith("Olá! Aqui é o Assistente Empresa A.")
    assert "\n\nOlá!" not in bot.sent[-1]["message"]
    assert worker.pending() == []


@dataclass
class Team:
    client: TestClient
    platform: Platform
    sent: list[dict]

    def path(self, suffix: str = "") -> str:
        return f"/api/v1/tenants/{self.platform.tenant_a}/tools/barbearia/attendance{suffix}"


@pytest.fixture
def team(bot: Bot) -> Iterator[Team]:
    platform = bot.platform
    app = create_app(Settings(
        _env_file=None, fiscal_master_key=MASTER_KEY, whatsapp_service_url="http://whatsapp.test",
        whatsapp_service_token="t" * 40,
    ))
    people = {str(platform.alice): platform.alice, str(platform.bob): platform.bob}

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        app.state.http = bot.engine.http
        yield Team(client, platform, bot.sent)


def test_team_follows_takes_over_replies_and_returns_to_the_bot(bot: Bot, team: Team) -> None:
    bot.llm.steps = [say("Olá! Como posso ajudar?")]
    bot.receive("Oi")
    alice = {"X-Test-Actor": str(team.platform.alice)}
    bob = {"X-Test-Actor": str(team.platform.bob)}

    assert team.client.get(team.path(), headers=bob).status_code == 404
    overview = team.client.get(team.path(), headers=alice).json()
    assert overview["enabled"] and overview["channel_active"] and overview["can_manage"]
    assert overview["conversations"][0]["phone"] == PHONE
    assert overview["conversations"][0]["last_author"] == "bot"

    reply = team.client.post(team.path(f"/conversations/{PHONE}/messages"), headers=alice,
                             json={"text": "Aqui é o Pedro, tudo certo?", "request_id": str(uuid4())})
    assert reply.status_code == 200, reply.text
    detail = reply.json()
    assert detail["conversation"]["mode"] == "human"
    assert detail["messages"][-1] == {**detail["messages"][-1], "author": "equipe",
                                      "body": "Aqui é o Pedro, tudo certo?"}
    assert team.sent[-1]["message"] == "Aqui é o Pedro, tudo certo?"
    assert team.sent[-1]["idempotency_key"].startswith("team:")

    assert bot.receive("Valeu!") == "human_mode"
    back = team.client.post(team.path(f"/conversations/{PHONE}/mode"), headers=alice, json={"mode": "bot"})
    assert back.json()["conversation"]["mode"] == "bot"

    off = team.client.put(team.path("/settings"), headers=alice, json={"enabled": False})
    assert off.status_code == 200 and team.client.get(team.path(), headers=alice).json()["enabled"] is False
    assert team.client.get(team.path("/conversations/5511000000000"), headers=alice).status_code == 404


def test_webhook_records_the_contact_key(postgres_platform: Platform) -> None:
    """O webhook real grava o HMAC do telefone (sem o número em claro) para ordenar por cliente."""
    from test_barber_whatsapp_postgres import FakeWhatsApp, signed

    platform = postgres_platform
    cleanup(platform)
    app = create_app(Settings(_env_file=None, fiscal_master_key=MASTER_KEY,
                              public_api_url="https://api.example.test"))
    app.dependency_overrides[authenticate] = lambda: Identity(platform.alice, None, "aal2", "synthetic")
    app.dependency_overrides[get_database] = lambda: platform.database
    fake = FakeWhatsApp(state="connected")
    try:
        with TestClient(app) as client:
            app.state.whatsapp = fake
            path = f"/api/v1/tenants/{platform.tenant_a}/tools/barbearia/whatsapp"
            assert client.get(path).json()["integration"]["status"] == "active"
            body = json.dumps({"id": "e1", "type": "message.received",
                               "data": {"phone": PHONE, "message": "Oi"}}).encode()
            response = client.post(f"/api/v1/integrations/barber/whatsapp/{platform.tenant_a}", content=body,
                                   headers=signed(fake.secret, body, "e1"))
            assert response.status_code == 200, response.text
        with platform.owner.begin() as connection:
            stored = connection.scalar(text(
                "SELECT contact FROM futuranext.bot_inbound_events WHERE tenant_id = :t"), {"t": platform.tenant_a})
        assert stored == contact_key(KEY, platform.tenant_a, PHONE) and PHONE not in stored
    finally:
        cleanup(platform)


def test_prompt_carries_calendar_catalog_and_flow(bot: Bot) -> None:
    bot.llm.steps = [say("Oi!")]
    bot.receive("Oi")
    prompt = bot.llm.seen[-1][0]["content"]
    assert "(hoje)" in prompt and "(amanhã)" in prompt
    assert "S1: AA Corte — 30 min, R$ 45,00" in prompt
    assert "[cancelar] Cancelar" in prompt and "{{" not in prompt.split("REGRAS FIXAS")[0].split("ROTEIRO")[0]


def test_reminder_goes_once_before_the_appointment(bot: Bot) -> None:
    bot.llm.steps = [say("Olá!")]
    bot.receive("Oi")  # cria o contato
    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_contacts SET name = 'Ana' WHERE tenant_id = :t"),
                           {"t": bot.tenant})
        professional, service = connection.execute(text("""
            SELECT (SELECT id FROM futuranext.agenda_professionals WHERE tenant_id = :t AND active LIMIT 1),
                   (SELECT id FROM futuranext.agenda_services WHERE tenant_id = :t AND name = 'AA Corte' AND active)"""),
            {"t": bot.tenant}).one()

        def booking(minutes_ahead: int, booked_minutes_ago: int) -> UUID:
            slot = connection.scalar(text("""
                INSERT INTO futuranext.agenda_slots (tenant_id, tool_slug, professional_id, service_id,
                    service_price_cents, request_id, request_digest, kind, status, starts_at, ends_at, label)
                VALUES (:t, 'barbearia', :p, :s, 4500, gen_random_uuid(), repeat('b', 64), 'appointment',
                    'scheduled', now() + make_interval(mins => :m), now() + make_interval(mins => :m + 30),
                    'Ana · WhatsApp') RETURNING id"""), {"t": bot.tenant, "p": professional, "s": service,
                                                         "m": minutes_ahead})
            booking_id = uuid4()
            connection.execute(text("""
                INSERT INTO futuranext.bot_bookings (slot_id, tenant_id, tool_slug, phone, booking_id, position,
                    created_at) VALUES (:slot, :t, 'barbearia', :phone, :b, 0, now() - make_interval(mins => :ago))
            """), {"slot": slot, "t": bot.tenant, "phone": PHONE, "b": booking_id, "ago": booked_minutes_ago})
            return booking_id

        booking(50, 180)    # dentro da próxima hora, marcado há 3 h: lembra
        booking(15, 5)      # marcado agora há pouco para daqui a 15 min: não lembra
        booking(180, 600)   # daqui a 3 h: ainda não
    assert bot.engine.notify(bot.tenant) == {"lembrete": 1, "resgate": 0, "retomada": 0}
    reminder = bot.sent[-1]["message"]
    assert reminder.startswith("Olá, Ana! Passando para lembrar do seu horário hoje às")
    assert "AA Corte" in reminder and "*" not in reminder
    assert bot.sent[-1]["idempotency_key"].startswith("lembrete:")
    assert bot.engine.notify(bot.tenant) == {"lembrete": 0, "resgate": 0, "retomada": 0}
    assert messages(bot)[-1] == ("bot", reminder)


def test_abandoned_booking_gets_a_single_rescue_and_yes_confirms(bot: Bot) -> None:
    day = bot.tomorrow
    bot.llm.steps = [
        call("salvar_nome_cliente", nome="Caio"),
        call("preparar_agendamento", servicos=["S1"], barbeiro="B1", data=day, horario="15:00"),
        say("Confere: corte amanhã às 15:00. Posso confirmar?"),
    ]
    bot.receive("Quero cortar amanhã às 15h")
    # Ainda dentro do prazo: nada a resgatar.
    assert bot.engine.notify(bot.tenant)["resgate"] == 0
    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_contacts SET last_inbound_at = now() - interval '40 minutes' "
                                "WHERE tenant_id = :t"), {"t": bot.tenant})
    assert bot.engine.notify(bot.tenant) == {"lembrete": 0, "resgate": 1, "retomada": 0}
    rescue = bot.sent[-1]["message"]
    assert rescue.startswith("Olá, Caio! Você estava agendando AA Corte com Pedro")
    assert "às 15:00" in rescue and "responder sim" in rescue
    assert bot.engine.notify(bot.tenant)["resgate"] == 0  # apenas uma tentativa

    # O "sim" do cliente confirma direto a ação mantida pendente pelo resgate.
    bot.llm.steps = [call("confirmar_acao"), say("Agendado!")]
    bot.receive("sim")
    assert [row.status for row in slots(bot)] == ["scheduled"]
    with bot.platform.owner.begin() as connection:
        status = connection.scalar(text("SELECT status FROM futuranext.bot_notifications WHERE tenant_id = :t"),
                                   {"t": bot.tenant})
    assert status == "sent"


def test_rescue_is_skipped_when_the_chosen_time_is_too_close(bot: Bot) -> None:
    bot.llm.steps = [call("salvar_nome_cliente", nome="Rui"), say("Qual horário?")]
    bot.receive("Oi")
    with bot.platform.owner.begin() as connection:
        connection.execute(text("""
            UPDATE futuranext.bot_contacts SET last_inbound_at = now() - interval '40 minutes',
                state = jsonb_build_object('pendente', jsonb_build_object('tipo', 'agendar', 'id', 'p-1',
                    'evento', 1, 'inicio', (now() + interval '10 minutes')::text,
                    'expira', now()::text, 'resumo', '{}'::jsonb))
            WHERE tenant_id = :t"""), {"t": bot.tenant})
    sent = len(bot.sent)
    assert bot.engine.notify(bot.tenant)["resgate"] == 0
    assert len(bot.sent) == sent
    with bot.platform.owner.begin() as connection:
        row = connection.execute(text("""
            SELECT (SELECT status FROM futuranext.bot_notifications WHERE tenant_id = :t) AS status,
                   (SELECT state FROM futuranext.bot_contacts WHERE tenant_id = :t) AS state"""),
            {"t": bot.tenant}).one()
    assert row.status == "skipped" and "pendente" not in row.state


def idle(bot: Bot, minutes: int) -> None:
    """Recua no tempo a conversa inteira, como se o cliente estivesse calado há `minutes`."""
    with bot.platform.owner.begin() as connection:
        connection.execute(text(
            "UPDATE futuranext.bot_messages SET created_at = created_at - make_interval(mins => :m) "
            "WHERE tenant_id = :t"), {"t": bot.tenant, "m": minutes})
        connection.execute(text(
            "UPDATE futuranext.bot_contacts SET last_inbound_at = last_inbound_at - make_interval(mins => :m) "
            "WHERE tenant_id = :t"), {"t": bot.tenant, "m": minutes})


def test_stalled_conversation_gets_a_single_nudge(bot: Bot) -> None:
    bot.llm.steps = [call("salvar_nome_cliente", nome="Léo"),
                     say("Tem preferência por algum barbeiro? 💈")]
    bot.receive("Quero cortar amanhã")
    assert bot.engine.notify(bot.tenant)["retomada"] == 0  # ainda dentro dos 10 minutos
    idle(bot, 11)
    assert bot.engine.notify(bot.tenant) == {"lembrete": 0, "resgate": 0, "retomada": 1}
    nudge = bot.sent[-1]["message"]
    assert nudge.startswith("Olá, Léo! Ainda está por aí?")
    assert bot.sent[-1]["idempotency_key"].startswith("resgate:conversa:")
    assert messages(bot)[-1] == ("bot", nudge)
    idle(bot, 60)
    assert bot.engine.notify(bot.tenant)["retomada"] == 0  # uma chamada por pausa, sem insistir

    # O cliente responde, a conversa segue e para de novo: nova chamada única.
    bot.llm.steps = [say("Qual horário prefere?")]
    bot.receive("Com o Pedro")
    idle(bot, 11)
    assert bot.engine.notify(bot.tenant)["retomada"] == 1
    assert bot.engine.notify(bot.tenant)["retomada"] == 0


def test_no_nudge_after_goodbye_or_with_the_team(bot: Bot) -> None:
    bot.llm.steps = [say("Por nada! Até mais.")]
    bot.receive("Obrigado")
    idle(bot, 30)
    assert bot.engine.notify(bot.tenant)["retomada"] == 0  # o assistente não perguntou nada

    bot.llm.steps = [say("Posso ajudar em algo mais?")]
    bot.receive("Valeu")
    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_contacts SET mode = 'human' WHERE tenant_id = :t"),
                           {"t": bot.tenant})
    idle(bot, 30)
    assert bot.engine.notify(bot.tenant)["retomada"] == 0  # conversa com a equipe

    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_contacts SET mode = 'bot' WHERE tenant_id = :t"),
                           {"t": bot.tenant})
    assert bot.engine.notify(bot.tenant)["retomada"] == 1  # de volta ao assistente, a pausa é chamada


AUDIO = {"type": "audio", "seconds": 5, "mimetype": "audio/ogg; codecs=opus"}


def release(bot: Bot) -> None:
    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_inbound_events SET locked_until = NULL WHERE tenant_id = :t"),
                           {"t": bot.tenant})


def test_audio_is_transcribed_and_answered_in_text(bot: Bot) -> None:
    bot.transcriber.results = ["Quero cortar o cabelo amanhã às dez"]
    bot.llm.steps = [say("Claro! Para amanhã às 10h, qual serviço você quer?")]
    assert bot.receive("[Áudio recebido]", media=AUDIO) == "replied"
    assert bot.transcriber.heard == [(b"OggS-audio", "audio/ogg; codecs=opus")]
    with bot.platform.owner.begin() as connection:
        instance = connection.scalar(text(
            "SELECT instance_id FROM futuranext.bot_channels WHERE tenant_id = :t"), {"t": bot.tenant})
    assert bot.media == [{"instance_id": str(instance), "message_id": "m-1"}]
    assert messages(bot)[0] == ("cliente", "[Áudio] Quero cortar o cabelo amanhã às dez")
    # A IA recebe só a transcrição, sem a marca (com ela, tendia a dizer que não ouviu o áudio).
    assert bot.llm.seen[0][-1] == {"role": "user", "content": "Quero cortar o cabelo amanhã às dez"}
    assert "chegam já transcritos" in bot.llm.seen[0][0]["content"]
    # A resposta sai por texto.
    assert bot.sent[-1]["message"].endswith("Claro! Para amanhã às 10h, qual serviço você quer?")


def test_audio_outage_retries_then_asks_the_client_to_write(bot: Bot) -> None:
    contact = contact_key(KEY, bot.tenant, PHONE)
    bot.transcriber.results = [TranscriptionUnavailable("HTTP_500")]
    assert bot.receive("[Áudio recebido]", media=AUDIO) == "audio_retry"
    assert messages(bot) == []
    release(bot)
    bot.transcriber.results = [TranscriptionUnavailable("HTTP_500")]
    assert bot.engine.process(bot.tenant, contact) == "audio_retry"
    release(bot)
    bot.transcriber.results = [TranscriptionUnavailable("HTTP_500")]
    bot.llm.steps = [say("Não consegui ouvir seu áudio. Pode escrever, por favor?")]
    assert bot.engine.process(bot.tenant, contact) == "replied"
    assert messages(bot)[0][1].startswith("[Áudio não ouvido] (falha técnica")
    # Áudio longo demais não é baixado; imagem continua sem leitura.
    bot.llm.steps = [say("Pode resumir por escrito?")]
    assert bot.receive("[Áudio recebido]", media={**AUDIO, "seconds": 900}) == "replied"
    assert len(bot.transcriber.heard) == 3 and messages(bot)[-2][1].startswith("[Áudio não ouvido] (áudio longo demais")
    bot.llm.steps = [say("Não consigo ver imagens, pode escrever?")]
    assert bot.receive("[Mídia recebida; download não disponível no MVP]") == "replied"
    assert "imagem ou arquivo" in messages(bot)[-2][1]


def test_blocked_client_is_handed_to_the_team_without_the_bot(bot: Bot) -> None:
    other = "5519911112222"
    with bot.platform.owner.begin() as connection:
        connection.execute(text("""
            INSERT INTO futuranext.agenda_client_blocks (tenant_id, tool_slug, phone, reason)
            VALUES (:t, 'barbearia', :p, 'Faltou 4 vezes')"""), {"t": bot.tenant, "p": PHONE})
    # Sem passos na IA simulada: qualquer chamada à IA falharia o teste.
    assert bot.receive("Oi, quero marcar um corte") == "blocked"
    assert bot.sent[-1]["phone"] == PHONE and "equipe" in bot.sent[-1]["message"]
    with bot.platform.owner.begin() as connection:
        contact = connection.execute(text(
            "SELECT mode, mode_reason FROM futuranext.bot_contacts WHERE tenant_id = :t AND phone = :p"),
            {"t": bot.tenant, "p": PHONE}).one()
    assert (contact.mode, contact.mode_reason) == ("human", "Cliente bloqueado")
    # Próximas mensagens ficam com a equipe (sem nova resposta automática).
    total = len(bot.sent)
    assert bot.receive("Alô?") == "human_mode"
    assert len(bot.sent) == total
    assert [author for author, _ in messages(bot)] == ["cliente", "bot", "cliente"]
    # Outro cliente segue normal, e o agendamento feito pelo bot grava o telefone.
    day = bot.tomorrow
    bot.llm.steps = [call("salvar_nome_cliente", nome="Ana"),
                     call("preparar_agendamento", servicos=["S1"], barbeiro="B1", data=day, horario="11:00"),
                     say("Confirma corte amanhã às 11h?")]
    assert bot.receive("Quero corte amanhã 11h", phone=other) == "replied"
    bot.llm.steps = [call("confirmar_acao"), say("Agendado!")]
    assert bot.receive("sim", phone=other) == "replied"
    with bot.platform.owner.begin() as connection:
        phones = connection.scalars(text(
            "SELECT client_phone FROM futuranext.agenda_slots WHERE tenant_id = :t AND kind = 'appointment'"),
            {"t": bot.tenant}).all()
    assert phones == [other]
