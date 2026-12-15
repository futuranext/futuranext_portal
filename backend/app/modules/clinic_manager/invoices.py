"""NFS-e por comanda no Clinic Manager, pelo Emissor Nacional.

Usa o motor da ferramenta Emissor Nacional (DPS, assinatura e envio), com certificado e parâmetros
próprios da clínica (ferramenta "clinica" em futuranext.fiscal_*) e numeração própria. A nota cobre só
os serviços da comanda (procedimentos, pacotes e mensalidades do clube), com o desconto proporcional;
produtos e vale-presente ficam fora (o vale é tributado quando vira serviço).

A conversa com o Emissor Nacional acontece fora de transação: a DPS é reservada e gravada como
"enviando" antes do envio, e uma nota sem resposta fica "verificar" para ser consultada (nunca reenviada
às cegas) na próxima tentativa.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from ...dependencies import CurrentUser, Data
from ..fiscal_crypto import CertificateInputError, open_certificate
from ..fiscal_schema import EmissionSettings, normalize_cnpj
from ..nfse import sefin as sefin_module
from ..nfse.dps import BRT, ServiceLine, build_dps, dps_id, validate_dps
from ..nfse.sefin import CommunicationError, describe_errors
from ..nfse.signing import sign_dps
from .repository import ClinicRepository, Record
from .routes import clinic, require

logger = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/clinic", tags=["Clinic Manager"])
SERVICE_KINDS = ("procedure", "package", "subscription")
INVOICE_FIELDS = """id, sale_id, environment, status, taker_document, taker_name, amount_cents, description,
                    dps_series, dps_number, nfse_number, access_key, message, created_at, issued_at,
                    nfse_xml IS NOT NULL AS has_xml"""


def sefin_client(environment: str, pfx: bytes, password: bytes):
    """Fábrica do cliente do Emissor Nacional (os testes trocam por um simulador)."""
    return sefin_module.SefinClient(environment, pfx, password)


class InvoiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Vazio: usa CPF e nome do cliente da comanda. Preencha para emitir em nome de outra pessoa ou empresa.
    taker_document: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] = ""
    taker_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""


class CounterInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    next_number: int = Field(ge=1, le=999_999_999_999_999)


def _digits(value: str) -> str:
    return "".join(char for char in value if char.isdigit())


def _cpf_ok(cpf: str) -> bool:
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for size in (9, 10):
        total = sum(int(cpf[index]) * (size + 1 - index) for index in range(size))
        if (total * 10 % 11) % 10 != int(cpf[size]):
            return False
    return True


def taker_document(value: str) -> str:
    digits = _digits(value)
    if len(digits) == 11 and _cpf_ok(digits):
        return digits
    if len(digits) == 14:
        try:
            return normalize_cnpj(digits)
        except ValueError:
            pass
    raise HTTPException(422, "Informe um CPF ou CNPJ válido do tomador.")


def fiscal_settings(repo: ClinicRepository) -> EmissionSettings:
    stored = repo.connection.scalar(text("SELECT clinic_manager.fiscal_settings(:tenant)"), {"tenant": repo.tenant})
    if not stored:
        raise HTTPException(409, "Cadastre os parâmetros da nota fiscal em Configurações › Nota fiscal.")
    return EmissionSettings.model_validate(stored)


def invoices_of(repo: ClinicRepository, sale_id: UUID) -> list[Record]:
    return repo._all(f"SELECT {INVOICE_FIELDS} FROM clinic_manager.invoices WHERE tenant_id = :tenant "
                     "AND sale_id = :sale ORDER BY created_at DESC", sale=sale_id)


def service_amount(sale: Record) -> tuple[int, str]:
    """Valor dos serviços com o desconto da comanda rateado, e a lista dos serviços."""
    services = [item for item in sale["items"] if item["kind"] in SERVICE_KINDS and item["unit_price_cents"] > 0]
    value = sum(item["quantity"] * item["unit_price_cents"] for item in services)
    gross = sale["gross_cents"]
    if value and gross and sale["discount_cents"]:
        value -= round(sale["discount_cents"] * value / gross)
    names = "; ".join(item["description"] for item in services)
    return max(value, 0), names[:1500]


def _sale(repo: ClinicRepository, sale_id: UUID) -> Record:
    from .finance import sale_detail  # evita import circular

    return sale_detail(repo, sale_id)


@router.get("/sales/{sale_id}/invoices")
def list_invoices(tenant_id: UUID, sale_id: UUID, identity: CurrentUser, database: Data):
    with clinic(database, identity, tenant_id) as repo:
        require(repo._one("SELECT id FROM clinic_manager.sales WHERE tenant_id = :tenant AND id = :id", id=sale_id),
                "Comanda")
        return invoices_of(repo, sale_id)


@router.get("/invoices")
def recent_invoices(tenant_id: UUID, identity: CurrentUser, database: Data):
    with clinic(database, identity, tenant_id) as repo:
        return repo._all(f"SELECT {INVOICE_FIELDS} FROM clinic_manager.invoices WHERE tenant_id = :tenant "
                         "ORDER BY created_at DESC LIMIT 200")


@router.get("/invoices/{invoice_id}/xml")
def invoice_xml(tenant_id: UUID, invoice_id: UUID, identity: CurrentUser, database: Data):
    with clinic(database, identity, tenant_id) as repo:
        row = require(repo._one("SELECT nfse_number, nfse_xml FROM clinic_manager.invoices WHERE tenant_id = :tenant "
                                "AND id = :id AND nfse_xml IS NOT NULL", id=invoice_id), "Nota")
    return Response(bytes(row["nfse_xml"]), media_type="application/xml", headers={
        "Content-Disposition": f'attachment; filename="NFSe_{row["nfse_number"] or "emitida"}.xml"'})


@router.put("/invoice-counter")
def set_counter(tenant_id: UUID, body: CounterInput, identity: CurrentUser, database: Data):
    with clinic(database, identity, tenant_id, admin=True) as repo:
        settings = fiscal_settings(repo)
        current = repo.connection.scalar(text("""SELECT next_number FROM clinic_manager.invoice_counters
            WHERE tenant_id = :tenant AND series = :series FOR UPDATE"""), {"tenant": tenant_id,
                                                                          "series": settings.dps_series})
        if current is not None and body.next_number < current:
            raise HTTPException(422, f"O próximo número já está em {current}. Ele só pode aumentar, para não "
                                     "repetir uma DPS já usada.")
        repo.connection.execute(text("""INSERT INTO clinic_manager.invoice_counters (tenant_id, series, next_number)
            VALUES (:tenant, :series, :next)
            ON CONFLICT (tenant_id, series) DO UPDATE SET next_number = :next, updated_at = now()"""),
            {"tenant": tenant_id, "series": settings.dps_series, "next": body.next_number})
    return {"next_number": body.next_number}


def _update(database, identity: CurrentUser, tenant_id: UUID, invoice_id: UUID, **values) -> None:
    values["updated_at"] = datetime.now(UTC)
    sets = ", ".join(f"{name} = :{name}" for name in values)
    with clinic(database, identity, tenant_id) as repo:
        repo.connection.execute(text(f"UPDATE clinic_manager.invoices SET {sets} WHERE tenant_id = :tenant "
                                     "AND id = :id"), {**values, "tenant": tenant_id, "id": invoice_id})


@router.post("/sales/{sale_id}/invoice")
def emit_invoice(tenant_id: UUID, sale_id: UUID, body: InvoiceInput, identity: CurrentUser, database: Data,
                 request: Request):
    from ..fiscal import configured_key

    key = configured_key(request)
    if key is None:
        raise HTTPException(503, "O cofre de certificados não está configurado. Fale com a FuturaNext.")
    with clinic(database, identity, tenant_id) as repo:
        settings = fiscal_settings(repo)
        sale = _sale(repo, sale_id)
        if sale["status"] != "closed":
            raise HTTPException(409, "Feche a comanda antes de emitir a nota.")
        # Uma emissão por comanda de cada vez.
        repo.connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                                {"name": f"clinic-invoice:{tenant_id}:{sale_id}"})
        pending = repo._one("""SELECT id, status, dps_series, dps_number, dps_id, taker_document, taker_name,
                amount_cents, description, environment FROM clinic_manager.invoices
            WHERE tenant_id = :tenant AND sale_id = :sale AND status <> 'rejeitada'""", sale=sale_id)
        if pending and pending["status"] == "emitida":
            raise HTTPException(409, "Esta comanda já tem nota emitida.")
        sealed = repo.connection.scalar(text("SELECT clinic_manager.fiscal_certificate(:tenant)"),
                                        {"tenant": tenant_id})
        if sealed is None:
            raise HTTPException(409, "Cadastre o certificado digital A1 em Configurações › Nota fiscal.")
        if pending:
            if pending["environment"] != settings.environment:
                raise HTTPException(409, "O ambiente de emissão mudou depois da primeira tentativa. "
                                         "Fale com o suporte para conferir esta nota.")
            invoice = pending  # tentativa anterior sem resposta: consulta a DPS antes de reenviar
            check_first = True
        else:
            amount, services = service_amount(sale)
            if amount <= 0:
                raise HTTPException(409, "A comanda não tem serviços com valor para a nota (produtos e "
                                         "vale-presente ficam fora da NFS-e).")
            client = repo._one("SELECT full_name, cpf FROM clinic_manager.clients WHERE tenant_id = :tenant "
                               "AND id = :id", id=sale["client_id"]) if sale["client_id"] else None
            document = taker_document(body.taker_document or (client or {}).get("cpf") or "")
            name = body.taker_name or (client or {}).get("full_name") or ""
            if not name:
                raise HTTPException(422, "Informe o nome do tomador.")
            template = settings.service_description.strip()
            description = template.replace("{servicos}", services) if template else services
            if not description:
                raise HTTPException(409, "Cadastre a descrição do serviço nos parâmetros da nota.")
            number = int(repo.connection.scalar(text("""
                INSERT INTO clinic_manager.invoice_counters (tenant_id, series, next_number)
                VALUES (:tenant, :series, 2)
                ON CONFLICT (tenant_id, series) DO UPDATE
                    SET next_number = clinic_manager.invoice_counters.next_number + 1, updated_at = now()
                RETURNING next_number - 1"""), {"tenant": tenant_id, "series": settings.dps_series}))
            invoice = repo._one("""INSERT INTO clinic_manager.invoices (tenant_id, sale_id, environment, status,
                    taker_document, taker_name, amount_cents, description, dps_series, dps_number, dps_id, created_by)
                VALUES (:tenant, :sale, :environment, 'enviando', :document, :name, :amount, :description, :series,
                        :number, :ident, :actor)
                RETURNING id, status, dps_series, dps_number, dps_id, taker_document, taker_name, amount_cents,
                          description, environment""",
                sale=sale_id, environment=settings.environment, document=document, name=name[:300], amount=amount,
                description=description[:2000], series=settings.dps_series, number=number,
                ident=dps_id(settings, settings.dps_series, number), actor=identity.user_id)
            check_first = False
    try:
        certificate = open_certificate(bytes(sealed), key, tenant_id, "clinica")
    except CertificateInputError as exc:
        raise HTTPException(409, str(exc)) from exc
    if certificate.not_after <= datetime.now(UTC):
        raise HTTPException(409, "O certificado digital está vencido. Envie um certificado válido.")
    if certificate.holder_cnpj and certificate.holder_cnpj != settings.issuer_cnpj:
        raise HTTPException(409, f"O certificado é do CNPJ {certificate.holder_cnpj}, mas o prestador cadastrado "
                                 f"é {settings.issuer_cnpj}. Confira os parâmetros da nota.")

    today = datetime.now(BRT).date()
    line = ServiceLine(reference=str(sale_id)[:8], taker_document=invoice["taker_document"],
                       taker_name=invoice["taker_name"], amount=Decimal(invoice["amount_cents"]) / 100,
                       competence=today, description=invoice["description"])
    try:
        dps, ident, _competence, _text = build_dps(settings, line, invoice["dps_series"], invoice["dps_number"])
        if ident != invoice["dps_id"]:
            raise ValueError("os parâmetros do prestador mudaram depois da reserva desta DPS")
        xml = sign_dps(dps, ident, certificate.pfx, certificate.password)
        validate_dps(xml, settings.environment)
    except Exception as exc:  # noqa: BLE001 - dado fora do leiaute: a nota fica rejeitada, sem envio
        _update(database, identity, tenant_id, invoice["id"], status="rejeitada",
                message=f"falha ao montar a DPS: {exc}"[:2000])
        return _result(database, identity, tenant_id, invoice["id"])

    client = sefin_client(settings.environment, certificate.pfx, certificate.password)
    result = None
    try:
        if check_first:
            result = client.find_by_dps(ident)
        if result is None:
            result = client.issue(xml)
    except CommunicationError as exc:
        logger.info('{"event": "clinic_invoice_no_answer", "error": "%s"}', str(exc)[:80])
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            logger.info('{"event": "clinic_invoice_close_failed"}')
    if result is None:
        _update(database, identity, tenant_id, invoice["id"], status="verificar",
                message="Sem resposta do Emissor Nacional. Clique em emitir de novo em alguns minutos: a nota "
                        "será consultada antes de qualquer reenvio.")
    elif result.success:
        alerts = describe_errors(result.alerts)
        _update(database, identity, tenant_id, invoice["id"], status="emitida", nfse_number=result.number or None,
                access_key=result.access_key or None, nfse_xml=result.xml or None, issued_at=datetime.now(UTC),
                message=(f"Alertas: {alerts}" if alerts else "")[:2000])
    else:
        _update(database, identity, tenant_id, invoice["id"], status="rejeitada", message=result.error[:2000])
    return _result(database, identity, tenant_id, invoice["id"])


def _result(database, identity: CurrentUser, tenant_id: UUID, invoice_id: UUID) -> Record:
    with clinic(database, identity, tenant_id) as repo:
        return repo._one(f"SELECT {INVOICE_FIELDS} FROM clinic_manager.invoices WHERE tenant_id = :tenant "
                         "AND id = :id", id=invoice_id)

