"""E-mails do Clinic Manager pelo Zoho Mail já configurado na plataforma (modelos próprios da clínica).

A equipe, a agenda e o atendente do WhatsApp só colocam pedidos na fila (clinic_manager.email_outbox,
um por empresa + tipo + referência, sem repetição). Um laço em segundo plano monta o e-mail na hora,
confere se o cliente tem e-mail e autorizou contato por e-mail, envia e registra a situação.
Nenhum e-mail leva dados de saúde (anamnese, prontuário, fotos).
"""

import json
import logging
import threading
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import Any
from uuid import UUID

from sqlalchemy import text

from ...database import Database
from .models import CLINIC_TZ

logger = logging.getLogger("uvicorn.error")
MAIL_CONTEXT = "clinica-mail"
KINDS = ("confirmation", "reminder", "cancellation", "budget", "receipt", "package_expiry")
METHOD = {"dinheiro": "Dinheiro", "pix": "Pix", "debito": "Cartão de débito", "credito": "Cartão de crédito",
          "credito_parcelado": "Crédito parcelado", "outro": "Outro"}
WEEKDAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


def enqueue(connection, tenant_id: UUID, kind: str, ref: str, actor: UUID | None = None) -> bool:
    """Põe um e-mail na fila. Repetir a mesma referência não gera outro envio."""
    assert kind in KINDS
    return bool(connection.execute(text("""
        INSERT INTO clinic_manager.email_outbox (tenant_id, kind, ref, created_by) VALUES (:tenant, :kind, :ref, :actor)
        ON CONFLICT (tenant_id, kind, ref) DO NOTHING RETURNING id
    """), {"tenant": tenant_id, "kind": kind, "ref": ref[:120], "actor": actor}).scalar())


def appointment_ref(appointment: dict[str, Any]) -> str:
    # O horário entra na referência: remarcar gera nova confirmação e novo lembrete.
    return f"{appointment['id']}:{appointment['starts_at'].astimezone(UTC):%Y%m%dT%H%M}"


def money(cents: int | None) -> str:
    value = f"{(cents or 0) / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {value}"


def when(moment: datetime) -> str:
    local = moment.astimezone(CLINIC_TZ)
    return f"{WEEKDAYS[local.weekday()]}, {local:%d/%m/%Y} às {local:%H:%M}"


def layout(company: str, name: str, title: str, paragraphs: list[str], rows: list[tuple[str, str]] | None = None) -> str:
    table = ""
    if rows:
        table = "<table style=\"border-collapse:collapse;margin:16px 0\">" + "".join(
            f"<tr><td style=\"padding:4px 16px 4px 0;color:#555\">{escape(label)}</td>"
            f"<td style=\"padding:4px 0\"><strong>{escape(value)}</strong></td></tr>" for label, value in rows) + "</table>"
    body = "".join(f"<p>{escape(item)}</p>" for item in paragraphs)
    greeting = f"Olá, {escape(name.split(' ')[0])}!" if name else "Olá!"
    return (f"<div style=\"font-family:Arial,sans-serif;font-size:15px;color:#1b2a2f;max-width:560px\">"
            f"<h2 style=\"color:#0b6b4f\">{escape(title)}</h2><p>{greeting}</p>{body}{table}"
            f"<p style=\"color:#777;font-size:12px\">Mensagem enviada por {escape(company)} pelo Clinic Manager (FuturaNext). "
            "Para não receber e-mails, avise a clínica.</p></div>")


