"""Saudação da clínica no início de toda conversa (16/12/2026)."""

from datetime import UTC, datetime, timedelta

from app.modules.clinic_manager.bot import greeting_text, starts_conversation, with_greeting

NOW = datetime(2026, 12, 16, 15, tzinfo=UTC)


def test_new_conversation_is_first_contact_or_six_hours_without_reply() -> None:
    assert starts_conversation({"last_outbound_at": None}, NOW)
    assert starts_conversation({"last_outbound_at": NOW - timedelta(hours=7)}, NOW)
    assert not starts_conversation({"last_outbound_at": NOW - timedelta(minutes=20)}, NOW)


def test_configured_greeting_with_name_and_default() -> None:
    client = {"social_name": None, "full_name": "Nicole Kiemy Buso"}
    configured = {"greeting": "Olá, {cliente.nome}! Aqui é a {empresa.nome}."}
    assert greeting_text(configured, "LK Beauty", {}, client) == "Olá, Nicole! Aqui é a LK Beauty."
    assert greeting_text(configured, "LK Beauty", {"name": None}, None) == "Olá! Aqui é a LK Beauty."
    assert greeting_text({"greeting": ""}, "LK Beauty", {}, None) == "Olá! Aqui é o atendimento virtual da LK Beauty."
    reply = with_greeting("Olá, Nicole! Aqui é a LK Beauty.", "Boa tarde, Nicole! Temos horário amanhã às 10h.")
    assert reply == "Olá, Nicole! Aqui é a LK Beauty.\n\nTemos horário amanhã às 10h."
