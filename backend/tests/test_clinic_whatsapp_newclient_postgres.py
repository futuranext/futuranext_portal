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
        prepared = isinstance(seen[-1], str) and seen[-1].startswith(("Preparado", "O cliente ainda"))
        return Reply("Confirma?" if prepared else "Qual horário prefere?", Usage("fake-model", 1, 1))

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

    # O "Sim" depois do "Confirma?" grava na hora (sem a IA) e manda o comprovante.
    chat.steps = []
    deliver_new(wa, "Sim")
    assert run(bot, wa) == "replied"
    assert sent[-1]["message"].startswith("Pronto, agendamento confirmado!")
    with wa.platform.owner.begin() as connection:
        row = connection.execute(text("""SELECT client.full_name, client.phone FROM clinic_manager.appointments item
            JOIN clinic_manager.clients client ON client.id = item.client_id
            WHERE item.tenant_id = :tenant AND item.source = 'whatsapp' AND client.phone = :phone"""),
            {"tenant": wa.tenant, "phone": NEW}).one()
    assert tuple(row) == ("Nicole Kiemy Buso", NEW)


def test_prompt_says_an_earlier_yes_does_not_count() -> None:
    from datetime import UTC, datetime

    prompt = system_prompt("Clínica", {"greeting": "", "knowledge": ""}, {"name": "Nicole"}, None, datetime.now(UTC))
    assert "Pergunte só uma vez" in prompt and "sem dizer que houve erro" in prompt
    assert "Nunca diga que está agendado" in prompt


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
        prepared = isinstance(seen[-1], str) and seen[-1].startswith(("Preparado", "O cliente ainda"))
        return Reply("Confirma?" if prepared else "Qual horário prefere?", Usage("fake-model", 1, 1))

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

    # Resposta que não é um sim simples: vai para a IA, que vê a ação preparada nas instruções e confirma.
    chat.steps = [call("confirmar", {}), answer]
    deliver_new(wa, "Pode confirmar sim, obrigado. Chego 10 min antes")
    assert run(bot, wa) == "replied"
    assert "AÇÃO PREPARADA, AGUARDANDO O SIM DO CLIENTE" in prompts[-1] and procedure["name"] in prompts[-1]
    assert seen[-1].startswith("Agendado:")


def test_one_yes_books_even_if_the_ai_only_wrote_the_summary(wa) -> None:
    """Caso de 16/12/2026 (10:21): a IA escreveu o resumo sem preparar; no "sim" preparou e tentou confirmar
    na mesma resposta (recusado), perguntou de novo, e no terceiro "sim" disse "confirmado" sem gravar."""
    provision(wa)
    team = setup_team(wa)
    procedure, professional = team["procedure"], team["professional"]
    wa.client.put(f"{wa.path()}/procedures/{procedure['id']}", headers=wa.who(wa.carol),
                  json={**{key: procedure[key] for key in (
                      "name", "category", "duration_minutes", "price_cents", "needs_room", "recommended_sessions",
                      "session_interval_days")}, "online_booking": True, "professional_ids": [professional["id"]]})
    chat, sent, seen = Script(), [], []
    bot = engine(wa, chat, sent)
    with wa.platform.owner.begin() as connection:
        before = connection.scalar(text("""SELECT count(*) FROM clinic_manager.appointments WHERE tenant_id = :tenant
            AND source = 'whatsapp'"""), {"tenant": wa.tenant})

    def answer(messages):
        seen.append(last_tool(messages))
        prepared = isinstance(seen[-1], str) and seen[-1].startswith(("Preparado", "O cliente ainda"))
        return Reply("Confirma?" if prepared else "Qual horário prefere?", Usage("fake-model", 1, 1))

    chat.steps = [call("horarios", {"procedimento_id": procedure["id"], "dia": team["day"].isoformat()}), answer]
    deliver_new(wa, "Quero horário, sou Nicole Kiemy Buso")
    assert run(bot, wa) == "replied"
    slot = seen[-1][0]
    # A IA só escreve o resumo e pergunta (sem chamar agendar): o sistema a corrige e ela prepara antes de perguntar.
    chat.steps = [lambda messages: Reply(f"Vou agendar às {slot['hora']}. Você confirma esse agendamento?",
                                         Usage("fake-model", 1, 1)),
                  call("agendar", {"procedimento_id": procedure["id"], "profissional_id": slot["profissional_id"],
                                   "inicio": slot["inicio"], "nome_cliente": "Nicole Kiemy Buso"}), answer]
    deliver_new(wa, slot["hora"])
    assert run(bot, wa) == "replied"
    assert sent[-1]["message"].endswith("Confirma?")
    # Um "sim" só: o sistema grava e manda o comprovante.
    chat.steps = []
    deliver_new(wa, "sim")
    assert run(bot, wa) == "replied"
    assert sent[-1]["message"].startswith("Pronto, agendamento confirmado!")
    with wa.platform.owner.begin() as connection:
        assert connection.scalar(text("""SELECT count(*) FROM clinic_manager.appointments WHERE tenant_id = :tenant
            AND source = 'whatsapp'"""), {"tenant": wa.tenant}) == before + 1


