"""Barber Manager: fila presencial (encaixe na hora) e lista de espera pelo WhatsApp."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import test_barber_bot_postgres as bot_tests
import test_barber_comanda_postgres as comanda_tests
import test_postgres
from sqlalchemy import text
from test_barber_bot_postgres import PHONE, Bot, call, say
from test_barber_comanda_postgres import Comanda

from app.modules.agenda_models import AGENDA_TZ
from app.modules.barber_queue import estimate, next_free

postgres_platform = test_postgres.platform
bot = bot_tests.bot
comanda = comanda_tests.comanda


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 15, hour, minute, tzinfo=UTC)


def test_next_free_skips_busy_time_and_respects_the_shift() -> None:
    windows = [(at(12), at(18))]
    busy = [(at(12), at(12, 40)), (at(12, 40), at(13, 10))]
    assert next_free(at(12, 5), timedelta(minutes=30), windows, busy) == at(13, 10)
    assert next_free(at(17, 45), timedelta(minutes=30), windows, []) is None
    assert next_free(at(10), timedelta(minutes=30), windows, []) == at(12)


def test_estimate_gives_each_client_the_first_barber_to_free_up() -> None:
    first, second = uuid4(), uuid4()
    windows = {first: [(at(12), at(18))], second: [(at(12), at(18))]}
    busy = {first: [(at(12), at(12, 30))], second: [(at(12), at(12, 50))]}
    entries = [{"id": "ana", "professional_id": None}, {"id": "bia", "professional_id": None},
               {"id": "caio", "professional_id": second}, {"id": "duda", "professional_id": None}]
    durations = dict.fromkeys(("ana", "bia", "caio", "duda"), timedelta(minutes=30))
    result = estimate(entries, [first, second], durations, windows, busy, at(12, 10))
    assert result["ana"] == (first, at(12, 30))
    assert result["bia"] == (second, at(12, 50))
    assert result["caio"] == (second, at(13, 20))  # quer o segundo barbeiro: espera por ele
    assert result["duda"] == (first, at(13))


def open_today(comanda: Comanda) -> tuple[dict, dict]:
    now = datetime.now(AGENDA_TZ)
    if now.hour == 23 and now.minute > 40:
        pytest.skip("Perto da meia-noite não há expediente de hoje para o encaixe.")
    professional = comanda.created("/professionals", {"name": f"Fila {uuid4().hex[:5]}"})
    service = comanda.created("/services", {"name": f"Corte {uuid4().hex[:5]}", "duration_minutes": 15,
                                            "price_cents": 5000})
    comanda.created("/hours", {"professional_id": professional["id"], "weekday": now.weekday(),
                               "opens_at": "00:00", "closes_at": "23:59"})
    return professional, service


def test_reception_queues_walk_ins_and_calls_them_now(comanda: Comanda) -> None:
    professional, service = open_today(comanda)
    add = {"name": "Ana", "service_ids": [service["id"]], "professional_id": professional["id"],
           "request_id": str(uuid4())}
    first = comanda.call("POST", "/queue", who="barber", json=add)
    assert first.status_code == 201, first.text
    again = comanda.call("POST", "/queue", who="barber", json=add)
    assert again.status_code == 201 and again.json()["id"] == first.json()["id"]  # idempotente
    second = comanda.call("POST", "/queue", who="barber", json={
        "name": "Bia", "service_ids": [service["id"]], "professional_id": professional["id"],
        "request_id": str(uuid4())}).json()
    # Fila presencial: um serviço só.
    assert comanda.call("POST", "/queue", json={"name": "X", "service_ids": [service["id"], service["id"]],
                                                "request_id": str(uuid4())}).status_code == 422

    view = comanda.call("GET", "/queue", who="barber")
    assert view.status_code == 200, view.text
    mine = [entry for entry in view.json()["entries"] if entry["professional_id"] == professional["id"]]
    assert [entry["name"] for entry in mine] == ["Ana", "Bia"]
    ana, bia = mine
    assert ana["estimated_professional_id"] == professional["id"]
    assert datetime.fromisoformat(bia["estimated_start"]) - datetime.fromisoformat(ana["estimated_start"]) \
        == timedelta(minutes=15)

    # O barbeiro (sem perfil de administrador) chama: o atendimento começa agora, confirmado.
    called = comanda.call("POST", f"/queue/{ana['id']}/call", who="barber", json={})
    assert called.status_code == 200, called.text
    assert called.json()["status"] == "chamado" and called.json()["slot_id"]
    with comanda.platform.owner.begin() as connection:
        slot = connection.execute(text("SELECT status, label, starts_at FROM futuranext.agenda_slots WHERE id = :id"),
                                  {"id": called.json()["slot_id"]}).one()
    assert slot.status == "confirmed" and slot.label == "Ana"
    assert abs(slot.starts_at - datetime.now(UTC)) < timedelta(minutes=2)
    # Chamar de novo não duplica; o mesmo barbeiro está ocupado para a próxima.
    assert comanda.call("POST", f"/queue/{ana['id']}/call", who="barber", json={}).json()["slot_id"] == slot_id(called)
    busy = comanda.call("POST", f"/queue/{second['id']}/call", who="barber", json={})
    assert busy.status_code == 409 and "ocupado" in busy.json()["detail"]

    assert comanda.call("DELETE", f"/queue/{second['id']}", who="barber").status_code == 204
    view = comanda.call("GET", "/queue", who="barber").json()
    assert second["id"] not in [entry["id"] for entry in view["entries"]]
    assert ana["id"] in [entry["id"] for entry in view["called"]]

    # Agendar em outro horário continua só com o administrador, e a fila é só do Barber Manager.
    later = (datetime.now(AGENDA_TZ) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert comanda.call("POST", "/appointments", who="barber", json={
        "professional_id": professional["id"], "service_id": service["id"], "starts_at": later,
        "client_name": "Fora", "request_id": str(uuid4())}).status_code == 403
    clinic = comanda.client.get(f"/api/v1/tenants/{comanda.platform.tenant_a}/tools/clinica/agenda/queue",
                                headers={"X-Test-Actor": str(comanda.platform.alice)})
    assert clinic.status_code in (403, 404)


def slot_id(response) -> str:
    return response.json()["slot_id"]


def test_barber_cannot_insert_a_future_appointment_directly(comanda: Comanda) -> None:
    """A regra no banco só libera para o usuário comum o encaixe que começa agora."""
    professional, service = open_today(comanda)
    with comanda.platform.database.session(comanda.barber, "aal2", comanda.platform.tenant_a) as connection:
        insert = text("""
            INSERT INTO futuranext.agenda_slots (tenant_id, tool_slug, professional_id, service_id, service_price_cents,
                kind, status, starts_at, ends_at, label, request_id, request_digest)
            VALUES (:t, 'barbearia', :p, :s, 100, 'appointment', 'confirmed', now() + interval '3 hours',
                now() + interval '3 hours 15 minutes', 'Fura-fila', :r, repeat('a', 64))""")
        with pytest.raises(Exception, match="row-level security"), connection.begin_nested():
            connection.execute(insert, {"t": comanda.platform.tenant_a, "p": professional["id"],
                                        "s": service["id"], "r": uuid4()})


# --- Lista de espera pelo WhatsApp --------------------------------------------------------------------

def waitlist_setup(bot: Bot) -> tuple[str, str]:
    """Barbeiro próprio do teste, com expediente amanhã das 10:00 às 10:30 e esse horário ocupado."""
    tenant = bot.tenant
    name = f"Zz {uuid4().hex[:5]}"
    day = datetime.fromisoformat(bot.tomorrow).date()
    with bot.platform.owner.begin() as connection:
        connection.execute(text("DELETE FROM futuranext.agenda_queue WHERE tenant_id = :t"), {"t": tenant})
        professional = connection.scalar(text("""
            INSERT INTO futuranext.agenda_professionals (tenant_id, tool_slug, name)
            VALUES (:t, 'barbearia', :n) RETURNING id"""), {"t": tenant, "n": name})
        connection.execute(text("""
            INSERT INTO futuranext.agenda_hours (tenant_id, tool_slug, professional_id, weekday, opens_at, closes_at)
            VALUES (:t, 'barbearia', :p, :d, '10:00', '10:30')"""), {"t": tenant, "p": professional, "d": day.weekday()})
        service = connection.scalar(text(
            "SELECT id FROM futuranext.agenda_services WHERE tenant_id = :t AND name = 'AA Corte' AND active"),
            {"t": tenant})
        start = datetime.fromisoformat(f"{bot.tomorrow}T10:00").replace(tzinfo=AGENDA_TZ)
        connection.execute(text("""
            INSERT INTO futuranext.agenda_slots (tenant_id, tool_slug, professional_id, service_id, service_price_cents,
                kind, status, starts_at, ends_at, label, request_id, request_digest)
            VALUES (:t, 'barbearia', :p, :s, 4500, 'appointment', 'scheduled', :a, :b, 'Outro', :r, repeat('b', 64))
        """), {"t": tenant, "p": professional, "s": service, "a": start, "b": start + timedelta(minutes=30),
               "r": uuid4()})
        names = connection.execute(text("""SELECT name FROM futuranext.agenda_professionals
            WHERE tenant_id = :t AND tool_slug = 'barbearia' AND active ORDER BY name, id"""), {"t": tenant}).scalars().all()
    return f"B{names.index(name) + 1}", str(professional)


def queue_rows(bot: Bot) -> list:
    with bot.platform.owner.begin() as connection:
        return connection.execute(text(
            "SELECT status, offer, declined, slot_id FROM futuranext.agenda_queue WHERE tenant_id = :t ORDER BY created_at"),
            {"t": bot.tenant}).all()


def free_the_slot(bot: Bot) -> None:
    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.agenda_slots SET status = 'cancelled' "
                                "WHERE tenant_id = :t AND label = 'Outro'"), {"t": bot.tenant})


def join(bot: Bot, code: str) -> None:
    bot.llm.steps = [
        call("salvar_nome_cliente", nome="Léo"),
        call("entrar_lista_espera", servicos=["S1"], data=bot.tomorrow, barbeiro=code, a_partir_de="10:00", ate="10:00"),
        say("Pronto, você está na lista de espera."),
    ]
    assert bot.receive("Não tem às 10h? Me avisa se vagar") == "replied"


def test_waitlist_offers_a_freed_slot_and_yes_books_it(bot: Bot) -> None:
    code, professional = waitlist_setup(bot)
    join(bot, code)
    result = json.loads(bot.llm.tool_results[-1]["content"])
    assert result["ok"] and result["lista_espera"]["faixa"] == "entre 10:00 e 10:00"
    assert [row.status for row in queue_rows(bot)] == ["aguardando"]

    # Ocupado: nada a oferecer.
    assert bot.engine.waitlist(bot.tenant) == {"ofertas": 0, "encerradas": 0}
    free_the_slot(bot)
    sent_before = len(bot.sent)
    assert bot.engine.waitlist(bot.tenant) == {"ofertas": 1, "encerradas": 0}
    offer = bot.sent[-1]
    assert len(bot.sent) == sent_before + 1 and offer["phone"] == PHONE
    assert offer["message"].startswith("Olá, Léo! Vagou um horário para AA Corte com Zz")
    assert "às 10:00" in offer["message"] and "Responda sim em até 15 minutos" in offer["message"]
    row = queue_rows(bot)[0]
    assert row.status == "oferecido" and row.offer["professional_id"] == professional
    # Oferta valendo: não repete nem oferece o mesmo horário a outro; o resgate não confunde com ela.
    assert bot.engine.waitlist(bot.tenant)["ofertas"] == 0
    with bot.platform.owner.begin() as connection:
        connection.execute(text("UPDATE futuranext.bot_contacts SET last_inbound_at = now() - interval '40 minutes' "
                                "WHERE tenant_id = :t"), {"t": bot.tenant})
    assert bot.engine.notify(bot.tenant)["resgate"] == 0

    bot.llm.steps = [call("confirmar_acao"), say("Reservado!")]
    assert bot.receive("sim") == "replied"
    assert json.loads(bot.llm.tool_results[-1]["content"])["ok"] is True
    row = queue_rows(bot)[0]
    assert row.status == "agendado" and row.slot_id is not None
    assert "Ação pendente: agendar aguardando" in bot.llm.seen[-2][0]["content"]
    assert "lista de espera" in bot.llm.seen[-2][0]["content"]


def test_waitlist_no_keeps_the_client_and_silence_drops_them(bot: Bot) -> None:
    code, _ = waitlist_setup(bot)
    join(bot, code)
    free_the_slot(bot)
    assert bot.engine.waitlist(bot.tenant)["ofertas"] == 1
    bot.llm.steps = [call("descartar_acao"), say("Sem problema, te aviso do próximo.")]
    bot.receive("não posso")
    row = queue_rows(bot)[0]
    assert row.status == "aguardando" and row.offer is None and len(row.declined) == 1
    # O único horário possível foi recusado: não oferece de novo.
    assert bot.engine.waitlist(bot.tenant)["ofertas"] == 0

    # Nova inscrição (substitui a do mesmo dia) e oferta sem resposta: sai da lista no fim do prazo.
    join(bot, code)
    assert [row.status for row in queue_rows(bot)] == ["desistiu", "aguardando"]
    assert bot.engine.waitlist(bot.tenant)["ofertas"] == 1
    with bot.platform.owner.begin() as connection:
        connection.execute(text("""UPDATE futuranext.agenda_queue
            SET offer = jsonb_set(offer, '{expires_at}', to_jsonb(CAST(:past AS text)))
            WHERE tenant_id = :t AND status = 'oferecido'"""),
            {"t": bot.tenant, "past": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()})
    assert bot.engine.waitlist(bot.tenant) == {"ofertas": 0, "encerradas": 1}
    assert queue_rows(bot)[-1].status == "sem_resposta"
    with bot.platform.owner.begin() as connection:
        state = connection.scalar(text("SELECT state FROM futuranext.bot_contacts WHERE tenant_id = :t"),
                                  {"t": bot.tenant})
    assert "pendente" not in state


def test_client_can_leave_the_waitlist(bot: Bot) -> None:
    code, _ = waitlist_setup(bot)
    join(bot, code)
    bot.llm.steps = [call("sair_lista_espera"), say("Tirei você da lista.")]
    bot.receive("pode me tirar da lista")
    assert [row.status for row in queue_rows(bot)] == ["desistiu"]
