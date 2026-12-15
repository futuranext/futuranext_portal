"""Clinic Manager (fase 3): comanda, caixa, comissões, despesas, estoque com lotes e relatórios."""

import base64
import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID

import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_clinic_manager_postgres import Clinic, book, setup_team
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.clinic_manager.finance_models import commissions, proportional
from app.modules.clinic_manager.models import CLINIC_TZ
from app.repository import Repository
from app.settings import Settings

postgres_platform = test_postgres.platform


@pytest.fixture(scope="module")
def finance(postgres_platform: Platform) -> Iterator[Clinic]:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        carol = add_auth_user(connection, email_for("carol3", platform.suffix))
        dani = add_auth_user(connection, email_for("dani3", platform.suffix))
        erin = add_auth_user(connection, email_for("erin3", platform.suffix))
        outsider = add_auth_user(connection, email_for("outsider3", platform.suffix))
    with platform.database.session(platform.admin, "aal2") as connection:
        repo = Repository(connection)
        tenant = repo.create_organization("Clínica F", f"f-{platform.suffix}")["id"]
        products = {item["slug"]: item["id"] for item in repo.list_products()}
    for subject, name, role in ((carol, "carol3", "cliente_admin"), (dani, "dani3", "cliente_usuario"),
                                (erin, "erin3", "cliente_usuario")):
        confirm_membership(platform.database, platform.admin, subject, tenant, email_for(name, platform.suffix), role)
    with platform.database.session(platform.admin, "aal2", tenant) as connection:
        assert Repository(connection).upsert_entitlement(tenant, products["clinica"], True, None, None)
    people = {str(item): item for item in (carol, dani, erin, outsider)}
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    app = create_app(Settings(_env_file=None, fiscal_master_key=key))

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        state = Clinic(client, platform, tenant, carol, dani)
        # erin: profissional com usuário no portal (cliente_usuario); outsider: fora da empresa.
        object.__setattr__(state, "erin", erin)
        object.__setattr__(state, "outsider", outsider)
        yield state


def call(state: Clinic, method: str, route: str, subject: UUID, payload: dict | None = None, status: int = 200):
    response = state.client.request(method, f"{state.path()}{route}", headers=state.who(subject), json=payload)
    assert response.status_code == status, response.text
    return response.json()


def product(state: Clinic, name: str, **extra) -> dict:
    return call(state, "POST", "/products", state.carol, {"name": name, "sale_price_cents": 5000,
                                                           "min_stock": 2, **extra}, 201)


def test_commission_split_is_exact() -> None:
    assert proportional([18000, 10000], 2800) == [1800, 1000]
    assert sum(proportional([1, 1, 1], 100)) == 100
    rows = commissions([
        {"quantity": 1, "unit_price_cents": 18000, "commission_bp": 3000},
        {"quantity": 2, "unit_price_cents": 5000, "commission_bp": 1000},
    ], 2800, 456)
    assert [row["base_cents"] for row in rows] == [15906, 8838]
    assert [row["commission_cents"] for row in rows] == [4772, 884]


