"""Clinic Manager: importação dos relatórios do Avec e saldo do cliente (crédito ou dívida).

Os arquivos são montados aqui com dados fictícios, no mesmo formato dos relatórios do Avec.
"""

import base64
import io
from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID

import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from openpyxl import Workbook
from test_clinic_manager_postgres import Clinic
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.clinic_manager.importer import parse_cents, read_file
from app.modules.clinic_manager.models import CLINIC_TZ
from app.repository import Repository
from app.settings import Settings

postgres_platform = test_postgres.platform


@pytest.fixture(scope="module")
def lk(postgres_platform: Platform) -> Iterator[Clinic]:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        admin = add_auth_user(connection, email_for("kessy", platform.suffix))
        desk = add_auth_user(connection, email_for("recep", platform.suffix))
    with platform.database.session(platform.admin, "aal2") as connection:
        repo = Repository(connection)
        tenant = repo.create_organization("Clínica Importada", f"imp-{platform.suffix}")["id"]
        products = {item["slug"]: item["id"] for item in repo.list_products()}
    for subject, name, role in ((admin, "kessy", "cliente_admin"), (desk, "recep", "cliente_usuario")):
        confirm_membership(platform.database, platform.admin, subject, tenant, email_for(name, platform.suffix), role)
    with platform.database.session(platform.admin, "aal2", tenant) as connection:
        assert Repository(connection).upsert_entitlement(tenant, products["clinica"], True, None, None)
    people = {str(admin): admin, str(desk): desk}
    app = create_app(Settings(_env_file=None))

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        yield Clinic(client, platform, tenant, admin, desk)


def xlsx(rows: list[list]) -> bytes:
    book = Workbook()
    for row in rows:
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def files() -> list[dict]:
    soon = datetime.now(CLINIC_TZ).date() + timedelta(days=5)
    past = datetime.now(CLINIC_TZ).date() - timedelta(days=5)
    clients = xlsx([
        ["Cliente", "Código", "Aniversário", "Telefone", "Celular", "E-mail", "Sexo", "Como Conheceu", "CPF", "CEP",
         "Endereço", "Número", "Estado", "Cidade", "Complemento", "Bairro", "Profissão", "Cadastrado", "Obs", "RG"],
        ["Ana Souza", "10", "04/12/1980", "", 41999990001, "ana@exemplo.com", "F", "Instagram", "529.982.247-25", "",
         "Rua A", 10, "PR", "Curitiba", "", "Centro", "Advogada", "05/03/2025", "", ""],
        ["Bia Lima", "", "", "", 41999990002, "invalido", "P", "", "111.111.111-11", "", "", 0, "", "", "", "", "",
         "06/03/2025", "Prefere tarde", ""],
        ["Carla Dias", "12", "", "", 41999990003, "", "M", "", "", "", "", 0, "", "", "", "", "", "07/03/2025", "", ""],
    ])
    services = "﻿avec_id;servico;categoria;descricao;duracao_min;custo;valor\n" \
               "1;Drenagem Linfática;Estética Corporal;;60;0,00;180,00\n" \
               "2;Limpeza de Pele Profunda;Estética Facial;;90;0,00;A partir de 200,00\n"
    agenda = xlsx([
        ["Data Cadastro Reserva", "Data Reserva", "Hora", "Cliente", "Celular", "Data Cadastro Cliente", "E-mail",
         "Profissional", "Serviço", "Origem", "Status", "Observação", "Data Comanda", "Número", "Quem Cadastrou"],
        ["01/12/2026", f"{soon:%d/%m/%Y}", "09:00", "Ana Souza", 41999990001, "", "", "Kessy", "Drenagem Linfática",
         "Local", "Agendado", "", "", 0, "Kessy"],
        ["01/12/2026", f"{soon:%d/%m/%Y}", "10:30", "Carla Dias", 41999990003, "", "", "Kessy",
         "Limpeza de Pele - Promocional", "Local", "Confirmado", "", "", 0, "Kessy"],
        ["01/12/2026", f"{soon:%d/%m/%Y}", "14:00", "Ana Souza", 41999990001, "", "", "Kessy", "Drenagem Linfática",
         "Local", "Cancelado", "", "", 0, "Kessy"],
        ["01/12/2026", f"{past:%d/%m/%Y}", "09:00", "Ana Souza", 41999990001, "", "", "Kessy", "Drenagem Linfática",
         "Local", "Agendado", "", "", 0, "Kessy"],
        ["01/12/2026", f"{soon:%d/%m/%Y}", "16:00", "Duda Nova", 41999990009, "", "", "Kessy", "Drenagem Linfática",
         "Online", "Agendado", "", "", 0, "Kessy"],
    ])
    packages = xlsx([
        ["Cliente", "Pacote", "Serviço", "Total", "Utilizados", "Validade", "Compra", "Valor de venda",
         "Valor unitário", "Valor pendente"],
        ["Ana Souza", "Drenagem 5 sessões", "Drenagem Linfática", 5, 2, "30/03/2030", "01/10/2026", 740, 148, 444],
        ["Carla Dias", "Drenagem 3", "Drenagem Linfática", 3, 3, "30/03/2030", "01/09/2026", 400, 133, 0],
    ])
    credits = "ultima_movimentacao;cliente;codigo_cliente;celular;email;credito_ou_divida\n" \
              "07/05/2025;Ana Souza;;41999990001;;107,40\n" \
              "10/09/2025;Carla Dias;;41999990003;;-287,00\n"
    raw = {"clientes.xlsx": clients, "servicos.csv": services.encode("utf-8"), "agenda.xlsx": agenda,
           "pacotes.xlsx": packages, "creditos.csv": credits.encode("utf-8")}
    return [{"name": name, "content_base64": base64.b64encode(content).decode()} for name, content in raw.items()]


