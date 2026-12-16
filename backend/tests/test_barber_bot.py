"""Atendente do Barber Manager: regras puras (horários, textos, ferramentas liberadas, envio, IA)."""

import json
from datetime import UTC, date, datetime, time, timedelta

import httpx
import pytest

from app.modules.barber_bot.availability import Busy, Window, free_starts, spread
from app.modules.barber_bot.engine import Engine, clean, personal
from app.modules.barber_bot.llm import LLMUnavailable, OpenAIChat
from app.modules.barber_bot.sender import SendFailed, send_text, split_text
from app.modules.barber_bot.tools import capabilities_of, definitions, money, render

MONDAY = date(2026, 12, 14)
EARLY = datetime(2026, 12, 1, tzinfo=UTC)
LATE = datetime(2027, 1, 30, tzinfo=UTC)


def at(hour: int, minute: int = 0, day: date = MONDAY) -> datetime:
    # 14/12/2026 em São Paulo é UTC-3 (sem horário de verão).
    return datetime.combine(day, time(hour, minute), tzinfo=UTC) + timedelta(hours=3)


def test_free_starts_respects_hours_busy_slots_and_preferences() -> None:
    windows = [Window("b1", 0, time(9), time(12)), Window("b2", 1, time(9), time(12))]
    busy = [Busy("b1", at(10), at(10, 30))]
    found = free_starts(MONDAY, timedelta(minutes=45), windows, busy, earliest=EARLY, latest=LATE)
    assert set(found) == {"b1"}  # b2 não trabalha na segunda.
    starts = [moment.astimezone(UTC) - timedelta(hours=3) for moment in found["b1"]]
    labels = [f"{moment:%H:%M}" for moment in starts]
    # 9:00 e 9:15 terminam antes das 10h; 9:30 já colide; depois só a partir das 10:30 até 11:15.
    assert labels == ["09:00", "09:15", "10:30", "10:45", "11:00", "11:15"]

    later = free_starts(MONDAY, timedelta(minutes=45), windows, busy, earliest=EARLY, latest=LATE,
                        after=time(10, 45), before=time(11))
    assert [f"{(moment - timedelta(hours=3)):%H:%M}" for moment in later["b1"]] == ["10:45", "11:00"]

    # Antecedência mínima: nada antes de 11h.
    notice = free_starts(MONDAY, timedelta(minutes=45), windows, busy, earliest=at(11), latest=LATE)
    assert notice["b1"] == [at(11), at(11, 15)]


def test_spread_keeps_first_and_last() -> None:
    values = list(range(10))
    assert spread(values, 3) == [0, 4, 9] or spread(values, 3) == [0, 5, 9]
    assert spread(values, 20) == values
    assert spread(values, 1) == [0]


def test_render_money_and_placeholders() -> None:
    assert money(4500) == "R$ 45,00"
    assert money(123456) == "R$ 1.234,56"
    text = render("Com {{ atendimento.profissional }} às {{atendimento.horario}} {{x.y}}",
                  {"atendimento.profissional": "Pedro", "atendimento.horario": "10:00"})
    assert text == "Com Pedro às 10:00 {{x.y}}"


def test_flow_tools_turn_capabilities_on_and_off() -> None:
    flow = {"etapas": [{"ferramentas": ["confirmar_agendamento", "consultar_disponibilidade"]},
                       {"ferramentas": ["cancelar_agendamento"]}]}
    capabilities = capabilities_of(flow)
    assert capabilities == {"agendar", "cancelar"}
    names = {item["function"]["name"] for item in definitions(capabilities)}
    assert {"preparar_agendamento", "preparar_cancelamento", "confirmar_acao",
            "consultar_disponibilidade"} <= names
    assert "preparar_remarcacao" not in names and "consultar_produtos" not in names
    # Sem nenhuma ferramenta de agenda no fluxo, o bot só informa e transfere.
    basic = {item["function"]["name"] for item in definitions(set())}
    assert basic == {"salvar_nome_cliente", "consultar_servicos", "consultar_barbeiros",
                     "transferir_atendimento_humano"}


def test_history_merges_sequences_and_starts_with_the_customer() -> None:
    history = [
        {"author": "bot", "body": "mensagem antiga"},
        {"author": "cliente", "body": "oi"}, {"author": "cliente", "body": "tudo bem?"},
        {"author": "equipe", "body": "Olá!"},
    ]
    assert Engine._history(history) == [
        {"role": "user", "content": "oi\ntudo bem?"},
        {"role": "assistant", "content": "[Equipe da barbearia] Olá!"},
    ]


