"""Clinic Manager (fase 3): comanda, caixa, comissões, despesas, estoque com lotes e relatórios."""

import base64
import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import ClassVar
from urllib.parse import urlencode
from uuid import UUID, uuid4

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
    assert {"served", "came_back", "first_timers", "rate"} <= set(report["returning"])
    wide = call(finance, "GET", f"/reports?from={today - timedelta(days=30)}&to={today + timedelta(days=60)}",
                finance.carol)
    assert sum(cell["total"] for cell in wide["heatmap"]) >= 1
    assert all(0 <= cell["weekday"] <= 6 and 0 <= cell["hour"] <= 23 for cell in wide["heatmap"])
    assert sum(row["clients"] for row in report["origins"]) >= 1
    staff = call(finance, "GET", f"/client-insights?from={today - timedelta(days=30)}&to={today + timedelta(days=60)}",
                 finance.dani)  # recepção vê relacionamento, sem valores
    assert staff["heatmap"] == wide["heatmap"] and "gross_cents" not in staff


def test_closing_the_sale_finishes_the_appointment(finance: Clinic) -> None:
    """Pedido da LK (17/12): comanda direto do atendimento confirmado, sem abrir caixa; fechar conclui."""
    team = setup_team(finance)
    started, later = (book(finance, team, hour).json() for hour in ("09:00", "10:00"))

    def status_of(appointment_id: str) -> str:
        with finance.platform.owner.begin() as connection:
            return connection.execute(text("SELECT status FROM clinic_manager.appointments WHERE id = :id"),
                                      {"id": appointment_id}).scalar_one()

    with finance.platform.owner.begin() as connection:  # o primeiro já começou (há 1 hora)
        connection.execute(text("""UPDATE clinic_manager.appointments SET status = 'confirmed',
            starts_at = now() - interval '1 hour', ends_at = now() - interval '30 minutes' WHERE id = :id"""),
            {"id": started["id"]})
    for appointment, expected in ((started, "completed"), (later, "scheduled")):
        sale = call(finance, "POST", "/sales", finance.dani, {"appointment_id": appointment["id"]}, 201)
        call(finance, "POST", f"/sales/{sale['id']}/payments", finance.dani,
             {"method": "pix", "amount_cents": sale["total_cents"]}, 201)
        assert call(finance, "POST", f"/sales/{sale['id']}/close", finance.dani)["status"] == "closed"
        assert status_of(appointment["id"]) == expected


def test_closing_the_sale_takes_one_session_of_the_package(finance: Clinic) -> None:
    """Pacote de 10 sessões: o atendimento marcado sem o pacote baixa 1 sessão pela comanda; o marcado com o
    pacote baixa ao concluir (fechar a comanda conclui). Nos dois casos a sessão sai com valor zero, uma vez só."""
    team = setup_team(finance)
    package = call(finance, "POST", "/packages", finance.dani, {"client_id": team["client"]["id"],
        "procedure_id": team["procedure"]["id"], "sessions_total": 10, "price_cents": 100000}, 201)
    plain = book(finance, team, "09:00").json()
    booked = book(finance, team, "10:00", package_id=package["id"]).json()
    with finance.platform.owner.begin() as connection:  # os dois já começaram
        for hours, appointment in ((4, plain), (2, booked)):
            connection.execute(text("""UPDATE clinic_manager.appointments SET status = 'confirmed',
                starts_at = now() - make_interval(hours => :hours), ends_at = now() - make_interval(hours => :hours - 1)
                WHERE id = :id"""), {"hours": hours, "id": appointment["id"]})

    def left() -> int:
        rows = call(finance, "GET", f"/clients/{team['client']['id']}/packages", finance.dani)
        return next(row for row in rows if row["id"] == package["id"])["sessions_left"]

    assert left() == 9  # a sessão marcada com o pacote fica reservada
    for appointment in (plain, booked):
        sale = call(finance, "POST", "/sales", finance.dani, {"appointment_id": appointment["id"]}, 201)
        assert sale["total_cents"] == 0
        assert call(finance, "POST", f"/sales/{sale['id']}/close", finance.dani)["status"] == "closed"
    assert left() == 8


