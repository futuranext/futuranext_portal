from datetime import date, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import Connection

from ..repository import Record, Repository
from .agenda_models import (
    DEFAULT_NO_SHOW_LIMIT,
    AgendaSlug,
    Conversation,
    Metrics,
    day_boundary,
    same_day_interval,
)

CatalogKind = Literal["professional", "service", "offering"]
SlotKind = Literal["appointment", "block"]
CATALOG_COLUMNS = {
    "professional": ("agenda_professionals", ("name", "active", "commission_bp", "product_commission_bp")),
    "service": ("agenda_services", ("name", "duration_minutes", "price_cents", "active")),
    "offering": ("agenda_offerings", ("name", "description", "price_cents", "active", "track_stock", "min_stock")),
}
# O saldo só muda por entrada/ajuste do administrador ou pela comanda, nunca pelo formulário do produto.
CATALOG_READONLY = {"professional": (), "service": (), "offering": ("stock_quantity",)}
HOURS_FIELDS = "id, professional_id, weekday, opens_at, closes_at, active"
SLOT_FIELDS = (
    "id, professional_id, service_id, service_price_cents, kind, status, starts_at, ends_at, label, "
    "client_phone, payment_method, payment_fee_bp, commission_bp, product_commission_bp, paid_at, "
    "started_at, wait_until"
)
ITEM_FIELDS = "id, offering_id, quantity, unit_price_cents"
EXTRA_FIELDS = "id, service_id, price_cents"
CONVERSATION_FIELDS = ", ".join(Conversation.model_fields)
CURRENT_TENANT = "tenant_id = :tenant AND tool_slug = :slug"
LIST_LIMIT = 600


