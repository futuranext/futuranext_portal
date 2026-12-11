"""Barber Manager, fase 2: telefone do cliente no atendimento, faltas, alerta e bloqueio."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
import test_postgres
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_barber_comanda_postgres import Comanda, comanda, setup_shop  # noqa: F401

from app.modules.agenda_models import AGENDA_TZ, phone_number

postgres_platform = test_postgres.platform
PHONE = "5511988887777"


def test_phone_is_normalized_to_digits_with_country_code() -> None:
    assert phone_number("(11) 98888-7777") == PHONE
    assert phone_number("+55 11 98888-7777") == PHONE
    assert phone_number("1133334444") == "551133334444"
    for invalid in ("123", "0011988887777", "abc"):
        with pytest.raises(ValueError):
            phone_number(invalid)


def test_no_shows_raise_the_alert_and_the_admin_blocks_the_client(comanda: Comanda) -> None:  # noqa: F811
    professional, service, _ = setup_shop(comanda)
    day = datetime.now(AGENDA_TZ).date() + timedelta(days=50)
    booked = comanda.created("/appointments", {
        "professional_id": professional["id"], "service_id": service["id"], "starts_at": f"{day}T10:00",
        "client_name": "Carlos", "client_phone": "(11) 98888-7777", "request_id": str(uuid4())})
    assert booked["client_phone"] == PHONE
    invalid = comanda.call("POST", "/appointments", json={
        "professional_id": professional["id"], "service_id": service["id"], "starts_at": f"{day}T11:00",
        "client_name": "Carlos", "client_phone": "12", "request_id": str(uuid4())})
    assert invalid.status_code == 422

    # Três faltas do mesmo telefone (o limite padrão é 3).
    for name in ("Faltou", "Faltou 2", "Faltou três"):
        slot = comanda.past_appointment(professional, service, name)
        assert slot["client_phone"] is None
        # O barbeiro não troca o telefone; o administrador sim.
        assert comanda.call("PUT", f"/appointments/{slot['id']}/client", who="barber",
                            json={"client_phone": PHONE}).status_code == 403
        saved = comanda.call("PUT", f"/appointments/{slot['id']}/client", json={"client_phone": PHONE})
        assert saved.status_code == 200 and saved.json()["client_phone"] == PHONE
        assert comanda.call("PATCH", f"/appointments/{slot['id']}", who="barber",
                            json={"status": "no_show"}).status_code == 200

    report = comanda.call("GET", "/clients").json()
    assert report["no_show_limit"] == 3 and report["alerts"] == 1
    first = report["clients"][0]
    assert (first["phone"], first["no_show"], first["over_limit"], first["blocked"]) == (PHONE, 3, True, False)
    assert first["appointments"] == 4 and first["name"]
    snapshot = comanda.call("GET", "", who="barber").json()
    assert snapshot["client_alerts"] == 1 and snapshot["blocked_phones"] == []
    assert comanda.call("GET", "/clients", who="barber").status_code == 403

    # Limite maior: sai do alerta.
    assert comanda.call("PUT", "/clients/policy", json={"no_show_limit": 5}).json() == {"no_show_limit": 5}
    assert comanda.call("PUT", "/clients/policy", who="barber", json={"no_show_limit": 1}).status_code == 403
    assert comanda.call("GET", "/clients").json()["alerts"] == 0
    comanda.call("PUT", "/clients/policy", json={"no_show_limit": 3})

    # Bloqueio manual pelo administrador; bloqueado não conta como alerta.
    assert comanda.call("PUT", f"/clients/{PHONE}/block", who="barber", json={}).status_code == 403
    blocked = comanda.call("PUT", "/clients/(11)%2098888-7777/block", json={"reason": "Faltou 3 vezes"})
    assert blocked.status_code == 200 and blocked.json() == {"phone": PHONE, "reason": "Faltou 3 vezes",
                                                             "blocked": True}
    report = comanda.call("GET", "/clients").json()
    assert report["alerts"] == 0 and report["clients"][0]["blocked"] is True
    assert report["clients"][0]["reason"] == "Faltou 3 vezes"
    assert comanda.call("GET", "").json()["blocked_phones"] == [PHONE]
    assert comanda.call("PUT", "/clients/12/block", json={}).status_code == 422
    with comanda.platform.owner.begin() as connection:
        actor = connection.scalar(text(
            "SELECT blocked_by FROM futuranext.agenda_client_blocks WHERE tenant_id = :t AND phone = :p"),
            {"t": comanda.platform.tenant_a, "p": PHONE})
    assert actor == comanda.platform.alice

    assert comanda.call("DELETE", f"/clients/{PHONE}/block", who="barber").status_code == 403
    assert comanda.call("DELETE", f"/clients/{PHONE}/block").status_code == 204
    assert comanda.call("GET", "/clients").json()["alerts"] == 1


def test_database_refuses_phone_change_by_the_barber(comanda: Comanda) -> None:  # noqa: F811
    professional, service, _ = setup_shop(comanda)
    slot = comanda.past_appointment(professional, service, "Telefone")
    platform = comanda.platform
    session = platform.database.session(comanda.barber, "aal2", platform.tenant_a)
    with pytest.raises(DBAPIError, match="telefone do cliente"), session as connection:
        connection.execute(text("UPDATE futuranext.agenda_slots SET client_phone = :p WHERE id = :id"),
                           {"p": PHONE, "id": slot["id"]})
    session = platform.database.session(comanda.barber, "aal2", platform.tenant_a)
    with pytest.raises(DBAPIError), session as connection:
        connection.execute(text("""INSERT INTO futuranext.agenda_client_blocks (tenant_id, tool_slug, phone)
            VALUES (:t, 'barbearia', :p)"""), {"t": platform.tenant_a, "p": PHONE})
