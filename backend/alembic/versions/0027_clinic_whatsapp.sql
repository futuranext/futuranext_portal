-- Clinic Manager (fase 4): atendente de IA pelo WhatsApp, com canal, fila, conversas e worker próprios.
--
-- Nada aqui usa as tabelas bot_* do Barber Manager. O atendente roda sem usuário logado, com
-- fn.bot = 'clinica' e fn.tenant_id = empresa; clinic_manager.bot_scope só aceita esse contexto para
-- empresas ativas, com a licença do Clinic Manager e com o canal da clínica criado. As políticas bot_*
-- dão a ele só leitura dos cadastros e da agenda, criação de clientes e agendamentos de origem
-- WhatsApp e mudança de situação dos agendamentos dele. Nunca lê dados de saúde nem financeiro.

SET LOCAL search_path = pg_catalog, extensions, public;

CREATE TABLE clinic_manager.wa_channel (
    tenant_id uuid PRIMARY KEY REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    instance_id uuid NOT NULL,
    key_id uuid,
    webhook_secret bytea NOT NULL,
    api_key bytea NOT NULL,
    provisioned_at timestamptz NOT NULL DEFAULT now(),
    provisioned_by uuid REFERENCES auth.users (id) ON DELETE SET NULL
);

CREATE TABLE clinic_manager.wa_settings (
    tenant_id uuid PRIMARY KEY REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    enabled boolean NOT NULL DEFAULT true,
    reminders boolean NOT NULL DEFAULT true,
    reminder_hours integer NOT NULL DEFAULT 24 CHECK (reminder_hours BETWEEN 2 AND 72),
    rescue boolean NOT NULL DEFAULT false,
    rescue_days integer NOT NULL DEFAULT 60 CHECK (rescue_days BETWEEN 30 AND 365),
    greeting text NOT NULL DEFAULT '' CHECK (length(greeting) <= 500),
    knowledge text NOT NULL DEFAULT '' CHECK (length(knowledge) <= 4000),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid REFERENCES auth.users (id) ON DELETE SET NULL
);

CREATE TABLE clinic_manager.wa_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    event_id text NOT NULL CHECK (length(event_id) BETWEEN 1 AND 120),
    event_type text NOT NULL CHECK (length(event_type) BETWEEN 1 AND 60),
    payload bytea NOT NULL,
    contact text CHECK (contact ~ '^[0-9a-f]{40}$'),
    received_at timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    locked_until timestamptz,
    last_error text CHECK (length(last_error) <= 120),
    UNIQUE (tenant_id, event_id)
);
CREATE INDEX wa_events_pending ON clinic_manager.wa_events (tenant_id, contact, id) WHERE processed_at IS NULL;

CREATE TABLE clinic_manager.wa_contacts (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    phone text NOT NULL CHECK (phone ~ '^[1-9][0-9]{7,14}$'),
    name text CHECK (length(name) <= 120),
    client_id uuid,
    mode text NOT NULL DEFAULT 'bot' CHECK (mode IN ('bot', 'human')),
    mode_reason text CHECK (length(mode_reason) <= 120),
    opted_out boolean NOT NULL DEFAULT false,
    state jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(state) = 'object' AND pg_column_size(state) <= 8192),
    last_inbound_at timestamptz,
    last_outbound_at timestamptz,
    rescued_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, phone),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id)
);

CREATE TABLE clinic_manager.wa_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL,
    phone text NOT NULL,
    author text NOT NULL CHECK (author IN ('cliente', 'bot', 'equipe')),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 4096),
    event_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid REFERENCES auth.users (id) ON DELETE SET NULL,
    FOREIGN KEY (tenant_id, phone) REFERENCES clinic_manager.wa_contacts (tenant_id, phone) ON DELETE CASCADE
);
CREATE INDEX wa_messages_phone ON clinic_manager.wa_messages (tenant_id, phone, id DESC);
CREATE UNIQUE INDEX wa_messages_event ON clinic_manager.wa_messages (tenant_id, event_id) WHERE event_id IS NOT NULL;

-- Lembrete enviado (um por agendamento) e pedido de confirmação pendente.
ALTER TABLE clinic_manager.appointments ADD COLUMN reminded_at timestamptz;

