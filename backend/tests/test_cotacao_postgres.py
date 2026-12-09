from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_postgres import Platform, platform  # noqa: F401 - fixture PostgreSQL compartilhada

from app.auth import Identity
from app.dependencies import authenticate, get_database
from app.modules.cotacao import CotacaoService, router
from app.repository import Repository


class Recorder:
    """Serviço de cotação simulado: registra o que a API do portal repassa."""

    def __init__(self):
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if request.url.path.endswith("/pdf"):
            return httpx.Response(200, content=b"%PDF-1.4", headers={"Content-Type": "application/pdf"})
        if request.url.path.endswith("/send"):
            return httpx.Response(409, json={"detail": "O WhatsApp da empresa está desconectado."})
        if request.method == "GET" and request.url.path.endswith("/delivery/template"):
            return httpx.Response(200, content=b"PKdocx")
        if request.url.path.endswith("/stats"):
            return httpx.Response(500, json={"detail": "interno"})
        return httpx.Response(200, json={"ok": True, "path": request.url.path})


def build(platform: Platform, user, email, recorder: Recorder | None):  # noqa: F811
    app = FastAPI()
    app.include_router(router)
    app.state.settings = SimpleNamespace()
    app.state.cotacao = None
    if recorder is not None:
        client = httpx.Client(transport=httpx.MockTransport(recorder))
        app.state.cotacao = CotacaoService(client, "http://cotacao-api:8000", "t" * 40)
    app.dependency_overrides[get_database] = lambda: platform.database
    app.dependency_overrides[authenticate] = lambda: Identity(user, email, "aal2", "test")
    return app


def license_cotacao(platform: Platform, tenant) -> None:  # noqa: F811
    with platform.owner.begin() as db:
        product = db.scalar(text("SELECT id FROM futuranext.products WHERE slug = 'cotacao-seguros'"))
    with platform.database.session(platform.admin, "aal2", tenant) as db:
        Repository(db).upsert_entitlement(tenant, product, True, None, None)


def test_agent_operates_conversations_and_admin_configures(platform: Platform) -> None:  # noqa: F811
    license_cotacao(platform, platform.tenant_a)
    license_cotacao(platform, platform.tenant_b)
    recorder = Recorder()
    base_b = f"/api/v1/tenants/{platform.tenant_b}/tools/cotacao-seguros"
    with TestClient(build(platform, platform.bob, "bob@example.test", recorder)) as client:
        assert client.get(base_b).json() == {"configured": True, "can_manage": False}
        assert client.get(f"{base_b}/conversations").json()["ok"]
        call = recorder.calls[-1]
        assert call.url.path == f"/service/v1/tenants/{platform.tenant_b}/cotacao/conversations"
        assert call.headers["authorization"] == "Bearer " + "t" * 40
        assert call.headers["x-actor-role"] == "agent" and call.headers["x-actor-id"] == str(platform.bob)
        assert call.headers["x-actor-email"] == "bob@example.test"
        assert client.put(f"{base_b}/conversations/5511999999999/mode", json={"mode": "human"}).json()["ok"]
        sent = client.post(f"{base_b}/conversations/5511999999999/send", json={"message": "Oi"})
        assert sent.status_code == 409 and "desconectado" in sent.json()["detail"]
        assert client.get(f"{base_b}/stats").status_code == 503  # erro interno do serviço não vaza
        pdf = client.get(f"{base_b}/quotations/026401130960/pdf")
        assert pdf.content == b"%PDF-1.4" and pdf.headers["content-type"] == "application/pdf"
        count = len(recorder.calls)
        for method, path, body in (("put", "/swissre/rules", {"general": {}}), ("put", "/bot/schedule", {}),
                                   ("post", "/faq/topics", {"titulo": "x"}), ("delete", "/faq/topics/1", None)):
            response = getattr(client, method)(base_b + path, **({"json": body} if body is not None else {}))
            assert response.status_code == 403, path
        assert len(recorder.calls) == count  # nada chega ao serviço sem o perfil
        assert client.get(f"{base_b}/conversations/12").status_code == 422
        assert client.get(f"{base_b}/quotations/..%2Fx/pdf").status_code in {404, 422}

    base_a = f"/api/v1/tenants/{platform.tenant_a}/tools/cotacao-seguros"
    with TestClient(build(platform, platform.alice, "alice@example.test", recorder)) as client:
        assert client.get(base_a).json() == {"configured": True, "can_manage": True}
        assert client.put(f"{base_a}/swissre/rules", json={"general": {"cpf": "1"}}).json()["ok"]
        assert recorder.calls[-1].headers["x-actor-role"] == "admin"
        assert client.get(f"{base_b}/conversations").status_code in {403, 404}


