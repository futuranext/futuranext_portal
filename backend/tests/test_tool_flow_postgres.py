"""Fluxo de conversação no PostgreSQL: modelo da Stylus, cópia, RLS, concorrência e isolamento."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import test_postgres
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_postgres import Platform

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.main import create_app
from app.settings import Settings

postgres_platform = test_postgres.platform
TEMPLATE = json.loads(
    (Path(__file__).resolve().parents[1] / "alembic/versions/0017_barber_manager.json")
    .read_text(encoding="utf-8")
)


@pytest.fixture
def client(postgres_platform: Platform) -> Iterator[TestClient]:
    platform = postgres_platform
    app = create_app(Settings(_env_file=None))
    people = {str(platform.alice): platform.alice, str(platform.bob): platform.bob,
              str(platform.admin): platform.admin}

    def actor(request: Request) -> Identity:
        subject = people.get(request.headers.get("X-Test-Actor", ""))
        if subject is None:
            raise HTTPException(401, "Sessão de teste ausente.")
        return Identity(subject, None, "aal2", "synthetic")

    app.dependency_overrides[authenticate] = actor
    app.dependency_overrides[get_database] = lambda: platform.database
    with TestClient(app) as test_client:
        yield test_client


def as_(subject) -> dict[str, str]:
    return {"X-Test-Actor": str(subject)}


def stylus(platform: Platform):
    with platform.owner.begin() as connection:
        return connection.scalar(
            text("SELECT id FROM futuranext.organizations WHERE slug = 'barbearia-stylus'")
        )


def test_product_is_renamed_and_stylus_holds_the_template(postgres_platform: Platform) -> None:
    with postgres_platform.owner.begin() as connection:
        assert connection.scalar(
            text("SELECT name FROM futuranext.products WHERE slug = 'barbearia'")
        ) == "Barber Manager"
        row = connection.execute(text("""
            SELECT flow.flow FROM futuranext.tool_flows flow
            JOIN futuranext.organizations org ON org.id = flow.tenant_id
            WHERE flow.is_template AND flow.tool_slug = 'barbearia' AND org.slug = 'barbearia-stylus'
        """)).one()
        assert row.flow == TEMPLATE


def test_new_company_gets_a_copy_and_edits_it_alone(
    client: TestClient, postgres_platform: Platform
) -> None:
    platform = postgres_platform
    path = f"/api/v1/tenants/{platform.tenant_a}/tools/barbearia/flow"
    assert client.get(path).status_code == 401

    first = client.get(path, headers=as_(platform.alice)).json()
    assert first["from_template"] and not first["is_template"] and first["template_available"]
    assert first["flow"]["etapa_inicial"] == "saudacao"

    edited = json.loads(json.dumps(first["flow"]))
    edited["assistente"]["nome"] = "Assistente da Empresa A"
    saved = client.put(path, headers=as_(platform.alice),
                       json={"flow": edited, "version": first["version"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == first["version"] + 1

    stale = client.put(path, headers=as_(platform.alice),
                       json={"flow": edited, "version": first["version"]})
    assert stale.status_code == 409

    edited["etapas"][0]["mensagem"] = "{{cliente.senha}}"
    invalid = client.put(path, headers=as_(platform.alice),
                         json={"flow": edited, "version": saved.json()["version"]})
    assert invalid.status_code == 400 and "cliente.senha" in invalid.json()["detail"]

    # O modelo da Stylus não muda com a edição da empresa A.
    with platform.owner.begin() as connection:
        assert connection.scalar(text(
            "SELECT flow FROM futuranext.tool_flows WHERE is_template AND tool_slug = 'barbearia'"
        )) == TEMPLATE

    restored = client.post(path + "/reset", headers=as_(platform.alice))
    assert restored.status_code == 200
    assert restored.json()["flow"]["assistente"]["nome"] == TEMPLATE["assistente"]["nome"]


def test_flow_is_isolated_between_companies_and_roles(
    client: TestClient, postgres_platform: Platform
) -> None:
    platform = postgres_platform
    company_a = f"/api/v1/tenants/{platform.tenant_a}/tools/barbearia/flow"
    company_b = f"/api/v1/tenants/{platform.tenant_b}/tools/barbearia/flow"
    assert client.get(company_a, headers=as_(platform.bob)).status_code == 404
    assert client.get(company_b, headers=as_(platform.bob)).status_code == 404
    assert client.get(company_b, headers=as_(platform.alice)).status_code == 404
    # Sem licença, nada é copiado para a empresa B.
    with platform.owner.begin() as connection:
        assert not connection.scalar(text(
            "SELECT EXISTS (SELECT FROM futuranext.tool_flows WHERE tenant_id = :tenant)"
        ), {"tenant": platform.tenant_b})

    # O runtime não enxerga o modelo de outra empresa nem consegue marcá-lo.
    with platform.database.session(platform.alice, "aal2", platform.tenant_a) as connection:
        visible = connection.scalars(text("SELECT tenant_id FROM futuranext.tool_flows")).all()
        assert set(visible) <= {platform.tenant_a}
    session = platform.database.session(platform.alice, "aal2", platform.tenant_a)
    with pytest.raises(DBAPIError, match="permission denied"), session as connection:
        connection.execute(text(
            "UPDATE futuranext.tool_flows SET is_template = true WHERE tenant_id = :tenant"
        ), {"tenant": platform.tenant_a})


def test_global_admin_edits_the_template_in_the_company_profile(
    client: TestClient, postgres_platform: Platform
) -> None:
    platform = postgres_platform
    tenant = stylus(platform)
    path = f"/api/v1/admin/clients/{tenant}/flows/barbearia"
    assert client.get(path, headers=as_(platform.alice)).status_code == 403

    current = client.get(path, headers=as_(platform.admin)).json()
    assert current["is_template"] and not current["template_available"]
    assert client.post(path + "/reset", headers=as_(platform.admin)).status_code == 409

    flow = current["flow"]
    flow["base_conhecimento"] = "Aceitamos Pix e cartão."
    saved = client.put(path, headers=as_(platform.admin),
                       json={"flow": flow, "version": current["version"]})
    assert saved.status_code == 200, saved.text
    with platform.owner.begin() as connection:
        connection.execute(text(
            "UPDATE futuranext.tool_flows SET flow = CAST(:flow AS jsonb) WHERE is_template"
        ), {"flow": json.dumps(TEMPLATE)})
