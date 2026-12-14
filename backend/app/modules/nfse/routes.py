"""Rotas do Emissor Nacional: planilhas (lotes), emissão, histórico e downloads."""

from __future__ import annotations

import base64
import binascii
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy import text

from ...dependencies import CurrentUser, Data, tenant_repository
from ..access import require_tool
from ..fiscal_crypto import CertificateInputError, open_certificate
from ..fiscal_schema import (
    BatchDetail,
    BatchUpload,
    BatchView,
    DpsCounter,
    EmissionSettings,
    EmissionView,
)
from .dps import BRT
from .runner import EmissionJob, is_running
from .spreadsheet import STATUS_LABEL, SpreadsheetError, fingerprint, parse, result_workbook

StatusFilter = Literal[
    "emitida", "pendente", "invalida", "duplicada", "enviando", "rejeitada", "verificar", "pulada", "todas"
]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STALE = timedelta(minutes=3)

router = APIRouter(prefix="/api/v1/tenants/{tenant_id}/tools/nfse/fiscal", tags=["Emissor Nacional"])


def _settings(connection, tenant_id: UUID) -> EmissionSettings | None:
    stored = connection.scalar(
        text("""SELECT settings FROM futuranext.fiscal_tool_settings
                WHERE tenant_id = :tenant AND tool_slug = 'nfse'"""),
        {"tenant": tenant_id},
    )
    return EmissionSettings.model_validate(stored) if stored else None


def _batch_views(connection, tenant_id: UUID, batch_id: UUID | None = None, limit: int = 50,
                 offset: int = 0) -> list[BatchView]:
    rows = connection.execute(
        text("""
            SELECT batch.id, batch.file_name, batch.layout, batch.environment, batch.status, batch.message,
                   batch.skipped_rows, batch.stop_requested, batch.created_at, batch.started_at,
                   batch.finished_at, batch.heartbeat_at,
                   coalesce(stats.counts, '{}'::jsonb) AS counts,
                   coalesce(stats.total_amount, 0) AS total_amount,
                   coalesce(stats.issued_amount, 0) AS issued_amount
            FROM futuranext.fiscal_batches batch
            LEFT JOIN LATERAL (
                SELECT jsonb_object_agg(status, quantity) AS counts,
                       sum(amount) FILTER (WHERE status NOT IN ('invalida', 'duplicada')) AS total_amount,
                       sum(amount) FILTER (WHERE status = 'emitida') AS issued_amount
                FROM (SELECT status, count(*) AS quantity, sum(amount) AS amount
                      FROM futuranext.fiscal_emissions WHERE batch_id = batch.id GROUP BY status) grouped
            ) stats ON true
            WHERE batch.tenant_id = :tenant AND (CAST(:batch AS uuid) IS NULL OR batch.id = :batch)
              AND batch.status <> 'descartado'
            ORDER BY batch.created_at DESC LIMIT :limit OFFSET :offset
        """),
        {"tenant": tenant_id, "batch": batch_id, "limit": limit, "offset": offset},
    ).mappings().all()
    views = []
    for row in rows:
        data = dict(row)
        running = is_running(row["id"])
        heartbeat = data.pop("heartbeat_at")
        if data["status"] == "emitindo" and not running and (
            heartbeat is None or datetime.now(UTC) - heartbeat > STALE
        ):
            data["status"] = "interrompido"
            data["message"] = data["message"] or "A emissão parou antes de terminar. Clique em Retomar."
        views.append(BatchView(**data, running=running or data["status"] == "emitindo"))
    return views


def _rows(connection, batch_id: UUID) -> list[EmissionView]:
    rows = connection.execute(
        text("""
            SELECT id, batch_id, row_number, reference, taker_document, taker_name, student_name, amount,
                   due_date, competence, status, message, dps_number, nfse_number, access_key, issued_at,
                   nfse_xml IS NOT NULL AS has_xml
            FROM futuranext.fiscal_emissions WHERE batch_id = :batch ORDER BY row_number
        """),
        {"batch": batch_id},
    ).mappings().all()
    return [EmissionView(**row) for row in rows]


def _detail(connection, tenant_id: UUID, batch_id: UUID) -> BatchDetail:
    views = _batch_views(connection, tenant_id, batch_id, limit=1)
    if not views:
        raise HTTPException(404, "Lote não encontrado.")
    return BatchDetail(**views[0].model_dump(), rows=_rows(connection, batch_id))