class Builder:
    """Monta assunto e corpo de cada tipo no contexto de envio (leitura restrita, sem dados de saúde)."""

    def __init__(self, connection, tenant_id: UUID):
        self.connection, self.tenant = connection, tenant_id

    def _one(self, query: str, **params: Any) -> dict | None:
        row = self.connection.execute(text(query), {"tenant": self.tenant, **params}).mappings().first()
        return dict(row) if row else None

    def _all(self, query: str, **params: Any) -> list[dict]:
        return [dict(row) for row in self.connection.execute(text(query), {"tenant": self.tenant, **params}).mappings()]

    def company(self) -> str:
        return self.connection.scalar(text("SELECT clinic_manager.mail_company(:tenant)"), {"tenant": self.tenant}) or "Clínica"

    def client(self, client_id: UUID) -> dict | None:
        return self._one("""SELECT coalesce(nullif(social_name, ''), full_name) AS name, email, email_opt_in, active
            FROM clinic_manager.clients WHERE tenant_id = :tenant AND id = :id""", id=client_id)

    def build(self, kind: str, ref: str) -> tuple[UUID, str, str] | str:
        """Devolve (cliente, assunto, html) ou um código de motivo para não enviar."""
        target = UUID(ref.split(":")[0])
        company = self.company()
        if kind in ("confirmation", "reminder", "cancellation"):
            item = self._one("""SELECT item.client_id, item.label, item.starts_at, item.status, item.price_cents,
                    item.package_id, person.name AS professional, unit.name AS unit, unit.address
                FROM clinic_manager.appointments item
                JOIN clinic_manager.professionals person ON person.tenant_id = item.tenant_id
                 AND person.id = item.professional_id
                LEFT JOIN clinic_manager.units unit ON unit.tenant_id = item.tenant_id AND unit.id = item.unit_id
                WHERE item.tenant_id = :tenant AND item.id = :id AND item.kind = 'appointment'""", id=target)
            if not item:
                return "NOT_FOUND"
            if kind != "cancellation" and item["status"] not in ("scheduled", "confirmed"):
                return "NOT_ACTIVE"
            if kind == "cancellation" and item["status"] != "cancelled":
                return "NOT_CANCELLED"
            client = self.client(item["client_id"])
            rows = [("Procedimento", item["label"]), ("Profissional", item["professional"]), ("Quando", when(item["starts_at"]))]
            if item["unit"]:
                rows.append(("Local", f"{item['unit']}{' - ' + item['address'] if item.get('address') else ''}"))
            if kind != "cancellation":
                rows.append(("Valor", "Sessão de pacote" if item["package_id"] else money(item["price_cents"])))
            titles = {"confirmation": ("Agendamento confirmado", ["Seu atendimento está agendado."]),
                      "reminder": ("Lembrete do seu atendimento", ["Passando para lembrar do seu atendimento.",
                                   "Se precisar remarcar ou cancelar, fale com a clínica."]),
                      "cancellation": ("Agendamento cancelado", [("Este atendimento foi cancelado. "
                                       "Para marcar outro horário, fale com a clínica.")])}
            title, paragraphs = titles[kind]
            return item["client_id"], f"{company}: {title.lower()}", layout(company, client["name"] if client else "",
                                                                           title, paragraphs, rows)
        if kind == "budget":
            budget = self._one("""SELECT client_id, valid_until, discount_cents, status FROM clinic_manager.budgets
                WHERE tenant_id = :tenant AND id = :id""", id=target)
            if not budget:
                return "NOT_FOUND"
            items = self._all("""SELECT procedure.name, item.sessions, item.unit_price_cents
                FROM clinic_manager.budget_items item JOIN clinic_manager.procedures procedure
                 ON procedure.tenant_id = item.tenant_id AND procedure.id = item.procedure_id
                WHERE item.tenant_id = :tenant AND item.budget_id = :id ORDER BY procedure.name""", id=target)
            total = sum(item["sessions"] * item["unit_price_cents"] for item in items)
            rows = [(f"{item['name']} ({item['sessions']}×)", money(item["sessions"] * item["unit_price_cents"])) for item in items]
            if budget["discount_cents"]:
                rows.append(("Desconto", f"- {money(budget['discount_cents'])}"))
            rows += [("Total", money(total - budget["discount_cents"])), ("Válido até", f"{budget['valid_until']:%d/%m/%Y}")]
            client = self.client(budget["client_id"])
            return budget["client_id"], f"{company}: seu orçamento", layout(
                company, client["name"] if client else "", "Seu orçamento", ["Segue o orçamento conversado na clínica."], rows)
        if kind == "receipt":
            sale = self._one("""SELECT client_id, discount_cents, closed_at, status FROM clinic_manager.sales
                WHERE tenant_id = :tenant AND id = :id""", id=target)
            if not sale or sale["status"] != "closed" or not sale["client_id"]:
                return "NOT_CLOSED"
            items = self._all("""SELECT description, quantity, unit_price_cents FROM clinic_manager.sale_items
                WHERE tenant_id = :tenant AND sale_id = :id ORDER BY created_at, id""", id=target)
            payments = self._all("""SELECT method, installments, amount_cents FROM clinic_manager.sale_payments
                WHERE tenant_id = :tenant AND sale_id = :id ORDER BY created_at, id""", id=target)
            rows = [(f"{item['description']} ({item['quantity']}×)", money(item["quantity"] * item["unit_price_cents"]))
                    for item in items]
            if sale["discount_cents"]:
                rows.append(("Desconto", f"- {money(sale['discount_cents'])}"))
            rows += [(METHOD.get(item["method"], item["method"]) + (f" {item['installments']}×" if item["installments"] > 1 else ""),
                      money(item["amount_cents"])) for item in payments]
            client = self.client(sale["client_id"])
            return sale["client_id"], f"{company}: recibo de pagamento", layout(
                company, client["name"] if client else "", "Recibo de pagamento",
                [(f"Pagamento recebido em {sale['closed_at'].astimezone(CLINIC_TZ):%d/%m/%Y}. "
                 "Este recibo não é nota fiscal.")], rows)
        package = self._one("""SELECT package.client_id, package.expires_on, package.sessions_total, procedure.name,
                (SELECT count(*) FROM clinic_manager.appointments item WHERE item.tenant_id = package.tenant_id
                  AND item.package_id = package.id AND item.status IN ('completed', 'no_show', 'scheduled', 'confirmed',
                  'checked_in'))::int AS used
            FROM clinic_manager.packages package JOIN clinic_manager.procedures procedure
              ON procedure.tenant_id = package.tenant_id AND procedure.id = package.procedure_id
            WHERE package.tenant_id = :tenant AND package.id = :id AND package.status = 'active'""", id=target)
        if not package or not package["expires_on"] or package["sessions_total"] <= package["used"]:
            return "NOT_DUE"
        client = self.client(package["client_id"])
        return package["client_id"], f"{company}: seu pacote está perto do vencimento", layout(
            company, client["name"] if client else "", "Seu pacote vence em breve",
            ["Você ainda tem sessões para usar. Fale com a clínica para agendar."],
            [("Pacote", package["name"]), ("Sessões restantes", str(package["sessions_total"] - package["used"])),
             ("Vence em", f"{package['expires_on']:%d/%m/%Y}")])


