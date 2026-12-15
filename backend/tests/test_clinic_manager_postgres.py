"""Clinic Manager (fase 1): cadastros, clientes, agenda e isolamento em relação ao Barber Manager."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_postgres import Platform, add_auth_user, confirm_membership, email_for

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.modules.clinic_manager.models import CLINIC_TZ
from app.repository import Repository
from app.settings import Settings

postgres_platform = test_postgres.platform


@dataclass(frozen=True)
class Clinic:
    client: TestClient
    platform: Platform
    tenant: UUID
    carol: UUID  # cliente_admin da clínica
    dani: UUID  # recepção (cliente_usuario)

    def path(self, tenant: UUID | None = None) -> str:
        return f"/api/v1/tenants/{tenant or self.tenant}/clinic"

    def who(self, subject: UUID) -> dict[str, str]:
        return {"X-Test-Actor": str(subject)}

    def post(self, route: str, payload: dict, subject: UUID | None = None, status: int = 201) -> dict:
        response = self.client.post(f"{self.path()}{route}", headers=self.who(subject or self.carol), json=payload)
        assert response.status_code == status, response.text
        return response.json()


@pytest.fixture(scope="module")
def clinic(postgres_platform: Platform) -> Iterator[Clinic]:
    platform = postgres_platform
    with platform.owner.begin() as connection:
        carol = add_auth_user(connection, email_for("carol", platform.suffix))
        dani = add_auth_user(connection, email_for("dani", platform.suffix))
    with platform.database.session(platform.admin, "aal2") as connection:
        repo = Repository(connection)
        tenant = repo.create_organization("Clínica C", f"c-{platform.suffix}")["id"]
        products = {item["slug"]: item["id"] for item in repo.list_products()}
    for subject, name, role in ((carol, "carol", "cliente_admin"), (dani, "dani", "cliente_usuario")):
        confirm_membership(platform.database, platform.admin, subject, tenant, email_for(name, platform.suffix), role)
    with platform.database.session(platform.admin, "aal2", tenant) as connection:
        assert Repository(connection).upsert_entitlement(tenant, products["clinica"], True, None, None)

    people = {str(carol): carol, str(dani): dani, str(platform.alice): platform.alice, str(platform.bob): platform.bob}
    app = create_app(Settings(_env_file=None))

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as client:
        yield Clinic(client, platform, tenant, carol, dani)


def future_day(days: int = 3):
    return datetime.now(CLINIC_TZ).date() + timedelta(days=days)


def setup_team(clinic: Clinic, *, needs_room: bool = False) -> dict:
    day = future_day()
    professional = clinic.post("/professionals", {"name": f"Dra. {uuid4().hex[:6]}", "specialty": "Biomedicina",
                                                  "commission_bp": 3000})
    procedure = clinic.post("/procedures", {
        "name": f"Limpeza de pele {uuid4().hex[:4]}", "category": "Facial", "duration_minutes": 60,
        "price_cents": 18000, "needs_room": needs_room, "recommended_sessions": 4, "session_interval_days": 30,
        "professional_ids": [professional["id"]],
    })
    clinic.post("/hours", {"professional_id": professional["id"], "weekday": day.weekday(),
                           "opens_at": "09:00", "closes_at": "12:00"})
    person = clinic.post("/clients", {"full_name": "Maria Teste", "phone": "(11) 98888-7777",
                                      "whatsapp_opt_in": True}, clinic.dani)
    return {"day": day, "professional": professional, "procedure": procedure, "client": person}


def book(clinic: Clinic, team: dict, hour: str, subject: UUID | None = None, **extra):
    return clinic.client.post(f"{clinic.path()}/appointments", headers=clinic.who(subject or clinic.dani), json={
        "request_id": str(uuid4()), "client_id": team["client"]["id"], "procedure_id": team["procedure"]["id"],
        "professional_id": team["professional"]["id"], "starts_at": f"{team['day']}T{hour}", **extra,
    })


def test_product_is_renamed_and_barber_manager_is_untouched(clinic: Clinic) -> None:
    with clinic.platform.owner.begin() as connection:
        names = dict(connection.execute(text(
            "SELECT slug, name FROM futuranext.products WHERE slug IN ('clinica', 'barbearia')")).all())
    assert names == {"clinica": "Clinic Manager", "barbearia": "Barber Manager"}


def test_reception_books_and_admin_manages_the_catalog(clinic: Clinic) -> None:
    team = setup_team(clinic)
    assert team["client"]["phone"] == "5511988887777" and team["client"]["whatsapp_opt_in"]
    # Recepção não altera cadastros.
    clinic.post("/procedures", {"name": "Peeling", "duration_minutes": 30, "price_cents": 1}, clinic.dani, 403)

    slots = clinic.client.get(f"{clinic.path()}/availability", headers=clinic.who(clinic.dani), params={
        "procedure_id": team["procedure"]["id"], "day": str(team["day"])}).json()
    assert [item["starts_at"][11:16] for item in slots][:3] == ["12:00", "12:15", "12:30"]  # 09:00 BRT em UTC
    assert len(slots) == 9  # 09:00 a 11:00, de 15 em 15 minutos

    created = book(clinic, team, "10:00")
    assert created.status_code == 201, created.text
    appointment = created.json()
    assert appointment["status"] == "scheduled" and appointment["price_cents"] == 18000
    assert book(clinic, team, "10:30").status_code == 409  # sobrepõe
    assert book(clinic, team, "11:30").status_code == 409  # termina depois do expediente
    assert book(clinic, team, "12:00", fit_in=True).status_code == 201  # encaixe
    # Encaixe simultâneo: só a equipe, e um atendimento comum não cai sobre ele.
    simultaneous = book(clinic, team, "10:30", fit_in=True)
    assert simultaneous.status_code == 201, simultaneous.text
    assert book(clinic, team, "11:00").status_code == 409
    free_now = clinic.client.get(f"{clinic.path()}/availability", headers=clinic.who(clinic.dani), params={
        "procedure_id": team["procedure"]["id"], "day": str(team["day"])}).json()
    assert "14:00" not in [item["starts_at"][11:16] for item in free_now]  # 11:00 BRT ocupado pelo encaixe
    cancel = clinic.client.patch(f"{clinic.path()}/appointments/{simultaneous.json()['id']}", headers=clinic.who(clinic.dani),
                                 json={"status": "cancelled", "cancel_reason": "teste"})
    assert cancel.status_code == 200, cancel.text
    slots = clinic.client.get(f"{clinic.path()}/availability", headers=clinic.who(clinic.dani), params={
        "procedure_id": team["procedure"]["id"], "day": str(team["day"])}).json()
    assert "13:00" not in [item["starts_at"][11:16] for item in slots]

    detail = clinic.client.get(f"{clinic.path()}/clients/{team['client']['id']}", headers=clinic.who(clinic.dani))
    assert [item["id"] for item in detail.json()["history"]][-1] == appointment["id"]

    # Fluxo de situação: confirmar, não concluir antes do horário, cancelar com motivo.
    path = f"{clinic.path()}/appointments/{appointment['id']}"
    assert clinic.client.patch(path, headers=clinic.who(clinic.dani), json={"status": "confirmed"}).json()[
        "status"] == "confirmed"
    assert clinic.client.patch(path, headers=clinic.who(clinic.dani), json={"status": "completed"}).status_code == 409
    moved = clinic.client.patch(path, headers=clinic.who(clinic.dani), json={"starts_at": f"{team['day']}T09:00"})
    assert moved.status_code == 200 and moved.json()["status"] == "scheduled"
    cancelled = clinic.client.patch(path, headers=clinic.who(clinic.dani),
                                    json={"status": "cancelled", "cancel_reason": "Cliente pediu"}).json()
    assert cancelled["status"] == "cancelled" and cancelled["cancel_reason"] == "Cliente pediu"
    assert clinic.client.patch(path, headers=clinic.who(clinic.dani), json={"status": "confirmed"}).status_code == 409

    audit = clinic.client.get(f"{clinic.path()}/audit", headers=clinic.who(clinic.carol)).json()
    entry = next(item for item in audit if item["record_id"] == appointment["id"] and item["operation"] == "UPDATE")
    assert "status" in entry["changed"] and "Cliente pediu" not in str(audit)
    assert clinic.client.get(f"{clinic.path()}/audit", headers=clinic.who(clinic.dani)).status_code == 403


def test_concurrent_bookings_keep_only_one(clinic: Clinic) -> None:
    team = setup_team(clinic)
    request = {"request_id": str(uuid4()), "client_id": team["client"]["id"],
               "procedure_id": team["procedure"]["id"], "professional_id": team["professional"]["id"],
               "starts_at": f"{team['day']}T09:00"}

    def attempt(request_id: str):
        return clinic.client.post(f"{clinic.path()}/appointments", headers=clinic.who(clinic.dani),
                                  json={**request, "request_id": request_id})

    ids = [str(uuid4()), str(uuid4())]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ids))
    assert sorted(item.status_code for item in results) == [201, 409]
    winner = next(index for index, item in enumerate(results) if item.status_code == 201)
    # Repetir o mesmo pedido devolve o mesmo atendimento; outro conteúdo com o mesmo id é recusado.
    assert attempt(ids[winner]).json()["id"] == results[winner].json()["id"]
    reused = clinic.client.post(f"{clinic.path()}/appointments", headers=clinic.who(clinic.dani),
                                json={**request, "request_id": ids[winner], "starts_at": f"{team['day']}T11:00"})
    assert reused.status_code == 409


def test_rooms_and_blocks(clinic: Clinic) -> None:
    team = setup_team(clinic, needs_room=True)
    no_room = book(clinic, team, "09:00")
    assert no_room.status_code == 409 and "sala" in no_room.json()["detail"].lower()
    room = clinic.post("/rooms", {"name": f"Sala {uuid4().hex[:4]}"})
    with_room = book(clinic, team, "09:00")
    assert with_room.status_code == 201 and with_room.json()["room_id"] == room["id"]

    # Outro profissional, mesmo horário: a única sala está ocupada.
    other = clinic.post("/professionals", {"name": "Outro Profissional", "procedure_ids": [team["procedure"]["id"]]})
    clinic.post("/hours", {"professional_id": other["id"], "weekday": team["day"].weekday(),
                           "opens_at": "09:00", "closes_at": "12:00"})
    assert book(clinic, {**team, "professional": other}, "09:30").status_code == 409

    block = clinic.post("/blocks", {"request_id": str(uuid4()), "label": "Manutenção", "room_id": room["id"],
                                    "starts_at": f"{team['day']}T11:00", "ends_at": f"{team['day']}T12:00"},
                        clinic.dani)
    assert book(clinic, {**team, "professional": other}, "11:00").status_code == 409
    cancel = clinic.client.post(f"{clinic.path()}/blocks/{block['id']}/cancel", headers=clinic.who(clinic.dani))
    assert cancel.json()["status"] == "cancelled"
    assert book(clinic, {**team, "professional": other}, "11:00").status_code == 201

    # Expediente com atendimento futuro não pode encolher.
    hours = next(item for item in clinic.client.get(clinic.path(), headers=clinic.who(clinic.carol)).json()["hours"]
                 if item["professional_id"] == team["professional"]["id"])
    shrink = clinic.client.put(f"{clinic.path()}/hours/{hours['id']}", headers=clinic.who(clinic.carol), json={
        "professional_id": team["professional"]["id"], "weekday": hours["weekday"], "opens_at": "10:00",
        "closes_at": "12:00"})
    assert shrink.status_code == 409


def test_clients_validation_and_search(clinic: Clinic) -> None:
    bad = clinic.client.post(f"{clinic.path()}/clients", headers=clinic.who(clinic.dani),
                             json={"full_name": "Sem CPF", "cpf": "111.111.111-11"})
    assert bad.status_code == 422
    person = clinic.post("/clients", {"full_name": "Joana Busca", "cpf": "529.982.247-25",
                                      "email": "Joana@Example.test"}, clinic.dani)
    assert person["cpf"] == "52998224725" and person["email"] == "joana@example.test"
    duplicate = clinic.client.post(f"{clinic.path()}/clients", headers=clinic.who(clinic.dani),
                                   json={"full_name": "Outra Joana", "cpf": "52998224725"})
    assert duplicate.status_code == 409
    found = clinic.client.get(f"{clinic.path()}/clients", headers=clinic.who(clinic.dani),
                              params={"search": "joana bus"}).json()
    assert [item["id"] for item in found] == [person["id"]]
    assert clinic.client.post(f"{clinic.path()}/clients", headers=clinic.who(clinic.dani),
                              json={"full_name": "Sem telefone", "whatsapp_opt_in": True}).status_code == 422


def test_isolation_between_companies_and_products(clinic: Clinic) -> None:
    platform = clinic.platform
    # Alice usa só o Barber Manager: não abre o Clinic Manager, nem o da empresa dela nem o da clínica.
    for tenant in (platform.tenant_a, clinic.tenant):
        assert clinic.client.get(clinic.path(tenant), headers=clinic.who(platform.alice)).status_code in (403, 404)
    # Bob é da Empresa B (com a ferramenta clínica): enxerga só os dados da própria empresa.
    own = clinic.client.get(clinic.path(platform.tenant_b), headers=clinic.who(platform.bob))
    assert own.status_code == 200 and own.json()["procedures"] == []
    assert clinic.client.get(clinic.path(), headers=clinic.who(platform.bob)).status_code in (403, 404)
    # O banco também recusa: na sessão da Empresa B não aparece nenhuma linha da clínica C.
    with platform.database.session(platform.bob, "aal2", platform.tenant_b) as connection:
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.clients")) == 0
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.appointments")) == 0
    with platform.database.session(platform.alice, "aal2", platform.tenant_a) as connection:
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.procedures")) == 0
    # Sem empresa no contexto, nada.
    with platform.database.engine.begin() as connection:
        assert connection.scalar(text("SELECT count(*) FROM clinic_manager.clients")) == 0


def test_barber_agenda_tables_get_no_clinic_rows(clinic: Clinic) -> None:
    with clinic.platform.owner.begin() as connection:
        rows = connection.execute(text("""
            SELECT (SELECT count(*) FROM futuranext.agenda_slots WHERE tenant_id = :tenant)
                 + (SELECT count(*) FROM futuranext.agenda_services WHERE tenant_id = :tenant)
                 + (SELECT count(*) FROM futuranext.agenda_professionals WHERE tenant_id = :tenant)
        """), {"tenant": clinic.tenant}).scalar_one()
    assert rows == 0
