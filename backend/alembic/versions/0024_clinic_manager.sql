-- Clinic Manager (fase 1): produto `clinica` renomeado e base operacional independente.
--
-- * Schema privado `clinic_manager`, fora da Data API. O papel da API (fn_app) só enxerga a
--   empresa que pode usar a ferramenta `clinica` (futuranext.can_use_tool), com RLS forçada.
-- * Cadastros (unidades, salas, equipamentos, profissionais, procedimentos, expediente e
--   configurações) exigem `cliente_admin`; clientes e agenda podem ser operados por qualquer
--   usuário com a ferramenta (recepção).
-- * Nenhuma tabela, política ou registro do Barber Manager é tocado. A única alteração no núcleo
--   é o nome comercial do produto `clinica`.
-- * Auditoria própria em clinic_manager.audit_log: guarda quem, quando, tabela, registro e os
--   nomes das colunas alteradas, nunca os valores (evita copiar dados pessoais ou de saúde).

SET LOCAL search_path = pg_catalog, extensions, public;
CREATE EXTENSION IF NOT EXISTS btree_gist;

UPDATE futuranext.products
SET name = 'Clinic Manager',
    description = 'Gestão de clínicas de estética: agenda, clientes, procedimentos, equipe, salas e equipamentos.'
WHERE slug = 'clinica';

CREATE SCHEMA clinic_manager;
REVOKE ALL ON SCHEMA clinic_manager FROM PUBLIC;
GRANT USAGE ON SCHEMA clinic_manager TO fn_app;

CREATE FUNCTION clinic_manager.can_read(org uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT futuranext.can_use_tool(org, 'clinica', false)
$$;

CREATE FUNCTION clinic_manager.can_admin(org uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = '' AS $$
    SELECT futuranext.can_use_tool(org, 'clinica', true)
$$;

CREATE TABLE clinic_manager.audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    actor_id uuid,
    table_name text NOT NULL CHECK (length(table_name) <= 63),
    record_id text CHECK (length(record_id) <= 80),
    operation text NOT NULL CHECK (operation IN ('INSERT', 'UPDATE', 'DELETE')),
    changed text[] NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_recent ON clinic_manager.audit_log (tenant_id, created_at DESC);

CREATE FUNCTION clinic_manager.audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    after_row jsonb := CASE WHEN TG_OP = 'DELETE' THEN NULL ELSE to_jsonb(NEW) END;
    before_row jsonb := CASE WHEN TG_OP = 'INSERT' THEN NULL ELSE to_jsonb(OLD) END;
    target jsonb := coalesce(after_row, before_row);
    columns text[];
BEGIN
    IF TG_OP = 'UPDATE' THEN
        SELECT coalesce(array_agg(key ORDER BY key), '{}') INTO columns
        FROM jsonb_object_keys(after_row) AS key
        WHERE after_row -> key IS DISTINCT FROM before_row -> key;
        IF cardinality(columns) = 0 THEN
            RETURN NULL;
        END IF;
    END IF;
    INSERT INTO clinic_manager.audit_log (tenant_id, actor_id, table_name, record_id, operation, changed)
    VALUES (
        (target ->> 'tenant_id')::uuid,
        nullif(current_setting('fn.actor_id', true), '')::uuid,
        TG_TABLE_NAME,
        left(coalesce(target ->> 'id', target ->> 'tenant_id'), 80),
        TG_OP,
        coalesce(columns, '{}')
    );
    RETURN NULL;
END
$$;

-- Configurações da agenda da clínica (uma linha por empresa).
CREATE TABLE clinic_manager.settings (
    tenant_id uuid PRIMARY KEY REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    minimum_notice_minutes integer NOT NULL DEFAULT 60 CHECK (minimum_notice_minutes BETWEEN 0 AND 10080),
    booking_horizon_days integer NOT NULL DEFAULT 90 CHECK (booking_horizon_days BETWEEN 1 AND 365),
    cancellation_notice_minutes integer NOT NULL DEFAULT 1440
        CHECK (cancellation_notice_minutes BETWEEN 0 AND 10080),
    slot_step_minutes integer NOT NULL DEFAULT 15 CHECK (slot_step_minutes IN (5, 10, 15, 20, 30, 60)),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE clinic_manager.units (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 100),
    address text NOT NULL DEFAULT '' CHECK (length(address) <= 300),
    phone text CHECK (phone ~ '^[0-9]{10,15}$'),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE TABLE clinic_manager.rooms (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    unit_id uuid,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, unit_id) REFERENCES clinic_manager.units (tenant_id, id)
);

CREATE TABLE clinic_manager.equipment (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    unit_id uuid,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    next_maintenance date,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, unit_id) REFERENCES clinic_manager.units (tenant_id, id)
);

CREATE TABLE clinic_manager.professionals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 100),
    specialty text NOT NULL DEFAULT '' CHECK (length(specialty) <= 100),
    council_registration text NOT NULL DEFAULT '' CHECK (length(council_registration) <= 40),
    phone text CHECK (phone ~ '^[0-9]{10,15}$'),
    email text CHECK (length(email) <= 320),
    commission_bp integer NOT NULL DEFAULT 0 CHECK (commission_bp BETWEEN 0 AND 10000),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE TABLE clinic_manager.procedures (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 120),
    category text NOT NULL DEFAULT '' CHECK (length(category) <= 60),
    description text NOT NULL DEFAULT '' CHECK (length(description) <= 1000),
    duration_minutes integer NOT NULL CHECK (duration_minutes BETWEEN 5 AND 480),
    price_cents integer NOT NULL CHECK (price_cents BETWEEN 0 AND 99999999),
    needs_room boolean NOT NULL DEFAULT false,
    equipment_id uuid,
    recommended_sessions integer NOT NULL DEFAULT 1 CHECK (recommended_sessions BETWEEN 1 AND 60),
    session_interval_days integer NOT NULL DEFAULT 0 CHECK (session_interval_days BETWEEN 0 AND 365),
    requires_anamnesis boolean NOT NULL DEFAULT false,
    preparation text NOT NULL DEFAULT '' CHECK (length(preparation) <= 1000),
    aftercare text NOT NULL DEFAULT '' CHECK (length(aftercare) <= 1000),
    online_booking boolean NOT NULL DEFAULT true,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, equipment_id) REFERENCES clinic_manager.equipment (tenant_id, id)
);