@router.post("/batches", response_model=BatchDetail, status_code=201)
def upload_batch(tenant_id: UUID, payload: BatchUpload, identity: CurrentUser, database: Data):
    if not re.search(r"\.xlsx$", payload.file_name, re.IGNORECASE):
        raise HTTPException(422, "Envie a planilha no formato .xlsx (Excel).")
    try:
        content = base64.b64decode(payload.content_base64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(422, "Arquivo inválido.") from exc
    try:
        sheet = parse(content)
    except SpreadsheetError as exc:
        raise HTTPException(422, str(exc)) from exc

    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse", write=True)
        connection = repo.connection
        settings = _settings(connection, tenant_id)
        if settings is None:
            raise HTTPException(409, "Cadastre os parâmetros de emissão antes de enviar a planilha.")
        prints = {row.row_number: fingerprint(sheet.layout, row.line) for row in sheet.rows if row.line}
        issued = {
            found.fingerprint: found.nfse_number
            for found in connection.execute(
                text("""
                    SELECT DISTINCT ON (fingerprint) fingerprint, nfse_number FROM futuranext.fiscal_emissions
                    WHERE tenant_id = :tenant AND status = 'emitida' AND fingerprint = ANY(:prints)
                """),
                {"tenant": tenant_id, "prints": list(set(prints.values()))},
            )
        } if prints else {}
        batch_id = connection.scalar(
            text("""
                INSERT INTO futuranext.fiscal_batches
                    (tenant_id, file_name, layout, environment, skipped_rows, source_file, created_by)
                VALUES (:tenant, :name, :layout, :environment, :skipped, :content, :actor)
                RETURNING id
            """),
            {
                "tenant": tenant_id, "name": payload.file_name[-200:], "layout": sheet.layout,
                "environment": settings.environment, "skipped": sheet.skipped_rows, "content": content,
                "actor": identity.user_id,
            },
        )
        seen: set[str] = set()
        records = []
        for row in sheet.rows:
            line, status, message = row.line, "pendente", ""
            mark = prints.get(row.row_number) or f"invalida:{batch_id}:{row.row_number}"
            if line is None:
                status, message = "invalida", row.problem
            elif mark in issued:
                status = "duplicada"
                message = f"já emitida antes (NFS-e {issued[mark] or 'sem número'})"
            elif mark in seen:
                status, message = "duplicada", "linha repetida nesta planilha"
            elif sheet.layout == "ccp" and settings.competence_rule == "vencimento" and line.due_date is None:
                status, message = "invalida", "data de vencimento ausente ou inválida"
            elif not line.description and not settings.service_description.strip():
                status, message = "invalida", "cadastre a descrição padrão do serviço nos parâmetros"
            seen.add(mark)
            records.append({
                "batch": batch_id, "tenant": tenant_id, "row_number": row.row_number,
                "reference": (line.reference if line else row.raw["reference"]),
                "taker_document": (line.taker_document if line else row.raw["taker_document"]),
                "taker_name": (line.taker_name if line else row.raw["taker_name"]),
                "student_name": (line.student_name if line else row.raw["student_name"]),
                "amount": line.amount if line else None,
                "due_date": line.due_date if line else None,
                "competence": line.competence if line else None,
                "description": line.description if line else "",
                "nbs": line.nbs if line else "", "cep": line.cep if line else "",
                "address_number": line.address_number if line else "",
                "fingerprint": mark, "status": status, "message": message[:2000],
            })
        connection.execute(
            text("""
                INSERT INTO futuranext.fiscal_emissions (
                    batch_id, tenant_id, row_number, reference, taker_document, taker_name, student_name,
                    amount, due_date, competence, description, nbs, cep, address_number, fingerprint,
                    status, message
                ) VALUES (
                    :batch, :tenant, :row_number, :reference, :taker_document, :taker_name, :student_name,
                    :amount, :due_date, :competence, :description, :nbs, :cep, :address_number, :fingerprint,
                    :status, :message
                )
            """),
            records,
        )
        return _detail(connection, tenant_id, batch_id)


@router.get("/batches", response_model=list[BatchView])
def list_batches(tenant_id: UUID, identity: CurrentUser, database: Data,
                 limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=100000)):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse")
        return _batch_views(repo.connection, tenant_id, limit=limit, offset=offset)


