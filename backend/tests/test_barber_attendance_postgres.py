"""Barber Manager: iniciar atendimento, aguardar o cliente atrasado e serviços extras na comanda."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import test_barber_comanda_postgres as comanda_tests
import test_postgres
from sqlalchemy import text
from test_barber_comanda_postgres import Comanda

from app.modules.agenda_models import AGENDA_TZ

postgres_platform = test_postgres.platform
comanda = comanda_tests.comanda


def setup(comanda: Comanda) -> tuple[dict, dict, dict]:
    local = datetime.now(AGENDA_TZ)
    if local.hour == 0 and local.minute < 10 or local.hour == 23 and local.minute > 50:
        pytest.skip("Perto da meia-noite o horário de teste cairia em outro dia.")
    professional = comanda.created("/professionals", {"name": f"Painel {uuid4().hex[:5]}"})
    cut = comanda.created("/services", {"name": f"Corte {uuid4().hex[:5]}", "duration_minutes": 30,
                                        "price_cents": 5000})
    beard = comanda.created("/services", {"name": f"Barba {uuid4().hex[:5]}", "duration_minutes": 15,
                                          "price_cents": 3000})
    for weekday in range(7):
        comanda.created("/hours", {"professional_id": professional["id"], "weekday": weekday,
                                   "opens_at": "00:00", "closes_at": "23:59"})
    return professional, cut, beard


def appointment_now(comanda: Comanda, professional: dict, service: dict, name: str, minutes_ago: int = 2) -> dict:
    """Agenda no futuro (regra de antecedência) e traz o horário para agora direto no banco."""
    day = datetime.now(AGENDA_TZ).date() + timedelta(days=40)
    slot = comanda.created("/appointments", {
        "professional_id": professional["id"], "service_id": service["id"],
        "starts_at": f"{day}T{10 + len(name) % 6:02d}:00", "client_name": name, "request_id": str(uuid4())})
    move(comanda, slot["id"], minutes_ago)
    return slot


def move(comanda: Comanda, slot_id: str, minutes_ago: int) -> None:
    with comanda.platform.owner.begin() as connection:
        connection.execute(text("""
            UPDATE futuranext.agenda_slots SET starts_at = date_trunc('minute', now()) - :ago * interval '1 minute',
                ends_at = date_trunc('minute', now()) - :ago * interval '1 minute' + interval '30 minutes'
            WHERE id = :id"""), {"id": slot_id, "ago": minutes_ago})


def test_barber_waits_for_a_late_client_and_starts_the_service(comanda: Comanda) -> None:
    professional, cut, _ = setup(comanda)
    slot = appointment_now(comanda, professional, cut, "Bia")
    route = f"/appointments/{slot['id']}"

    waited = comanda.call("POST", f"{route}/wait", who="barber")
    assert waited.status_code == 200, waited.text
    first = datetime.fromisoformat(waited.json()["wait_until"])
    assert abs(first - (datetime.now(UTC) + timedelta(minutes=10))) < timedelta(minutes=1)
    again = comanda.call("POST", f"{route}/wait", who="barber").json()
    assert datetime.fromisoformat(again["wait_until"]) - first == timedelta(minutes=10)

    # Passou 1 hora do horário: só iniciar ou registrar a falta.
    move(comanda, slot["id"], 65)
    late = comanda.call("POST", f"{route}/wait", who="barber")
    assert late.status_code == 409 and "1 hora" in late.json()["detail"]

    started = comanda.call("POST", f"{route}/start", who="barber")
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "confirmed" and body["started_at"] and body["wait_until"] is None
    assert comanda.call("POST", f"{route}/start", who="barber").json()["started_at"] == body["started_at"]
    assert comanda.call("POST", f"{route}/wait", who="barber").status_code == 409

    # O painel lê o início pela agenda do dia.
    today = datetime.now(AGENDA_TZ).date()
    snapshot = comanda.call("GET", f"?from={today - timedelta(days=1)}&to={today + timedelta(days=1)}", who="barber")
    mine = next(item for item in snapshot.json()["slots"] if item["id"] == slot["id"])
    assert mine["started_at"] == body["started_at"]

    # Atendimento de outro dia não começa agora; concluído também não.
    future = comanda.created("/appointments", {
        "professional_id": professional["id"], "service_id": cut["id"],
        "starts_at": f"{today + timedelta(days=41)}T15:00", "client_name": "Caio", "request_id": str(uuid4())})
    assert comanda.call("POST", f"/appointments/{future['id']}/start", who="barber").status_code == 422
    assert comanda.call("POST", f"/appointments/{future['id']}/wait", who="barber").status_code == 422
    assert comanda.call("PATCH", route, who="barber", json={"status": "completed"}).status_code == 200
    assert comanda.call("POST", f"{route}/start", who="barber").status_code == 409

    clinic = comanda.client.post(f"/api/v1/tenants/{comanda.platform.tenant_a}/tools/clinica/agenda/appointments/"
                                 f"{slot['id']}/start", headers={"X-Test-Actor": str(comanda.platform.alice)})
    assert clinic.status_code in (403, 404)


def test_extra_services_add_to_the_amount_and_leave_with_a_no_show(comanda: Comanda) -> None:
    professional, cut, beard = setup(comanda)
    slot = appointment_now(comanda, professional, cut, "Duda", minutes_ago=5)
    route = f"/appointments/{slot['id']}/services"
    request = {"service_id": beard["id"], "request_id": str(uuid4())}

    added = comanda.call("POST", route, who="barber", json=request)
    assert added.status_code == 201, added.text
    body = added.json()
    assert body["service_price_cents"] == 8000
    assert [(item["service_id"], item["price_cents"]) for item in body["extra_services"]] == [(beard["id"], 3000)]
    replay = comanda.call("POST", route, who="barber", json=request).json()
    assert replay["service_price_cents"] == 8000 and len(replay["extra_services"]) == 1  # idempotente
    reused = comanda.call("POST", route, who="barber", json={"service_id": cut["id"], "request_id": request["request_id"]})
    assert reused.status_code == 409

    # Mudar o preço do cadastro depois não altera o que foi lançado.
    assert comanda.call("PATCH", f"/services/{beard['id']}", json={**{k: beard[k] for k in ("name", "duration_minutes", "active")}, "price_cents": 9900}).status_code == 200
    paid = comanda.call("PUT", f"/appointments/{slot['id']}/payment", who="barber", json={"payment_method": "pix"})
    assert paid.status_code == 200, paid.text
    assert paid.json()["service_price_cents"] == 8000 and paid.json()["status"] == "completed"

    extra = body["extra_services"][0]["id"]
    removed = comanda.call("DELETE", f"{route}/{extra}", who="barber")
    assert removed.status_code == 200 and removed.json()["service_price_cents"] == 5000
    assert removed.json()["extra_services"] == []
    assert comanda.call("DELETE", f"{route}/{extra}", who="barber").status_code == 404

    # Falta: os extras saem e o valor volta ao do serviço agendado.
    comanda.call("POST", route, who="barber", json={"service_id": beard["id"], "request_id": str(uuid4())})
    assert comanda.call("PATCH", f"/appointments/{slot['id']}", who="barber",
                        json={"status": "no_show"}).status_code == 200
    with comanda.platform.owner.begin() as connection:
        price = connection.scalar(text("SELECT service_price_cents FROM futuranext.agenda_slots WHERE id = :id"),
                                  {"id": slot["id"]})
        extras = connection.scalar(text("SELECT count(*) FROM futuranext.agenda_slot_services WHERE slot_id = :id"),
                                   {"id": slot["id"]})
    assert (price, extras) == (5000, 0)
    refused = comanda.call("POST", route, who="barber", json={"service_id": beard["id"], "request_id": str(uuid4())})
    assert refused.status_code == 409


def test_called_walk_in_starts_right_away(comanda: Comanda) -> None:
    professional, cut, _ = setup(comanda)
    entry = comanda.call("POST", "/queue", who="barber", json={
        "name": "Edu", "service_ids": [cut["id"]], "professional_id": professional["id"],
        "request_id": str(uuid4())}).json()
    called = comanda.call("POST", f"/queue/{entry['id']}/call", who="barber", json={})
    assert called.status_code == 200, called.text
    with comanda.platform.owner.begin() as connection:
        started = connection.scalar(text("SELECT started_at FROM futuranext.agenda_slots WHERE id = :id"),
                                    {"id": called.json()["slot_id"]})
    assert started is not None