-- Quem realiza cada procedimento. Sem vínculo, o procedimento não aparece para o profissional.
CREATE TABLE clinic_manager.procedure_professionals (
    tenant_id uuid NOT NULL,
    procedure_id uuid NOT NULL,
    professional_id uuid NOT NULL,
    PRIMARY KEY (tenant_id, procedure_id, professional_id),
    FOREIGN KEY (tenant_id, procedure_id) REFERENCES clinic_manager.procedures (tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, professional_id) REFERENCES clinic_manager.professionals (tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE clinic_manager.hours (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    professional_id uuid NOT NULL,
    unit_id uuid,
    weekday smallint NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    opens_at time(0) NOT NULL,
    closes_at time(0) NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, professional_id) REFERENCES clinic_manager.professionals (tenant_id, id),
    FOREIGN KEY (tenant_id, unit_id) REFERENCES clinic_manager.units (tenant_id, id),
    CHECK (opens_at < closes_at),
    CONSTRAINT hours_overlap EXCLUDE USING gist (
        tenant_id WITH =, professional_id WITH =, weekday WITH =,
        int4range((EXTRACT(EPOCH FROM opens_at))::int, (EXTRACT(EPOCH FROM closes_at))::int, '[)') WITH &&
    ) WHERE (active)
);
CREATE INDEX hours_scope ON clinic_manager.hours (tenant_id, professional_id);

CREATE TABLE clinic_manager.clients (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    full_name text NOT NULL CHECK (length(btrim(full_name)) BETWEEN 2 AND 120),
    social_name text NOT NULL DEFAULT '' CHECK (length(social_name) <= 120),
    phone text CHECK (phone ~ '^[0-9]{10,15}$'),
    email text CHECK (length(email) <= 320),
    birth_date date CHECK (birth_date > DATE '1900-01-01'),
    cpf text CHECK (cpf ~ '^[0-9]{11}$'),
    gender text NOT NULL DEFAULT '' CHECK (gender IN ('', 'feminino', 'masculino', 'outro', 'nao_informar')),
    address text NOT NULL DEFAULT '' CHECK (length(address) <= 300),
    referral_source text NOT NULL DEFAULT '' CHECK (length(referral_source) <= 80),
    notes text NOT NULL DEFAULT '' CHECK (length(notes) <= 2000),
    whatsapp_opt_in boolean NOT NULL DEFAULT false,
    email_opt_in boolean NOT NULL DEFAULT false,
    consent_at timestamptz,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);
CREATE UNIQUE INDEX clients_cpf ON clinic_manager.clients (tenant_id, cpf) WHERE cpf IS NOT NULL;
CREATE INDEX clients_phone ON clinic_manager.clients (tenant_id, phone) WHERE phone IS NOT NULL;
CREATE INDEX clients_name ON clinic_manager.clients (tenant_id, lower(full_name));

-- Agenda: atendimentos e bloqueios (de profissional, sala ou equipamento) na mesma tabela, para o
-- banco impedir sobreposição entre eles.
CREATE TABLE clinic_manager.appointments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('appointment', 'block')),
    status text NOT NULL,
    unit_id uuid,
    professional_id uuid,
    procedure_id uuid,
    client_id uuid,
    room_id uuid,
    equipment_id uuid,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    price_cents integer CHECK (price_cents BETWEEN 0 AND 99999999),
    label text NOT NULL DEFAULT '' CHECK (length(label) <= 120),
    notes text NOT NULL DEFAULT '' CHECK (length(notes) <= 1000),
    source text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'whatsapp')),
    fit_in boolean NOT NULL DEFAULT false,
    cancel_reason text NOT NULL DEFAULT '' CHECK (length(cancel_reason) <= 300),
    request_id uuid NOT NULL,
    request_digest text NOT NULL CHECK (length(request_digest) = 64),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, request_id),
    FOREIGN KEY (tenant_id, unit_id) REFERENCES clinic_manager.units (tenant_id, id),
    FOREIGN KEY (tenant_id, professional_id) REFERENCES clinic_manager.professionals (tenant_id, id),
    FOREIGN KEY (tenant_id, procedure_id) REFERENCES clinic_manager.procedures (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, room_id) REFERENCES clinic_manager.rooms (tenant_id, id),
    FOREIGN KEY (tenant_id, equipment_id) REFERENCES clinic_manager.equipment (tenant_id, id),
    CHECK (ends_at > starts_at AND ends_at - starts_at <= interval '31 days'),
    CHECK (
        (kind = 'appointment'
            AND status IN ('scheduled', 'confirmed', 'checked_in', 'completed', 'cancelled', 'no_show')
            AND professional_id IS NOT NULL AND procedure_id IS NOT NULL AND client_id IS NOT NULL
            AND price_cents IS NOT NULL)
        OR (kind = 'block' AND status IN ('blocked', 'cancelled')
            AND procedure_id IS NULL AND client_id IS NULL AND price_cents IS NULL
            AND num_nonnulls(professional_id, room_id, equipment_id) >= 1
            AND length(btrim(label)) >= 1)
    ),
    CONSTRAINT appointments_professional_overlap EXCLUDE USING gist (
        tenant_id WITH =, professional_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&
    ) WHERE (status <> 'cancelled' AND professional_id IS NOT NULL),
    CONSTRAINT appointments_room_overlap EXCLUDE USING gist (
        tenant_id WITH =, room_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&
    ) WHERE (status <> 'cancelled' AND room_id IS NOT NULL),
    CONSTRAINT appointments_equipment_overlap EXCLUDE USING gist (
        tenant_id WITH =, equipment_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&
    ) WHERE (status <> 'cancelled' AND equipment_id IS NOT NULL)
);
CREATE INDEX appointments_range ON clinic_manager.appointments (tenant_id, starts_at);
CREATE INDEX appointments_client ON clinic_manager.appointments (tenant_id, client_id, starts_at DESC)
    WHERE client_id IS NOT NULL;