@router.get("/batches/{batch_id}", response_model=BatchDetail)
def get_batch(tenant_id: UUID, batch_id: UUID, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse")
        return _detail(repo.connection, tenant_id, batch_id)


@router.post("/batches/{batch_id}/emit", response_model=BatchView)
def emit_batch(tenant_id: UUID, batch_id: UUID, identity: CurrentUser, database: Data, request: Request):
    from ..fiscal import configured_key

    key = configured_key(request)
    if key is None:
        raise HTTPException(503, "O cofre de certificados não está configurado. Fale com a FuturaNext.")
    if is_running(batch_id):
        raise HTTPException(409, "Este lote já está em emissão.")
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse", write=True)
        connection = repo.connection
        settings = _settings(connection, tenant_id)
        if settings is None:
            raise HTTPException(409, "Cadastre os parâmetros de emissão antes de emitir.")
        batch = connection.execute(
            text("""SELECT environment, status, heartbeat_at FROM futuranext.fiscal_batches
                    WHERE id = :batch AND tenant_id = :tenant"""),
            {"batch": batch_id, "tenant": tenant_id},
        ).one_or_none()
        if batch is None or batch.status == "descartado":
            raise HTTPException(404, "Lote não encontrado.")
        if batch.environment != settings.environment:
            raise HTTPException(409, "O ambiente de emissão mudou depois do envio desta planilha. "
                                     "Envie a planilha de novo.")
        sealed = connection.scalar(text("SELECT futuranext.fiscal_certificate_for_emission(:tenant)"),
                                   {"tenant": tenant_id})
        if sealed is None:
            raise HTTPException(409, "Cadastre o certificado digital A1 antes de emitir.")
        try:
            certificate = open_certificate(bytes(sealed), key, tenant_id, "nfse")
        except CertificateInputError as exc:
            raise HTTPException(409, str(exc)) from exc
        if certificate.not_after <= datetime.now(UTC):
            raise HTTPException(409, "O certificado digital está vencido. Envie um certificado válido.")
        if certificate.holder_cnpj and certificate.holder_cnpj != settings.issuer_cnpj:
            raise HTTPException(409, f"O certificado é do CNPJ {certificate.holder_cnpj}, mas o prestador "
                                     f"cadastrado é {settings.issuer_cnpj}. Confira os parâmetros.")
        claimed = connection.scalar(
            text("""
                UPDATE futuranext.fiscal_batches
                SET status = 'emitindo', stop_requested = false, message = NULL, finished_at = NULL,
                    started_at = coalesce(started_at, now()), heartbeat_at = now()
                WHERE id = :batch AND tenant_id = :tenant
                  AND (status IN ('pronto', 'interrompido', 'concluido')
                       OR (status = 'emitindo' AND (heartbeat_at IS NULL OR heartbeat_at < now() - :stale)))
                  AND EXISTS (SELECT FROM futuranext.fiscal_emissions
                              WHERE batch_id = :batch AND status IN ('pendente', 'enviando', 'verificar'))
                RETURNING id
            """),
            {"batch": batch_id, "tenant": tenant_id, "stale": STALE},
        )
        if claimed is None:
            raise HTTPException(409, "Não há notas pendentes neste lote, ou ele já está em emissão.")
    job = EmissionJob(database, identity.user_id, identity.aal, tenant_id, batch_id, settings, certificate)
    job.start()
    with tenant_repository(database, identity, tenant_id) as repo:
        return _batch_views(repo.connection, tenant_id, batch_id, limit=1)[0]


@router.post("/batches/{batch_id}/stop", response_model=BatchView)
def stop_batch(tenant_id: UUID, batch_id: UUID, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse", write=True)
        repo.connection.execute(
            text("""UPDATE futuranext.fiscal_batches SET stop_requested = true
                    WHERE id = :batch AND tenant_id = :tenant AND status = 'emitindo'"""),
            {"batch": batch_id, "tenant": tenant_id},
        )
        views = _batch_views(repo.connection, tenant_id, batch_id, limit=1)
    if not views:
        raise HTTPException(404, "Lote não encontrado.")
    return views[0]


@router.delete("/batches/{batch_id}", status_code=204)
def discard_batch(tenant_id: UUID, batch_id: UUID, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse", write=True)
        discarded = repo.connection.scalar(
            text("""
                UPDATE futuranext.fiscal_batches SET status = 'descartado', finished_at = now()
                WHERE id = :batch AND tenant_id = :tenant AND status = 'pronto'
                  AND NOT EXISTS (SELECT FROM futuranext.fiscal_emissions
                                  WHERE batch_id = :batch AND dps_id IS NOT NULL)
                RETURNING id
            """),
            {"batch": batch_id, "tenant": tenant_id},
        )
    if discarded is None:
        raise HTTPException(409, "Só é possível descartar uma planilha que ainda não começou a ser emitida.")
    return Response(status_code=204)


@router.get("/batches/{batch_id}/spreadsheet", response_class=Response)
def batch_spreadsheet(tenant_id: UUID, batch_id: UUID, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse")
        batch = repo.connection.execute(
            text("""SELECT file_name, layout, source_file FROM futuranext.fiscal_batches
                    WHERE id = :batch AND tenant_id = :tenant"""),
            {"batch": batch_id, "tenant": tenant_id},
        ).one_or_none()
        if batch is None:
            raise HTTPException(404, "Lote não encontrado.")
        rows = repo.connection.execute(
            text("""SELECT row_number, status, message, dps_series, dps_number, dps_id, nfse_number,
                           access_key, issued_at
                    FROM futuranext.fiscal_emissions WHERE batch_id = :batch"""),
            {"batch": batch_id},
        ).mappings().all()
    content = result_workbook(bytes(batch.source_file), batch.layout, [dict(row) for row in rows])
    stem = re.sub(r"[^\w.-]+", "_", batch.file_name.rsplit(".", 1)[0])[:80] or "planilha"
    return Response(content, media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{stem}_emitida.xlsx"'})


def _search(connection, tenant_id: UUID, q: str, start: date | None, end: date | None,
            status: str, limit: int) -> list[dict]:
    digits = re.sub(r"\D", "", q)
    status = None if status == "todas" else status
    return [dict(row) for row in connection.execute(
        text("""
            SELECT emission.id, emission.batch_id, emission.row_number, emission.reference,
                   emission.taker_document, emission.taker_name, emission.student_name, emission.amount,
                   emission.due_date, emission.competence, emission.status, emission.message,
                   emission.dps_number, emission.nfse_number, emission.access_key, emission.issued_at,
                   emission.nfse_xml IS NOT NULL AS has_xml, batch.environment, batch.file_name
            FROM futuranext.fiscal_emissions emission
            JOIN futuranext.fiscal_batches batch ON batch.id = emission.batch_id
            WHERE emission.tenant_id = :tenant AND batch.status <> 'descartado'
              AND (CAST(:status AS text) IS NULL OR emission.status = :status)
              AND (CAST(:start AS timestamptz) IS NULL OR coalesce(emission.issued_at, emission.updated_at) >= :start)
              AND (CAST(:end AS timestamptz) IS NULL OR coalesce(emission.issued_at, emission.updated_at) < :end)
              AND (:q = '' OR emission.taker_name ILIKE :like OR emission.student_name ILIKE :like
                   OR emission.reference ILIKE :like
                   OR (:digits <> '' AND (emission.taker_document LIKE :digits_like
                                          OR emission.nfse_number = :digits OR emission.access_key LIKE :digits_like)))
            ORDER BY coalesce(emission.issued_at, emission.updated_at) DESC, emission.row_number
            LIMIT :limit
        """),
        {
            "tenant": tenant_id, "status": status,
            "start": datetime.combine(start, time(), BRT) if start else None,
            "end": datetime.combine(end + timedelta(days=1), time(), BRT) if end else None,
            "q": q, "like": f"%{q}%", "digits": digits, "digits_like": f"%{digits}%", "limit": limit,
        },
    ).mappings()]


@router.get("/emissions", response_model=list[EmissionView])
def search_emissions(
    tenant_id: UUID, identity: CurrentUser, database: Data,
    q: str = Query("", max_length=100), start: date | None = None, end: date | None = None,
    status: StatusFilter = "emitida",
):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse")
        return [EmissionView(**{k: v for k, v in row.items() if k in EmissionView.model_fields})
                for row in _search(repo.connection, tenant_id, q.strip(), start, end, status, 500)]


@router.get("/emissions/export", response_class=Response)
def export_emissions(
    tenant_id: UUID, identity: CurrentUser, database: Data,
    q: str = Query("", max_length=100), start: date | None = None, end: date | None = None,
    status: StatusFilter = "emitida",
):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse")
        rows = _search(repo.connection, tenant_id, q.strip(), start, end, status, 10000)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Notas"
    headers = ("Emitida em", "Nº NFS-e", "Chave de acesso", "Tomador", "CPF/CNPJ", "Referência", "Aluno",
               "Valor", "Competência", "Situação", "Mensagem", "Ambiente", "Planilha", "Nº DPS")
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="164E63")
    for row in rows:
        issued = row["issued_at"].astimezone(BRT).replace(tzinfo=None) if row["issued_at"] else None
        sheet.append((
            issued, row["nfse_number"], row["access_key"], row["taker_name"], row["taker_document"],
            row["reference"], row["student_name"], float(row["amount"] or Decimal(0)), row["competence"],
            STATUS_LABEL.get(row["status"], row["status"]), row["message"],
            "Produção" if row["environment"] == "producao" else "Produção restrita", row["file_name"],
            row["dps_number"],
        ))
    for index, width in enumerate((18, 12, 52, 36, 16, 14, 30, 12, 13, 18, 50, 18, 30, 10), start=1):
        sheet.column_dimensions[sheet.cell(1, index).column_letter].width = width
    for cells in sheet.iter_rows(min_row=2):
        cells[0].number_format = "dd/mm/yyyy hh:mm"
        cells[4].number_format = "@"
        cells[7].number_format = "#,##0.00"
        cells[8].number_format = "dd/mm/yyyy"
    sheet.freeze_panes = "A2"
    buffer = BytesIO()
    workbook.save(buffer)
    return Response(buffer.getvalue(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="notas-emitidas.xlsx"'})


@router.get("/emissions/{emission_id}/xml", response_class=Response)
def emission_xml(tenant_id: UUID, emission_id: UUID, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse")
        row = repo.connection.execute(
            text("""SELECT nfse_xml, access_key, nfse_number FROM futuranext.fiscal_emissions
                    WHERE id = :id AND tenant_id = :tenant AND nfse_xml IS NOT NULL"""),
            {"id": emission_id, "tenant": tenant_id},
        ).one_or_none()
    if row is None:
        raise HTTPException(404, "XML indisponível para esta nota.")
    name = f"NFSe_{row.access_key or row.nfse_number or emission_id}.xml"
    return Response(bytes(row.nfse_xml), media_type="application/xml",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.put("/dps-counter", response_model=DpsCounter)
def set_dps_counter(tenant_id: UUID, payload: DpsCounter, identity: CurrentUser, database: Data):
    with tenant_repository(database, identity, tenant_id) as repo:
        require_tool(repo, tenant_id, "nfse", write=True)
        settings = _settings(repo.connection, tenant_id)
        if settings is None:
            raise HTTPException(409, "Cadastre os parâmetros de emissão antes da numeração.")
        current = repo.connection.scalar(
            text("""SELECT next_number FROM futuranext.fiscal_dps_counters
                    WHERE tenant_id = :tenant AND series = :series"""),
            {"tenant": tenant_id, "series": settings.dps_series},
        )
        if current is not None and payload.next_number < current:
            raise HTTPException(422, f"O próximo número já está em {current}. Ele só pode aumentar, para "
                                     "não repetir uma DPS já usada.")
        repo.connection.execute(
            text("""
                INSERT INTO futuranext.fiscal_dps_counters (tenant_id, series, next_number)
                VALUES (:tenant, :series, :next)
                ON CONFLICT (tenant_id, series) DO UPDATE SET next_number = :next, updated_at = now()
            """),
            {"tenant": tenant_id, "series": settings.dps_series, "next": payload.next_number},
        )
    return payload


def next_dps_number(connection, tenant_id: UUID, settings) -> int | None:
    if not isinstance(settings, dict) or not settings.get("dps_series"):
        return None
    value = connection.scalar(
        text("""SELECT next_number FROM futuranext.fiscal_dps_counters
                WHERE tenant_id = :tenant AND series = :series"""),
        {"tenant": tenant_id, "series": settings["dps_series"]},
    )
    return int(value) if value is not None else 1