def test_client_list_filters_by_package_and_procedure(finance: Clinic) -> None:
    """Lista de clientes (pedido 17/12): só com pacote ativo, por procedimento, quantidade e total."""
    team = setup_team(finance)
    tag = uuid4().hex[:6]
    owner, other = (call(finance, "POST", "/clients", finance.dani, {"full_name": f"{name} {tag}"}, 201)
                    for name in ("Ana Pacote", "Bia Avulsa"))
    call(finance, "POST", "/packages", finance.dani, {"client_id": owner["id"],
         "procedure_id": team["procedure"]["id"], "sessions_total": 10, "price_cents": 100000}, 201)

    def names(**query) -> list[str]:
        rows = call(finance, "GET", f"/clients?{urlencode({'search': tag, **query})}", finance.dani)
        return [row["full_name"] for row in rows]

    assert names() == [owner["full_name"], other["full_name"]]
    assert names(with_package="true") == [owner["full_name"]]
    assert names(procedure_id=team["procedure"]["id"]) == [owner["full_name"]]
    assert names(limit=1) == [owner["full_name"]]
    first = call(finance, "GET", f"/clients?{urlencode({'search': tag, 'limit': 1})}", finance.dani)[0]
    assert first["total"] == 2 and first["packages"] == 1 and first["package_sessions"] == 10
    assert len(names(limit=0)) == 2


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


def test_subscription_gift_card_and_cashback(finance: Clinic) -> None:
    team = setup_team(finance)
    client, procedure = team["client"]["id"], team["procedure"]["id"]
    # Clube: plano com 2 sessões por mês, cobrado na comanda; ao fechar viram as sessões do mês.
    call(finance, "POST", "/plans", finance.dani, {"name": "Clube Pele", "price_cents": 30000,
                                                    "items": [{"procedure_id": procedure, "sessions": 2}]}, 403)
    plan = call(finance, "POST", "/plans", finance.carol, {"name": "Clube Pele", "price_cents": 30000,
                                                            "items": [{"procedure_id": procedure, "sessions": 2}]}, 201)
    subscription = call(finance, "POST", "/subscriptions", finance.dani, {"client_id": client, "plan_id": plan["id"]}, 201)
    assert subscription["paid_this_month"] is False
    sale = call(finance, "POST", "/sales", finance.dani, {"client_id": client}, 201)
    path = f"/sales/{sale['id']}"
    sale = call(finance, "POST", f"{path}/items", finance.dani, {"kind": "subscription",
                                                                "subscription_id": subscription["id"]}, 201)
    assert sale["total_cents"] == 30000
    call(finance, "POST", f"{path}/items", finance.dani, {"kind": "subscription", "subscription_id": subscription["id"]}, 409)
    # Vale-presente vendido na mesma comanda.
    sale = call(finance, "POST", f"{path}/items", finance.dani, {"kind": "gift_card", "gift_amount_cents": 10000,
                                                                "recipient_name": "Ana"}, 201)
    code = sale["items"][-1]["description"].split()[1]
    assert sale["total_cents"] == 40000
    assert call(finance, "GET", f"/gift-cards?code={code}", finance.dani) == []  # pendente até fechar
    # Cashback de 5% sobre o que foi pago (não sobre saldo ou vale).
    call(finance, "PUT", "/loyalty", finance.dani, {"cashback_bp": 500}, 403)
    call(finance, "PUT", "/loyalty", finance.carol, {"cashback_bp": 500, "cashback_min_cents": 1000})
    call(finance, "POST", f"{path}/payments", finance.dani, {"method": "pix", "amount_cents": 40000}, 201)
    call(finance, "POST", f"{path}/close", finance.dani)
    packages = call(finance, "GET", f"/clients/{client}/packages", finance.dani)
    [month] = [item for item in packages if item.get("subscription_id")]
    assert (month["sessions_total"], month["price_cents"]) == (2, 30000) and month["expires_on"]
    assert call(finance, "GET", "/subscriptions", finance.dani)[0]["paid_this_month"] is True
    credits = call(finance, "GET", f"/clients/{client}/credits", finance.dani)
    assert credits["balance_cents"] == 2000 and credits["moves"][0]["kind"] == "cashback"

    # Vale usado como pagamento em outra comanda (sem cliente), até o saldo.
    [card] = call(finance, "GET", f"/gift-cards?code={code}", finance.dani)
    assert (card["status"], card["balance_cents"]) == ("active", 10000)
    other = call(finance, "POST", "/sales", finance.dani, {"client_id": None}, 201)
    other_path = f"/sales/{other['id']}"
    call(finance, "POST", f"{other_path}/items", finance.dani, {"kind": "procedure", "procedure_id": procedure}, 201)
    call(finance, "POST", f"{other_path}/payments", finance.dani, {"method": "vale_presente", "amount_cents": 12000,
                                                                    "gift_card_code": code}, 422)
    call(finance, "POST", f"{other_path}/payments", finance.dani, {"method": "vale_presente", "amount_cents": 5000,
                                                                    "gift_card_code": "ZZZZZZZZ"}, 404)
    call(finance, "POST", f"{other_path}/payments", finance.dani, {"method": "vale_presente", "amount_cents": 10000,
                                                                    "gift_card_code": code.lower()}, 201)
    call(finance, "POST", f"{other_path}/payments", finance.dani, {"method": "pix", "amount_cents": 8000}, 201)
    call(finance, "POST", f"{other_path}/close", finance.dani)
    assert call(finance, "GET", f"/gift-cards?code={code}", finance.dani)[0]["balance_cents"] == 0
    call(finance, "PUT", "/loyalty", finance.carol, {"cashback_bp": 0})