def call(state: Clinic, method: str, route: str, subject: UUID, payload: dict | None = None, status: int = 200):
    response = state.client.request(method, f"{state.path()}{route}", headers=state.who(subject), json=payload)
    assert response.status_code == status, response.text
    return response.json()


def test_parser_reads_avec_formats() -> None:
    parsed = {item["name"]: read_file(base64.b64decode(item["content_base64"]), item["name"]) for item in files()}
    assert {name: item.kind for name, item in parsed.items()} == {
        "clientes.xlsx": "clients", "servicos.csv": "services", "agenda.xlsx": "appointments",
        "pacotes.xlsx": "packages", "creditos.csv": "credits"}
    ana, bia = parsed["clientes.xlsx"].records[:2]
    assert ana["phone"] == "5541999990001" and ana["cpf"] == "52998224725" and ana["gender"] == "feminino"
    assert ana["birth_date"].year == 1980 and "Curitiba - PR" in ana["address"] and "Advogada" in ana["notes"]
    assert bia["cpf"] is None and bia["email"] is None and bia["gender"] == "nao_informar"
    assert any("CPF inválido" in problem for problem in parsed["clientes.xlsx"].problems)
    limpeza = parsed["servicos.csv"].records[1]
    assert limpeza["price_cents"] == 20000 and "A partir de" in limpeza["description"]
    assert [item["amount_cents"] for item in parsed["creditos.csv"].records] == [10740, -28700]
    assert parse_cents("1.234,56") == 123456 and parse_cents(740) == 74000 and parse_cents("R$ 90,00") == 9000