CREATE FUNCTION clinic_manager.bot_scope(org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT current_setting('fn.bot', true) = 'clinica'
       AND org = futuranext.tenant()
       AND futuranext.actor() IS NULL
       AND EXISTS (
            SELECT FROM clinic_manager.wa_channel channel
            JOIN futuranext.organizations org_row ON org_row.id = channel.tenant_id AND org_row.active
            JOIN futuranext.tenant_products license ON license.tenant_id = channel.tenant_id
            JOIN futuranext.products product ON product.id = license.product_id
            WHERE channel.tenant_id = org AND product.slug = 'clinica' AND product.active AND license.active
              AND license.starts_at <= now() AND (license.ends_at IS NULL OR license.ends_at > now())
       )
$$;

-- A empresa também usa o atendente do Barber Manager (licença ativa ou canal criado)? Só leitura.
CREATE FUNCTION clinic_manager.barber_bot_in_use(org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT clinic_manager.can_read(org) AND (
        EXISTS (SELECT FROM futuranext.bot_channels channel WHERE channel.tenant_id = org
                AND channel.tool_slug = 'barbearia')
        OR EXISTS (SELECT FROM futuranext.tenant_products license
                   JOIN futuranext.products product ON product.id = license.product_id
                   WHERE license.tenant_id = org AND product.slug = 'barbearia' AND product.active
                     AND license.active AND (license.ends_at IS NULL OR license.ends_at > now()))
    )
$$;

CREATE FUNCTION clinic_manager.wa_secret(org uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT webhook_secret FROM clinic_manager.wa_channel WHERE tenant_id = org
$$;

CREATE FUNCTION clinic_manager.wa_record(org uuid, event text, kind text, sealed bytea, contact_key text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM clinic_manager.wa_channel WHERE tenant_id = org) THEN
        RETURN false;
    END IF;
    INSERT INTO clinic_manager.wa_events (tenant_id, event_id, event_type, payload, contact)
    VALUES (org, event, kind, sealed, contact_key)
    ON CONFLICT (tenant_id, event_id) DO NOTHING;
    RETURN FOUND;
END
$$;

CREATE FUNCTION clinic_manager.wa_pending(max_items integer)
RETURNS TABLE (tenant_id uuid, contact text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT event.tenant_id, event.contact
    FROM clinic_manager.wa_events event
    JOIN clinic_manager.wa_channel channel ON channel.tenant_id = event.tenant_id
    JOIN futuranext.organizations org_row ON org_row.id = event.tenant_id AND org_row.active
    WHERE event.processed_at IS NULL
    GROUP BY event.tenant_id, event.contact
    HAVING bool_and(event.locked_until IS NULL OR event.locked_until < now())
    ORDER BY min(event.id)
    LIMIT least(greatest(max_items, 1), 100)
$$;

CREATE FUNCTION clinic_manager.wa_tenants() RETURNS TABLE (tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT channel.tenant_id FROM clinic_manager.wa_channel channel
    JOIN futuranext.organizations org_row ON org_row.id = channel.tenant_id AND org_row.active
$$;

CREATE FUNCTION clinic_manager.wa_prune() RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $$
    WITH removed AS (
        DELETE FROM clinic_manager.wa_events WHERE processed_at < now() - interval '7 days' RETURNING 1
    ) SELECT count(*)::integer FROM removed
$$;

CREATE FUNCTION clinic_manager.wa_company(org uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT name FROM futuranext.organizations WHERE id = org AND clinic_manager.bot_scope(org)
$$;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['wa_channel', 'wa_settings', 'wa_events', 'wa_contacts', 'wa_messages'] LOOP
        EXECUTE format('ALTER TABLE clinic_manager.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE clinic_manager.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
    END LOOP;
    FOREACH relation IN ARRAY ARRAY['wa_channel', 'wa_settings'] LOOP
        EXECUTE format('CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON clinic_manager.%I
                        FOR EACH ROW EXECUTE FUNCTION clinic_manager.audit()', relation);
    END LOOP;
    -- Leitura dos cadastros e da agenda pelo atendente (sem prontuário nem financeiro).
    FOREACH relation IN ARRAY ARRAY['settings', 'units', 'rooms', 'equipment', 'professionals', 'procedures',
                                    'procedure_professionals', 'hours', 'clients', 'appointments', 'packages',
                                    'wa_channel', 'wa_settings', 'wa_events', 'wa_contacts', 'wa_messages'] LOOP
        EXECUTE format('CREATE POLICY bot_read ON clinic_manager.%I FOR SELECT TO fn_app
                        USING (clinic_manager.bot_scope(tenant_id))', relation);
    END LOOP;
END
$$;

-- Equipe: canal (sem segredos, ver grants), preferências, conversas e respostas.
CREATE POLICY clinic_read ON clinic_manager.wa_channel FOR SELECT TO fn_app USING (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_admin_write ON clinic_manager.wa_channel FOR ALL TO fn_app
    USING (clinic_manager.can_admin(tenant_id)) WITH CHECK (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_read ON clinic_manager.wa_settings FOR SELECT TO fn_app USING (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_admin_insert ON clinic_manager.wa_settings FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_admin_update ON clinic_manager.wa_settings FOR UPDATE TO fn_app
    USING (clinic_manager.can_admin(tenant_id)) WITH CHECK (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_read ON clinic_manager.wa_contacts FOR SELECT TO fn_app USING (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_update ON clinic_manager.wa_contacts FOR UPDATE TO fn_app
    USING (clinic_manager.can_read(tenant_id)) WITH CHECK (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_read ON clinic_manager.wa_messages FOR SELECT TO fn_app USING (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_insert ON clinic_manager.wa_messages FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_read(tenant_id) AND author = 'equipe');

-- Atendente: fila, conversas, clientes e agendamentos de origem WhatsApp.
CREATE POLICY bot_update ON clinic_manager.wa_events FOR UPDATE TO fn_app
    USING (clinic_manager.bot_scope(tenant_id)) WITH CHECK (clinic_manager.bot_scope(tenant_id));
CREATE POLICY bot_insert ON clinic_manager.wa_contacts FOR INSERT TO fn_app WITH CHECK (clinic_manager.bot_scope(tenant_id));
CREATE POLICY bot_update ON clinic_manager.wa_contacts FOR UPDATE TO fn_app
    USING (clinic_manager.bot_scope(tenant_id)) WITH CHECK (clinic_manager.bot_scope(tenant_id));
CREATE POLICY bot_insert ON clinic_manager.wa_messages FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.bot_scope(tenant_id) AND author IN ('cliente', 'bot'));
CREATE POLICY bot_insert ON clinic_manager.clients FOR INSERT TO fn_app WITH CHECK (clinic_manager.bot_scope(tenant_id));
CREATE POLICY bot_insert ON clinic_manager.appointments FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.bot_scope(tenant_id) AND kind = 'appointment' AND source = 'whatsapp'
                AND status = 'scheduled' AND NOT fit_in);
CREATE POLICY bot_update ON clinic_manager.appointments FOR UPDATE TO fn_app
    USING (clinic_manager.bot_scope(tenant_id) AND kind = 'appointment')
    WITH CHECK (clinic_manager.bot_scope(tenant_id) AND kind = 'appointment' AND NOT fit_in);

REVOKE ALL ON clinic_manager.wa_channel, clinic_manager.wa_settings, clinic_manager.wa_events,
    clinic_manager.wa_contacts, clinic_manager.wa_messages FROM PUBLIC;
-- O segredo do webhook só é lido pela função wa_secret (recebimento); a chave de envio fica cifrada.
GRANT SELECT (tenant_id, instance_id, key_id, provisioned_at, api_key) ON clinic_manager.wa_channel TO fn_app;
GRANT INSERT, DELETE ON clinic_manager.wa_channel TO fn_app;
GRANT SELECT, INSERT ON clinic_manager.wa_settings TO fn_app;
GRANT UPDATE (enabled, reminders, reminder_hours, rescue, rescue_days, greeting, knowledge, updated_at, updated_by)
    ON clinic_manager.wa_settings TO fn_app;
GRANT SELECT (id, tenant_id, event_id, event_type, payload, contact, received_at, processed_at, attempts, locked_until,
    last_error) ON clinic_manager.wa_events TO fn_app;
GRANT UPDATE (processed_at, attempts, locked_until, last_error) ON clinic_manager.wa_events TO fn_app;
GRANT SELECT, INSERT ON clinic_manager.wa_contacts, clinic_manager.wa_messages TO fn_app;
GRANT UPDATE (name, client_id, mode, mode_reason, opted_out, state, last_inbound_at, last_outbound_at, rescued_at,
    updated_at) ON clinic_manager.wa_contacts TO fn_app;
GRANT UPDATE (reminded_at) ON clinic_manager.appointments TO fn_app;

REVOKE ALL ON FUNCTION clinic_manager.bot_scope(uuid), clinic_manager.barber_bot_in_use(uuid),
    clinic_manager.wa_secret(uuid), clinic_manager.wa_record(uuid, text, text, bytea, text),
    clinic_manager.wa_pending(integer), clinic_manager.wa_tenants(), clinic_manager.wa_prune(),
    clinic_manager.wa_company(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.bot_scope(uuid), clinic_manager.barber_bot_in_use(uuid),
    clinic_manager.wa_secret(uuid), clinic_manager.wa_record(uuid, text, text, bytea, text),
    clinic_manager.wa_pending(integer), clinic_manager.wa_tenants(), clinic_manager.wa_prune(),
    clinic_manager.wa_company(uuid) TO fn_app;

-- Consumo de IA dos dois assistentes (WhatsApp e portal): só contadores, nunca o conteúdo.
CREATE TABLE clinic_manager.ai_usage (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    assistant text NOT NULL CHECK (assistant IN ('whatsapp', 'portal')),
    model text NOT NULL CHECK (length(model) BETWEEN 1 AND 64),
    input_tokens integer NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens integer NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    cached_tokens integer NOT NULL DEFAULT 0 CHECK (cached_tokens >= 0),
    duration_ms integer NOT NULL DEFAULT 0 CHECK (duration_ms >= 0),
    status text NOT NULL CHECK (status IN ('ok', 'error', 'limit')),
    actor_id uuid,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ai_usage_day ON clinic_manager.ai_usage (tenant_id, assistant, created_at);
CREATE INDEX ai_usage_recent ON clinic_manager.ai_usage (created_at);
ALTER TABLE clinic_manager.ai_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE clinic_manager.ai_usage FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.ai_usage TO %I USING (true) WITH CHECK (true)',
                   current_user);
END $$;
CREATE POLICY clinic_admin_read ON clinic_manager.ai_usage FOR SELECT TO fn_app
    USING (clinic_manager.can_admin(tenant_id));
CREATE POLICY platform_read ON clinic_manager.ai_usage FOR SELECT TO fn_app
    USING (futuranext.tenant() IS NULL AND futuranext.has_permission('admin.access'));
GRANT SELECT ON clinic_manager.ai_usage TO fn_app;

CREATE FUNCTION clinic_manager.record_ai_usage(org uuid, kind text, model_name text, tokens_in integer,
    tokens_out integer, tokens_cached integer, elapsed integer, outcome text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF NOT (clinic_manager.bot_scope(org) OR clinic_manager.can_read(org)) THEN
        RAISE EXCEPTION 'sem acesso' USING ERRCODE = '42501';
    END IF;
    INSERT INTO clinic_manager.ai_usage (tenant_id, assistant, model, input_tokens, output_tokens, cached_tokens,
        duration_ms, status, actor_id)
    VALUES (org, kind, model_name, greatest(tokens_in, 0), greatest(tokens_out, 0), greatest(tokens_cached, 0),
        greatest(elapsed, 0), outcome, futuranext.actor());
END
$$;

CREATE FUNCTION clinic_manager.ai_calls_today(org uuid, kind text) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT count(*)::integer FROM clinic_manager.ai_usage
    WHERE tenant_id = org AND assistant = kind AND status <> 'limit'
      AND created_at >= date_trunc('day', now() AT TIME ZONE 'America/Sao_Paulo') AT TIME ZONE 'America/Sao_Paulo'
      AND (clinic_manager.bot_scope(org) OR clinic_manager.can_read(org))
$$;
REVOKE ALL ON FUNCTION clinic_manager.record_ai_usage(uuid, text, text, integer, integer, integer, integer, text),
    clinic_manager.ai_calls_today(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.record_ai_usage(uuid, text, text, integer, integer, integer, integer, text),
    clinic_manager.ai_calls_today(uuid, text) TO fn_app;

DO $$
DECLARE
    api_role text;
BEGIN
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA clinic_manager FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA clinic_manager FROM %I', api_role);
        END IF;
    END LOOP;
END
$$;
