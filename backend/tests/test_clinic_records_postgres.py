"""Clinic Manager (fase 2): privacidade do prontuário, arquivos cifrados, pacotes e orçamentos."""

import base64
import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_clinic_manager_postgres import Clinic, book, setup_team
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.clinic_manager.models import CLINIC_TZ
from app.repository import Repository
from app.settings import Settings

postgres_platform = test_postgres.platform
PNG = b"\x89PNG\r\n\x1a\n" + secrets.token_bytes(64)


@pytest.fixture(scope="module")
def records(postgres_platform: Platform) -> Iterator[Clinic]:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        carol = add_auth_user(connection, email_for("carol2", platform.suffix))
        dani = add_auth_user(connection, email_for("dani2", platform.suffix))
        erin = add_auth_user(connection, email_for("erin2", platform.suffix))
        outsider = add_auth_user(connection, email_for("outsider2", platform.suffix))
    with platform.database.session(platform.admin, "aal2") as connection:
        repo = Repository(connection)
        tenant = repo.create_organization("Clínica R", f"r-{platform.suffix}")["id"]
        products = {item["slug"]: item["id"] for item in repo.list_products()}
    for subject, name, role in ((carol, "carol2", "cliente_admin"), (dani, "dani2", "cliente_usuario"),
                                (erin, "erin2", "cliente_usuario")):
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


def get(records: Clinic, route: str, subject: UUID, status: int = 200):
    response = records.client.get(f"{records.path()}{route}", headers=records.who(subject))
    assert response.status_code == status, response.text
    return response.json() if status == 200 and "json" in response.headers.get("content-type", "") else response


TEMPLATE = {"name": "Anamnese facial", "valid_days": 180, "questions": [
    {"id": "gestante", "label": "Está gestante?", "type": "yes_no", "required": True, "alert": True},
    {"id": "alergias", "label": "Alergias", "type": "text"},
    {"id": "pele", "label": "Tipo de pele", "type": "choice", "options": ["seca", "oleosa", "mista"]},
]}


def test_clinical_data_is_private_and_immutable(records: Clinic) -> None:
    team = setup_team(records)
    procedure = {**team["procedure"], "requires_anamnesis": True}
    procedure.pop("id")
    response = records.client.put(f"{records.path()}/procedures/{team['procedure']['id']}",
                                  headers=records.who(records.carol),
                                  json={**procedure, "professional_ids": [team["professional"]["id"]]})
    assert response.status_code == 200, response.text
    assert book(records, team, "09:00").status_code == 201
    window = f"?from={team['day']}&to={team['day'] + timedelta(days=1)}"
    agenda = get(records, window, records.dani)
    assert [item["anamnesis_pending"] for item in agenda["appointments"] if item["kind"] == "appointment"] == [True]

    client_id = team["client"]["id"]
    for route in (f"/clients/{client_id}/clinical",):
        get(records, route, records.dani, 403)
    assert records.client.post(f"{records.path()}/clients/{client_id}/notes", headers=records.who(records.dani),
                               json={"body": "teste"}).status_code == 403

    template = records.post("/anamnesis-templates", TEMPLATE)
    bad = records.client.post(f"{records.path()}/clients/{client_id}/anamnesis", headers=records.who(records.carol),
                              json={"template_id": template["id"], "answers": {"alergias": "nenhuma"}})
    assert bad.status_code == 422  # obrigatória sem resposta
    form = records.post(f"/clients/{client_id}/anamnesis", {"template_id": template["id"], "client_acknowledged": True,
                        "answers": {"gestante": "sim", "pele": "mista", "extra": "ignorada"}})
    assert form["alerts"] == ["Está gestante?"] and "extra" not in form["answers"]
    agenda = get(records, window, records.dani)
    assert [item["anamnesis_pending"] for item in agenda["appointments"] if item["kind"] == "appointment"] == [False]

    # Profissional com usuário ligado lê e escreve o prontuário; a evolução sai com o nome dele.
    get(records, f"/clients/{client_id}/clinical", records.erin, 403)
    member = next(item for item in get(records, "/members", records.carol) if item["user_id"] == str(records.erin))
    person = {**team["professional"], "user_id": member["user_id"], "procedure_ids": [team["procedure"]["id"]]}
    person.pop("id")
    assert records.client.put(f"{records.path()}/professionals/{team['professional']['id']}",
                              headers=records.who(records.carol), json=person).status_code == 200
    note = records.post(f"/clients/{client_id}/notes", {"body": "Pele sensível, usar protocolo suave."}, records.erin)
    assert note["professional_id"] == team["professional"]["id"]
    record = get(records, f"/clients/{client_id}/clinical", records.erin)
    assert [item["body"] for item in record["notes"]] == ["Pele sensível, usar protocolo suave."]
    assert record["forms"][0]["template_name"] == "Anamnese facial"

    # Usuário de fora da empresa não pode ser ligado a um profissional.
    outsider = {**person, "user_id": str(records.outsider)}
    assert records.client.put(f"{records.path()}/professionals/{team['professional']['id']}",
                              headers=records.who(records.carol), json=outsider).status_code == 422

    # No banco: a recepção não enxerga nenhuma linha clínica e ninguém altera uma evolução.
    with records.platform.database.session(records.dani, "aal2", records.tenant) as connection:
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.clinical_notes")) == 0
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.anamnesis_forms")) == 0
    with pytest.raises(DBAPIError),             records.platform.database.session(records.carol, "aal2", records.tenant) as connection:
        connection.execute(text("UPDATE clinic_manager.clinical_notes SET body = 'alterado'"))
    audit = get(records, "/audit", records.carol)
    assert "Pele sensível" not in str(audit) and "Está gestante" not in str(audit)