DO $$
DECLARE
    relation text;
    admin_tables text[] := ARRAY['settings', 'units', 'rooms', 'equipment', 'professionals', 'procedures',
                                 'procedure_professionals', 'hours'];
    staff_tables text[] := ARRAY['clients', 'appointments'];
BEGIN
    FOREACH relation IN ARRAY admin_tables || staff_tables || ARRAY['audit_log'] LOOP
        EXECUTE format('ALTER TABLE clinic_manager.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE clinic_manager.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
    END LOOP;
    FOREACH relation IN ARRAY admin_tables || staff_tables LOOP
        EXECUTE format('CREATE POLICY clinic_read ON clinic_manager.%I FOR SELECT TO fn_app
                        USING (clinic_manager.can_read(tenant_id))', relation);
        EXECUTE format('CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON clinic_manager.%I
                        FOR EACH ROW EXECUTE FUNCTION clinic_manager.audit()', relation);
    END LOOP;
    FOREACH relation IN ARRAY admin_tables LOOP
        EXECUTE format('CREATE POLICY clinic_admin_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_admin(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_admin_update ON clinic_manager.%I FOR UPDATE TO fn_app
                        USING (clinic_manager.can_admin(tenant_id)) WITH CHECK (clinic_manager.can_admin(tenant_id))',
                       relation);
    END LOOP;
    FOREACH relation IN ARRAY staff_tables LOOP
        EXECUTE format('CREATE POLICY clinic_staff_insert ON clinic_manager.%I FOR INSERT TO fn_app
                        WITH CHECK (clinic_manager.can_read(tenant_id))', relation);
        EXECUTE format('CREATE POLICY clinic_staff_update ON clinic_manager.%I FOR UPDATE TO fn_app
                        USING (clinic_manager.can_read(tenant_id)) WITH CHECK (clinic_manager.can_read(tenant_id))',
                       relation);
    END LOOP;
END
$$;

CREATE POLICY clinic_admin_delete ON clinic_manager.procedure_professionals FOR DELETE TO fn_app
    USING (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_audit_read ON clinic_manager.audit_log FOR SELECT TO fn_app
    USING (clinic_manager.can_admin(tenant_id));

REVOKE ALL ON ALL TABLES IN SCHEMA clinic_manager FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA clinic_manager FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.can_read(uuid), clinic_manager.can_admin(uuid) TO fn_app;

GRANT SELECT, INSERT ON clinic_manager.settings, clinic_manager.units, clinic_manager.rooms,
    clinic_manager.equipment, clinic_manager.professionals, clinic_manager.procedures,
    clinic_manager.procedure_professionals, clinic_manager.hours, clinic_manager.clients,
    clinic_manager.appointments TO fn_app;
GRANT DELETE ON clinic_manager.procedure_professionals TO fn_app;
GRANT SELECT ON clinic_manager.audit_log TO fn_app;
GRANT UPDATE (minimum_notice_minutes, booking_horizon_days, cancellation_notice_minutes, slot_step_minutes,
    updated_at) ON clinic_manager.settings TO fn_app;
GRANT UPDATE (name, address, phone, active) ON clinic_manager.units TO fn_app;
GRANT UPDATE (unit_id, name, active) ON clinic_manager.rooms TO fn_app;
GRANT UPDATE (unit_id, name, next_maintenance, active) ON clinic_manager.equipment TO fn_app;
GRANT UPDATE (name, specialty, council_registration, phone, email, commission_bp, active)
    ON clinic_manager.professionals TO fn_app;
GRANT UPDATE (name, category, description, duration_minutes, price_cents, needs_room, equipment_id,
    recommended_sessions, session_interval_days, requires_anamnesis, preparation, aftercare, online_booking,
    active) ON clinic_manager.procedures TO fn_app;
GRANT UPDATE (unit_id, weekday, opens_at, closes_at, active) ON clinic_manager.hours TO fn_app;
GRANT UPDATE (full_name, social_name, phone, email, birth_date, cpf, gender, address, referral_source, notes,
    whatsapp_opt_in, email_opt_in, consent_at, active, updated_at) ON clinic_manager.clients TO fn_app;
GRANT UPDATE (status, starts_at, ends_at, professional_id, room_id, equipment_id, notes, cancel_reason,
    updated_at) ON clinic_manager.appointments TO fn_app;

DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA clinic_manager FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA clinic_manager FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA clinic_manager FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA clinic_manager FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
