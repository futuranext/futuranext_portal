-- Clinic Manager (fase 5): tabela de preços da IA (painel de consumo) e e-mails da clínica.
--
-- * ai_prices: preço por milhão de tokens de cada modelo, editado pelo administrador da plataforma;
--   nenhum preço fica fixo no código. O custo é estimado na consulta (tokens × preço vigente).
-- * email_outbox: e-mails a enviar (confirmação, lembrete, cancelamento, orçamento, recibo e
--   vencimento de pacote). Uma linha por (empresa, tipo, referência): não há envio repetido.
--   O corpo é montado na hora do envio, sem dados de saúde, e respeita o e-mail autorizado do cliente.
-- * O envio roda sem usuário, no contexto fn.bot = 'clinica-mail' (clinic_manager.mail_scope), que só
--   lê o necessário para montar os e-mails.

SET LOCAL search_path = pg_catalog, extensions, public;

CREATE TABLE clinic_manager.ai_prices (
    model text PRIMARY KEY CHECK (model ~ '^[a-z0-9][a-z0-9.:-]{1,63}$'),
    input_per_million numeric(12, 4) NOT NULL CHECK (input_per_million >= 0),
    cached_input_per_million numeric(12, 4) NOT NULL DEFAULT 0 CHECK (cached_input_per_million >= 0),
    output_per_million numeric(12, 4) NOT NULL CHECK (output_per_million >= 0),
    currency text NOT NULL DEFAULT 'USD' CHECK (currency IN ('USD', 'BRL')),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid REFERENCES auth.users (id) ON DELETE SET NULL
);
ALTER TABLE clinic_manager.ai_prices ENABLE ROW LEVEL SECURITY;
ALTER TABLE clinic_manager.ai_prices FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.ai_prices TO %I USING (true) WITH CHECK (true)',
                   current_user);
END $$;
CREATE POLICY platform_read ON clinic_manager.ai_prices FOR SELECT TO fn_app
    USING (futuranext.tenant() IS NULL AND futuranext.has_permission('admin.access'));
CREATE POLICY platform_write ON clinic_manager.ai_prices FOR ALL TO fn_app
    USING (futuranext.tenant() IS NULL AND futuranext.has_permission('admin.product.manage'))
    WITH CHECK (futuranext.tenant() IS NULL AND futuranext.has_permission('admin.product.manage'));
GRANT SELECT, INSERT, DELETE ON clinic_manager.ai_prices TO fn_app;
GRANT UPDATE (input_per_million, cached_input_per_million, output_per_million, currency, updated_at, updated_by)
    ON clinic_manager.ai_prices TO fn_app;

CREATE TABLE clinic_manager.email_outbox (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('confirmation', 'reminder', 'cancellation', 'budget', 'receipt',
                                       'package_expiry')),
    ref text NOT NULL CHECK (length(ref) BETWEEN 1 AND 120),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'skipped', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    last_error text CHECK (length(last_error) <= 120),
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    created_by uuid,
    UNIQUE (tenant_id, kind, ref)
);
CREATE INDEX email_outbox_pending ON clinic_manager.email_outbox (tenant_id, id) WHERE status = 'pending';
ALTER TABLE clinic_manager.email_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE clinic_manager.email_outbox FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.email_outbox TO %I USING (true) WITH CHECK (true)',
                   current_user);
END $$;

CREATE FUNCTION clinic_manager.mail_scope(org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT current_setting('fn.bot', true) = 'clinica-mail'
       AND org = futuranext.tenant()
       AND futuranext.actor() IS NULL
       AND EXISTS (
            SELECT FROM futuranext.organizations org_row
            JOIN futuranext.tenant_products license ON license.tenant_id = org_row.id
            JOIN futuranext.products product ON product.id = license.product_id
            WHERE org_row.id = org AND org_row.active AND product.slug = 'clinica' AND product.active
              AND license.active AND license.starts_at <= now() AND (license.ends_at IS NULL OR license.ends_at > now())
       )
$$;

-- Empresas com a clínica ativa (para o envio percorrer): só identificadores.
CREATE FUNCTION clinic_manager.mail_tenants() RETURNS TABLE (tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT DISTINCT org_row.id FROM futuranext.organizations org_row
    JOIN futuranext.tenant_products license ON license.tenant_id = org_row.id
    JOIN futuranext.products product ON product.id = license.product_id
    WHERE org_row.active AND product.slug = 'clinica' AND product.active AND license.active
      AND license.starts_at <= now() AND (license.ends_at IS NULL OR license.ends_at > now())
$$;

CREATE FUNCTION clinic_manager.mail_company(org uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT name FROM futuranext.organizations WHERE id = org AND clinic_manager.mail_scope(org)
$$;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['clients', 'appointments', 'professionals', 'procedures', 'units', 'packages',
                                    'budgets', 'budget_items', 'sales', 'sale_items', 'sale_payments', 'email_outbox'] LOOP
        EXECUTE format('CREATE POLICY mail_read ON clinic_manager.%I FOR SELECT TO fn_app
                        USING (clinic_manager.mail_scope(tenant_id))', relation);
    END LOOP;
END
$$;
CREATE POLICY mail_insert ON clinic_manager.email_outbox FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.mail_scope(tenant_id) AND kind IN ('reminder', 'package_expiry'));
CREATE POLICY mail_update ON clinic_manager.email_outbox FOR UPDATE TO fn_app
    USING (clinic_manager.mail_scope(tenant_id)) WITH CHECK (clinic_manager.mail_scope(tenant_id));
-- A equipe e o atendente do WhatsApp colocam e-mails na fila; a equipe vê a situação dos envios.
CREATE POLICY clinic_insert ON clinic_manager.email_outbox FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_read(tenant_id) OR clinic_manager.bot_scope(tenant_id));
CREATE POLICY clinic_read ON clinic_manager.email_outbox FOR SELECT TO fn_app
    USING (clinic_manager.can_read(tenant_id) OR clinic_manager.bot_scope(tenant_id));

GRANT SELECT, INSERT ON clinic_manager.email_outbox TO fn_app;
GRANT UPDATE (status, attempts, last_error, sent_at) ON clinic_manager.email_outbox TO fn_app;

REVOKE ALL ON FUNCTION clinic_manager.mail_scope(uuid), clinic_manager.mail_tenants(),
    clinic_manager.mail_company(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION clinic_manager.mail_scope(uuid), clinic_manager.mail_tenants(),
    clinic_manager.mail_company(uuid) TO fn_app;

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