def test_files_are_encrypted_and_checked(records: Clinic) -> None:
    team = setup_team(records)
    client_id = team["client"]["id"]
    payload = {"kind": "before", "title": "Antes - rosto", "content_type": "image/png",
               "content_base64": base64.b64encode(PNG).decode()}
    assert records.client.post(f"{records.path()}/clients/{client_id}/files", headers=records.who(records.dani),
                               json=payload).status_code == 403
    fake = {**payload, "content_base64": base64.b64encode(b"%PDF-1.4 nao e png").decode()}
    assert records.client.post(f"{records.path()}/clients/{client_id}/files", headers=records.who(records.carol),
                               json=fake).status_code == 422
    stored = records.post(f"/clients/{client_id}/files", payload)
    assert stored["size_bytes"] == len(PNG)
    with records.platform.owner.begin() as connection:
        sealed = connection.scalar(text("SELECT sealed FROM clinic_manager.client_files WHERE id = :id"),
                                   {"id": stored["id"]})
    assert PNG[8:40] not in bytes(sealed)
    download = get(records, f"/files/{stored['id']}", records.carol)
    assert download.content == PNG and download.headers["cache-control"] == "no-store"
    get(records, f"/files/{stored['id']}", records.dani, 403)
    assert records.client.delete(f"{records.path()}/files/{stored['id']}",
                                 headers=records.who(records.carol)).status_code == 204
    get(records, f"/files/{stored['id']}", records.carol, 404)


def test_packages_control_sessions(records: Clinic) -> None:
    team = setup_team(records)
    package = records.post("/packages", {"client_id": team["client"]["id"], "procedure_id": team["procedure"]["id"],
                                         "sessions_total": 2, "price_cents": 30000}, records.dani)
    assert package["sessions_left"] == 2
    first = book(records, team, "09:00", package_id=package["id"])
    assert first.status_code == 201 and first.json()["price_cents"] == 0
    assert book(records, team, "10:00", package_id=package["id"]).status_code == 201
    assert book(records, team, "11:00", package_id=package["id"]).status_code == 409
    listed = get(records, f"/clients/{team['client']['id']}/packages", records.dani)[0]
    assert (listed["sessions_booked"], listed["sessions_left"]) == (2, 0)
    blocked = records.client.patch(f"{records.path()}/packages/{package['id']}", headers=records.who(records.dani),
                                   json={"status": "cancelled"})
    assert blocked.status_code == 409
    records.client.patch(f"{records.path()}/appointments/{first.json()['id']}", headers=records.who(records.dani),
                         json={"status": "cancelled"})
    assert book(records, team, "11:00", package_id=package["id"]).status_code == 201
    # Pacote de outro procedimento não serve.
    other = records.post("/procedures", {"name": f"Outro {uuid4().hex[:4]}", "duration_minutes": 30, "price_cents": 100,
                                         "professional_ids": [team["professional"]["id"]]})
    wrong = records.post("/packages", {"client_id": team["client"]["id"], "procedure_id": other["id"],
                                       "sessions_total": 1, "price_cents": 100}, records.dani)
    assert book(records, team, "11:30", package_id=wrong["id"]).status_code == 409


def test_budget_approval_creates_packages(records: Clinic) -> None:
    team = setup_team(records)
    second = records.post("/procedures", {"name": f"Peeling {uuid4().hex[:4]}", "duration_minutes": 30,
                                          "price_cents": 10000, "professional_ids": [team["professional"]["id"]]})
    valid = (datetime.now(CLINIC_TZ).date() + timedelta(days=15)).isoformat()
    budget = records.post("/budgets", {"client_id": team["client"]["id"], "valid_until": valid, "discount_cents": 1001,
                                       "items": [{"procedure_id": team["procedure"]["id"], "sessions": 4,
                                                  "unit_price_cents": 18000},
                                                 {"procedure_id": second["id"], "sessions": 1,
                                                  "unit_price_cents": 10000}]}, records.dani)
    assert budget["total_cents"] == 72000 + 10000 - 1001 and budget["status"] == "open"
    approved = records.post(f"/budgets/{budget['id']}/approve", {}, records.dani, 200)
    assert approved["status"] == "approved"
    assert records.client.post(f"{records.path()}/budgets/{budget['id']}/reject",
                               headers=records.who(records.dani)).status_code == 409
    packages = get(records, f"/clients/{team['client']['id']}/packages", records.dani)
    assert sorted(item["price_cents"] for item in packages) == [9878, 71121]
    assert sum(item["price_cents"] for item in packages) == budget["total_cents"]
    too_much = records.client.post(f"{records.path()}/budgets", headers=records.who(records.dani), json={
        "client_id": team["client"]["id"], "valid_until": valid, "discount_cents": 999999,
        "items": [{"procedure_id": second["id"], "sessions": 1, "unit_price_cents": 100}]})
    assert too_much.status_code == 422
