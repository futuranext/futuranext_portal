"""Acesso ao schema `clinic_manager`. Toda consulta é filtrada pela empresa e pela RLS."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

Record = dict[str, Any]

# Colunas editáveis por cadastro (a mesma lista dos GRANT UPDATE da migração 0024).
CATALOG = {
    "units": ("name", "address", "phone", "active"),
    "rooms": ("unit_id", "name", "active"),
    "equipment": ("unit_id", "name", "next_maintenance", "active"),
    "professionals": ("name", "specialty", "council_registration", "phone", "email", "commission_bp", "active",
                      "user_id"),
    "procedures": ("name", "category", "description", "duration_minutes", "price_cents", "needs_room",
                   "equipment_id", "recommended_sessions", "session_interval_days", "requires_anamnesis",
                   "preparation", "aftercare", "online_booking", "active"),
}
CLIENT_FIELDS = ("full_name", "social_name", "phone", "email", "birth_date", "cpf", "gender", "address",
                 "referral_source", "notes", "whatsapp_opt_in", "email_opt_in", "active")
SETTINGS_FIELDS = ("minimum_notice_minutes", "booking_horizon_days", "cancellation_notice_minutes",
                   "slot_step_minutes")
APPOINTMENT_FIELDS = ("id, kind, status, unit_id, professional_id, procedure_id, client_id, room_id, equipment_id, "
                      "starts_at, ends_at, price_cents, label, notes, source, fit_in, cancel_reason, package_id, group_id, "
                      "created_at")
CONTACT_FIELDS = ("address", "maps_url", "phone", "instagram", "website", "email", "directions")
DEFAULT_SETTINGS = {"minimum_notice_minutes": 60, "booking_horizon_days": 90,
                    "cancellation_notice_minutes": 1440, "slot_step_minutes": 15}
LIST_LIMIT = 1000


class ClinicRepository:
    def __init__(self, connection: Connection, tenant_id: UUID, actor_id: UUID | None):
        self.connection = connection
        self.tenant = tenant_id
        self.actor = actor_id

    def _all(self, query: str, **params: Any) -> list[Record]:
        return [dict(row) for row in self.connection.execute(text(query), {"tenant": self.tenant, **params}).mappings()]

    def _one(self, query: str, **params: Any) -> Record | None:
        row = self.connection.execute(text(query), {"tenant": self.tenant, **params}).mappings().one_or_none()
        return dict(row) if row else None

    # --- Configurações -------------------------------------------------------------------------

    def settings(self) -> Record:
        row = self._one(f"SELECT {', '.join(SETTINGS_FIELDS)} FROM clinic_manager.settings WHERE tenant_id = :tenant")
        return row or dict(DEFAULT_SETTINGS)

    def save_settings(self, values: Record) -> Record:
        columns = ", ".join(SETTINGS_FIELDS)
        updates = ", ".join(f"{name} = EXCLUDED.{name}" for name in SETTINGS_FIELDS)
        return self._one(f"""
            INSERT INTO clinic_manager.settings (tenant_id, {columns})
            VALUES (:tenant, {', '.join(':' + name for name in SETTINGS_FIELDS)})
            ON CONFLICT (tenant_id) DO UPDATE SET {updates}, updated_at = now()
            RETURNING {columns}
        """, **values)

    def contact(self) -> Record:
        """Endereço, Google Maps, telefone, Instagram… da clínica (dados da empresa, não de clientes)."""
        row = self._one(f"SELECT {', '.join(CONTACT_FIELDS)} FROM clinic_manager.settings WHERE tenant_id = :tenant")
        return row or dict.fromkeys(CONTACT_FIELDS, "")

    def save_contact(self, values: Record) -> Record:
        columns = ", ".join(CONTACT_FIELDS)
        updates = ", ".join(f"{name} = EXCLUDED.{name}" for name in CONTACT_FIELDS)
        return self._one(f"""
            INSERT INTO clinic_manager.settings (tenant_id, {columns})
            VALUES (:tenant, {', '.join(':' + name for name in CONTACT_FIELDS)})
            ON CONFLICT (tenant_id) DO UPDATE SET {updates}, updated_at = now()
            RETURNING {columns}
        """, **values)

    # --- Cadastros -----------------------------------------------------------------------------

    def catalog(self, table: str) -> list[Record]:
        fields = ", ".join(("id", *CATALOG[table]))
        return self._all(f"SELECT {fields} FROM clinic_manager.{table} WHERE tenant_id = :tenant "
                         f"ORDER BY active DESC, lower(name), id LIMIT {LIST_LIMIT}")

    def catalog_item(self, table: str, item_id: UUID) -> Record | None:
        fields = ", ".join(("id", *CATALOG[table]))
        return self._one(f"SELECT {fields} FROM clinic_manager.{table} WHERE tenant_id = :tenant AND id = :id",
                         id=item_id)

    def create(self, table: str, values: Record) -> Record:
        names = [name for name in CATALOG[table] if name in values]
        fields = ", ".join(("id", *CATALOG[table]))
        return self._one(f"""
            INSERT INTO clinic_manager.{table} (tenant_id, {', '.join(names)})
            VALUES (:tenant, {', '.join(':' + name for name in names)}) RETURNING {fields}
        """, **{name: values[name] for name in names})

    def update(self, table: str, item_id: UUID, values: Record) -> Record | None:
        names = [name for name in CATALOG[table] if name in values]
        fields = ", ".join(("id", *CATALOG[table]))
        return self._one(f"""
            UPDATE clinic_manager.{table} SET {', '.join(f'{name} = :{name}' for name in names)}
            WHERE tenant_id = :tenant AND id = :id RETURNING {fields}
        """, id=item_id, **{name: values[name] for name in names})

    def links(self) -> list[Record]:
        return self._all("SELECT procedure_id, professional_id FROM clinic_manager.procedure_professionals "
                         "WHERE tenant_id = :tenant")

    def set_links(self, *, procedure_id: UUID | None = None, professional_id: UUID | None = None,
                  others: list[UUID]) -> None:
        """Substitui os vínculos de um procedimento (ou de um profissional)."""
        mine, theirs = ("procedure_id", "professional_id") if procedure_id else ("professional_id", "procedure_id")
        owner = procedure_id or professional_id
        self.connection.execute(text(f"""
            DELETE FROM clinic_manager.procedure_professionals
            WHERE tenant_id = :tenant AND {mine} = :owner AND NOT ({theirs} = ANY(CAST(:others AS uuid[])))
        """), {"tenant": self.tenant, "owner": owner, "others": [str(item) for item in others]})
        if others:
            self.connection.execute(text(f"""
                INSERT INTO clinic_manager.procedure_professionals (tenant_id, {mine}, {theirs})
                SELECT :tenant, :owner, other FROM unnest(CAST(:others AS uuid[])) AS other
                ON CONFLICT DO NOTHING
            """), {"tenant": self.tenant, "owner": owner, "others": [str(item) for item in others]})

    def performs(self, procedure_id: UUID, professional_id: UUID) -> bool:
        return self._one("""
            SELECT 1 AS ok FROM clinic_manager.procedure_professionals
            WHERE tenant_id = :tenant AND procedure_id = :procedure AND professional_id = :professional
        """, procedure=procedure_id, professional=professional_id) is not None

    def hours(self, professional_id: UUID | None = None) -> list[Record]:
        extra = "AND professional_id = :professional" if professional_id else ""
        return self._all(f"""
            SELECT id, professional_id, unit_id, weekday, opens_at, closes_at, active FROM clinic_manager.hours
            WHERE tenant_id = :tenant {extra} ORDER BY professional_id, weekday, opens_at
        """, professional=professional_id)

    def create_hours(self, values: Record) -> Record:
        return self._one("""
            INSERT INTO clinic_manager.hours (tenant_id, professional_id, unit_id, weekday, opens_at, closes_at, active)
            VALUES (:tenant, :professional_id, :unit_id, :weekday, :opens_at, :closes_at, :active)
            RETURNING id, professional_id, unit_id, weekday, opens_at, closes_at, active
        """, **values)

    def update_hours(self, hours_id: UUID, values: Record) -> Record | None:
        return self._one("""
            UPDATE clinic_manager.hours SET unit_id = :unit_id, weekday = :weekday, opens_at = :opens_at,
                closes_at = :closes_at, active = :active
            WHERE tenant_id = :tenant AND id = :id AND professional_id = :professional_id
            RETURNING id, professional_id, unit_id, weekday, opens_at, closes_at, active
        """, id=hours_id, **values)

    # --- Clientes ------------------------------------------------------------------------------

    def clients(self, search: str = "", limit: int | None = 200, procedure_id: UUID | None = None,
                with_package: bool = False) -> list[Record]:
        """Busca de clientes. `procedure_id`: fez/agendou o procedimento ou tem pacote dele; `with_package`: só quem
        tem pacote ativo com sessões livres (do procedimento, se escolhido). `total` = quantos atendem ao filtro."""
        digits = "".join(char for char in search if char.isdigit())
        return self._all(f"""
            SELECT client.id, {', '.join('client.' + name for name in CLIENT_FIELDS)}, client.created_at,
                   stats.last_visit, stats.next_visit, coalesce(stats.visits, 0) AS visits,
                   coalesce(stats.no_shows, 0) AS no_shows, pkg.packages, pkg.package_sessions,
                   count(*) OVER () AS total
            FROM clinic_manager.clients client
            LEFT JOIN LATERAL (
                SELECT count(*)::int AS packages, coalesce(sum(live.free_sessions), 0)::int AS package_sessions
                FROM (
                    SELECT package.sessions_total
                           - (SELECT count(*) FROM clinic_manager.appointments booked
                              WHERE booked.tenant_id = package.tenant_id AND booked.package_id = package.id
                                AND booked.status IN ('completed', 'no_show', 'scheduled', 'confirmed', 'checked_in'))
                           - coalesce((SELECT sum(used.quantity) FROM clinic_manager.sale_items used
                              JOIN clinic_manager.sales sale ON sale.tenant_id = used.tenant_id AND sale.id = used.sale_id
                              WHERE used.tenant_id = package.tenant_id AND used.session_package_id = package.id
                                AND sale.status <> 'cancelled'), 0) AS free_sessions
                    FROM clinic_manager.packages package
                    WHERE package.tenant_id = client.tenant_id AND package.client_id = client.id
                      AND package.status = 'active'
                      AND (package.expires_on IS NULL
                           OR package.expires_on >= (now() AT TIME ZONE 'America/Sao_Paulo')::date)
                      AND (CAST(:procedure AS uuid) IS NULL OR package.procedure_id = CAST(:procedure AS uuid))
                ) live
                WHERE live.free_sessions > 0
            ) pkg ON true
            LEFT JOIN LATERAL (
                SELECT max(starts_at) FILTER (WHERE status = 'completed') AS last_visit,
                       min(starts_at) FILTER (WHERE status IN ('scheduled', 'confirmed') AND starts_at >= now())
                           AS next_visit,
                       count(*) FILTER (WHERE status = 'completed') AS visits,
                       count(*) FILTER (WHERE status = 'no_show') AS no_shows
                FROM clinic_manager.appointments
                WHERE tenant_id = client.tenant_id AND client_id = client.id AND kind = 'appointment'
            ) stats ON true
            WHERE client.tenant_id = :tenant
              AND (:search = '' OR lower(client.full_name) LIKE '%' || lower(:search) || '%'
                   OR lower(client.social_name) LIKE '%' || lower(:search) || '%'
                   OR (:digits <> '' AND (client.phone LIKE '%' || :digits || '%' OR client.cpf = :digits)))
              AND (NOT :with_package OR pkg.packages > 0)
              AND (CAST(:procedure AS uuid) IS NULL OR EXISTS (
                       SELECT 1 FROM clinic_manager.appointments done
                       WHERE done.tenant_id = client.tenant_id AND done.client_id = client.id
                         AND done.procedure_id = CAST(:procedure AS uuid) AND done.status <> 'cancelled')
                   OR EXISTS (
                       SELECT 1 FROM clinic_manager.packages owned
                       WHERE owned.tenant_id = client.tenant_id AND owned.client_id = client.id
                         AND owned.procedure_id = CAST(:procedure AS uuid)))
            ORDER BY client.active DESC, lower(client.full_name), client.id
            {f"LIMIT {int(limit)}" if limit else ""}
        """, search=search.strip(), digits=digits if len(digits) >= 4 else "", procedure=procedure_id,
            with_package=with_package)

    def client(self, client_id: UUID) -> Record | None:
        return self._one(f"""
            SELECT id, {', '.join(CLIENT_FIELDS)}, consent_at, created_at FROM clinic_manager.clients
            WHERE tenant_id = :tenant AND id = :id
        """, id=client_id)

    def create_client(self, values: Record) -> Record:
        names = ", ".join(CLIENT_FIELDS)
        return self._one(f"""
            INSERT INTO clinic_manager.clients (tenant_id, {names}, consent_at)
            VALUES (:tenant, {', '.join(':' + name for name in CLIENT_FIELDS)},
                    CASE WHEN :whatsapp_opt_in OR :email_opt_in THEN now() END)
            RETURNING id, {names}, consent_at, created_at
        """, **values)

    def update_client(self, client_id: UUID, values: Record) -> Record | None:
        sets = ", ".join(f"{name} = :{name}" for name in CLIENT_FIELDS)
        return self._one(f"""
            UPDATE clinic_manager.clients SET {sets}, updated_at = now(),
                consent_at = CASE WHEN :whatsapp_opt_in OR :email_opt_in THEN coalesce(consent_at, now()) END
            WHERE tenant_id = :tenant AND id = :id
            RETURNING id, {', '.join(CLIENT_FIELDS)}, consent_at, created_at
        """, id=client_id, **values)

    def client_history(self, client_id: UUID) -> list[Record]:
        return self._all(f"""
            SELECT {APPOINTMENT_FIELDS} FROM clinic_manager.appointments
            WHERE tenant_id = :tenant AND client_id = :client ORDER BY starts_at DESC LIMIT 200
        """, client=client_id)

    # --- Agenda --------------------------------------------------------------------------------

    def appointments(self, start: datetime, end: datetime) -> list[Record]:
        fields = ", ".join(f"item.{name.strip()}" for name in APPOINTMENT_FIELDS.split(","))
        return self._all(f"""
            SELECT {fields}, client.full_name AS client_name, client.phone AS client_phone,
                   coalesce(procedure.requires_anamnesis AND item.status IN ('scheduled', 'confirmed', 'checked_in')
                            AND NOT clinic_manager.anamnesis_ok(item.tenant_id, item.client_id), false)
                       AS anamnesis_pending
            FROM clinic_manager.appointments item
            LEFT JOIN clinic_manager.clients client ON client.tenant_id = item.tenant_id AND client.id = item.client_id
            LEFT JOIN clinic_manager.procedures procedure
              ON procedure.tenant_id = item.tenant_id AND procedure.id = item.procedure_id
            WHERE item.tenant_id = :tenant AND item.starts_at < :end AND item.ends_at > :start
            ORDER BY item.starts_at, item.id LIMIT 3000
        """, start=start, end=end)

    def busy(self, start: datetime, end: datetime, exclude: UUID | None = None) -> list[Record]:
        return self._all("""
            SELECT id, professional_id, room_id, equipment_id, starts_at, ends_at FROM clinic_manager.appointments
            WHERE tenant_id = :tenant AND status <> 'cancelled' AND starts_at < :end AND ends_at > :start
              AND (CAST(:exclude AS uuid) IS NULL OR id <> CAST(:exclude AS uuid))
        """, start=start, end=end, exclude=exclude)

    def appointment(self, appointment_id: UUID, *, lock: bool = False) -> Record | None:
        return self._one(f"""
            SELECT {APPOINTMENT_FIELDS}, request_digest FROM clinic_manager.appointments
            WHERE tenant_id = :tenant AND id = :id {'FOR UPDATE' if lock else ''}
        """, id=appointment_id)

    def group(self, appointment_id: UUID) -> list[Record]:
        """Horários do mesmo atendimento (vários procedimentos), o primeiro antes, cancelados fora."""
        return self._all(f"""
            SELECT {APPOINTMENT_FIELDS} FROM clinic_manager.appointments
            WHERE tenant_id = :tenant AND kind = 'appointment' AND status NOT IN ('cancelled', 'no_show')
              AND coalesce(group_id, id) = :id
            ORDER BY group_id IS NOT NULL, starts_at, created_at
        """, id=appointment_id)

    def by_request(self, request_id: UUID) -> Record | None:
        return self._one(f"""
            SELECT {APPOINTMENT_FIELDS}, request_digest FROM clinic_manager.appointments
            WHERE tenant_id = :tenant AND request_id = :request
        """, request=request_id)

    def lock_professional(self, professional_id: UUID) -> Record | None:
        """Serializa reservas da empresa (profissional e escolha automática de sala) até o fim da transação.

        Trava consultiva, porque a recepção não tem permissão de alterar o cadastro do profissional.
        """
        self.connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('clinic:' || :tenant, 0))"),
                                {"tenant": str(self.tenant)})
        return self._one("SELECT id, active FROM clinic_manager.professionals WHERE tenant_id = :tenant AND id = :id",
                         id=professional_id)

    def insert_appointment(self, values: Record) -> Record:
        return self._one(f"""
            INSERT INTO clinic_manager.appointments (tenant_id, kind, status, unit_id, professional_id, procedure_id,
                client_id, room_id, equipment_id, starts_at, ends_at, price_cents, label, notes, source, fit_in,
                package_id, group_id, request_id, request_digest, created_by)
            VALUES (:tenant, :kind, :status, :unit_id, :professional_id, :procedure_id, :client_id, :room_id,
                :equipment_id, :starts_at, :ends_at, :price_cents, :label, :notes, :source, :fit_in, :package_id,
                :group_id, :request_id, :request_digest, :actor)
            RETURNING {APPOINTMENT_FIELDS}
        """, actor=self.actor, **{"group_id": None, **values})

    def update_appointment(self, appointment_id: UUID, values: Record) -> Record | None:
        sets = ", ".join(f"{name} = :{name}" for name in values)
        return self._one(f"""
            UPDATE clinic_manager.appointments SET {sets}, updated_at = now()
            WHERE tenant_id = :tenant AND id = :id RETURNING {APPOINTMENT_FIELDS}
        """, id=appointment_id, **values)

    def audit(self, limit: int = 100) -> list[Record]:
        return self._all("""
            SELECT id, actor_id, table_name, record_id, operation, changed, created_at FROM clinic_manager.audit_log
            WHERE tenant_id = :tenant ORDER BY created_at DESC, id DESC LIMIT :limit
        """, limit=limit)

    def today(self) -> date:
        return self.connection.execute(text("SELECT (now() AT TIME ZONE 'America/Sao_Paulo')::date")).scalar_one()
