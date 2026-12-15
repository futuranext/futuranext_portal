-- Clinic Manager: importação de dados de outro sistema (Avec) e saldo do cliente (crédito ou dívida).
--
-- * client_credits: extrato imutável do saldo do cliente. Valor positivo é crédito (a favor do cliente),
--   negativo é dívida. O saldo é a soma. Lançamentos manuais e de importação são do administrador; a
--   comanda paga com o saldo do cliente grava o débito (kind = 'comanda') ao fechar.
-- * sale_payments.method ganha 'saldo_cliente' (pagamento com o crédito do cliente).
-- * import_links: liga o registro de origem (sistema, tipo, chave) ao registro criado aqui, para uma
--   segunda importação do mesmo arquivo não duplicar nada.
-- * import_runs: resumo de cada importação (contagens e mensagens, sem dados pessoais).
-- * appointments.source ganha 'importacao'.

SET LOCAL search_path = pg_catalog, extensions, public;

CREATE TABLE clinic_manager.client_credits (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    client_id uuid NOT NULL,
    amount_cents integer NOT NULL CHECK (amount_cents <> 0 AND amount_cents BETWEEN -999999999 AND 999999999),
    kind text NOT NULL CHECK (kind IN ('importacao', 'ajuste', 'comanda')),
    sale_id uuid,
    reason text NOT NULL CHECK (length(btrim(reason)) BETWEEN 2 AND 300),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, client_id) REFERENCES clinic_manager.clients (tenant_id, id),
    FOREIGN KEY (tenant_id, sale_id) REFERENCES clinic_manager.sales (tenant_id, id),
    CHECK ((kind = 'comanda') = (sale_id IS NOT NULL))
);
CREATE INDEX client_credits_client ON clinic_manager.client_credits (tenant_id, client_id, created_at DESC);
-- Uma comanda debita o saldo uma vez só.
CREATE UNIQUE INDEX client_credits_sale ON clinic_manager.client_credits (tenant_id, sale_id) WHERE sale_id IS NOT NULL;

CREATE TABLE clinic_manager.import_links (
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('avec')),
    kind text NOT NULL CHECK (kind IN ('client', 'procedure', 'appointment', 'package', 'credit')),
    external_key text NOT NULL CHECK (length(external_key) BETWEEN 1 AND 300),
    local_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, source, kind, external_key)
);

CREATE TABLE clinic_manager.import_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES futuranext.organizations (id) ON DELETE CASCADE,
    source text NOT NULL CHECK (source IN ('avec')),
    summary jsonb NOT NULL CHECK (jsonb_typeof(summary) = 'object' AND pg_column_size(summary) <= 65536),
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX import_runs_recent ON clinic_manager.import_runs (tenant_id, created_at DESC);

ALTER TABLE clinic_manager.appointments DROP CONSTRAINT appointments_source_check;
ALTER TABLE clinic_manager.appointments ADD CONSTRAINT appointments_source_check
    CHECK (source IN ('manual', 'whatsapp', 'importacao'));

ALTER TABLE clinic_manager.sale_payments DROP CONSTRAINT sale_payments_method_check;
ALTER TABLE clinic_manager.sale_payments ADD CONSTRAINT sale_payments_method_check
    CHECK (method IN ('dinheiro', 'pix', 'debito', 'credito', 'credito_parcelado', 'outro', 'saldo_cliente'));

DO $$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['client_credits', 'import_links', 'import_runs'] LOOP
        EXECUTE format('ALTER TABLE clinic_manager.%I ENABLE ROW LEVEL SECURITY', relation);
        EXECUTE format('ALTER TABLE clinic_manager.%I FORCE ROW LEVEL SECURITY', relation);
        EXECUTE format('CREATE POLICY owner_operations ON clinic_manager.%I TO %I USING (true) WITH CHECK (true)',
                       relation, current_user);
    END LOOP;
END
$$;

-- Saldo: a recepção lê (para usar na comanda) e grava só o débito de uma comanda; o resto é do administrador.
CREATE POLICY clinic_read ON clinic_manager.client_credits FOR SELECT TO fn_app
    USING (clinic_manager.can_read(tenant_id));
CREATE POLICY clinic_insert ON clinic_manager.client_credits FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_admin(tenant_id)
                OR (kind = 'comanda' AND amount_cents < 0 AND clinic_manager.can_read(tenant_id)));
CREATE TRIGGER audit AFTER INSERT OR UPDATE OR DELETE ON clinic_manager.client_credits
    FOR EACH ROW EXECUTE FUNCTION clinic_manager.audit();

CREATE POLICY clinic_admin_read ON clinic_manager.import_links FOR SELECT TO fn_app
    USING (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_admin_insert ON clinic_manager.import_links FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_admin_read ON clinic_manager.import_runs FOR SELECT TO fn_app
    USING (clinic_manager.can_admin(tenant_id));
CREATE POLICY clinic_admin_insert ON clinic_manager.import_runs FOR INSERT TO fn_app
    WITH CHECK (clinic_manager.can_admin(tenant_id));

-- Imutáveis: só SELECT e INSERT.
GRANT SELECT, INSERT ON clinic_manager.client_credits, clinic_manager.import_links, clinic_manager.import_runs
    TO fn_app;

-- Agenda simultânea: o encaixe lançado pela equipe pode ocupar o mesmo horário de outro atendimento do
-- profissional. Os demais (inclusive os do atendente do WhatsApp) continuam sem sobreposição; a API ainda
-- confere, sob a trava do profissional, que um atendimento comum não caia sobre um encaixe.
ALTER TABLE clinic_manager.appointments DROP CONSTRAINT appointments_professional_overlap;
ALTER TABLE clinic_manager.appointments ADD CONSTRAINT appointments_professional_overlap EXCLUDE USING gist (
    tenant_id WITH =, professional_id WITH =, tstzrange(starts_at, ends_at, '[)') WITH &&
) WHERE (status <> 'cancelled' AND professional_id IS NOT NULL AND NOT fit_in);