def test_stock_lots_leave_by_expiry(finance: Clinic) -> None:
    item = product(finance, "Ácido hialurônico", usage="use", unit="ml")
    call(finance, "POST", "/products", finance.dani, {"name": "Sem permissão"}, 403)
    soon = (datetime.now(CLINIC_TZ).date() + timedelta(days=10)).isoformat()
    later = (datetime.now(CLINIC_TZ).date() + timedelta(days=200)).isoformat()
    call(finance, "POST", f"/products/{item['id']}/entries", finance.carol,
         {"quantity": 5, "lot_code": "B", "expires_on": later, "unit_cost_cents": 900}, 201)
    stocked = call(finance, "POST", f"/products/{item['id']}/entries", finance.carol,
                   {"quantity": 3, "lot_code": "A", "expires_on": soon}, 201)
    assert stocked["stock"] == 8 and stocked["expiring"] and not stocked["low_stock"]
    call(finance, "POST", f"/products/{item['id']}/entries", finance.dani, {"quantity": 1}, 403)
    # Recepção registra consumo: sai primeiro o lote que vence antes.
    used = call(finance, "POST", "/stock/use", finance.dani, {"product_id": item["id"], "quantity": 4}, 201)
    assert used["stock"] == 4
    lots = {lot["lot_code"]: lot["quantity"] for lot in call(finance, "GET", f"/products/{item['id']}/lots", finance.dani)}
    assert lots == {"A": 0, "B": 4}
    call(finance, "POST", "/stock/use", finance.dani, {"product_id": item["id"], "quantity": 5}, 409)
    lot_b = next(lot for lot in call(finance, "GET", f"/products/{item['id']}/lots", finance.carol) if lot["lot_code"] == "B")
    call(finance, "POST", f"/products/{item['id']}/adjust", finance.dani,
         {"lot_id": lot_b["id"], "kind": "loss", "quantity": 1, "reason": "Frasco quebrado"}, 403)
    call(finance, "POST", f"/products/{item['id']}/adjust", finance.carol,
         {"lot_id": lot_b["id"], "kind": "loss", "quantity": 9, "reason": "Excesso"}, 409)
    adjusted = call(finance, "POST", f"/products/{item['id']}/adjust", finance.carol,
                    {"lot_id": lot_b["id"], "kind": "adjust", "quantity": 2, "reason": "Contagem"})
    assert adjusted["stock"] == 2 and adjusted["low_stock"]
    kinds = [row["kind"] for row in call(finance, "GET", "/stock/movements", finance.dani) if row["product_id"] == item["id"]]
    assert sorted(kinds) == ["adjust", "entry", "entry", "use", "use"]
    # O saldo do lote nunca fica negativo, nem por escrita direta da recepção.
    with finance.platform.database.session(finance.dani, "aal2", finance.tenant) as connection:

        changed = connection.execute(text("UPDATE clinic_manager.stock_lots SET quantity = 99")).rowcount
    assert changed == 0