def test_duplicate_clients_are_merged(finance: Clinic) -> None:
    team = setup_team(finance)
    keep = team["client"]
    other = finance.post("/clients", {"full_name": "maria   TESTE", "email": "maria@exemplo.com",
                                      "cpf": "52998224725"}, finance.dani)
    call(finance, "POST", "/clients/" + other["id"] + "/credits", finance.carol, {"amount_cents": 1500, "reason": "Troco"}, 201)
    groups = call(finance, "GET", "/client-duplicates", finance.carol)
    assert any({keep["id"], other["id"]} <= {person["id"] for person in group["clients"]} for group in groups)
    call(finance, "POST", "/client-merge", finance.dani, {"keep_id": keep["id"], "duplicate_id": other["id"]}, 403)
    merged = call(finance, "POST", "/client-merge", finance.carol, {"keep_id": keep["id"], "duplicate_id": other["id"]})
    assert merged["client"]["cpf"] == "52998224725" and merged["client"]["email"] == "maria@exemplo.com"
    assert call(finance, "GET", f"/clients/{keep['id']}/credits", finance.dani)["balance_cents"] == 1500
    gone = call(finance, "GET", f"/clients/{other['id']}", finance.carol)
    assert gone["active"] is False and "juntado" in gone["notes"]


class FakeSefin:
    """Emissor Nacional simulado: a primeira nota perde a resposta, a consulta da DPS a recupera."""

    sent: ClassVar[list[bytes]] = []
    known: ClassVar[dict] = {}

    def __init__(self, environment, pfx, password):
        assert environment == "restrita" and pfx

    def close(self):
        pass

    def issue(self, xml: bytes):
        from app.modules.nfse.sefin import CommunicationError, Result

        FakeSefin.sent.append(xml)
        ident = xml.split(b'Id="', 1)[1].split(b'"', 1)[0].decode()
        FakeSefin.known[ident] = Result(True, access_key="3".zfill(50), number="77", xml=b"<NFSe>ok</NFSe>")
        if len(FakeSefin.sent) == 1:
            raise CommunicationError("ReadTimeout")
        return FakeSefin.known[ident]

    def find_by_dps(self, ident: str):
        return FakeSefin.known.get(ident)