def test_affirmative_detection() -> None:
    from app.modules.clinic_manager.bot import affirmative, asked_to_confirm

    for yes in ("sim", "Sim!", "s", "pode", "Pode sim", "pode ser", "ok 👍", "Sim, pode confirmar", "confirmo", "isso mesmo"):
        assert affirmative([yes]), yes
    for other in ("não", "sim, mas pode ser às 10h?", "Quero mudar o horário", "Sim não", ""):
        assert not affirmative([other]), other
    assert asked_to_confirm("Olá!\n\nMicroagulhamento às 11:30. Posso confirmar?")
    assert not asked_to_confirm("Temos 11:30 e 11:45. Qual prefere?")


def test_reply_that_skips_the_tools_is_corrected_or_blocked(wa) -> None:
    """Caso de 16/12/2026 (10:40): a IA escreveu "preparado" e "confirmado" sem chamar nenhuma ferramenta."""
    provision(wa)
    team = setup_team(wa)
    procedure, professional = team["procedure"], team["professional"]
    wa.client.put(f"{wa.path()}/procedures/{procedure['id']}", headers=wa.who(wa.carol),
                  json={**{key: procedure[key] for key in (
                      "name", "category", "duration_minutes", "price_cents", "needs_room", "recommended_sessions",
                      "session_interval_days")}, "online_booking": True, "professional_ids": [professional["id"]]})
    chat, sent, seen = Script(), [], []
    bot = engine(wa, chat, sent)
    phone_of = {"x": None}

    def answer(messages):
        seen.append(last_tool(messages))
        prepared = isinstance(seen[-1], str) and seen[-1].startswith(("Preparado", "O cliente ainda"))
        return Reply("Confirma?" if prepared else "Qual horário prefere?", Usage("fake-model", 1, 1))

    chat.steps = [call("horarios", {"procedimento_id": procedure["id"], "dia": team["day"].isoformat()}), answer]
    deliver_new(wa, "Quero horário, sou Nicole Kiemy Buso")
    assert run(bot, wa) == "replied"
    slot = seen[-1][0]
    phone_of["x"] = slot

    # Pede confirmação sem preparar: o sistema devolve com a correção e a IA prepara antes de perguntar.
    chat.steps = [
        lambda messages: Reply("Seu agendamento está preparado. Você confirma esse agendamento?", Usage("fake-model", 1, 1)),
        call("agendar", lambda m: {"procedimento_id": procedure["id"], "profissional_id": slot["profissional_id"],
                                   "inicio": slot["inicio"], "nome_cliente": "Nicole Kiemy Buso"}),
        answer]
    deliver_new(wa, slot["hora"])
    assert run(bot, wa) == "replied"
    assert seen[-1].startswith("Preparado:")

    # Diz "confirmado" sem gravar, duas vezes: não envia a confirmação falsa, passa para a equipe.
    with wa.platform.owner.begin() as connection:
        connection.execute(text("""UPDATE clinic_manager.wa_contacts SET state = '{}'::jsonb
            WHERE tenant_id = :tenant AND phone = :phone"""), {"tenant": wa.tenant, "phone": NEW})
    fake = Reply("Seu agendamento está confirmado!", Usage("fake-model", 1, 1))
    chat.steps = [lambda messages: fake, lambda messages: fake]
    deliver_new(wa, "Obrigada, até mais tarde então")
    assert run(bot, wa) == "transferred"
    assert "não consegui concluir o agendamento" in sent[-1]["message"]


def test_old_time_is_refused_when_preparing(wa) -> None:
    """Caso de 16/12/2026 (11:04): a IA repetiu os horários das 10:39 e o 11:30 já estava em cima da hora."""
    from datetime import datetime, timedelta

    provision(wa)
    team = setup_team(wa)
    procedure, professional = team["procedure"], team["professional"]
    wa.client.put(f"{wa.path()}/procedures/{procedure['id']}", headers=wa.who(wa.carol),
                  json={**{key: procedure[key] for key in (
                      "name", "category", "duration_minutes", "price_cents", "needs_room", "recommended_sessions",
                      "session_interval_days")}, "online_booking": True, "professional_ids": [professional["id"]]})
    chat, sent, seen = Script(), [], []
    bot = engine(wa, chat, sent)
    soon = (datetime.now() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    with wa.platform.owner.begin() as connection:  # o teste anterior passou este contato para a equipe
        connection.execute(text("""UPDATE clinic_manager.wa_contacts SET mode = 'bot', state = '{}'::jsonb
            WHERE tenant_id = :tenant AND phone = :phone"""), {"tenant": wa.tenant, "phone": NEW})

    def answer(messages):
        seen.append(last_tool(messages))
        return Reply("Qual horário prefere?", Usage("fake-model", 1, 1))

    chat.steps = [call("agendar", {"procedimento_id": procedure["name"], "profissional_id": professional["name"],
                                   "inicio": soon, "nome_cliente": "Nicole Kiemy Buso"}), answer]
    deliver_new(wa, "Quero agora")
    assert run(bot, wa) == "replied"
    assert seen[-1].startswith("Não foi possível") and "Chame horarios" in seen[-1]


def test_prompt_is_consultative_and_does_not_lead_with_prices() -> None:
    from datetime import UTC, datetime

    prompt = system_prompt("Clínica", {"greeting": "", "knowledge": ""}, {"name": "Ana"}, None, datetime.now(UTC))
    assert "ATENDIMENTO CONSULTIVO" in prompt and "qual é a principal queixa e a região" in prompt
    assert "Não informe valores por iniciativa própria" in prompt and "avaliação" in prompt