def test_sale_from_appointment_to_reports(finance: Clinic) -> None:
    team = setup_team(finance)
    appointment = book(finance, team, "09:00")
    assert appointment.status_code == 201, appointment.text
    appointment = appointment.json()
    call(finance, "PUT", "/finance/fees", finance.dani, [{"method": "credito", "fee_bp": 300}], 403)
    fees = call(finance, "PUT", "/finance/fees", finance.carol, [{"method": "credito", "fee_bp": 300}])
    assert fees["credito"] == 300 and fees["pix"] == 0
    cream = product(finance, "Protetor solar", commission_bp=1000)
    call(finance, "POST", f"/products/{cream['id']}/entries", finance.carol, {"quantity": 3}, 201)

    sale = call(finance, "POST", "/sales", finance.dani, {"appointment_id": appointment["id"]}, 201)
    assert call(finance, "POST", "/sales", finance.dani, {"appointment_id": appointment["id"]}, 201)["id"] == sale["id"]
    assert sale["client_id"] == team["client"]["id"] and sale["total_cents"] == 18000
    assert sale["items"][0]["commission_bp"] == 3000
    sale = call(finance, "POST", f"/sales/{sale['id']}/items", finance.dani, {
        "kind": "product", "product_id": cream["id"], "quantity": 2, "professional_id": team["professional"]["id"]}, 201)
    call(finance, "PUT", f"/sales/{sale['id']}/discount", finance.dani, {"discount_cents": 99999}, 422)
    sale = call(finance, "PUT", f"/sales/{sale['id']}/discount", finance.dani, {"discount_cents": 2800})
    assert sale["total_cents"] == 25200
    call(finance, "POST", f"/sales/{sale['id']}/close", finance.dani, status=409)
    call(finance, "POST", f"/sales/{sale['id']}/payments", finance.dani, {"method": "pix", "amount_cents": 30000}, 422)
    call(finance, "POST", f"/sales/{sale['id']}/payments", finance.dani,
         {"method": "pix", "amount_cents": 1000, "installments": 2}, 422)
    call(finance, "POST", f"/sales/{sale['id']}/payments", finance.dani, {"method": "pix", "amount_cents": 10000}, 201)
    sale = call(finance, "POST", f"/sales/{sale['id']}/payments", finance.dani,
                {"method": "credito", "amount_cents": 15200, "installments": 3}, 201)
    assert sale["due_cents"] == 0 and sale["fees_cents"] == 456
    closed = call(finance, "POST", f"/sales/{sale['id']}/close", finance.dani)
    assert closed["status"] == "closed"
    call(finance, "POST", f"/sales/{sale['id']}/items", finance.dani, {"kind": "product", "product_id": cream["id"]}, 409)
    call(finance, "POST", f"/sales/{sale['id']}/cancel", finance.dani, status=409)
    stock = next(item for item in call(finance, "GET", "/products", finance.dani) if item["id"] == cream["id"])
    assert stock["stock"] == 1

    cash = call(finance, "GET", "/cash", finance.dani)
    assert cash["gross_cents"] >= 25200 and cash["fees_cents"] >= 456
    call(finance, "GET", "/reports", finance.dani, status=403)
    call(finance, "GET", "/expenses", finance.dani, status=403)
    today = datetime.now(CLINIC_TZ).date()
    call(finance, "POST", "/expenses", finance.dani, {"category": "aluguel", "description": "Aluguel",
                                                      "amount_cents": 1000, "due_on": today.isoformat()}, 403)
    expense = call(finance, "POST", "/expenses", finance.carol, {"category": "aluguel", "description": "Aluguel",
        "amount_cents": 5000, "due_on": today.isoformat(), "paid_on": today.isoformat()}, 201)
    assert expense in call(finance, "GET", "/expenses", finance.carol)
    report = call(finance, "GET", f"/reports?from={today}&to={today + timedelta(days=1)}", finance.carol)
    assert report["sales"] == 1 and report["gross_cents"] == 28000 and report["net_cents"] == 25200 - 456
    assert report["products_cents"] == 10000 and report["expenses_paid_cents"] == 5000
    assert report["by_professional"][0]["commission_cents"] == 5656
    assert report["result_cents"] == 25200 - 456 - 5000 - 5656
    assert report["by_method"] == {"pix": 10000, "credito": 15200}
    assert any(item["id"] == cream["id"] for item in report["low_stock"])


def test_packages_are_charged_once_and_sessions_are_free(finance: Clinic) -> None:
    team = setup_team(finance)
    package = call(finance, "POST", "/packages", finance.dani, {"client_id": team["client"]["id"],
        "procedure_id": team["procedure"]["id"], "sessions_total": 4, "price_cents": 60000}, 201)
    sale = call(finance, "POST", "/sales", finance.dani, {"client_id": team["client"]["id"]}, 201)
    sale = call(finance, "POST", f"/sales/{sale['id']}/items", finance.dani,
                {"kind": "package", "package_id": package["id"]}, 201)
    assert sale["total_cents"] == 60000
    other = call(finance, "POST", "/sales", finance.dani, {"client_id": team["client"]["id"]}, 201)
    call(finance, "POST", f"/sales/{other['id']}/items", finance.dani, {"kind": "package", "package_id": package["id"]}, 409)
    call(finance, "POST", f"/sales/{other['id']}/cancel", finance.dani)
    session = book(finance, team, "10:00", package_id=package["id"])
    assert session.status_code == 201, session.text
    visit = call(finance, "POST", "/sales", finance.dani, {"appointment_id": session.json()["id"]}, 201)
    assert visit["total_cents"] == 0 and visit["items"][0]["commission_bp"] == 0
    call(finance, "POST", f"/sales/{visit['id']}/items", finance.dani, {"kind": "package", "package_id": package["id"],
                                                                        "quantity": 2}, 422)