class AgendaRepository(Repository):
    def __init__(self, connection: Connection, tenant_id: UUID, slug: AgendaSlug):
        super().__init__(connection)
        self.scope = {"tenant": tenant_id, "slug": slug}

    def catalog(self, kind: CatalogKind) -> list[Record]:
        table, columns = CATALOG_COLUMNS[kind]
        columns = (*columns, *CATALOG_READONLY[kind])
        return self._rows(
            f"SELECT id, {', '.join(columns)} FROM futuranext.{table} "
            f"WHERE {CURRENT_TENANT} ORDER BY name, id",
            **self.scope,
        )

    def save_catalog(
        self, kind: CatalogKind, data: Record, item_id: UUID | None = None
    ) -> Record | None:
        table, columns = CATALOG_COLUMNS[kind]
        returning = f"RETURNING id, {', '.join((*columns, *CATALOG_READONLY[kind]))}"
        if item_id is None:
            bindings = ", ".join(f":{column}" for column in columns)
            return self._one(
                f"INSERT INTO futuranext.{table} (tenant_id, tool_slug, {', '.join(columns)}) "
                f"VALUES (:tenant, :slug, {bindings}) {returning}",
                **self.scope,
                **data,
            )
        assignments = ", ".join(f"{column} = :{column}" for column in columns)
        return self._one(
            f"UPDATE futuranext.{table} SET {assignments} "
            f"WHERE {CURRENT_TENANT} AND id = :id {returning}",
            **self.scope,
            **data,
            id=item_id,
        )

    def delete_catalog(self, kind: Literal["service", "offering"], item_id: UUID) -> bool:
        table, _ = CATALOG_COLUMNS[kind]
        return self._one(
            f"DELETE FROM futuranext.{table} WHERE {CURRENT_TENANT} AND id = :id RETURNING id",
            **self.scope,
            id=item_id,
        ) is not None

    def lock_professional(self, professional: UUID) -> Record | None:
        return self._one(
            f"SELECT id, active, commission_bp, product_commission_bp FROM futuranext.agenda_professionals "
            f"WHERE {CURRENT_TENANT} AND id = :id FOR NO KEY UPDATE",
            **self.scope,
            id=professional,
        )

    def professional(self, professional: UUID) -> Record | None:
        """Leitura sem trava, para quem opera a comanda (o barbeiro não trava o cadastro)."""
        return self._one(
            f"SELECT id, active, commission_bp, product_commission_bp FROM futuranext.agenda_professionals "
            f"WHERE {CURRENT_TENANT} AND id = :id",
            **self.scope,
            id=professional,
        )

    def lock_service(self, service: UUID) -> Record | None:
        return self._one(
            f"SELECT duration_minutes, price_cents, active FROM futuranext.agenda_services "
            f"WHERE {CURRENT_TENANT} AND id = :id FOR SHARE",
            **self.scope,
            id=service,
        )

    def hours(self, hours_id: UUID) -> Record | None:
        return self._one(
            f"SELECT {HOURS_FIELDS} FROM futuranext.agenda_hours "
            f"WHERE {CURRENT_TENANT} AND id = :id",
            **self.scope,
            id=hours_id,
        )

    def save_hours(self, data: Record, hours_id: UUID | None = None) -> Record | None:
        if hours_id is None:
            return self._one(
                f"""INSERT INTO futuranext.agenda_hours (
                    tenant_id, tool_slug, professional_id, weekday, opens_at, closes_at, active
                ) VALUES (
                    :tenant, :slug, :professional_id, :weekday, :opens_at, :closes_at, :active
                ) RETURNING {HOURS_FIELDS}""",
                **self.scope,
                **data,
            )
        return self._one(
            f"""UPDATE futuranext.agenda_hours SET weekday = :weekday,
                opens_at = :opens_at, closes_at = :closes_at, active = :active
            WHERE {CURRENT_TENANT} AND id = :id
            RETURNING {HOURS_FIELDS}""",
            **self.scope,
            **data,
            id=hours_id,
        )

    def inside_hours(self, professional: UUID, start: datetime, finish: datetime) -> bool:
        interval = same_day_interval(start, finish)
        if interval is None:
            return False
        weekday, opens_at, closes_at = interval
        return bool(
            self._scalar(
                f"""SELECT EXISTS (
                SELECT FROM futuranext.agenda_hours WHERE {CURRENT_TENANT}
                    AND professional_id = :professional AND active AND weekday = :weekday
                    AND opens_at <= :opens_at AND closes_at >= :closes_at
            )""",
                **self.scope,
                professional=professional,
                weekday=weekday,
                opens_at=opens_at,
                closes_at=closes_at,
            )
        )

    def future_outside_hours(self, professional: UUID) -> bool:
        return bool(
            self._scalar(
                f"""SELECT EXISTS (
                SELECT FROM (
                    SELECT starts_at AT TIME ZONE 'America/Sao_Paulo' AS starts_local,
                           ends_at AT TIME ZONE 'America/Sao_Paulo' AS ends_local
                    FROM futuranext.agenda_slots
                    WHERE {CURRENT_TENANT} AND professional_id = :professional
                        AND status IN ('scheduled', 'confirmed') AND starts_at > now()
                ) AS slot
                WHERE NOT EXISTS (
                    SELECT FROM futuranext.agenda_hours WHERE {CURRENT_TENANT}
                        AND active AND professional_id = :professional
                        AND slot.starts_local::date = slot.ends_local::date
                        AND weekday = EXTRACT(ISODOW FROM slot.starts_local)::int - 1
                        AND opens_at <= slot.starts_local::time
                        AND closes_at >= slot.ends_local::time
                )
            )""",
                **self.scope,
                professional=professional,
            )
        )

    def conversation(self) -> Conversation:
        current = self._one(
            f"SELECT {CONVERSATION_FIELDS} FROM futuranext.agenda_conversation "
            f"WHERE {CURRENT_TENANT}",
            **self.scope,
        )
        return Conversation.model_validate(current) if current else Conversation()

    def save_conversation(self, data: Conversation) -> Record | None:
        fields = Conversation.model_fields
        bindings = ", ".join(f":{field}" for field in fields)
        assignments = ", ".join(f"{field} = excluded.{field}" for field in fields)
        return self._one(
            f"""INSERT INTO futuranext.agenda_conversation (
                tenant_id, tool_slug, {CONVERSATION_FIELDS}
            ) VALUES (:tenant, :slug, {bindings}) ON CONFLICT (tenant_id, tool_slug)
            DO UPDATE SET {assignments} RETURNING {CONVERSATION_FIELDS}""",
            **self.scope,
            **data.model_dump(),
        )

    def request_result(self, request_id: UUID) -> Record | None:
        return self._one(
            f"SELECT {SLOT_FIELDS}, request_digest FROM futuranext.agenda_slots "
            f"WHERE {CURRENT_TENANT} AND request_id = :id",
            **self.scope,
            id=request_id,
        )

    def insert_slot(self, data: Record) -> Record | None:
        return self._one(
            f"""INSERT INTO futuranext.agenda_slots (
                tenant_id, tool_slug, professional_id, service_id, service_price_cents, kind,
                status, starts_at, ends_at, label, client_phone, request_id, request_digest
            ) VALUES (
                :tenant, :slug, :professional_id, :service_id, :service_price_cents, :kind,
                :status, :starts_at, :ends_at, :label, :client_phone, :request_id, :request_digest
            ) ON CONFLICT (tenant_id, tool_slug, request_id) DO NOTHING
            RETURNING {SLOT_FIELDS}""",
            **self.scope,
            **{"client_phone": None, **data},
        )

    def slot(self, slot_id: UUID, kind: SlotKind) -> Record | None:
        return self._one(
            f"SELECT {SLOT_FIELDS} FROM futuranext.agenda_slots "
            f"WHERE {CURRENT_TENANT} AND id = :id AND kind = :kind",
            **self.scope,
            id=slot_id,
            kind=kind,
        )

    def update_slot(
        self,
        slot_id: UUID,
        status: str,
        starts_at: datetime,
        ends_at: datetime,
    ) -> Record | None:
        return self._one(
            f"""UPDATE futuranext.agenda_slots SET status = :status,
                starts_at = :starts_at, ends_at = :ends_at
            WHERE {CURRENT_TENANT} AND id = :id RETURNING {SLOT_FIELDS}""",
            **self.scope,
            id=slot_id,
            status=status,
            starts_at=starts_at,
            ends_at=ends_at,
        )

    # --- Comanda: pagamento, produtos e estoque -------------------------------------------------

    def lock_slot(self, slot_id: UUID) -> Record | None:
        return self._one(
            f"SELECT {SLOT_FIELDS} FROM futuranext.agenda_slots "
            f"WHERE {CURRENT_TENANT} AND id = :id AND kind = 'appointment' FOR UPDATE",
            **self.scope,
            id=slot_id,
        )

    def items(self, slot_ids: list[UUID]) -> dict[UUID, list[Record]]:
        grouped: dict[UUID, list[Record]] = {slot_id: [] for slot_id in slot_ids}
        if not slot_ids:
            return grouped
        for row in self._rows(
            f"SELECT slot_id, {ITEM_FIELDS} FROM futuranext.agenda_slot_items "
            f"WHERE {CURRENT_TENANT} AND slot_id = ANY(:ids) ORDER BY created_at, id",
            **self.scope,
            ids=list(slot_ids),
        ):
            grouped[row.pop("slot_id")].append(row)
        return grouped

    def extra_services(self, slot_ids: list[UUID]) -> dict[UUID, list[Record]]:
        """Serviços extras lançados na comanda (só o Barber Manager usa)."""
        grouped: dict[UUID, list[Record]] = {slot_id: [] for slot_id in slot_ids}
        if not slot_ids or self.scope["slug"] != "barbearia":
            return grouped
        for row in self._rows(
            f"SELECT slot_id, {EXTRA_FIELDS} FROM futuranext.agenda_slot_services "
            f"WHERE {CURRENT_TENANT} AND slot_id = ANY(:ids) ORDER BY created_at, id",
            **self.scope,
            ids=list(slot_ids),
        ):
            grouped[row.pop("slot_id")].append(row)
        return grouped

    def with_items(self, slot: Record | None) -> Record | None:
        if slot is not None:
            slot = {**slot, "items": self.items([slot["id"]])[slot["id"]],
                    "extra_services": self.extra_services([slot["id"]])[slot["id"]]}
        return slot

    def extra_request(self, request_id: UUID) -> Record | None:
        return self._one(
            f"SELECT slot_id, service_id FROM futuranext.agenda_slot_services "
            f"WHERE {CURRENT_TENANT} AND request_id = :id",
            **self.scope,
            id=request_id,
        )

    def add_extra_service(self, slot_id: UUID, service_id: UUID, price: int, request_id: UUID) -> None:
        self._one(
            """INSERT INTO futuranext.agenda_slot_services (
                tenant_id, tool_slug, slot_id, service_id, price_cents, request_id
            ) VALUES (:tenant, :slug, :slot, :service, :price, :request)
            ON CONFLICT (tenant_id, tool_slug, request_id) DO NOTHING RETURNING id""",
            **self.scope,
            slot=slot_id,
            service=service_id,
            price=price,
            request=request_id,
        )

    def delete_extra_service(self, slot_id: UUID, extra_id: UUID) -> bool:
        return self._one(
            f"DELETE FROM futuranext.agenda_slot_services "
            f"WHERE {CURRENT_TENANT} AND slot_id = :slot AND id = :id RETURNING id",
            **self.scope,
            slot=slot_id,
            id=extra_id,
        ) is not None

    def set_attendance(self, slot_id: UUID, started_at: datetime | None, wait_until: datetime | None,
                       status: str) -> Record | None:
        return self._one(
            f"""UPDATE futuranext.agenda_slots SET started_at = :started, wait_until = :wait, status = :status
            WHERE {CURRENT_TENANT} AND id = :id AND kind = 'appointment' RETURNING {SLOT_FIELDS}""",
            **self.scope,
            id=slot_id,
            started=started_at,
            wait=wait_until,
            status=status,
        )

    def offering_for_sale(self, offering_id: UUID) -> Record | None:
        return self._one(
            f"SELECT id, price_cents, active FROM futuranext.agenda_offerings "
            f"WHERE {CURRENT_TENANT} AND id = :id",
            **self.scope,
            id=offering_id,
        )

    def item_request(self, request_id: UUID) -> Record | None:
        return self._one(
            f"SELECT slot_id, offering_id, quantity FROM futuranext.agenda_slot_items "
            f"WHERE {CURRENT_TENANT} AND request_id = :id",
            **self.scope,
            id=request_id,
        )

    def add_item(self, slot_id: UUID, offering_id: UUID, quantity: int, price: int, request_id: UUID) -> None:
        self._one(
            """INSERT INTO futuranext.agenda_slot_items (
                tenant_id, tool_slug, slot_id, offering_id, quantity, unit_price_cents, request_id
            ) VALUES (:tenant, :slug, :slot, :offering, :quantity, :price, :request)
            ON CONFLICT (tenant_id, tool_slug, request_id) DO NOTHING RETURNING id""",
            **self.scope,
            slot=slot_id,
            offering=offering_id,
            quantity=quantity,
            price=price,
            request=request_id,
        )

    def delete_slot_item(self, slot_id: UUID, item_id: UUID) -> bool:
        return self._one(
            f"DELETE FROM futuranext.agenda_slot_items "
            f"WHERE {CURRENT_TENANT} AND slot_id = :slot AND id = :id RETURNING id",
            **self.scope,
            slot=slot_id,
            id=item_id,
        ) is not None

    def clear_items(self, slot_id: UUID) -> int:
        """Remove os produtos da comanda (o gatilho devolve as quantidades ao estoque) e os serviços
        extras (o gatilho desconta o valor)."""
        if self.scope["slug"] == "barbearia":
            self._rows(
                f"DELETE FROM futuranext.agenda_slot_services WHERE {CURRENT_TENANT} AND slot_id = :slot "
                "RETURNING id",
                **self.scope,
                slot=slot_id,
            )
        return len(self._rows(
            "DELETE FROM futuranext.agenda_slot_items "
            f"WHERE {CURRENT_TENANT} AND slot_id = :slot RETURNING id",
            **self.scope,
            slot=slot_id,
        ))

    def change_stock(self, offering_id: UUID, change: int) -> Record | None:
        table, columns = CATALOG_COLUMNS["offering"]
        return self._one(
            f"UPDATE futuranext.{table} SET stock_quantity = stock_quantity + :change "
            f"WHERE {CURRENT_TENANT} AND id = :id "
            f"RETURNING id, {', '.join((*columns, *CATALOG_READONLY['offering']))}",
            **self.scope,
            id=offering_id,
            change=change,
        )

    def payment_fees(self) -> dict[str, int]:
        rows = self._rows(
            f"SELECT method, fee_bp FROM futuranext.agenda_payment_fees WHERE {CURRENT_TENANT}",
            **self.scope,
        )
        return {row["method"]: row["fee_bp"] for row in rows}

    def save_payment_fees(self, fees: dict[str, int]) -> dict[str, int]:
        for method, fee in fees.items():
            self._one(
                """INSERT INTO futuranext.agenda_payment_fees (tenant_id, tool_slug, method, fee_bp)
                VALUES (:tenant, :slug, :method, :fee) ON CONFLICT (tenant_id, tool_slug, method)
                DO UPDATE SET fee_bp = excluded.fee_bp RETURNING method""",
                **self.scope,
                method=method,
                fee=fee,
            )
        return self.payment_fees()

    def set_payment(self, slot_id: UUID, payment: Record | None) -> Record | None:
        values = payment or dict.fromkeys(("payment_method", "payment_fee_bp", "commission_bp",
                                           "product_commission_bp"))
        return self._one(
            f"""UPDATE futuranext.agenda_slots SET status = 'completed',
                payment_method = :payment_method, payment_fee_bp = :payment_fee_bp,
                commission_bp = :commission_bp, product_commission_bp = :product_commission_bp,
                paid_at = CASE WHEN CAST(:payment_method AS text) IS NULL THEN NULL ELSE now() END
            WHERE {CURRENT_TENANT} AND id = :id RETURNING {SLOT_FIELDS}""",
            **self.scope,
            **values,
            id=slot_id,
        )

    def closing_rows(self, first: date, last: date) -> list[Record]:
        """Atendimentos do período (pelo início) que estão concluídos ou deveriam ter sido fechados."""
        return self._rows(
            """SELECT slot.id, slot.professional_id, slot.status, slot.starts_at, slot.label,
                slot.service_price_cents AS service_cents, slot.payment_method, slot.payment_fee_bp,
                slot.commission_bp, slot.product_commission_bp,
                coalesce(sum(item.quantity * item.unit_price_cents), 0)::bigint AS products_cents
            FROM futuranext.agenda_slots slot
            LEFT JOIN futuranext.agenda_slot_items item ON item.tenant_id = slot.tenant_id
                AND item.tool_slug = slot.tool_slug AND item.slot_id = slot.id
            WHERE slot.tenant_id = :tenant AND slot.tool_slug = :slug AND slot.kind = 'appointment'
                AND slot.starts_at >= :begin AND slot.starts_at < :end
                AND (slot.status = 'completed'
                    OR (slot.status IN ('scheduled', 'confirmed') AND slot.starts_at <= now()))
            GROUP BY slot.id ORDER BY slot.starts_at, slot.id""",
            **self.scope,
            begin=day_boundary(first),
            end=day_boundary(last),
        )

    def occupancy(self, first: date, last: date) -> Record:
        """Ocupação por dia e profissional. O expediente vem das faixas semanais ativas hoje;
        reservado = agendamentos não cancelados (inclui faltas), pelo dia de início."""
        rows = self._rows(
            f"""WITH days AS (
                SELECT day::date AS day FROM generate_series(CAST(:first AS date),
                    CAST(:last AS date) - 1, interval '1 day') AS day
            ), opened AS (
                SELECT days.day, hours.professional_id,
                    sum(extract(epoch FROM hours.closes_at - hours.opens_at) / 60)::int AS open_minutes
                FROM days JOIN futuranext.agenda_hours hours
                    ON hours.weekday = extract(isodow FROM days.day)::int - 1
                WHERE hours.tenant_id = :tenant AND hours.tool_slug = :slug AND hours.active
                GROUP BY 1, 2
            ), used AS (
                SELECT (starts_at AT TIME ZONE 'America/Sao_Paulo')::date AS day, professional_id,
                    coalesce(sum(extract(epoch FROM ends_at - starts_at) / 60) FILTER (
                        WHERE kind = 'appointment' AND status <> 'cancelled'), 0)::int AS booked_minutes,
                    coalesce(sum(extract(epoch FROM ends_at - starts_at) / 60) FILTER (
                        WHERE status = 'blocked'), 0)::int AS blocked_minutes,
                    count(*) FILTER (WHERE kind = 'appointment' AND status <> 'cancelled') AS appointments,
                    count(*) FILTER (WHERE status = 'completed') AS completed,
                    count(*) FILTER (WHERE status = 'no_show') AS no_show,
                    count(*) FILTER (WHERE kind = 'appointment' AND status = 'cancelled') AS cancelled,
                    coalesce(sum(service_price_cents) FILTER (WHERE status = 'completed'), 0)
                        AS completed_amount_cents,
                    coalesce(sum(service_price_cents) FILTER (
                        WHERE status IN ('scheduled', 'confirmed', 'completed')), 0) AS expected_amount_cents
                FROM futuranext.agenda_slots
                WHERE {CURRENT_TENANT} AND starts_at >= :begin AND starts_at < :end
                GROUP BY 1, 2
            )
            SELECT day, professional_id, coalesce(open_minutes, 0) AS open_minutes,
                coalesce(booked_minutes, 0) AS booked_minutes, coalesce(blocked_minutes, 0) AS blocked_minutes,
                coalesce(appointments, 0) AS appointments, coalesce(completed, 0) AS completed,
                coalesce(no_show, 0) AS no_show, coalesce(cancelled, 0) AS cancelled,
                coalesce(completed_amount_cents, 0) AS completed_amount_cents,
                coalesce(expected_amount_cents, 0) AS expected_amount_cents
            FROM opened FULL JOIN used USING (day, professional_id)
            ORDER BY day, professional_id""",
            **self.scope,
            first=first,
            last=last,
            begin=day_boundary(first),
            end=day_boundary(last),
        )
        service_rows = self._rows(
            f"""SELECT (starts_at AT TIME ZONE 'America/Sao_Paulo')::date AS day, professional_id, service_id,
                count(*) AS appointments,
                coalesce(sum(extract(epoch FROM ends_at - starts_at) / 60), 0)::int AS booked_minutes,
                coalesce(sum(service_price_cents) FILTER (WHERE status = 'completed'), 0)
                    AS completed_amount_cents,
                coalesce(sum(service_price_cents) FILTER (
                    WHERE status IN ('scheduled', 'confirmed', 'completed')), 0) AS expected_amount_cents
            FROM futuranext.agenda_slots
            WHERE {CURRENT_TENANT} AND starts_at >= :begin AND starts_at < :end
                AND kind = 'appointment' AND status <> 'cancelled' AND service_id IS NOT NULL
            GROUP BY 1, 2, 3
            ORDER BY 1, 2, 3""",
            **self.scope,
            begin=day_boundary(first),
            end=day_boundary(last),
        )
        # Inclui serviços inativos: o histórico continua com o nome certo.
        services = self._rows(
            f"SELECT id, name, active FROM futuranext.agenda_services WHERE {CURRENT_TENANT} ORDER BY name, id",
            **self.scope,
        )
        return {
            "range_start": first,
            "range_end": last,
            "professionals": self.catalog("professional"),
            "services": services,
            "rows": rows,
            "service_rows": service_rows,
        }

    def snapshot(self, first: date, last: date) -> Record:
        begin, end = day_boundary(first), day_boundary(last)
        window = f"{CURRENT_TENANT} AND starts_at < :end AND ends_at > :begin"
        args = self.scope | {"begin": begin, "end": end}
        slots = self._rows(
            f"""SELECT {SLOT_FIELDS}, count(*) OVER () AS total,
                count(*) FILTER (WHERE status = 'scheduled') OVER () AS scheduled,
                count(*) FILTER (WHERE status = 'confirmed') OVER () AS confirmed,
                count(*) FILTER (WHERE status = 'cancelled' AND kind = 'appointment') OVER ()
                    AS cancelled,
                count(*) FILTER (WHERE status = 'completed') OVER () AS completed,
                count(*) FILTER (WHERE status = 'no_show') OVER () AS no_show,
                count(*) FILTER (WHERE status = 'blocked') OVER () AS blocked,
                coalesce(sum(service_price_cents) FILTER (WHERE status = 'completed') OVER (), 0)
                    AS completed_amount_cents
            FROM futuranext.agenda_slots WHERE {window}
            ORDER BY starts_at, id LIMIT :limit""",
            **args,
            limit=LIST_LIMIT,
        )
        metrics = slots[0] if slots else {}
        items = self.items([slot["id"] for slot in slots])
        extras = self.extra_services([slot["id"] for slot in slots if slot["kind"] == "appointment"])
        slots = [{**slot, "items": items[slot["id"]], "extra_services": extras.get(slot["id"], [])} for slot in slots]
        return {
            "range_start": first,
            "range_end": last,
            "professionals": self.catalog("professional"),
            "services": self.catalog("service"),
            "offerings": self.catalog("offering"),
            "payment_fees": self.payment_fees(),
            "hours": self._rows(
                f"SELECT {HOURS_FIELDS} FROM futuranext.agenda_hours WHERE {CURRENT_TENANT} "
                "ORDER BY weekday, opens_at, id",
                **self.scope,
            ),
            "slots": slots,
            "truncated": metrics.get("total", 0) > LIST_LIMIT,
            "metrics": Metrics.model_validate(metrics),
            "conversation": self.conversation(),
            "blocked_phones": [row["phone"] for row in self._rows(
                f"SELECT phone FROM futuranext.agenda_client_blocks WHERE {CURRENT_TENANT} ORDER BY phone",
                **self.scope,
            )],
            "client_alerts": self.client_alerts(),
        }

    # --- Clientes: telefone, faltas e bloqueio ---------------------------------------------------

    def set_client_phone(self, slot_id: UUID, phone: str | None) -> Record | None:
        return self._one(
            f"""UPDATE futuranext.agenda_slots SET client_phone = :phone
            WHERE {CURRENT_TENANT} AND id = :id AND kind = 'appointment' RETURNING {SLOT_FIELDS}""",
            **self.scope, id=slot_id, phone=phone,
        )

    def no_show_limit(self) -> int:
        row = self._one(
            f"SELECT no_show_limit FROM futuranext.agenda_client_policy WHERE {CURRENT_TENANT}",
            **self.scope,
        )
        return int(row["no_show_limit"]) if row else DEFAULT_NO_SHOW_LIMIT

    def save_no_show_limit(self, limit: int) -> int:
        row = self._one(
            """INSERT INTO futuranext.agenda_client_policy (tenant_id, tool_slug, no_show_limit)
            VALUES (:tenant, :slug, :limit)
            ON CONFLICT (tenant_id, tool_slug) DO UPDATE SET no_show_limit = EXCLUDED.no_show_limit
            RETURNING no_show_limit""",
            **self.scope, limit=limit,
        )
        assert row is not None
        return int(row["no_show_limit"])

    def client_block(self, phone: str) -> Record | None:
        return self._one(
            f"SELECT phone, reason, blocked_at FROM futuranext.agenda_client_blocks "
            f"WHERE {CURRENT_TENANT} AND phone = :phone",
            **self.scope, phone=phone,
        )

    def block_client(self, phone: str, reason: str) -> Record | None:
        return self._one(
            """INSERT INTO futuranext.agenda_client_blocks (tenant_id, tool_slug, phone, reason, blocked_by)
            VALUES (:tenant, :slug, :phone, :reason, futuranext.actor())
            ON CONFLICT (tenant_id, tool_slug, phone) DO UPDATE SET reason = EXCLUDED.reason
            RETURNING phone, reason, blocked_at""",
            **self.scope, phone=phone, reason=reason,
        )

    def unblock_client(self, phone: str) -> bool:
        return self._one(
            f"DELETE FROM futuranext.agenda_client_blocks WHERE {CURRENT_TENANT} AND phone = :phone "
            "RETURNING phone",
            **self.scope, phone=phone,
        ) is not None

    def client_alerts(self, limit: int | None = None) -> int:
        """Clientes não bloqueados que chegaram ao limite de faltas."""
        row = self._one(
            f"""SELECT count(*) AS total FROM (
                SELECT client_phone FROM futuranext.agenda_slots
                WHERE {CURRENT_TENANT} AND kind = 'appointment' AND status = 'no_show'
                    AND client_phone IS NOT NULL
                GROUP BY client_phone HAVING count(*) >= :limit
            ) over_limit
            WHERE NOT EXISTS (SELECT 1 FROM futuranext.agenda_client_blocks block
                WHERE block.tenant_id = :tenant AND block.tool_slug = :slug
                    AND block.phone = over_limit.client_phone)""",
            **self.scope, limit=limit or self.no_show_limit(),
        )
        return int(row["total"]) if row else 0

    def clients(self, limit: int, rows: int) -> list[Record]:
        """Um registro por telefone: atendimentos, faltas e bloqueio. Primeiro quem passou do limite."""
        return self._rows(
            f"""WITH stats AS (
                SELECT client_phone AS phone, count(*) AS appointments,
                    count(*) FILTER (WHERE status = 'completed') AS completed,
                    count(*) FILTER (WHERE status = 'no_show') AS no_show,
                    count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
                    max(starts_at) AS last_at,
                    (array_agg(label ORDER BY starts_at DESC))[1] AS name
                FROM futuranext.agenda_slots
                WHERE {CURRENT_TENANT} AND kind = 'appointment' AND client_phone IS NOT NULL
                GROUP BY client_phone
            ), blocks AS (
                SELECT phone, reason, blocked_at FROM futuranext.agenda_client_blocks WHERE {CURRENT_TENANT}
            )
            SELECT coalesce(stats.phone, blocks.phone) AS phone, stats.name,
                coalesce(stats.appointments, 0) AS appointments, coalesce(stats.completed, 0) AS completed,
                coalesce(stats.no_show, 0) AS no_show, coalesce(stats.cancelled, 0) AS cancelled,
                stats.last_at, blocks.phone IS NOT NULL AS blocked, coalesce(blocks.reason, '') AS reason,
                blocks.blocked_at,
                blocks.phone IS NULL AND coalesce(stats.no_show, 0) >= :limit AS over_limit
            FROM stats FULL JOIN blocks ON blocks.phone = stats.phone
            ORDER BY over_limit DESC, blocked DESC, no_show DESC, last_at DESC NULLS LAST, phone
            LIMIT :rows""",
            **self.scope, limit=limit, rows=rows,
        )
