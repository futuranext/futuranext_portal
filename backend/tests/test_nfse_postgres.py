import time
from base64 import b64encode, urlsafe_b64encode
from datetime import date
from io import BytesIO
from typing import ClassVar

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Request
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import text
from test_nfse import ISSUER, PASSWORD, fill, rsa_certificate
from test_postgres import platform  # noqa: F401

from app.auth import Identity
from app.dependencies import authenticate
from app.main import create_app
from app.modules.fiscal_template import legacy_ccp_template
from app.modules.nfse import runner
from app.modules.nfse.sefin import CommunicationError, Result
from app.repository import Repository
from app.settings import Settings


class FakeSefin:
    """Simula o Emissor Nacional: Maria é emitida, Pedro é rejeitado e Carla perde a resposta uma vez."""

    sent: ClassVar[list[bytes]] = []
    known: ClassVar[dict[str, Result]] = {}
    lost_once: ClassVar[set[str]] = set()

    def __init__(self, environment, pfx, password):
        assert environment == "restrita" and pfx and password == PASSWORD

    def close(self):
        pass

    def issue(self, xml: bytes) -> Result:
        FakeSefin.sent.append(xml)
        ident = xml.split(b'Id="', 1)[1].split(b'"', 1)[0].decode()
        if b"Pedro" in xml:
            return Result(False, error="HTTP 400: E0312 Código de tributação inválido")
        number = str(len(FakeSefin.known) + 100)
        result = Result(True, access_key=f"3519071{number:0>43}", number=number, xml=b"<NFSe>" + xml[:40] + b"</NFSe>")
        FakeSefin.known[ident] = result
        if b"Carla" in xml and ident not in FakeSefin.lost_once:
            FakeSefin.lost_once.add(ident)
            raise CommunicationError("ReadTimeout")
        return result

    def find_by_dps(self, ident: str):
        return FakeSefin.known.get(ident)


def wait_batch(client, url, headers):
    for _ in range(100):
        body = client.get(url, headers=headers).json()
        if not body["running"]:
            return body
        time.sleep(0.1)
    raise AssertionError("o lote não terminou")


