"""Emissão de um lote em segundo plano, dentro do processo da API.

Regras herdadas do robô de emissão:
  - o número da DPS é reservado e gravado ANTES do envio: um número nunca é reutilizado;
  - em falha de comunicação, a DPS é consultada antes de reenviar, para nunca emitir em duplicidade;
  - duas linhas seguidas sem resposta interrompem o lote (a API está fora do ar).
A thread grava com a sessão do administrador que mandou emitir, então as mesmas políticas do banco valem.
O certificado aberto fica só na memória desta thread e some quando ela termina.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import httpx
from sqlalchemy import text

from ...database import Database
from ..fiscal_crypto import OpenCertificate
from ..fiscal_schema import EmissionSettings
from .dps import (
    BRT,
    Address,
    FutureCompetence,
    ServiceLine,
    build_dps,
    competence_for,
    dps_id,
    validate_dps,
)
from .sefin import CommunicationError, Result, SefinClient, describe_errors
from .signing import sign_dps

logger = logging.getLogger("uvicorn.error")
MAX_ATTEMPTS = 3
MAX_SILENT_IN_A_ROW = 2
RETRY_WAIT_SECONDS = 5.0
RUNNING: dict[UUID, EmissionJob] = {}
RUNNING_LOCK = threading.Lock()


def is_running(batch_id: UUID) -> bool:
    with RUNNING_LOCK:
        job = RUNNING.get(batch_id)
        return bool(job and job.is_alive())


class EmissionJob(threading.Thread):
    def __init__(
        self,
        database: Database,
        actor_id: UUID,
        aal: str,
        tenant_id: UUID,
        batch_id: UUID,
        settings: EmissionSettings,
        certificate: OpenCertificate,
        *,
        client: SefinClient | None = None,
        http: httpx.Client | None = None,
        retry_wait: float | None = None,
    ):
        super().__init__(name=f"nfse-{batch_id}", daemon=True)
        self.database, self.actor_id, self.aal = database, actor_id, aal
        self.tenant_id, self.batch_id, self.settings = tenant_id, batch_id, settings
        self.certificate, self.client = certificate, client
        self.retry_wait = RETRY_WAIT_SECONDS if retry_wait is None else retry_wait
        self.http = http
        self.stop_event = threading.Event()
        self.addresses: dict[str, Address | None] = {}

    # ------------------------------------------------------------------ banco
    def session(self):
        return self.database.session(self.actor_id, self.aal, self.tenant_id)

    def _update_row(self, row_id: UUID, **values) -> None:
        values["updated_at"] = datetime.now(UTC)
        assignments = ", ".join(f"{name} = :{name}" for name in values)
        with self.session() as connection:
            connection.execute(
                text(f"UPDATE futuranext.fiscal_emissions SET {assignments} WHERE id = :row_id"),
                {**values, "row_id": row_id},
            )

    def _heartbeat(self) -> bool:
        """Atualiza o sinal de vida e devolve True se o usuário pediu para parar."""
        with self.session() as connection:
            return bool(connection.scalar(
                text("""
                    UPDATE futuranext.fiscal_batches SET heartbeat_at = now()
                    WHERE id = :batch RETURNING stop_requested
                """),
                {"batch": self.batch_id},
            ))

    def _reserve(self) -> int:
        with self.session() as connection:
            return int(connection.scalar(
                text("""
                    INSERT INTO futuranext.fiscal_dps_counters (tenant_id, series, next_number)
                    VALUES (:tenant, :series, 2)
                    ON CONFLICT (tenant_id, series) DO UPDATE
                        SET next_number = futuranext.fiscal_dps_counters.next_number + 1, updated_at = now()
                    RETURNING next_number - 1
                """),
                {"tenant": self.tenant_id, "series": self.settings.dps_series},
            ))

    def _duplicate_of(self, row) -> str | None:
        with self.session() as connection:
            found = connection.execute(
                text("""
                    SELECT nfse_number, status FROM futuranext.fiscal_emissions
                    WHERE tenant_id = :tenant AND fingerprint = :fingerprint AND id <> :id
                      AND status IN ('emitida', 'enviando', 'verificar')
                    LIMIT 1
                """),
                {"tenant": self.tenant_id, "fingerprint": row.fingerprint, "id": row.id},
            ).one_or_none()
        if found is None:
            return None
        if found.status == "emitida":
            return f"já emitida antes (NFS-e {found.nfse_number or 'sem número'})"
        return "a mesma cobrança está em envio em outro lote"

    # ------------------------------------------------------------------ apoio
    def _address(self, cep: str) -> Address | None:
        if not (self.settings.lookup_address and cep):
            return None
        if cep not in self.addresses:
            found = None
            try:
                client = self.http or httpx.Client(timeout=10, trust_env=False, follow_redirects=False)
                try:
                    response = client.get(f"https://viacep.com.br/ws/{cep}/json/")
                    data = response.json() if response.status_code == 200 else {}
                finally:
                    if self.http is None:
                        client.close()
                if isinstance(data, dict) and not data.get("erro") and data.get("ibge") and data.get("logradouro"):
                    found = Address(str(data["ibge"]), str(data["logradouro"]), str(data.get("bairro") or ""))
            except (httpx.HTTPError, ValueError):
                found = None
            self.addresses[cep] = found
        return self.addresses[cep]

    def _send(self, xml: bytes, ident: str, check_first: bool) -> Result | None:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                if check_first or attempt > 1:
                    existing = self.client.find_by_dps(ident)
                    if existing:
                        return existing
                return self.client.issue(xml)
            except CommunicationError as exc:
                logger.info('{"event": "nfse_communication_retry", "attempt": %d, "error": "%s"}',
                            attempt, str(exc)[:80])
                if self.stop_event.wait(self.retry_wait * attempt):
                    return None
        return None

    @staticmethod
    def _line(row) -> ServiceLine:
        return ServiceLine(
            reference=row.reference, taker_document=row.taker_document, taker_name=row.taker_name,
            amount=Decimal(row.amount), due_date=row.due_date,
            competence=row.competence if row.layout == "generico" else None,
            description=row.description if row.layout == "generico" else "",
            nbs=row.nbs, cep=row.cep, address_number=row.address_number, student_name=row.student_name,
        )

    # ------------------------------------------------------------------ laço
    def run(self) -> None:
        with RUNNING_LOCK:
            RUNNING[self.batch_id] = self
        final_message = None
        try:
            if self.client is None:
                self.client = SefinClient(self.settings.environment, self.certificate.pfx, self.certificate.password)
            final_message = self._process()
        except Exception as exc:  # erro inesperado: o lote fica interrompido para retomar
            logger.exception('{"event": "nfse_batch_failed"}')
            final_message = f"Emissão interrompida por erro interno ({exc.__class__.__name__}). Tente retomar."
        finally:
            try:
                if self.client is not None:
                    self.client.close()
            except Exception:  # noqa: BLE001
                logger.info('{"event": "nfse_client_close_failed"}')
            try:
                self._finish(final_message)
            except Exception:
                logger.exception('{"event": "nfse_batch_finish_failed"}')
            with RUNNING_LOCK:
                RUNNING.pop(self.batch_id, None)
            self.certificate = None  # type: ignore[assignment]

    def _finish(self, message: str | None) -> None:
        with self.session() as connection:
            open_rows = connection.scalar(
                text("""
                    SELECT count(*) FROM futuranext.fiscal_emissions
                    WHERE batch_id = :batch AND status IN ('pendente', 'enviando', 'verificar')
                """),
                {"batch": self.batch_id},
            )
            connection.execute(
                text("""
                    UPDATE futuranext.fiscal_batches
                    SET status = :status, message = :message, finished_at = now(), heartbeat_at = now(),
                        stop_requested = false
                    WHERE id = :batch
                """),
                {
                    "batch": self.batch_id,
                    "status": "interrompido" if open_rows else "concluido",
                    "message": message,
                },
            )

    def _process(self) -> str | None:
        with self.session() as connection:
            rows = connection.execute(
                text("""
                    SELECT emission.*, batch.layout FROM futuranext.fiscal_emissions emission
                    JOIN futuranext.fiscal_batches batch ON batch.id = emission.batch_id
                    WHERE emission.batch_id = :batch AND emission.status IN ('pendente', 'enviando', 'verificar')
                    ORDER BY emission.row_number
                """),
                {"batch": self.batch_id},
            ).all()
        silent = 0
        for row in rows:
            if self._heartbeat() or self.stop_event.is_set():
                return "Emissão interrompida a pedido do usuário. As linhas restantes continuam pendentes."
            line = self._line(row)
            series, number = row.dps_series, row.dps_number
            check_first = row.dps_id is not None
            if row.dps_id is None:
                duplicate = self._duplicate_of(row)
                if duplicate:
                    self._update_row(row.id, status="duplicada", message=duplicate)
                    continue
                try:
                    competence_for(self.settings, line, datetime.now(BRT).date())
                except FutureCompetence as exc:
                    self._update_row(row.id, status="pulada",
                                     message=f"competência futura ({exc}); fica para outra emissão")
                    continue
                except ValueError as exc:
                    self._update_row(row.id, status="invalida", message=str(exc))
                    continue
                series, number = self.settings.dps_series, self._reserve()
                ident = dps_id(self.settings, series, number)
                self._update_row(row.id, status="enviando", dps_series=series, dps_number=number, dps_id=ident,
                                 message="")
            try:
                dps, ident, competence, description = build_dps(
                    self.settings, line, series, number, address=self._address(line.cep)
                )
                if row.dps_id is not None and ident != row.dps_id:
                    raise ValueError("os parâmetros do prestador mudaram depois da reserva desta DPS")
                xml = sign_dps(dps, ident, self.certificate.pfx, self.certificate.password)
                validate_dps(xml, self.settings.environment)
            except FutureCompetence as exc:
                self._update_row(row.id, status="rejeitada", message=f"competência futura ({exc})")
                continue
            except Exception as exc:  # noqa: BLE001 - dado da linha fora do leiaute: registra e segue
                self._update_row(row.id, status="rejeitada", message=f"falha ao montar a DPS: {exc}"[:2000])
                continue

            result = self._send(xml, ident, check_first)
            if result is None:
                self._update_row(row.id, status="verificar",
                                 message="sem resposta do Emissor Nacional; a DPS será consultada ao retomar")
                silent += 1
                if self.stop_event.is_set():
                    return "Emissão interrompida a pedido do usuário."
                if silent >= MAX_SILENT_IN_A_ROW:
                    return ("O Emissor Nacional parou de responder. Aguarde alguns minutos e clique em Retomar: "
                            "as notas sem resposta serão conferidas antes de qualquer reenvio.")
                continue
            silent = 0
            if result.success:
                alerts = describe_errors(result.alerts)
                self._update_row(
                    row.id, status="emitida", nfse_number=result.number or None,
                    access_key=result.access_key or None, nfse_xml=result.xml or None,
                    issued_at=datetime.now(UTC), competence=competence, description=description,
                    message=(f"Alertas: {alerts}" if alerts else "")[:2000],
                )
            else:
                self._update_row(row.id, status="rejeitada", message=result.error[:2000])
        return None
