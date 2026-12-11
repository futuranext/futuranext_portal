"""Barber Manager, fase 1: comanda do atendimento (pagamento, comissão, produtos e estoque)."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.agenda_models import AGENDA_TZ, slot_amounts
from app.settings import Settings

postgres_platform = test_postgres.platform


class Comanda:
    def __init__(self, client: TestClient, platform: Platform, barber: UUID):
        self.client, self.platform, self.barber = client, platform, barber
        self.base = f"/api/v1/tenants/{platform.tenant_a}/tools/barbearia/agenda"

    def call(self, method: str, route: str, who: str = "admin", **kwargs):
        subject = self.platform.alice if who == "admin" else self.barber
        return self.client.request(method, f"{self.base}{route}", headers={"X-Test-Actor": str(subject)}, **kwargs)

    def created(self, route: str, payload: dict) -> dict:
        response = self.call("POST", route, json=payload)
        assert response.status_code == 201, response.text
        return response.json()

    def past_appointment(self, professional: dict, service: dict, name: str) -> dict:
        """Agenda no futuro (regra de antecedência) e leva o horário para o passado direto no banco."""
        day = datetime.now(AGENDA_TZ).date() + timedelta(days=50)
        hour = 9 + len(name) % 8
        slot = self.created("/appointments", {
            "professional_id": professional["id"], "service_id": service["id"],
            "starts_at": f"{day}T{hour:02d}:00", "client_name": name, "request_id": str(uuid4())})
        with self.platform.owner.begin() as connection:
            connection.execute(text("""
                UPDATE futuranext.agenda_slots SET starts_at = now() - interval '2 hours' - (:shift * interval '1 hour'),
                    ends_at = now() - interval '90 minutes' - (:shift * interval '1 hour') WHERE id = :id"""),
                {"id": slot["id"], "shift": len(name)})
        return slot


@pytest.fixture
def comanda(postgres_platform: Platform) -> Iterator[Comanda]:
    platform = postgres_platform
    email = email_for(f"barbeiro-{uuid4().hex[:6]}", platform.suffix)
    with platform.owner.begin() as connection:
        barber = add_auth_user(connection, email)
    confirm_membership(platform.database, platform.admin, barber, platform.tenant_a, email)
    app = create_app(Settings(_env_file=None))

    def actor(request: Request) -> Identity:
        subject = request.headers.get("X-Test-Actor")
        for known in (platform.alice, barber):
            if subject == str(known):
                return Identity(known, None, "aal2", "synthetic")
        raise HTTPException(401, "Sessão de teste ausente.")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        yield Comanda(client, platform, barber)


def setup_shop(comanda: Comanda) -> tuple[dict, dict, dict]:
    day = datetime.now(AGENDA_TZ).date() + timedelta(days=50)
    professional = comanda.created("/professionals", {
        "name": f"Barbeiro {uuid4().hex[:5]}", "commission_bp": 4000, "product_commission_bp": 1000})
    service = comanda.created("/services", {"name": f"Corte {uuid4().hex[:5]}", "duration_minutes": 30,
                                            "price_cents": 10000})
    comanda.created("/hours", {"professional_id": professional["id"], "weekday": day.weekday(),
                               "opens_at": "08:00", "closes_at": "20:00"})
    pomade = comanda.created("/offerings", {"name": f"Pomada {uuid4().hex[:5]}", "price_cents": 3000,
                                            "stock_quantity": 3, "min_stock": 2})
    assert pomade["track_stock"] is True and pomade["stock_quantity"] == 3
    return professional, service, pomade


def test_commission_is_calculated_on_the_amount_without_the_card_fee() -> None:
    # Serviço R$ 100,00 e produtos R$ 60,00 no crédito com 3,5%: comissão 40% / 10% sobre o líquido.
    assert slot_amounts(10000, 6000, 350, 4000, 1000) == {
        "fee_cents": 350 + 210, "service_commission_cents": 3860, "product_commission_cents": 579}
    assert slot_amounts(10000, 0, 0, 5000, 0)["service_commission_cents"] == 5000


def test_barber_runs_the_comanda_and_stock_follows_the_items(comanda: Comanda) -> None:
    professional, service, pomade = setup_shop(comanda)
    fees = comanda.call("PUT", "/payment-fees", json={"credito": 350, "debito": 150})
    assert fees.status_code == 200 and fees.json() == {"dinheiro": 0, "pix": 0, "debito": 150, "credito": 350}
    assert comanda.call("PUT", "/payment-fees", who="barber", json={"credito": 0}).status_code == 403

    slot = comanda.past_appointment(professional, service, "Cliente da comanda")
    path = f"/appointments/{slot['id']}"
    request = str(uuid4())
    added = comanda.call("POST", f"{path}/items", who="barber",
                         json={"offering_id": pomade["id"], "quantity": 2, "request_id": request})
    assert added.status_code == 201, added.text
    assert [(item["quantity"], item["unit_price_cents"]) for item in added.json()["items"]] == [(2, 3000)]
    # Repetir a mesma solicitação não lança de novo nem baixa o estoque duas vezes.
    again = comanda.call("POST", f"{path}/items", who="barber",
                         json={"offering_id": pomade["id"], "quantity": 2, "request_id": request})
    assert again.status_code == 201 and len(again.json()["items"]) == 1
    snapshot = comanda.call("GET", "", who="barber").json()
    assert next(item for item in snapshot["offerings"] if item["id"] == pomade["id"])["stock_quantity"] == 1
    # Sem saldo, o lançamento é recusado.
    short = comanda.call("POST", f"{path}/items", who="barber",
                         json={"offering_id": pomade["id"], "quantity": 2, "request_id": str(uuid4())})
    assert short.status_code == 409 and "Estoque insuficiente" in short.json()["detail"]

    paid = comanda.call("PUT", f"{path}/payment", who="barber", json={"payment_method": "credito"})
    assert paid.status_code == 200, paid.text
    body = paid.json()
    assert body["status"] == "completed" and body["payment_method"] == "credito"
    assert (body["payment_fee_bp"], body["commission_bp"], body["product_commission_bp"]) == (350, 4000, 1000)

    # Mudar a taxa e a comissão depois não altera o atendimento já pago.
    comanda.call("PUT", "/payment-fees", json={"credito": 500})
    comanda.call("PATCH", f"/professionals/{professional['id']}",
                 json={"name": professional["name"], "active": True, "commission_bp": 5000, "product_commission_bp": 0})
    day = datetime.now(AGENDA_TZ).date()
    closing = comanda.call("GET", "/closing", params={"from": str(day - timedelta(days=1)),
                                                      "to": str(day + timedelta(days=1))})
    assert closing.status_code == 200, closing.text
    mine = next(row for row in closing.json()["by_professional"] if row["professional_id"] == professional["id"])
    assert mine == {"professional_id": professional["id"], "appointments": 1, "service_cents": 10000,
                    "products_cents": 6000, "fee_cents": 560, "service_commission_cents": 3860,
                    "product_commission_cents": 579, "commission_cents": 4439}
    credit = next(row for row in closing.json()["methods"] if row["method"] == "credito")
    assert credit["net_cents"] >= 16000 - 560
    assert comanda.call("GET", "/closing", who="barber").status_code == 403

    # Remover o produto devolve o saldo.
    item_id = body["items"][0]["id"]
    removed = comanda.call("DELETE", f"{path}/items/{item_id}", who="barber")
    assert removed.status_code == 200 and removed.json()["items"] == []
    snapshot = comanda.call("GET", "").json()
    assert next(item for item in snapshot["offerings"] if item["id"] == pomade["id"])["stock_quantity"] == 3


def test_barber_cannot_reschedule_or_touch_catalog_and_stock(comanda: Comanda) -> None:
    professional, service, pomade = setup_shop(comanda)
    future_day = datetime.now(AGENDA_TZ).date() + timedelta(days=50)
    slot = comanda.created("/appointments", {
        "professional_id": professional["id"], "service_id": service["id"],
        "starts_at": f"{future_day}T15:00", "client_name": "Cliente futuro", "request_id": str(uuid4())})
    path = f"/appointments/{slot['id']}"
    assert comanda.call("PATCH", path, who="barber", json={"starts_at": f"{future_day}T16:00"}).status_code == 403
    confirmed = comanda.call("PATCH", path, who="barber", json={"status": "confirmed"})
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed"
    early = comanda.call("PUT", f"{path}/payment", who="barber", json={"payment_method": "pix"})
    assert early.status_code == 422
    assert comanda.call("POST", f"/offerings/{pomade['id']}/stock", who="barber", json={"change": 5}).status_code == 403
    assert comanda.call("POST", "/professionals", who="barber", json={"name": "Intruso"}).status_code == 403

    # No banco, o gatilho impede o usuário comum de remarcar mesmo com a política de operação.
    session = comanda.platform.database.session(comanda.barber, "aal2", comanda.platform.tenant_a)
    with pytest.raises(DBAPIError, match="Somente o administrador remarca"), session as connection:
        connection.execute(text("""UPDATE futuranext.agenda_slots
            SET starts_at = starts_at + interval '1 hour', ends_at = ends_at + interval '1 hour'
            WHERE id = :id"""), {"id": slot["id"]})

    # Entrada de estoque pelo administrador; saldo negativo é recusado.
    entry = comanda.call("POST", f"/offerings/{pomade['id']}/stock", json={"change": 7})
    assert entry.status_code == 200 and entry.json()["stock_quantity"] == 10
    assert comanda.call("POST", f"/offerings/{pomade['id']}/stock", json={"change": -11}).status_code == 409
    # Editar o produto não mexe no saldo.
    edited = comanda.call("PATCH", f"/offerings/{pomade['id']}", json={
        "name": pomade["name"], "price_cents": 3500, "active": True, "track_stock": True, "min_stock": 4})
    assert edited.status_code == 200 and edited.json()["stock_quantity"] == 10


def test_cancelled_or_no_show_appointments_take_no_payment_or_items(comanda: Comanda) -> None:
    professional, service, pomade = setup_shop(comanda)
    slot = comanda.past_appointment(professional, service, "Faltou")
    path = f"/appointments/{slot['id']}"
    assert comanda.call("PATCH", path, who="barber", json={"status": "no_show"}).status_code == 200
    assert comanda.call("PUT", f"{path}/payment", who="barber", json={"payment_method": "pix"}).status_code == 409
    item = {"offering_id": pomade["id"], "quantity": 1, "request_id": str(uuid4())}
    assert comanda.call("POST", f"{path}/items", who="barber", json=item).status_code == 409

    # Concluído sem pagamento aparece como pendência no fechamento.
    other = comanda.past_appointment(professional, service, "Sem pagamento ainda")
    comanda.call("PATCH", f"/appointments/{other['id']}", who="barber", json={"status": "completed"})
    day = datetime.now(AGENDA_TZ).date()
    closing = comanda.call("GET", "/closing", params={"from": str(day - timedelta(days=1)),
                                                      "to": str(day + timedelta(days=1))}).json()
    assert other["id"] in {row["id"] for row in closing["pending"]}
    assert slot["id"] not in {row["id"] for row in closing["pending"]}
    undo = comanda.call("DELETE", f"/appointments/{other['id']}/payment", who="barber")
    assert undo.status_code == 200 and undo.json()["payment_method"] is None



def test_finished_appointments_can_be_corrected(comanda: Comanda) -> None:
    professional, service, pomade = setup_shop(comanda)
    slot = comanda.past_appointment(professional, service, "Corrigir situação")
    path = f"/appointments/{slot['id']}"
    item = {"offering_id": pomade["id"], "quantity": 2, "request_id": str(uuid4())}
    assert comanda.call("POST", f"{path}/items", who="barber", json=item).status_code == 201
    paid = comanda.call("PUT", f"{path}/payment", who="barber", json={"payment_method": "pix"})
    assert paid.status_code == 200 and paid.json()["status"] == "completed"

    def stock() -> int:
        offerings = comanda.call("GET", "", who="barber").json()["offerings"]
        return next(row for row in offerings if row["id"] == pomade["id"])["stock_quantity"]

    assert stock() == 1
    # Concluído e pago por engano: virar falta desfaz o pagamento e devolve os produtos.
    missed = comanda.call("PATCH", path, who="barber", json={"status": "no_show"})
    assert missed.status_code == 200, missed.text
    body = missed.json()
    assert (body["status"], body["payment_method"], body["items"]) == ("no_show", None, [])
    assert stock() == 3
    # O cliente veio afinal: volta a concluído e recebe pagamento de novo.
    back = comanda.call("PATCH", path, who="barber", json={"status": "completed"})
    assert back.status_code == 200 and back.json()["status"] == "completed"
    again = comanda.call("PUT", f"{path}/payment", who="barber", json={"payment_method": "dinheiro"})
    assert again.status_code == 200 and again.json()["payment_method"] == "dinheiro"
    cancelled = comanda.call("PATCH", path, who="barber", json={"status": "cancelled"})
    assert cancelled.status_code == 200 and cancelled.json()["payment_method"] is None
    revived = comanda.call("PATCH", path, who="barber", json={"status": "completed"})
    assert revived.status_code == 200, revived.text
    # Agendamento futuro cancelado não vira concluído nem falta.
    future = comanda.created("/appointments", {
        "professional_id": professional["id"], "service_id": service["id"], "client_name": "Futuro",
        "starts_at": f"{datetime.now(AGENDA_TZ).date() + timedelta(days=50)}T17:30", "request_id": str(uuid4())})
    future_path = f"/appointments/{future['id']}"
    assert comanda.call("PATCH", future_path, who="barber", json={"status": "cancelled"}).status_code == 200
    assert comanda.call("PATCH", future_path, who="barber", json={"status": "completed"}).status_code == 422
    assert comanda.call("PATCH", future_path, who="barber", json={"status": "confirmed"}).status_code == 409