def test_send_text_is_idempotent_and_classifies_errors() -> None:
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        assert request.headers["Authorization"] == "Bearer wp_key"
        if body["phone"] == "5511000000001":
            return httpx.Response(403, json={"error": {"code": "OPTED_OUT"}})
        if body["phone"] == "5511000000002":
            return httpx.Response(409, json={"error": {"code": "NOT_CONNECTED"}})
        if body["phone"] == "5511000000003":
            return httpx.Response(409, json={"error": {"code": "IDEMPOTENCY_CONFLICT"}})
        return httpx.Response(202, json={"id": "m1"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    send_text(client, "http://wa", "wp_key", "inst", "5511999999999", "Olá", "bot:e1")
    assert sent[-1] == {"instance_id": "inst", "phone": "5511999999999", "message": "Olá",
                        "idempotency_key": "bot:e1:0"}
    send_text(client, "http://wa", "wp_key", "inst", "5511000000003", "Olá", "bot:e1")
    with pytest.raises(SendFailed) as opted:
        send_text(client, "http://wa", "wp_key", "inst", "5511000000001", "Olá", "bot:e2")
    assert opted.value.code == "OPTED_OUT" and not opted.value.retry
    with pytest.raises(SendFailed) as offline:
        send_text(client, "http://wa", "wp_key", "inst", "5511000000002", "Olá", "bot:e3")
    assert offline.value.retry
    assert split_text("a " * 3000, 4096)[0].endswith("a") and len(split_text("a " * 3000, 4096)) == 2


def test_openai_tool_calls_are_parsed_and_errors_become_unavailable() -> None:
    replies = iter([
        httpx.Response(200, json={"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "consultar_servicos", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "x", "arguments": "não é json"}},
        ]}}]}),
        httpx.Response(429, json={}),
    ])
    client = httpx.Client(transport=httpx.MockTransport(lambda request: next(replies)))
    llm = OpenAIChat(client, "sk-test", "gpt-4o-mini")
    completion = llm.complete([{"role": "user", "content": "oi"}], [{"type": "function"}])
    assert [call.name for call in completion.tool_calls] == ["consultar_servicos", "x"]
    assert completion.tool_calls[1].arguments == {"_invalido": True}
    assert completion.raw["tool_calls"]
    with pytest.raises(LLMUnavailable):
        llm.complete([{"role": "user", "content": "oi"}], [])


def test_replies_have_no_asterisks() -> None:
    assert clean("Agendado para *terça-feira* às **13:30** com *Jefferson*.  \n\n\n\nAté lá!") == \
        "Agendado para terça-feira às 13:30 com Jefferson.\n\nAté lá!"
    assert personal("Olá, ! Tudo bem?", "") == "Olá! Tudo bem?"
    assert personal("Olá, Ana!", "Ana") == "Olá, Ana!"


def test_conversation_settings_texts_reach_the_assistant() -> None:
    from uuid import uuid4

    from app.modules.agenda_models import Conversation
    from app.modules.barber_bot.prompt import system_prompt
    from app.modules.barber_bot.tools import Turn

    rules = Conversation(greeting="Olá, sou atendente virtual da Barbearia Stylus!",
                         confirmation="Agendamento realizado com sucesso!", handoff="Teste encaminhamento",
                         faq="Aceitamos Pix.", minimum_notice_minutes=10)
    flow = {"assistente": {"boas_vindas": "Boas-vindas do fluxo"}, "mensagens": {"transferencia": "Do fluxo"}}
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)

    def prompt(contact: dict) -> str:
        turn = Turn(tenant_id=uuid4(), phone="5511999999999", number=1, now=now, flow=flow,
                    catalog={"services": [], "offerings": [], "professionals": [], "hours": [], "rules": rules},
                    contact=contact, open_store=lambda: None)
        return system_prompt(turn, "Barbearia Stylus")

    first = prompt({"turns": 0})
    assert "Saudação da barbearia: Olá, sou atendente virtual da Barbearia Stylus!" in first
    assert "Boas-vindas do fluxo" not in first and "Início de conversa" in first
    assert "Agendamento realizado com sucesso!" in first and "Aceitamos Pix." in first
    assert "Transferência: Teste encaminhamento" in first
    # Voltou depois de um dia: cumprimenta de novo; mensagem recente: não repete.
    assert "Início de conversa" in prompt({"turns": 4, "last_outbound_at": now - timedelta(days=1)})
    assert "não repita a saudação" in prompt({"turns": 4, "last_outbound_at": now - timedelta(minutes=5)})
    # Só "Oi" pouco depois da última resposta: o cliente recomeça, e a saudação volta.
    from app.modules.barber_bot.prompt import only_salutation

    assert only_salutation(["Oi"]) and not only_salutation(["Oi, quero cortar amanhã"])


def test_greeting_opens_every_new_conversation() -> None:
    from app.modules.barber_bot.prompt import with_greeting

    greeting = "Olá, Ana! Aqui é a Barbearia Stylus."
    assert with_greeting(greeting, "Temos horário às 15h. Pode ser?") == f"{greeting}\n\nTemos horário às 15h. Pode ser?"
    # A IA cumprimentou por conta própria: o cumprimento dela sai, a saudação da barbearia fica.
    assert with_greeting(greeting, "Oi, Ana! Temos horário às 15h.") == f"{greeting}\n\nTemos horário às 15h."
    # A IA já começou com a própria saudação: não duplica.
    assert with_greeting(greeting, f"{greeting} Temos horário às 15h.") == f"{greeting} Temos horário às 15h."
    assert with_greeting("", "Resposta") == "Resposta"