def test_sales_are_isolated_from_other_companies(finance: Clinic) -> None:
    platform = finance.platform
    call(finance, "GET", "/sales", finance.outsider, status=404)
    response = finance.client.get(f"{finance.path(platform.tenant_a)}/sales", headers=finance.who(finance.carol))
    assert response.status_code in (403, 404)


def test_presale_keeps_sessions_and_the_next_visit_uses_them(finance: Clinic) -> None:
    """Pedido da LK: comprou 2 limpezas, fez 1 hoje; a outra fica paga e é baixada na próxima vez."""
    team = setup_team(finance)
    client, procedure = team["client"]["id"], team["procedure"]["id"]
    sale = call(finance, "POST", "/sales", finance.dani, {"client_id": client}, 201)
    path = f"/sales/{sale['id']}"
    call(finance, "POST", f"{path}/items", finance.dani, {"kind": "procedure", "procedure_id": procedure,
                                                         "quantity": 2, "prepaid_sessions": 3}, 422)
    sale = call(finance, "POST", f"{path}/items", finance.dani, {"kind": "procedure", "procedure_id": procedure,
                                                                "quantity": 2, "prepaid_sessions": 1}, 201)
    assert sale["total_cents"] == 36000 and sale["items"][0]["prepaid_sessions"] == 1
    assert call(finance, "GET", f"/clients/{client}/packages", finance.dani) == []  # só ao fechar
    call(finance, "POST", f"{path}/payments", finance.dani, {"method": "pix", "amount_cents": 36000}, 201)
    call(finance, "POST", f"{path}/close", finance.dani)
    [credit] = call(finance, "GET", f"/clients/{client}/packages", finance.dani)
    assert (credit["sessions_total"], credit["sessions_left"], credit["price_cents"]) == (1, 1, 18000)
    assert credit["sale_id"] == sale["id"]

    # Pré-venda não pode ser cobrada de novo como pacote.
    other = call(finance, "POST", "/sales", finance.dani, {"client_id": client}, 201)
    call(finance, "POST", f"/sales/{other['id']}/items", finance.dani, {"kind": "package", "package_id": credit["id"]}, 409)

    # Próxima visita pela agenda: a comanda do atendimento já baixa a sessão paga, com valor zero.
    visit = book(finance, team, "10:00")
    assert visit.status_code == 201, visit.text
    detail = call(finance, "POST", "/sales", finance.dani, {"appointment_id": visit.json()["id"]}, 201)
    [item] = detail["items"]
    assert item["session_package_id"] == credit["id"] and item["unit_price_cents"] == 0 and detail["total_cents"] == 0
    [credit] = call(finance, "GET", f"/clients/{client}/packages", finance.dani)
    assert credit["sessions_left"] == 0
    # Sem sessões livres, a baixa manual é recusada; cancelar a comanda devolve a sessão.
    call(finance, "POST", f"/sales/{other['id']}/items", finance.dani, {"kind": "procedure", "procedure_id": procedure,
                                                                        "session_package_id": credit["id"]}, 409)
    call(finance, "POST", f"/sales/{detail['id']}/cancel", finance.dani)
    assert call(finance, "GET", f"/clients/{client}/packages", finance.dani)[0]["sessions_left"] == 1
    used = call(finance, "POST", f"/sales/{other['id']}/items", finance.dani, {
        "kind": "procedure", "procedure_id": procedure, "session_package_id": credit["id"]}, 201)
    assert used["total_cents"] == 0 and "sessão já paga" in used["items"][0]["description"]
    # Sem cliente na comanda não há pré-venda.
    loose = call(finance, "POST", "/sales", finance.dani, {"client_id": None}, 201)
    call(finance, "POST", f"/sales/{loose['id']}/items", finance.dani, {"kind": "procedure", "procedure_id": procedure,
                                                                        "quantity": 2, "prepaid_sessions": 1}, 422)
