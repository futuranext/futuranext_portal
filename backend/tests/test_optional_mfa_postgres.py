"""Verificação em duas etapas opcional (0036 para clientes, 0037 para todos, inclusive a equipe)."""

from uuid import UUID

import test_postgres
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_postgres import Platform

from app.auth import Identity
from app.dependencies import authenticate, get_database, optional_database
from app.main import create_app
from app.settings import Settings

postgres_platform = test_postgres.platform


def client_for(platform: Platform, subject: UUID, aal: str = "aal1") -> TestClient:
    app = create_app(Settings(_env_file=None))
    app.dependency_overrides[authenticate] = lambda: Identity(subject, None, aal, "synthetic")
    app.dependency_overrides[get_database] = lambda: platform.database
    app.dependency_overrides[optional_database] = lambda: platform.database
    return TestClient(app)


def factor(platform: Platform, subject: UUID, status: str | None) -> None:
    with platform.owner.begin() as connection:
        connection.execute(text("DELETE FROM auth.mfa_factors WHERE user_id = :user"), {"user": subject})
        if status:
            connection.execute(text("INSERT INTO auth.mfa_factors (user_id, status) VALUES (:user, :status)"),
                               {"user": subject, "status": status})


def test_client_without_authenticator_enters_with_password_only(postgres_platform: Platform) -> None:
    platform = postgres_platform
    factor(platform, platform.alice, None)
    with client_for(platform, platform.alice) as client:
        context = client.get("/api/v1/auth/context")
        assert context.status_code == 200, context.text
        assert context.json()["aal"] == "aal1"
        assert client.get(f"/api/v1/tenants/{platform.tenant_a}/products").status_code == 200

    # Configuração começada e não concluída (QR lido pela metade) não obriga.
    factor(platform, platform.alice, "unverified")
    with client_for(platform, platform.alice) as client:
        assert client.get("/api/v1/auth/context").status_code == 200


def test_only_who_activated_an_authenticator_needs_it(postgres_platform: Platform) -> None:
    platform = postgres_platform
    factor(platform, platform.alice, "verified")
    try:
        with client_for(platform, platform.alice) as client:
            denied = client.get("/api/v1/auth/context")
            assert denied.status_code == 403
            assert denied.json()["detail"] == "Conclua a verificação em duas etapas."
        with client_for(platform, platform.alice, "aal2") as client:
            assert client.get("/api/v1/auth/context").status_code == 200
    finally:
        factor(platform, platform.alice, None)

    # Equipe FuturaNext (0037): também opcional; sem autenticador entra só com a senha, inclusive no /admin.
    factor(platform, platform.admin, None)
    with client_for(platform, platform.admin) as client:
        assert client.get("/api/v1/auth/context").status_code == 200
        assert client.get("/api/v1/admin/clients").status_code == 200
    factor(platform, platform.admin, "verified")
    try:
        with client_for(platform, platform.admin) as client:
            assert client.get("/api/v1/admin/clients").status_code == 403
        with client_for(platform, platform.admin, "aal2") as client:
            assert client.get("/api/v1/admin/clients").status_code == 200
    finally:
        factor(platform, platform.admin, None)

