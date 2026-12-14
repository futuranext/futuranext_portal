from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import BestAvailableEncryption, pkcs12
from cryptography.x509.oid import NameOID
from lxml import etree
from openpyxl import Workbook, load_workbook

from app.modules.fiscal_crypto import certificate_holder, open_certificate, seal_certificate
from app.modules.fiscal_schema import EmissionSettings
from app.modules.fiscal_template import emission_template, legacy_ccp_template
from app.modules.nfse.dps import (
    BRT,
    Address,
    FutureCompetence,
    ServiceLine,
    build_dps,
    competence_for,
    dps_id,
    validate_dps,
)
from app.modules.nfse.sefin import tls_context
from app.modules.nfse.signing import sign_dps
from app.modules.nfse.spreadsheet import (
    SpreadsheetError,
    fingerprint,
    parse,
    result_workbook,
    valid_cpf,
)

PASSWORD = b"senha-de-teste"
ISSUER = "04825533000163"


def rsa_certificate(cnpj: str = ISSUER) -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"ESCOLA TESTE LTDA:{cnpj}")])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=200))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return pkcs12.serialize_key_and_certificates(b"a1", key, cert, None, BestAvailableEncryption(PASSWORD))


def settings(**changes) -> EmissionSettings:
    base = {
        "issuer_cnpj": ISSUER, "municipality_ibge": "3519071", "national_tax_code": "080101",
        "simples_option": 3, "simples_regime": 1, "piscofins_cst": "08", "approx_tax_mode": "simples",
        "approx_tax_percent": "15.89",
        "service_description": "Referente a mensalidade escolar paga no mês de {mes_extenso}/{ano} - {nome_aluno}",
    }
    return EmissionSettings.model_validate({**base, **changes})


LINE = ServiceLine(reference="00123", taker_document="52998224725", taker_name="Maria Responsável",
                   amount=Decimal("850.00"), due_date=date(2026, 12, 10), cep="13184000",
                   address_number="45", student_name="João Aluno", nbs="122011000")


@pytest.mark.parametrize("environment", ["restrita", "producao"])
@pytest.mark.parametrize("ibscbs", [False, True])
def test_signed_dps_matches_official_schema(environment, ibscbs):
    config = settings(environment=environment, ibscbs_enabled=ibscbs, ibscbs_operation="030101",
                      ibscbs_cst="200", ibscbs_class="200028", iss_rate="5.00")
    now = datetime(2026, 12, 14, 10, 0, tzinfo=BRT)
    dps, ident, competence, description = build_dps(
        config, LINE, "7", 42, now=now, address=Address("3519071", "Rua das Flores", "Centro"))
    assert ident == dps_id(config, "7", 42) and len(ident) == 45
    assert competence == date(2026, 12, 14)
    assert description == "Referente a mensalidade escolar paga no mês de dezembro/2026 - João Aluno"
    xml = sign_dps(dps, ident, rsa_certificate(), PASSWORD)
    assert xml.startswith(b'<?xml version="1.0" encoding="UTF-8"?>')
    validate_dps(xml, environment)
    root = etree.fromstring(xml)
    ns = {"n": "http://www.sped.fazenda.gov.br/nfse"}
    assert root.findtext("n:infDPS/n:tpAmb", namespaces=ns) == ("1" if environment == "producao" else "2")
    assert root.findtext("n:infDPS/n:toma/n:CPF", namespaces=ns) == "52998224725"
    assert root.findtext("n:infDPS/n:valores/n:vServPrest/n:vServ", namespaces=ns) == "850.00"


def test_cnpj_taker_without_address_and_competence_rules():
    company = ServiceLine(reference="X", taker_document="11222333000181", taker_name="Empresa", amount=Decimal(10),
                          competence=date(2026, 11, 30), description="Consultoria")
    config = settings(approx_tax_mode="nao_informar", piscofins_cst="")
    dps, ident, competence, description = build_dps(config, company, "1", 1)
    validate_dps(sign_dps(dps, ident, rsa_certificate(), PASSWORD), "restrita")
    assert (competence, description) == (date(2026, 11, 30), "Consultoria")
    future = ServiceLine(reference="1", taker_document="52998224725", taker_name="A", amount=Decimal(1),
                         due_date=date(2030, 1, 1))
    with pytest.raises(FutureCompetence):
        competence_for(settings(competence_rule="vencimento"), future, date(2026, 12, 14))
    assert competence_for(settings(), future, date(2026, 12, 14)) == date(2026, 12, 14)
    with pytest.raises(ValueError, match="descrição"):
        build_dps(settings(service_description=""), LINE, "1", 1)


def test_ibscbs_requires_all_codes():
    with pytest.raises(ValueError, match="IBS/CBS"):
        settings(ibscbs_enabled=True, ibscbs_operation="030101")