class ClinicMailWorker:
    """Envia a fila a cada minuto e agenda lembretes e avisos de vencimento de pacote."""

    def __init__(self, database: Database, mailer, *, interval: float = 60.0,
                 clock=lambda: datetime.now(UTC)):
        self.database, self.mailer, self.interval, self.clock = database, mailer, interval, clock
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="clinic-mail", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self, timeout: float = 10) -> None:
        self.stop_event.set()
        self.thread.join(timeout)

    def tenants(self) -> list[UUID]:
        with self.database.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            return [row.tenant_id for row in connection.execute(text("SELECT tenant_id FROM clinic_manager.mail_tenants()"))]

    def schedule(self, tenant_id: UUID) -> int:
        """Lembretes (próximas 24 h) e pacotes que vencem em 7 dias, só para quem autorizou e-mail."""
        added = 0
        with self.database.bot_session(tenant_id, MAIL_CONTEXT) as connection:
            due = connection.execute(text("""
                SELECT item.id, item.starts_at FROM clinic_manager.appointments item
                JOIN clinic_manager.clients client ON client.tenant_id = item.tenant_id AND client.id = item.client_id
                WHERE item.tenant_id = :tenant AND item.kind = 'appointment' AND item.status IN ('scheduled', 'confirmed')
                  AND item.starts_at > now() + interval '2 hours' AND item.starts_at < now() + interval '24 hours'
                  AND client.email_opt_in AND client.email IS NOT NULL LIMIT 200"""), {"tenant": tenant_id}).mappings().all()
            for row in due:
                added += enqueue(connection, tenant_id, "reminder", appointment_ref(dict(row)))
            soon = date.today() + timedelta(days=7)
            packages = connection.execute(text("""
                SELECT package.id FROM clinic_manager.packages package
                JOIN clinic_manager.clients client ON client.tenant_id = package.tenant_id AND client.id = package.client_id
                WHERE package.tenant_id = :tenant AND package.status = 'active' AND package.expires_on IS NOT NULL
                  AND package.expires_on BETWEEN current_date AND :soon AND client.email_opt_in
                  AND client.email IS NOT NULL LIMIT 200"""), {"tenant": tenant_id, "soon": soon}).all()
            for row in packages:
                added += enqueue(connection, tenant_id, "package_expiry", str(row.id))
        return added

    def send(self, tenant_id: UUID, limit: int = 20) -> dict[str, int]:
        counts = {"sent": 0, "skipped": 0, "failed": 0}
        with self.database.bot_session(tenant_id, MAIL_CONTEXT) as connection:
            pending = connection.execute(text("""SELECT id, kind, ref, attempts FROM clinic_manager.email_outbox
                WHERE tenant_id = :tenant AND status = 'pending' ORDER BY id LIMIT :limit"""),
                {"tenant": tenant_id, "limit": limit}).mappings().all()
        for row in pending:
            with self.database.bot_session(tenant_id, MAIL_CONTEXT) as connection:
                builder = Builder(connection, tenant_id)
                built = builder.build(row["kind"], row["ref"])
                recipient = None
                if not isinstance(built, str):
                    client = builder.client(built[0])
                    if not client or not client["active"] or not client["email_opt_in"] or not client["email"]:
                        built = "NO_CONSENT"
                    else:
                        recipient = client["email"]
            if isinstance(built, str):
                self._mark(tenant_id, row["id"], "skipped", built)
                counts["skipped"] += 1
                continue
            delivered = self.mailer.deliver(recipient=recipient, subject=built[1], html=built[2])
            status = "sent" if delivered else ("failed" if row["attempts"] >= 2 else "pending")
            self._mark(tenant_id, row["id"], status, None if delivered else "DELIVERY")
            counts["sent" if delivered else "failed"] += 1
        return counts

    def _mark(self, tenant_id: UUID, outbox_id: int, status: str, error: str | None) -> None:
        with self.database.bot_session(tenant_id, MAIL_CONTEXT) as connection:
            connection.execute(text("""UPDATE clinic_manager.email_outbox SET status = :status, last_error = :error,
                attempts = attempts + 1, sent_at = CASE WHEN :status = 'sent' THEN now() END
                WHERE tenant_id = :tenant AND id = :id"""),
                {"tenant": tenant_id, "id": outbox_id, "status": status, "error": error})

    def tick(self) -> None:
        for tenant in self.tenants():
            self.schedule(tenant)
            result = self.send(tenant)
            if any(result.values()):
                logger.info(json.dumps({"event": "clinic_mail", "tenant": str(tenant), **result}))

    def _loop(self) -> None:
        while not self.stop_event.wait(self.interval):
            try:
                self.tick()
            except Exception:
                logger.exception("Falha no envio de e-mails do Clinic Manager")