def test_emission_flow_with_history_spreadsheet_and_duplicates(platform, monkeypatch):  # noqa: F811
    tenant = platform.tenant_a
    with platform.database.session(platform.admin, "aal2") as connection:
        products = {product["slug"]: product["id"] for product in Repository(connection).list_products()}
    with platform.database.session(platform.admin, "aal2", tenant) as connection:
        Repository(connection).upsert_entitlement(tenant, products["nfse"], True, None, None)

    monkeypatch.setattr(runner, "SefinClient", FakeSefin)
    monkeypatch.setattr(runner, "RETRY_WAIT_SECONDS", 0.01)
    key = urlsafe_b64encode(AESGCM.generate_key(bit_length=256)).decode()
    app = create_app(Settings(_env_file=None, fiscal_master_key=key))

    def identity(request: Request) -> Identity:
        user = platform.alice if request.headers.get("x-fixture-user") == "alice" else platform.bob
        return Identity(user, None, "aal2", "synthetic-not-a-token")

    app.dependency_overrides[authenticate] = identity
    alice = {"x-fixture-user": "alice"}
    base = f"/api/v1/tenants/{tenant}/tools/nfse/fiscal"
    sheet = fill(legacy_ccp_template(), "Base", [
        ("001", "João", "Maria", date(2026, 12, 1), "529.982.247-25", "45", "13184000", 850, None, None, ""),
        ("002", "Ana", "Pedro", date(2026, 12, 1), "01234567890", "", "", 100, None, None, ""),
        ("003", "Bia", "Carla", date(2026, 12, 1), "52998224725", "", "", 99.9, None, None, ""),
        ("004", "Rui", "Sem CPF", date(2026, 12, 1), "123", "", "", 10, None, None, ""),
        ("005", "Lia", "Antiga", date(2026, 12, 1), "52998224725", "", "", 10, None, "Já emitida", ""),
    ])
    upload = {"file_name": "Base_Emissao_Nota_Fiscal.xlsx", "content_base64": b64encode(sheet).decode()}

    with TestClient(app) as client:
        app.state.database = platform.database
        assert client.post(base + "/batches", headers=alice, json=upload).status_code == 409  # sem parâmetros
        settings = {
            "environment": "restrita", "issuer_cnpj": ISSUER, "municipality_ibge": "3519071",
            "national_tax_code": "080101", "simples_option": 3, "lookup_address": False,
            "service_description": "Mensalidade {mes_extenso}/{ano} - {nome_aluno}",
        }
        assert client.put(base + "/settings", headers=alice, json=settings).status_code == 200
        assert client.put(base + "/dps-counter", headers=alice, json={"next_number": 50}).status_code == 200
        assert client.get(base, headers=alice).json()["next_dps_number"] == 50

        created = client.post(base + "/batches", headers=alice, json=upload)
        assert created.status_code == 201, created.text
        batch = created.json()
        assert batch["layout"] == "ccp" and batch["skipped_rows"] == 1 and batch["status"] == "pronto"
        assert batch["counts"] == {"pendente": 3, "invalida": 1}
        assert client.post(base + "/batches", json=upload).status_code == 404  # bob não é desta empresa
        url = f"{base}/batches/{batch['id']}"

        # Sem certificado não emite.
        assert client.post(url + "/emit", headers=alice).status_code == 409
        other = {"content_base64": b64encode(rsa_certificate("11222333000181")).decode(),
                 "password": PASSWORD.decode()}
        assert client.put(base + "/certificate", headers=alice, json=other).status_code == 200
        mismatch = client.post(url + "/emit", headers=alice)
        assert mismatch.status_code == 409 and "11222333000181" in mismatch.json()["detail"]
        good = {"content_base64": b64encode(rsa_certificate()).decode(), "password": PASSWORD.decode()}
        saved = client.put(base + "/certificate", headers=alice, json=good).json()
        assert saved["holder"] == "ESCOLA TESTE LTDA" and saved["holder_cnpj"] == ISSUER

        started = client.post(url + "/emit", headers=alice)
        assert started.status_code == 200, started.text
        done = wait_batch(client, url, alice)
        assert done["status"] == "concluido", done
        assert done["counts"] == {"emitida": 2, "rejeitada": 1, "invalida": 1}
        rows = {row["taker_name"]: row for row in done["rows"]}
        assert rows["Maria"]["nfse_number"] and rows["Maria"]["dps_number"] == 50
        assert rows["Pedro"]["dps_number"] == 51 and "E0312" in rows["Pedro"]["message"]
        assert rows["Carla"]["status"] == "emitida" and rows["Carla"]["dps_number"] == 52
        assert len([xml for xml in FakeSefin.sent if b"Carla" in xml]) == 1  # recuperada pela consulta da DPS
        assert client.get(base, headers=alice).json()["next_dps_number"] == 53
        assert client.put(base + "/dps-counter", headers=alice, json={"next_number": 10}).status_code == 422

        result = client.get(url + "/spreadsheet", headers=alice)
        assert result.status_code == 200
        workbook = load_workbook(BytesIO(result.content))["Base"]
        assert workbook["I2"].value == rows["Maria"]["nfse_number"]
        assert workbook["J3"].value.startswith("NF nao emitida devido o erro: HTTP 400")
        assert workbook["J6"].value == "Já emitida"

        xml = client.get(f"{base}/emissions/{rows['Maria']['id']}/xml", headers=alice)
        assert xml.status_code == 200 and xml.content.startswith(b"<NFSe>")
        assert client.get(base + "/emissions").status_code == 404
        history = client.get(base + "/emissions", headers=alice, params={"q": "529.982"}).json()
        assert {row["taker_name"] for row in history} == {"Maria", "Carla"}
        everything = client.get(base + "/emissions", headers=alice, params={"status": "todas"}).json()
        assert len(everything) == 4
        export = client.get(base + "/emissions/export", headers=alice)
        assert export.status_code == 200 and load_workbook(BytesIO(export.content))["Notas"].max_row == 3
        listed = client.get(base + "/batches", headers=alice).json()
        assert [item["id"] for item in listed] == [batch["id"]]

        # A mesma planilha de novo: as já emitidas aparecem como duplicadas, Pedro volta pendente.
        again = client.post(base + "/batches", headers=alice, json=upload).json()
        assert again["counts"] == {"duplicada": 2, "pendente": 1, "invalida": 1}
        assert client.delete(f"{base}/batches/{again['id']}", headers=alice).status_code == 204
        assert len(client.get(base + "/batches", headers=alice).json()) == 1
        assert client.delete(url, headers=alice).status_code == 409

    with platform.database.session(platform.alice, "aal2", tenant) as connection:
        audit = connection.execute(text("SELECT count(*) FROM futuranext.fiscal_batches")).scalar()
        assert audit == 2