def test_invoice_per_sale_with_own_certificate(finance: Clinic, monkeypatch) -> None:
    from test_nfse import ISSUER, PASSWORD, rsa_certificate

    from app.modules.clinic_manager import invoices

    monkeypatch.setattr(invoices, "sefin_client", FakeSefin)
    team = setup_team(finance)
    procedure, client = team["procedure"]["id"], team["client"]["id"]
    fiscal = f"/api/v1/tenants/{finance.tenant}/tools/clinica/fiscal"
    sale = call(finance, "POST", "/sales", finance.dani, {"client_id": client}, 201)
    path = f"/sales/{sale['id']}"
    call(finance, "POST", f"{path}/items", finance.dani, {"kind": "procedure", "procedure_id": procedure,
                                                          "unit_price_cents": 20000}, 201)
    cream = product(finance, "Protetor NF")
    call(finance, "POST", f"/products/{cream['id']}/entries", finance.carol, {"quantity": 3}, 201)
    call(finance, "POST", f"{path}/items", finance.dani, {"kind": "product", "product_id": cream["id"]}, 201)
    call(finance, "PUT", f"{path}/discount", finance.dani, {"discount_cents": 2500})
    call(finance, "POST", f"{path}/invoice", finance.dani, {}, 409)  # sem parâmetros
    settings = {"environment": "restrita", "issuer_cnpj": ISSUER, "municipality_ibge": "3519071",
                "national_tax_code": "060101", "simples_option": 3, "lookup_address": False,
                "service_description": "Serviços de estética: {servicos}"}
    who = finance.who(finance.carol)
    assert finance.client.put(f"{fiscal}/settings", headers=finance.who(finance.dani), json=settings).status_code == 403
    assert finance.client.put(f"{fiscal}/settings", headers=who, json=settings).status_code == 200
    call(finance, "POST", f"{path}/invoice", finance.dani, {}, 409)  # comanda aberta
    call(finance, "POST", f"{path}/payments", finance.dani, {"method": "pix", "amount_cents": 22500}, 201)
    call(finance, "POST", f"{path}/close", finance.dani)
    call(finance, "POST", f"{path}/invoice", finance.dani, {}, 409)  # sem certificado
    upload = {"content_base64": base64.b64encode(rsa_certificate()).decode(), "password": PASSWORD.decode()}
    assert finance.client.put(f"{fiscal}/certificate", headers=who, json=upload).status_code == 200
    call(finance, "POST", f"{path}/invoice", finance.dani, {"taker_document": "111.111.111-11"}, 422)
    first = call(finance, "POST", f"{path}/invoice", finance.dani, {"taker_document": "529.982.247-25"})
    # Só o serviço entra (R$ 200 - desconto rateado de 25 / 250 × 200 = 20): R$ 180.
    assert first["status"] == "verificar" and first["amount_cents"] == 18000 and first["dps_number"] == 1
    assert "Limpeza" in first["description"] or first["description"].startswith("Serviços de estética")
    second = call(finance, "POST", f"{path}/invoice", finance.dani, {})
    assert (second["id"], second["status"], second["nfse_number"]) == (first["id"], "emitida", "77")
    assert len(FakeSefin.sent) == 1  # recuperada pela consulta, sem reenvio
    call(finance, "POST", f"{path}/invoice", finance.dani, {}, 409)  # já emitida
    assert finance.client.get(fiscal, headers=who).json()["next_dps_number"] == 2
    call(finance, "PUT", "/invoice-counter", finance.carol, {"next_number": 1}, 422)
    call(finance, "PUT", "/invoice-counter", finance.carol, {"next_number": 40})
    xml = finance.client.get(f"{finance.path()}/invoices/{first['id']}/xml", headers=who)
    assert xml.status_code == 200 and xml.content == b"<NFSe>ok</NFSe>"
    assert call(finance, "GET", "/invoices", finance.dani)[0]["id"] == first["id"]