def test_import_preview_apply_and_reimport(lk: Clinic) -> None:
    body = {"files": files()}
    call(lk, "POST", "/import/preview", lk.dani, body, 403)

    preview = call(lk, "POST", "/import/preview", lk.carol, body)
    assert preview["counts"]["clients"] == {"new": 3}
    assert preview["counts"]["services"] == {"new": 2}
    assert [item["name"] for item in preview["services_to_map"]] == ["Limpeza de Pele - Promocional"]
    assert preview["services_to_map"][0]["suggestion"] == "servico:Limpeza de Pele Profunda"
    assert [item["name"] for item in preview["professionals_to_map"]] == ["Kessy"]
    # Sem as escolhas, nada é gravado.
    call(lk, "POST", "/import/apply", lk.carol, body, 409)

    body |= {"services": {"Limpeza de Pele - Promocional": "servico:Limpeza de Pele Profunda"},
             "professionals": {"Kessy": "novo"}}
    result = call(lk, "POST", "/import/apply", lk.carol, body)
    counts = result["counts"]
    assert counts["clients"] == {"new": 3, "from_appointments": 1}
    assert counts["appointments"] == {"new": 3, "cancelled": 1, "past_open": 1}
    assert counts["packages"] == {"new": 1, "used_up": 1}
    assert counts["credits"] == {"credit": 1, "debt": 1}

    people = {item["full_name"]: item for item in call(lk, "GET", "/clients", lk.dani)}
    assert set(people) == {"Ana Souza", "Bia Lima", "Carla Dias", "Duda Nova"}
    assert not people["Ana Souza"]["whatsapp_opt_in"]  # sem consentimento registrado no Avec
    model = call(lk, "GET", "", lk.carol)
    assert {item["name"] for item in model["professionals"]} == {"Kessy"}
    procedures = {item["name"]: item for item in model["procedures"]}
    assert procedures["Limpeza de Pele Profunda"]["duration_minutes"] == 90
    ana = call(lk, "GET", f"/clients/{people['Ana Souza']['id']}", lk.carol)
    assert [item["source"] for item in ana["history"]] == ["importacao"]
    packages = call(lk, "GET", f"/clients/{ana['id']}/packages", lk.carol)
    assert [(item["sessions_total"], item["price_cents"]) for item in packages] == [(3, 0)]
    assert call(lk, "GET", f"/clients/{ana['id']}/credits", lk.dani)["balance_cents"] == 10740
    assert call(lk, "GET", f"/clients/{people['Carla Dias']['id']}/credits", lk.dani)["balance_cents"] == -28700

    again = call(lk, "POST", "/import/apply", lk.carol, body)
    assert again["counts"]["clients"] == {"existing": 3}
    assert again["counts"]["appointments"] == {"existing": 3, "cancelled": 1, "past_open": 1}
    assert again["counts"]["packages"] == {"existing": 1, "used_up": 1}
    assert again["counts"]["credits"] == {"existing": 2}
    assert len(call(lk, "GET", "/clients", lk.dani)) == 4
    assert len(call(lk, "GET", "/import/runs", lk.carol)) == 2


def test_client_credit_pays_a_comanda(lk: Clinic) -> None:
    person = lk.post("/clients", {"full_name": "Eva Saldo", "phone": "41999990099"}, lk.dani)
    path = f"/clients/{person['id']}/credits"
    call(lk, "POST", path, lk.dani, {"amount_cents": 5000, "reason": "Adiantamento"}, 403)
    assert call(lk, "POST", path, lk.carol, {"amount_cents": 5000, "reason": "Adiantamento"}, 201)["balance_cents"] == 5000

    product = call(lk, "POST", "/products", lk.carol, {"name": "Sérum", "sale_price_cents": 8000, "usage": "sale"}, 201)
    call(lk, "POST", f"/products/{product['id']}/entries", lk.carol, {"quantity": 5, "unit_cost_cents": 1000}, 201)
    sale = call(lk, "POST", "/sales", lk.dani, {"client_id": person["id"]}, 201)
    sale = call(lk, "POST", f"/sales/{sale['id']}/items", lk.dani, {"kind": "product", "product_id": product["id"],
                                                                     "quantity": 1}, 201)
    assert sale["client_balance_cents"] == 5000
    call(lk, "POST", f"/sales/{sale['id']}/payments", lk.dani, {"method": "saldo_cliente", "amount_cents": 6000}, 422)
    call(lk, "POST", f"/sales/{sale['id']}/payments", lk.dani, {"method": "saldo_cliente", "amount_cents": 5000}, 201)
    sale = call(lk, "POST", f"/sales/{sale['id']}/payments", lk.dani, {"method": "pix", "amount_cents": 3000}, 201)
    assert [payment["fee_bp"] for payment in sale["payments"] if payment["method"] == "saldo_cliente"] == [0]
    closed = call(lk, "POST", f"/sales/{sale['id']}/close", lk.dani)
    assert closed["status"] == "closed" and closed["client_balance_cents"] == 0
    moves = call(lk, "GET", path, lk.dani)["moves"]
    assert [(item["kind"], item["amount_cents"]) for item in moves] == [("comanda", -5000), ("ajuste", 5000)]

    # Comanda sem cliente não usa saldo.
    loose = call(lk, "POST", "/sales", lk.dani, {"client_id": None}, 201)
    call(lk, "POST", f"/sales/{loose['id']}/items", lk.dani, {"kind": "product", "product_id": product["id"],
                                                               "quantity": 1}, 201)
    call(lk, "POST", f"/sales/{loose['id']}/payments", lk.dani, {"method": "saldo_cliente", "amount_cents": 100}, 422)
