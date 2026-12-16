"""Saudação da clínica no início de toda conversa (16/12/2026)."""

from datetime import UTC, datetime, timedelta

from app.modules.clinic_manager.bot import (
    greeting_text,
    only_salutation,
    starts_conversation,
    with_greeting,
)

NOW = datetime(2026, 12, 16, 15, tzinfo=UTC)


def test_new_conversation_is_first_contact_or_six_hours_without_reply() -> None:
    assert starts_conversation({"last_outbound_at": None}, NOW)
    assert starts_conversation({"last_outbound_at": NOW - timedelta(hours=2)}, NOW)
    assert not starts_conversation({"last_outbound_at": NOW - timedelta(minutes=20)}, NOW)


def test_configured_greeting_with_name_and_default() -> None:
    client = {"social_name": None, "full_name": "Nicole Kiemy Buso"}
    configured = {"greeting": "Olá, {cliente.nome}! Aqui é a {empresa.nome}."}
    assert greeting_text(configured, "LK Beauty", {}, client) == "Olá, Nicole! Aqui é a LK Beauty."
    assert greeting_text(configured, "LK Beauty", {"name": None}, None) == "Olá! Aqui é a LK Beauty."
    assert greeting_text({"greeting": ""}, "LK Beauty", {}, None) == "Olá! Aqui é o atendimento virtual da LK Beauty."
    reply = with_greeting("Olá, Nicole! Aqui é a LK Beauty.", "Boa tarde, Nicole! Temos horário amanhã às 10h.")
    assert reply == "Olá, Nicole! Aqui é a LK Beauty.\n\nTemos horário amanhã às 10h."


def test_a_bare_hello_restarts_the_conversation() -> None:
    """Caso de 16/12/2026: "Oi" pouco depois da última resposta veio sem a saudação."""
    recent = {"last_outbound_at": NOW - timedelta(minutes=25)}
    assert not starts_conversation(recent, NOW)
    for hello in ("Oi", "oi!", "Olá", "Bom dia", "Oi, tudo bem?", "boa tarde pessoal", "Oie"):
        assert only_salutation([hello]), hello
        assert starts_conversation(recent, NOW, only_salutation([hello]))
    for other in ("Oi, quero marcar limpeza de pele", "Sim", "Pode ser às 10h", ""):
        assert not only_salutation([other]), other
    assert with_greeting("Olá! Aqui é a LK Beauty.", "Olá! Como posso te ajudar hoje?") == (
        "Olá! Aqui é a LK Beauty.\n\nComo posso te ajudar hoje?")


def test_short_codes_are_found_and_long_ones_too() -> None:
    from uuid import uuid4

    from app.modules.clinic_manager.bot import _pick, code

    items = [{"id": uuid4(), "name": "Microagulhamento"}, {"id": uuid4(), "name": "Limpeza de pele"}]
    assert len(code(items[0]["id"])) == 6
    assert _pick(items, code(items[1]["id"]))["name"] == "Limpeza de pele"
    assert _pick(items, str(items[0]["id"]))["name"] == "Microagulhamento"
    assert _pick(items, "microagulhamento")["name"] == "Microagulhamento"
    assert _pick(items, "zzzzzz") is None