def test_requires_license_and_configured_service(platform: Platform) -> None:  # noqa: F811
    base_b = f"/api/v1/tenants/{platform.tenant_b}/tools/cotacao-seguros"
    with platform.owner.begin() as db:
        db.execute(text("""
            UPDATE futuranext.tenant_products SET active = false
            WHERE tenant_id = :tenant AND product_id = (
                SELECT id FROM futuranext.products WHERE slug = 'cotacao-seguros')
        """), {"tenant": platform.tenant_b})
    recorder = Recorder()
    with TestClient(build(platform, platform.bob, "bob@example.test", recorder)) as client:
        assert client.get(base_b).status_code == 404
        assert client.get(f"{base_b}/conversations").status_code == 404
    assert recorder.calls == []
    license_cotacao(platform, platform.tenant_b)
    with TestClient(build(platform, platform.bob, "bob@example.test", None)) as client:
        assert client.get(base_b).json() == {"configured": False, "can_manage": False}
        assert client.get(f"{base_b}/conversations").status_code == 503


def test_quotation_template_is_forwarded_as_file(platform: Platform) -> None:  # noqa: F811
    license_cotacao(platform, platform.tenant_a)
    license_cotacao(platform, platform.tenant_b)
    recorder = Recorder()
    base_a = f"/api/v1/tenants/{platform.tenant_a}/tools/cotacao-seguros"
    base_b = f"/api/v1/tenants/{platform.tenant_b}/tools/cotacao-seguros"
    template = b"PK" + bytes(range(256)) * 40
    with TestClient(build(platform, platform.bob, "bob@example.test", recorder)) as client:
        assert client.get(f"{base_b}/delivery").json()["ok"]
        download = client.get(f"{base_b}/delivery/template")
        assert download.content == b"PKdocx"
        assert download.headers["content-type"].startswith("application/vnd.openxmlformats")
        count = len(recorder.calls)
        assert client.put(f"{base_b}/delivery", json={"send_template": True}).status_code == 403
        assert client.put(f"{base_b}/delivery/template", content=template).status_code == 403
        assert len(recorder.calls) == count
    with TestClient(build(platform, platform.alice, "alice@example.test", recorder)) as client:
        saved = client.put(
            f"{base_a}/delivery/template", content=template,
            headers={"Content-Type": "application/octet-stream", "X-Filename": "Cota%C3%A7%C3%A3o.docx"},
        )
        assert saved.json()["ok"]
        call = recorder.calls[-1]
        assert call.method == "PUT" and call.url.path.endswith("/cotacao/delivery/template")
        assert call.content == template and call.headers["x-filename"] == "Cota%C3%A7%C3%A3o.docx"
        assert call.headers["content-type"].startswith("application/vnd.openxmlformats")
        assert call.headers["x-actor-role"] == "admin"
        assert client.put(f"{base_a}/delivery/template", content=b"").status_code == 422
        big = client.put(f"{base_a}/delivery/template", content=b"0" * (10 * 1024 * 1024 + 1))
        assert big.status_code == 413
        assert client.put(f"{base_a}/delivery", json={"send_template": True}).json()["ok"]