def test_several_procedures_in_one_visit_share_one_sale(finance: Clinic) -> None:
    """Pedido de 21/12/2026: vários procedimentos no mesmo atendimento, com profissionais diferentes."""
    team = setup_team(finance)
    other = finance.post("/professionals", {"name": f"Dra. {uuid4().hex[:6]}", "commission_bp": 1000})
    extra = finance.post("/procedures", {"name": f"Drenagem {uuid4().hex[:4]}", "duration_minutes": 30,
                                         "price_cents": 9800, "professional_ids": [other["id"]]})
    finance.post("/hours", {"professional_id": other["id"], "weekday": team["day"].weekday(),
                            "opens_at": "09:00", "closes_at": "12:00"})
    first = book(finance, team, "09:00").json()
    joined = book(finance, team, "10:00", procedure_id=extra["id"], professional_id=other["id"], group_id=first["id"])
    assert joined.status_code == 201, joined.text
    joined = joined.json()
    assert joined["group_id"] == first["id"]
    # Juntar pelo horário extra aponta para o primeiro; cliente diferente é recusado.
    third = book(finance, team, "10:30", procedure_id=extra["id"], professional_id=other["id"], group_id=joined["id"])
    assert third.status_code == 201 and third.json()["group_id"] == first["id"]
    stranger = finance.post("/clients", {"full_name": "Outra Pessoa"}, finance.dani)
    refused = book(finance, team, "11:00", client_id=stranger["id"], group_id=first["id"])
    assert refused.status_code == 409

    sale = call(finance, "POST", "/sales", finance.dani, {"appointment_id": joined["id"]}, 201)
    assert sale["appointment_id"] == first["id"] and len(sale["items"]) == 3
    assert sale["total_cents"] == 18000 + 9800 + 9800
    assert {item["professional_id"] for item in sale["items"]} == {team["professional"]["id"], other["id"]}
    assert call(finance, "POST", "/sales", finance.dani, {"appointment_id": first["id"]}, 201)["id"] == sale["id"]

    # Comanda já aberta: o procedimento novo do atendimento entra nela.
    finance.post("/hours", {"professional_id": other["id"], "weekday": team["day"].weekday(),
                            "opens_at": "13:00", "closes_at": "15:00"})
    late = book(finance, team, "13:00", procedure_id=extra["id"], professional_id=other["id"], group_id=first["id"])
    assert late.status_code == 201, late.text
    assert len(call(finance, "GET", f"/sales/{sale['id']}", finance.dani)["items"]) == 4

    with finance.platform.owner.begin() as connection:  # o atendimento já começou
        connection.execute(text("""UPDATE clinic_manager.appointments SET starts_at = starts_at - interval '10 days',
            ends_at = ends_at - interval '10 days' WHERE id = :id OR group_id = :id"""), {"id": first["id"]})
    sale = call(finance, "GET", f"/sales/{sale['id']}", finance.dani)
    call(finance, "POST", f"/sales/{sale['id']}/payments", finance.dani, {"method": "pix", "amount_cents": sale["total_cents"]}, 201)
    assert call(finance, "POST", f"/sales/{sale['id']}/close", finance.dani)["status"] == "closed"
    with finance.platform.owner.begin() as connection:
        statuses = connection.execute(text("""SELECT DISTINCT status FROM clinic_manager.appointments
            WHERE id = :id OR group_id = :id"""), {"id": first["id"]}).scalars().all()
    assert statuses == ["completed"]
    closed = book(finance, team, "11:00", group_id=first["id"])
    assert closed.status_code == 409
