"""Acesso ao banco no contexto do bot (Database.bot_session): fila, conversas e agenda."""

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection

from ...repository import Record, Repository
from ..agenda_models import Conversation
from ..agenda_repository import AgendaRepository
from ..barber_queue import QueueRepository

TOOL = "barbearia"
SCOPE = "tenant_id = :tenant AND tool_slug = :tool"
LEASE = "5 minutes"
CLAIM_LIMIT = 20
CONTACT_FIELDS = (
    "phone, name, mode, mode_reason, mode_changed_at, state, turns, last_inbound_at, "
    "last_outbound_at, created_at, updated_at"
)


class BotStore(Repository):
    def __init__(self, connection: Connection, tenant_id: UUID, tool: str = TOOL):
        super().__init__(connection)
        self.tenant_id = tenant_id
        self.tool = tool
        self.scope = {"tenant": tenant_id, "tool": tool}

    @property
    def agenda(self) -> AgendaRepository:
        return AgendaRepository(self.connection, self.tenant_id, self.tool)

    @property
    def queue(self) -> QueueRepository:
        return QueueRepository(self.connection, self.tenant_id, self.tool)

    def queue_decline(self, entry_id: UUID, professional_id: str, starts_at: str) -> None:
        """O cliente recusou o horário oferecido: volta a aguardar, sem receber esse horário de novo."""
        entry = self.queue.entry(entry_id, lock=True)
        if entry is None or entry["status"] not in ("aguardando", "oferecido"):
            return
        declined = [*(entry["declined"] or []), {"barbeiro": professional_id, "inicio": starts_at}][-20:]
        self.queue.update(entry_id, status="aguardando", offer=None, declined=declined)

    # --- Fila -------------------------------------------------------------------------------

    def claim(self, contact: str | None) -> list[Record]:
        """Reserva (lease) os eventos pendentes de um cliente. Vazio se outro processo já está nele."""
        self._scalar("SELECT pg_advisory_xact_lock(hashtextextended(:name, 7019))",
                     name=f"bot:{self.tenant_id}:{contact or '-'}")
        leased = self._scalar(
            f"""SELECT EXISTS (SELECT FROM futuranext.bot_inbound_events WHERE {SCOPE}
                AND contact IS NOT DISTINCT FROM :contact AND processed_at IS NULL
                AND locked_until > now())""",
            **self.scope, contact=contact,
        )
        if leased:
            return []
        rows = self._rows(
            f"""UPDATE futuranext.bot_inbound_events SET locked_until = now() + interval '{LEASE}',
                attempts = attempts + 1
            WHERE id IN (
                SELECT id FROM futuranext.bot_inbound_events WHERE {SCOPE}
                    AND contact IS NOT DISTINCT FROM :contact AND processed_at IS NULL
                ORDER BY id LIMIT :limit FOR UPDATE SKIP LOCKED
            ) RETURNING id, event_id, event_type, payload, attempts, received_at""",
            **self.scope, contact=contact, limit=CLAIM_LIMIT,
        )
        return sorted(rows, key=lambda row: row["id"])

    def finish(self, ids: list[int], error: str | None = None) -> None:
        if ids:
            self._rows(
                f"""UPDATE futuranext.bot_inbound_events SET processed_at = now(), locked_until = NULL,
                    last_error = :error WHERE {SCOPE} AND id = ANY(:ids) RETURNING id""",
                **self.scope, ids=ids, error=error[:120] if error else None,
            )

    def retry_later(self, ids: list[int], error: str, seconds: int) -> None:
        if ids:
            self._rows(
                f"""UPDATE futuranext.bot_inbound_events
                SET locked_until = now() + make_interval(secs => :seconds), last_error = :error
                WHERE {SCOPE} AND id = ANY(:ids) RETURNING id""",
                **self.scope, ids=ids, error=error[:120], seconds=seconds,
            )

    # --- Empresa e canal ----------------------------------------------------------------------

    def profile(self) -> Record | None:
        value = self._scalar("SELECT futuranext.bot_profile(:tenant, :tool)", **self.scope)
        return value if isinstance(value, dict) else None

    def channel(self) -> Record | None:
        return self._one(f"SELECT instance_id, api_key FROM futuranext.bot_channels WHERE {SCOPE}",
                         **self.scope)

    def enabled(self) -> bool:
        value = self._scalar(f"SELECT enabled FROM futuranext.bot_preferences WHERE {SCOPE}",
                             **self.scope)
        return value is None or bool(value)

    def replies_today(self) -> int:
        return int(self._scalar(
            f"""SELECT count(*) FROM futuranext.bot_messages WHERE {SCOPE} AND author = 'bot'
                AND created_at >= date_trunc('day', now() AT TIME ZONE 'America/Sao_Paulo')
                    AT TIME ZONE 'America/Sao_Paulo'""",
            **self.scope,
        ) or 0)

    # --- Contatos e mensagens -----------------------------------------------------------------

    def contact(self, phone: str) -> Record:
        """Cria o contato na primeira mensagem e trava a linha até o fim da transação."""
        self._rows(
            """INSERT INTO futuranext.bot_contacts (tenant_id, tool_slug, phone)
            VALUES (:tenant, :tool, :phone) ON CONFLICT DO NOTHING RETURNING phone""",
            **self.scope, phone=phone,
        )
        row = self._one(
            f"SELECT {CONTACT_FIELDS} FROM futuranext.bot_contacts WHERE {SCOPE} AND phone = :phone "
            "FOR UPDATE",
            **self.scope, phone=phone,
        )
        assert row is not None
        return row

    def update_contact(self, phone: str, **fields: Any) -> None:
        allowed = {"name", "mode", "mode_reason", "mode_changed_at", "state", "turns",
                   "last_inbound_at", "last_outbound_at"}
        if not fields or not set(fields) <= allowed:
            raise ValueError("Campos de contato inválidos.")
        values = {key: json.dumps(value) if key == "state" else value for key, value in fields.items()}
        assignments = ", ".join(
            f"{key} = CAST(:{key} AS jsonb)" if key == "state" else f"{key} = :{key}" for key in fields
        )
        self._rows(
            f"""UPDATE futuranext.bot_contacts SET {assignments}, updated_at = now()
            WHERE {SCOPE} AND phone = :phone RETURNING phone""",
            **self.scope, phone=phone, **values,
        )

    def add_message(self, phone: str, author: str, body: str, event_id: str | None = None) -> bool:
        return bool(self._rows(
            """INSERT INTO futuranext.bot_messages (tenant_id, tool_slug, phone, author, body, event_id)
            VALUES (:tenant, :tool, :phone, :author, :body, :event_id)
            ON CONFLICT (tenant_id, tool_slug, event_id) DO NOTHING RETURNING id""",
            **self.scope, phone=phone, author=author, body=body[:4096], event_id=event_id,
        ))

    def history(self, phone: str, limit: int = 20) -> list[Record]:
        rows = self._rows(
            f"""SELECT author, body, created_at FROM futuranext.bot_messages
            WHERE {SCOPE} AND phone = :phone ORDER BY id DESC LIMIT :limit""",
            **self.scope, phone=phone, limit=limit,
        )
        return rows[::-1]

    def inbound_since(self, phone: str, since: datetime) -> int:
        return int(self._scalar(
            f"""SELECT count(*) FROM futuranext.bot_messages WHERE {SCOPE} AND phone = :phone
                AND author = 'cliente' AND created_at >= :since""",
            **self.scope, phone=phone, since=since,
        ) or 0)

    # --- Agenda ---------------------------------------------------------------------------------

    def catalog(self) -> Record:
        agenda = self.agenda
        active = f"{SCOPE} AND active"
        return {
            "services": self._rows(
                f"SELECT id, name, duration_minutes, price_cents FROM futuranext.agenda_services "
                f"WHERE {active} ORDER BY name, id", **self.scope),
            "offerings": self._rows(
                f"SELECT id, name, description, price_cents FROM futuranext.agenda_offerings "
                f"WHERE {active} ORDER BY name, id", **self.scope),
            "professionals": self._rows(
                f"SELECT id, name FROM futuranext.agenda_professionals WHERE {active} "
                "ORDER BY name, id", **self.scope),
            "hours": self._rows(
                """SELECT hours.professional_id, hours.weekday, hours.opens_at, hours.closes_at
                FROM futuranext.agenda_hours hours
                JOIN futuranext.agenda_professionals professional ON professional.id = hours.professional_id
                    AND professional.active
                WHERE hours.tenant_id = :tenant AND hours.tool_slug = :tool AND hours.active
                ORDER BY hours.weekday, hours.opens_at""", **self.scope),
            "rules": agenda.conversation(),
        }

    def busy(self, begin: datetime, end: datetime) -> list[Record]:
        return self._rows(
            f"""SELECT id, professional_id, starts_at, ends_at FROM futuranext.agenda_slots
            WHERE {SCOPE} AND status IN ('scheduled', 'confirmed', 'blocked')
                AND starts_at < :end AND ends_at > :begin""",
            **self.scope, begin=begin, end=end,
        )

    def bookings(self, phone: str) -> list[Record]:
        """Agendamentos futuros ativos feitos pelo bot para este telefone, agrupados."""
        rows = self._rows(
            """SELECT booking.booking_id, booking.position, slot.id AS slot_id, slot.status,
                slot.starts_at, slot.ends_at, slot.service_id, slot.service_price_cents,
                slot.professional_id, professional.name AS professional,
                service.name AS service
            FROM futuranext.bot_bookings booking
            JOIN futuranext.agenda_slots slot ON slot.id = booking.slot_id
            JOIN futuranext.agenda_professionals professional ON professional.id = slot.professional_id
            JOIN futuranext.agenda_services service ON service.id = slot.service_id
            WHERE booking.tenant_id = :tenant AND booking.tool_slug = :tool AND booking.phone = :phone
                AND slot.status IN ('scheduled', 'confirmed') AND slot.ends_at > now()
            ORDER BY slot.starts_at, booking.position""",
            **self.scope, phone=phone,
        )
        groups: dict[UUID, list[Record]] = {}
        for row in rows:
            groups.setdefault(row["booking_id"], []).append(row)
        return [{"booking_id": key, "slots": value} for key, value in groups.items()]

    def link_booking(self, slot_id: UUID, phone: str, booking_id: UUID, position: int) -> None:
        self._rows(
            """INSERT INTO futuranext.bot_bookings (slot_id, tenant_id, tool_slug, phone, booking_id, position)
            VALUES (:slot, :tenant, :tool, :phone, :booking, :position)
            ON CONFLICT (slot_id) DO NOTHING RETURNING slot_id""",
            **self.scope, slot=slot_id, phone=phone, booking=booking_id, position=position,
        )

    def rules(self) -> Conversation:
        return self.agenda.conversation()

    # --- Mensagens automáticas (lembrete e resgate) ---------------------------------------------

    def due_reminders(self, lead_minutes: int) -> list[Record]:
        """Agendamentos do bot que começam dentro da antecedência do lembrete e ainda sem lembrete.

        Não lembra agendamentos feitos já dentro da janela (o cliente acabou de marcar) nem os que
        começam em menos de 10 minutos (worker parado, por exemplo).
        """
        return self._rows(
            """SELECT booking.booking_id, booking.phone, contact.name AS customer,
                min(slot.starts_at) AS starts_at, max(slot.ends_at) AS ends_at,
                min(professional.name) AS professional,
                string_agg(service.name, ', ' ORDER BY booking.position) AS services,
                sum(slot.service_price_cents) AS amount_cents
            FROM futuranext.bot_bookings booking
            JOIN futuranext.agenda_slots slot ON slot.id = booking.slot_id
            JOIN futuranext.agenda_professionals professional ON professional.id = slot.professional_id
            JOIN futuranext.agenda_services service ON service.id = slot.service_id
            JOIN futuranext.bot_contacts contact ON contact.tenant_id = booking.tenant_id
                AND contact.tool_slug = booking.tool_slug AND contact.phone = booking.phone
            WHERE booking.tenant_id = :tenant AND booking.tool_slug = :tool
                AND slot.status IN ('scheduled', 'confirmed')
                AND slot.starts_at BETWEEN now() + interval '10 minutes'
                    AND now() + make_interval(mins => :lead)
                AND NOT EXISTS (SELECT FROM futuranext.bot_notifications sent
                    WHERE sent.tenant_id = booking.tenant_id AND sent.tool_slug = booking.tool_slug
                        AND sent.kind = 'lembrete' AND sent.ref = booking.booking_id::text)
            GROUP BY booking.booking_id, booking.phone, contact.name
            HAVING min(booking.created_at) < min(slot.starts_at) - make_interval(mins => :lead)
            ORDER BY min(slot.starts_at) LIMIT 50""",
            **self.scope, lead=lead_minutes,
        )

    def abandoned(self, after_minutes: int) -> list[Record]:
        """Clientes com agendamento preparado e não confirmado, em silêncio há `after_minutes`.

        Só conversas com o assistente e com a última mensagem do cliente há menos de 20 horas
        (dentro da janela de 24 h do WhatsApp). Uma tentativa por agendamento preparado.
        """
        return self._rows(
            """SELECT contact.phone, contact.name, contact.state
            FROM futuranext.bot_contacts contact
            WHERE contact.tenant_id = :tenant AND contact.tool_slug = :tool AND contact.mode = 'bot'
                AND contact.state -> 'pendente' ->> 'tipo' = 'agendar'
                AND NOT (contact.state -> 'pendente') ? 'lista_espera'
                AND contact.last_inbound_at < now() - make_interval(mins => :after)
                AND contact.last_inbound_at > now() - interval '20 hours'
                AND NOT EXISTS (SELECT FROM futuranext.bot_notifications sent
                    WHERE sent.tenant_id = contact.tenant_id AND sent.tool_slug = contact.tool_slug
                        AND sent.kind = 'resgate' AND sent.ref = contact.state -> 'pendente' ->> 'id')
            ORDER BY contact.last_inbound_at LIMIT 50""",
            **self.scope, after=after_minutes,
        )

    def stalled(self, after_minutes: int) -> list[Record]:
        """Conversas em que a última mensagem é do assistente, há `after_minutes`, sem resposta.

        Fica de fora: conversa com a equipe, agendamento já preparado (esse tem o resgate próprio),
        mensagem automática (lembrete, resgate ou retomada: no máximo uma chamada por pausa),
        cliente que agendou na última mensagem dele e conversa fora da janela de 24 h do WhatsApp.
        Quem decide se a mensagem do assistente é uma pergunta é o motor.
        """
        return self._rows(
            """SELECT contact.phone, contact.name, last.id AS message_id, last.body
            FROM futuranext.bot_contacts contact
            CROSS JOIN LATERAL (SELECT message.id, message.author, message.body, message.event_id,
                    message.created_at
                FROM futuranext.bot_messages message
                WHERE message.tenant_id = contact.tenant_id AND message.tool_slug = contact.tool_slug
                    AND message.phone = contact.phone
                ORDER BY message.id DESC LIMIT 1) last
            WHERE contact.tenant_id = :tenant AND contact.tool_slug = :tool AND contact.mode = 'bot'
                AND contact.state -> 'pendente' IS NULL
                AND contact.last_inbound_at > now() - interval '20 hours'
                AND last.author = 'bot'
                AND last.created_at < now() - make_interval(mins => :after)
                AND last.created_at > contact.last_inbound_at
                AND coalesce(last.event_id, '') !~ '^(lembrete|resgate|lista_espera):'
                AND NOT EXISTS (SELECT FROM futuranext.bot_bookings booking
                    WHERE booking.tenant_id = contact.tenant_id AND booking.tool_slug = contact.tool_slug
                        AND booking.phone = contact.phone AND booking.created_at >= contact.last_inbound_at)
                AND NOT EXISTS (SELECT FROM futuranext.bot_notifications sent
                    WHERE sent.tenant_id = contact.tenant_id AND sent.tool_slug = contact.tool_slug
                        AND sent.kind = 'resgate' AND sent.ref = 'conversa:' || last.id)
            ORDER BY last.created_at LIMIT 50""",
            **self.scope, after=after_minutes,
        )

    def claim_notification(self, phone: str, kind: str, ref: str) -> bool:
        """Registra o envio antes de enviar: se já existe, não envia de novo (no máximo uma vez)."""
        return bool(self._rows(
            """INSERT INTO futuranext.bot_notifications (tenant_id, tool_slug, phone, kind, ref)
            VALUES (:tenant, :tool, :phone, :kind, :ref)
            ON CONFLICT (tenant_id, tool_slug, kind, ref) DO NOTHING RETURNING id""",
            **self.scope, phone=phone, kind=kind, ref=ref,
        ))

    def finish_notification(self, kind: str, ref: str, status: str, detail: str | None = None) -> None:
        self._rows(
            f"""UPDATE futuranext.bot_notifications SET status = :status, detail = :detail
            WHERE {SCOPE} AND kind = :kind AND ref = :ref RETURNING id""",
            **self.scope, kind=kind, ref=ref, status=status, detail=detail[:120] if detail else None,
        )
