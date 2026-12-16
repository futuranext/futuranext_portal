"""Clinic Manager: cliente sem cadastro informa o nome e agenda pelo WhatsApp (caso de 15/12/2026)."""

import hashlib
import hmac
import json
import time
from uuid import uuid4

import test_clinic_whatsapp_postgres as base
from sqlalchemy import text
from test_clinic_manager_postgres import setup_team
from test_clinic_whatsapp_postgres import SECRET, Script, call, engine, last_tool, provision, run

from app.modules.clinic_manager.ai import Reply, Usage
from app.modules.clinic_manager.bot import system_prompt

postgres_platform = base.postgres_platform
wa = base.wa
NEW = "5541995598070"


def deliver_new(wa, message: str):
    body = json.dumps({"type": "message.received", "data": {"phone": NEW, "message": message, "name": "Nicole"}}).encode()
    stamp = str(int(time.time()))
    signature = "sha256=" + hmac.new(SECRET, stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return wa.client.post(f"/api/v1/integrations/clinic/whatsapp/{wa.tenant}", content=body, headers={
        "x-event-id": uuid4().hex, "x-timestamp": stamp, "x-signature": signature, "content-type": "application/json"})


def test_new_client_gives_the_name_and_books_after_the_yes(wa) -> None:
    provision(wa)
    team = setup_team(wa)
    wa.client.put(f"{wa.path()}/procedures/{team['procedure']['id']}", headers=wa.who(wa.carol),
                  json={**{key: team["procedure"][key] for key in (
                      "name", "category", "duration_minutes", "price_cents", "needs_room", "recommended_sessions",
                      "session_interval_days")}, "online_booking": True, "professional_ids": [team["professional"]["id"]]})
    chat, sent, seen = Script(), [], []
    bot = engine(wa, chat, sent)

    def answer(messages):
        seen.append(last_tool(messages))
        return Reply("Confirma?", Usage("fake-model", 1, 1))

    # Com o nome em mãos a IA prepara e já tenta confirmar na mesma resposta: recusado sem gravar,
    # com a orientação de perguntar (e sem tratar como erro).
    chat.steps = [
        call("horarios", {"procedimento_id": team["procedure"]["id"], "dia": team["day"].isoformat()}),
        call("agendar", lambda m: {"procedimento_id": team["procedure"]["id"],
                                   "profissional_id": last_tool(m)[0]["profissional_id"],
                                   "inicio": last_tool(m)[0]["inicio"], "nome_cliente": "Nicole Kiemy Buso"}),
        call("confirmar", {}), answer]
    deliver_new(wa, "Nicole Kiemy Buso")
    assert run(bot, wa) == "replied"
    assert "não é um erro" in seen[-1] and "pergunte se o cliente confirma" in seen[-1]

    chat.steps = [call("confirmar", {}), answer]
    deliver_new(wa, "Sim")
    assert run(bot, wa) == "replied"
    assert seen[-1].startswith("Agendado:")
    with wa.platform.owner.begin() as connection:
        row = connection.execute(text("""SELECT client.full_name, client.phone FROM clinic_manager.appointments item
            JOIN clinic_manager.clients client ON client.id = item.client_id
            WHERE item.tenant_id = :tenant AND item.source = 'whatsapp' AND client.phone = :phone"""),
            {"tenant": wa.tenant, "phone": NEW}).one()
    assert tuple(row) == ("Nicole Kiemy Buso", NEW)


def test_prompt_says_an_earlier_yes_does_not_count() -> None:
    from datetime import UTC, datetime

    prompt = system_prompt("Clínica", {"greeting": "", "knowledge": ""}, {"name": "Nicole"}, None, datetime.now(UTC))
    assert "Nunca chame confirmar na mesma resposta" in prompt and "sem dizer que houve erro" in prompt


def test_booking_works_when_the_ai_only_has_the_names(wa) -> None:
    """Caso de 16/12/2026: os códigos dos procedimentos não ficam no histórico; numa mensagem seguinte a IA chamou
    agendar com os nomes ("microagulhamento") e recebeu "não encontrado". Agora o nome basta, e o "Sim" encontra a
    ação preparada nas instruções."""
    provision(wa)
    team = setup_team(wa)
    procedure, professional = team["procedure"], team["professional"]
    wa.client.put(f"{wa.path()}/procedures/{procedure['id']}", headers=wa.who(wa.carol),
                  json={**{key: procedure[key] for key in (
                      "name", "category", "duration_minutes", "price_cents", "needs_room", "recommended_sessions",
                      "session_interval_days")}, "online_booking": True, "professional_ids": [professional["id"]]})
    chat, sent, seen = Script(), [], []
    bot = engine(wa, chat, sent)
    prompts = chat.prompts

    def answer(messages):
        seen.append(last_tool(messages))
        return Reply("Confirma?", Usage("fake-model", 1, 1))

    chat.steps = [call("horarios", {"procedimento_id": procedure["name"].upper(), "dia": team["day"].isoformat(),
                                    "profissional_id": professional["name"]}), answer]
    deliver_new(wa, "Quero horário")
    assert run(bot, wa) == "replied"
    slot = seen[-1][0]

    chat.steps = [call("agendar", {"procedimento_id": procedure["name"].lower(), "profissional_id": professional["name"],
                                   "inicio": slot["inicio"], "nome_cliente": "Nicole Kiemy Buso"}), answer]
    deliver_new(wa, "Pode ser esse")
    assert run(bot, wa) == "replied"
    assert seen[-1].startswith("Preparado:")

    chat.steps = [call("confirmar", {}), answer]
    deliver_new(wa, "Sim")
    assert run(bot, wa) == "replied"
    assert "AÇÃO PREPARADA, AGUARDANDO O SIM DO CLIENTE" in prompts[-1] and procedure["name"] in prompts[-1]
    assert seen[-1].startswith("Agendado:")