def test_certificate_round_trip_holder_and_tls_context():
    pfx = rsa_certificate()
    key = b"k" * 32
    from uuid import uuid4
    tenant = uuid4()
    import base64
    sealed = seal_certificate(base64.b64encode(pfx).decode(), PASSWORD.decode(), key, tenant, "nfse")
    assert (sealed.holder, sealed.holder_cnpj) == ("ESCOLA TESTE LTDA", ISSUER)
    opened = open_certificate(sealed.sealed_payload, key, tenant, "nfse")
    assert opened.pfx == pfx and opened.password == PASSWORD and opened.holder_cnpj == ISSUER
    with pytest.raises(ValueError):
        open_certificate(sealed.sealed_payload, key, uuid4(), "nfse")
    assert tls_context(pfx, PASSWORD) is not None
    _, cert, _ = pkcs12.load_key_and_certificates(pfx, PASSWORD)
    assert certificate_holder(cert) == ("ESCOLA TESTE LTDA", ISSUER)


def fill(template: bytes, sheet: str, rows: list[tuple]) -> bytes:
    workbook = load_workbook(BytesIO(template))
    target = workbook[sheet]
    for index, values in enumerate(rows, start=2):
        for column, value in enumerate(values, start=1):
            target.cell(index, column, value)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_ccp_spreadsheet_reads_blank_status_rows_and_writes_result():
    content = fill(legacy_ccp_template(), "Base", [
        ("00123", "João", "Maria", date(2026, 12, 10), "529.982.247-25", "45", "13184000", 850, None, None, ""),
        ("00124", "Ana", "Pedro", "10/12/2026", 52998224725, "", "", "1.200,50", None, "Já emitida", ""),
        ("00125", "Rui", "Sem CPF", "10/12/2026", "123", "", "", 100, None, None, ""),
        ("00126", "Lia", "Valor zero", "10/12/2026", "52998224725", "", "", 0, None, None, ""),
        (None, None, None, None, None, None, None, None, None, None, None),
        ("00127", "Bia", "Carla", "10/12/2026", 1234567890, "", "1318400", "99.9", None, None, "122011000"),
    ])
    sheet = parse(content)
    assert sheet.layout == "ccp" and sheet.skipped_rows == 1
    assert [row.row_number for row in sheet.rows] == [2, 4, 5, 7]
    first, no_cpf, zero, padded = sheet.rows
    assert first.line.taker_document == "52998224725" and first.line.amount == Decimal("850.00")
    assert first.line.due_date == date(2026, 12, 10)
    assert "CPF" in no_cpf.problem and "maior que zero" in zero.problem
    # CPF digitado como número perde o zero à esquerda; o CEP também.
    assert padded.line.taker_document == "01234567890" and padded.line.cep == "01318400"
    assert padded.line.nbs == "122011000" and padded.line.amount == Decimal("99.90")
    assert fingerprint("ccp", first.line) == fingerprint("ccp", first.line)

    issued = datetime(2026, 12, 14, 13, 5, tzinfo=UTC)
    result = result_workbook(content, "ccp", [
        {"row_number": 2, "status": "emitida", "nfse_number": "77", "access_key": "3519" + "0" * 46,
         "issued_at": issued, "dps_series": "1", "dps_number": 5, "message": "", "dps_id": "DPS1"},
        {"row_number": 4, "status": "invalida", "message": "CPF do tomador inválido"},
    ])
    base = load_workbook(BytesIO(result))["Base"]
    header = [cell.value for cell in base[1]]
    assert header[:11] == ["Aluno", "Nome Aluno", "Nome Responsável", "Data Vencimento", "CPF Responsável",
                           "Numero Endereco", "CEP", "Vlr Recebido", "NF", "Status", "NBS"]
    assert header[11:] == ["Chave de Acesso", "Data Emissão", "Número DPS", "Situação no portal"]
    assert base["I2"].value == "77" and base["J2"].value.startswith("NFSE Emitida com sucesso: Número: 77")
    assert base["M2"].value == datetime(2026, 12, 14, 10, 5) and base["N2"].value == "1/5"
    assert base["J3"].value == "Já emitida" and base["J4"].value == "NF nao emitida: CPF do tomador inválido"


def test_generic_spreadsheet_and_rejections():
    content = fill(emission_template(), "Emissão", [
        ("R1", "11.222.333/0001-81", "Empresa", date(2026, 11, 30), "", "", 1500, "Consultoria", ""),
    ])
    sheet = parse(content)
    assert sheet.layout == "generico" and sheet.rows[0].line.competence == date(2026, 11, 30)
    assert sheet.rows[0].line.description == "Consultoria"
    with pytest.raises(SpreadsheetError, match="xlsx"):
        parse(b"not a workbook")
    with pytest.raises(SpreadsheetError, match="cabeçalhos"):
        workbook = Workbook()
        workbook.active.append(("a", "b"))
        buffer = BytesIO()
        workbook.save(buffer)
        parse(buffer.getvalue())
    with pytest.raises(SpreadsheetError, match="não tem linhas"):
        parse(legacy_ccp_template())
    assert valid_cpf("52998224725") and not valid_cpf("11111111111") and not valid_cpf("52998224724")
